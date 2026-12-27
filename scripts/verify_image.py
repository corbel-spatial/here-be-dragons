"""In-container post-build verification script for here-be-dragons Docker images.

Designed to run inside a built container in a single spin-up:

    docker run --rm -i \
        -e EXPECTED_PYTHON=v3.15.3 \
        -e EXPECTED_GEOS=3.15.1 \
        -e EXPECTED_PROJ=9.9.1 \
        -e EXPECTED_GDAL=v3.13.4 \
        -e EXPECTED_ARROW=apache-arrow-27.0.0 \
        -e EXPECTED_MARIMO=0.26.1 \
        localhost/here-be-dragons:latest python - --json < scripts/verify_image.py

Uses only the Python standard library at module level so it can also be imported
on the host for unit testing.
"""

from __future__ import annotations

import argparse
import importlib
import json
import math
import os
import platform
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

REQUIRED_PACKAGES = (
    "numpy",
    "pandas",
    "pyproj",
    "shapely",
    "osgeo.gdal",
    "pyarrow",
    "geoarrow.pyarrow",
    "geopandas",
    "pyogrio",
    "marimo",
    "lonboard",
)

OPTIONAL_PACKAGES = (
    "geojson",
    "fiona",
    "geoalchemy2",
    "geopy",
    "mapclassify",
    "matplotlib",
    "psycopg",
    "psycopg2",
)


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str


def normalize_expected_version(raw: str, fallback_tag: str = "") -> str:
    """Normalize a tag string from versions.env into a comparable version token.

    Handles:
    - Leading prefixes like ``v``, ``apache-arrow-``
    - ``main`` branch builds by falling back to ``fallback_tag`` (e.g. ``3.17``)
    """
    value = raw.strip()
    if not value:
        return ""
    if value == "main":
        value = fallback_tag.strip()
        if not value:
            return ""
        # Strip trailing "-dev" / ".dev" from synthetic tags like "3.17.0-dev"
        value = re.sub(r"[-.]dev$", "", value)
    return re.sub(r"^[a-zA-Z-]+", "", value)


def _canonicalize_prerelease(version: str) -> str:
    """Normalize prerelease spellings (e.g. ``beta2`` -> ``b2``, ``RC1`` -> ``rc1``)."""
    v = version.lower()
    v = re.sub(r"alpha(\d+)", r"a\1", v)
    v = re.sub(r"beta(\d+)", r"b\1", v)
    return v


def _contains_version_token(haystack: str, needle: str) -> bool:
    """Return True if ``needle`` appears in ``haystack`` on clean version boundaries."""
    pattern = rf"(?<!\d){re.escape(needle)}(?!\d|-?(?:a|alpha|b|beta|rc)\d)"
    return bool(re.search(pattern, haystack, flags=re.IGNORECASE))


def version_matches(
    actual: str,
    expected_raw: str,
    *,
    fallback_tag: str = "",
    core_only: bool = False,
) -> bool:
    """Return True if ``actual`` matches ``expected_raw``.

    When ``core_only=True`` (used for Arrow where C++ reports ``-SNAPSHOT`` and
    Python reports ``.dev0``), only the ``major.minor.patch`` core is compared.
    """
    expected = normalize_expected_version(expected_raw, fallback_tag=fallback_tag)
    if not expected:
        return False

    if core_only:
        expected_core = re.search(r"\d+\.\d+\.\d+", expected)
        actual_core = re.search(r"\d+\.\d+\.\d+", actual)
        if not expected_core or not actual_core:
            return False
        return expected_core.group(0) == actual_core.group(0)

    if _contains_version_token(actual, expected):
        return True

    return _contains_version_token(
        _canonicalize_prerelease(actual),
        _canonicalize_prerelease(expected),
    )


def _run_cmd(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return (proc.stdout or proc.stderr).strip()


def check_python_version() -> CheckResult:
    expected = os.environ.get("EXPECTED_PYTHON", "")
    fallback = os.environ.get("EXPECTED_PYTHON_FALLBACK", "")
    py_cli = _run_cmd(["python", "--version"]).split()[-1]
    py3_cli = _run_cmd(["python3", "--version"]).split()[-1]
    py_rt = platform.python_version()

    is_main = expected.strip() == "main"
    if is_main and not fallback:
        return CheckResult(
            "python_version",
            False,
            "EXPECTED_PYTHON is 'main' without EXPECTED_PYTHON_FALLBACK",
        )
    ok_cli = version_matches(py_cli, expected, fallback_tag=fallback)
    ok_cli3 = version_matches(py3_cli, expected, fallback_tag=fallback)
    ok_rt = version_matches(py_rt, expected, fallback_tag=fallback)
    passed = ok_cli and ok_cli3 and ok_rt
    detail = (
        f"expected={expected!r} (fallback={fallback!r}), "
        f"python={py_cli}, python3={py3_cli}, runtime={py_rt}"
    )
    return CheckResult("python_version", passed, detail)


def check_geos_version() -> CheckResult:
    expected = os.environ.get("EXPECTED_GEOS", "")
    cli_ver = _run_cmd(["geos-config", "--version"])
    shapely = importlib.import_module("shapely")
    py_ver = str(shapely.geos_version_string)
    passed = version_matches(cli_ver, expected) and version_matches(py_ver, expected)
    return CheckResult(
        "geos_version",
        passed,
        f"expected={expected!r}, geos-config={cli_ver}, shapely={py_ver}",
    )


def check_proj_version() -> CheckResult:
    expected = os.environ.get("EXPECTED_PROJ", "")
    cli_ver = _run_cmd(["proj"]).splitlines()[0]
    pyproj = importlib.import_module("pyproj")
    py_ver = str(pyproj.proj_version_str)
    passed = version_matches(cli_ver, expected) and version_matches(py_ver, expected)
    return CheckResult(
        "proj_version",
        passed,
        f"expected={expected!r}, proj={cli_ver}, pyproj={py_ver}",
    )


def check_gdal_version() -> CheckResult:
    expected = os.environ.get("EXPECTED_GDAL", "")
    cli_ver = _run_cmd(["gdal-config", "--version"])
    gdal = importlib.import_module("osgeo.gdal")
    py_ver = str(gdal.__version__)
    passed = version_matches(cli_ver, expected) and version_matches(py_ver, expected)
    return CheckResult(
        "gdal_version",
        passed,
        f"expected={expected!r}, gdal-config={cli_ver}, osgeo.gdal={py_ver}",
    )


def check_arrow_version() -> CheckResult:
    expected = os.environ.get("EXPECTED_ARROW", "")
    pyarrow = importlib.import_module("pyarrow")
    py_ver = str(pyarrow.__version__)
    cpp_ver = str(pyarrow.cpp_version)
    passed = version_matches(py_ver, expected, core_only=True) and version_matches(
        cpp_ver, expected, core_only=True
    )
    return CheckResult(
        "arrow_version",
        passed,
        f"expected={expected!r}, pyarrow={py_ver}, cpp={cpp_ver}",
    )


def check_marimo_version() -> CheckResult:
    expected = os.environ.get("EXPECTED_MARIMO", "")
    cli_ver = _run_cmd(["marimo", "--version"])
    marimo = importlib.import_module("marimo")
    py_ver = str(marimo.__version__)
    passed = version_matches(cli_ver, expected) and version_matches(py_ver, expected)
    return CheckResult(
        "marimo_version",
        passed,
        f"expected={expected!r}, cli={cli_ver}, marimo={py_ver}",
    )


def check_core_imports() -> CheckResult:
    missing: list[str] = []
    for mod in REQUIRED_PACKAGES:
        try:
            importlib.import_module(mod)
        except Exception as exc:  # noqa: BLE001
            missing.append(f"{mod} ({exc})")

    present_optional: list[str] = []
    missing_optional: list[str] = []
    for mod in OPTIONAL_PACKAGES:
        try:
            importlib.import_module(mod)
            present_optional.append(mod)
        except Exception:  # noqa: BLE001
            missing_optional.append(mod)

    passed = len(missing) == 0
    detail = (
        f"missing_required={missing}, "
        f"optional_present={present_optional}, "
        f"optional_missing={missing_optional}"
    )
    return CheckResult("core_imports", passed, detail)


def check_shapely_smoke() -> CheckResult:
    geom = importlib.import_module("shapely.geometry")
    circle = geom.Point(0, 0).buffer(1.0)
    box1 = geom.box(0, 0, 2, 2)
    box2 = geom.box(1, 1, 3, 3)
    inter_area = box1.intersection(box2).area
    passed = math.isclose(circle.area, math.pi, rel_tol=1e-2) and math.isclose(
        inter_area, 1.0, rel_tol=1e-9
    )
    return CheckResult(
        "shapely_smoke",
        passed,
        f"unit_circle_area={circle.area:.4f}, box_intersection_area={inter_area:.4f}",
    )


def check_pyproj_smoke() -> CheckResult:
    pyproj = importlib.import_module("pyproj")
    pyproj_datadir = importlib.import_module("pyproj.datadir")
    data_dir = Path(pyproj_datadir.get_data_dir())
    proj_db = data_dir / "proj.db"
    transformer = pyproj.Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
    x, y = transformer.transform(-122.4194, 37.7749)
    passed = (
        proj_db.exists()
        and math.isclose(x, -13627665.27, rel_tol=1e-4)
        and math.isclose(y, 4547675.35, rel_tol=1e-4)
    )
    return CheckResult(
        "pyproj_smoke",
        passed,
        f"proj_db={proj_db} (exists={proj_db.exists()}), sf_3857=({x:.2f}, {y:.2f})",
    )


def check_gdal_smoke() -> CheckResult:
    gdal = importlib.import_module("osgeo.gdal")
    gdal.UseExceptions()
    driver_count = gdal.GetDriverCount()
    gtiff = gdal.GetDriverByName("GTiff")
    gpkg = gdal.GetDriverByName("GPKG")
    mem = gdal.GetDriverByName("MEM")
    ds = mem.Create("", 4, 4, 1, gdal.GDT_Byte)
    band = ds.GetRasterBand(1)
    band.Fill(42)
    stats = band.ComputeStatistics(False)
    ds = None
    passed = (
        driver_count > 0
        and gtiff is not None
        and gpkg is not None
        and math.isclose(stats[0], 42.0)
        and math.isclose(stats[1], 42.0)
    )
    return CheckResult(
        "gdal_smoke",
        passed,
        f"drivers={driver_count}, GTiff={gtiff is not None}, GPKG={gpkg is not None}, mem_stats={stats}",
    )


def check_geopandas_io_smoke() -> CheckResult:
    gpd = importlib.import_module("geopandas")
    geom = importlib.import_module("shapely.geometry")

    gdf = gpd.GeoDataFrame(
        {"name": ["sf", "nyc"]},
        geometry=[geom.Point(-122.4194, 37.7749), geom.Point(-74.0060, 40.7128)],
        crs="EPSG:4326",
    )
    projected = gdf.to_crs("EPSG:3857")

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        gpkg_path = tmp / "test.gpkg"
        parquet_path = tmp / "test.parquet"

        projected.to_file(gpkg_path, driver="GPKG", engine="pyogrio")
        from_gpkg = gpd.read_file(gpkg_path, engine="pyogrio")

        projected.to_parquet(parquet_path)
        from_parquet = gpd.read_parquet(parquet_path)

    passed = (
        len(from_gpkg) == 2
        and len(from_parquet) == 2
        and from_gpkg.crs == projected.crs
        and from_parquet.crs == projected.crs
        and bool(from_gpkg.geometry.geom_equals_exact(projected.geometry, 1e-6).all())
        and bool(
            from_parquet.geometry.geom_equals_exact(projected.geometry, 1e-6).all()
        )
    )
    return CheckResult(
        "geopandas_io_smoke",
        passed,
        f"gpkg_rows={len(from_gpkg)}, parquet_rows={len(from_parquet)}, crs={from_parquet.crs}",
    )


def check_geoarrow_smoke() -> CheckResult:
    ga = importlib.import_module("geoarrow.pyarrow")
    arr = ga.as_wkb(["POINT (0 1)", "POINT (2 3)"])
    passed = len(arr) == 2
    return CheckResult(
        "geoarrow_smoke",
        passed,
        f"len={len(arr)}, type={arr.type}",
    )


def check_tools_uv_pixi() -> CheckResult:
    uv_ver = _run_cmd(["uv", "--version"])
    pixi_ver = _run_cmd(["pixi", "--version"])
    passed = uv_ver.startswith("uv ") and pixi_ver.startswith("pixi ")
    return CheckResult("tools_uv_pixi", passed, f"uv={uv_ver}, pixi={pixi_ver}")


def check_runtime_env() -> CheckResult:
    uid = os.getuid()
    notebook = Path("/home/ubuntu/here-be-dragons.py")
    gdal_data = os.environ.get("GDAL_DATA", "")
    passed = uid == 1000 and notebook.is_file() and bool(gdal_data)
    return CheckResult(
        "runtime_env",
        passed,
        f"uid={uid}, notebook_exists={notebook.is_file()}, GDAL_DATA={gdal_data!r}",
    )


ALL_CHECKS: tuple[tuple[str, Callable[[], CheckResult]], ...] = (
    ("python_version", check_python_version),
    ("geos_version", check_geos_version),
    ("proj_version", check_proj_version),
    ("gdal_version", check_gdal_version),
    ("arrow_version", check_arrow_version),
    ("marimo_version", check_marimo_version),
    ("core_imports", check_core_imports),
    ("shapely_smoke", check_shapely_smoke),
    ("pyproj_smoke", check_pyproj_smoke),
    ("gdal_smoke", check_gdal_smoke),
    ("geopandas_io_smoke", check_geopandas_io_smoke),
    ("geoarrow_smoke", check_geoarrow_smoke),
    ("tools_uv_pixi", check_tools_uv_pixi),
    ("runtime_env", check_runtime_env),
)


def run_all_checks() -> list[CheckResult]:
    results: list[CheckResult] = []
    for name, check_fn in ALL_CHECKS:
        try:
            results.append(check_fn())
        except Exception as exc:  # noqa: BLE001
            results.append(CheckResult(name, False, f"{type(exc).__name__}: {exc}"))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify a here-be-dragons Docker image."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON results to stdout.",
    )
    args = parser.parse_args(argv)

    results = run_all_checks()
    all_passed = all(r.passed for r in results)

    if args.as_json:
        payload: dict[str, Any] = {
            "passed": all_passed,
            "checks": [asdict(r) for r in results],
        }
        print(json.dumps(payload, indent=2))
    else:
        for r in results:
            status = "PASS" if r.passed else "FAIL"
            print(f"[{status}] {r.name}: {r.detail}")

    return 0 if all_passed else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
