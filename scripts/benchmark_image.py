#!/usr/bin/env python3
"""Standalone geospatial, Arrow, and free-threading benchmark suite.

Runs either directly inside a built here-be-dragons container or from the host
against one or more Docker images, and compares JSON benchmark reports for
GIL vs no-GIL scaling and release-over-release regression checks.

Uses only the Python standard library at module level so it can run on the host
or be unit-tested without extra dependencies.

Usage:
    # From host against a local image
    python3 scripts/benchmark_image.py --image localhost/here-be-dragons:latest

    # Save report JSON and compare two reports (e.g. GIL vs no-GIL, or two releases)
    python3 scripts/benchmark_image.py --image localhost/here-be-dragons:latest --output /tmp/latest.json
    python3 scripts/benchmark_image.py --image localhost/here-be-dragons:latest-nogil --output /tmp/nogil.json
    python3 scripts/benchmark_image.py --compare /tmp/latest.json /tmp/nogil.json

    # Fail with exit code 1 if any benchmark regresses by >25%
    python3 scripts/benchmark_image.py --compare /tmp/old.json /tmp/new.json --regression-threshold 0.25

    # Directly inside a container
    docker run --rm -i localhost/here-be-dragons:latest python - --json < scripts/benchmark_image.py
"""

from __future__ import annotations

import argparse
import concurrent.futures
import importlib
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SCRIPT_PATH = Path(__file__).resolve()


@dataclass
class BenchResult:
    name: str
    category: str
    unit: str
    work_units: int
    threads: int
    rounds: int
    median_ms: float
    min_ms: float
    max_ms: float
    ops_per_sec: float
    speedup: float | None = None
    detail: str = ""


def _measure(
    fn: Callable[[], int],
    *,
    rounds: int,
    warmup: int = 1,
) -> tuple[int, list[float]]:
    """Run ``warmup`` unmeasured calls then ``rounds`` timed calls, returning ms."""
    work_units = 0
    for _ in range(warmup):
        work_units = fn()

    samples_ms: list[float] = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        work_units = fn()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        samples_ms.append(elapsed_ms)
    return work_units, samples_ms


def _summarize(
    *,
    name: str,
    category: str,
    unit: str,
    work_units: int,
    threads: int,
    samples_ms: Sequence[float],
    speedup: float | None = None,
    detail: str = "",
) -> BenchResult:
    med = statistics.median(samples_ms)
    ops = (work_units / (med / 1000.0)) if med > 0 else 0.0
    return BenchResult(
        name=name,
        category=category,
        unit=unit,
        work_units=work_units,
        threads=threads,
        rounds=len(samples_ms),
        median_ms=round(med, 3),
        min_ms=round(min(samples_ms), 3),
        max_ms=round(max(samples_ms), 3),
        ops_per_sec=round(ops, 2),
        speedup=round(speedup, 3) if speedup is not None else None,
        detail=detail,
    )


def _haversine_batch(count: int, seed: int) -> int:
    """Pure-Python trig loop exercising CPython bytecode + float math (GIL-sensitive)."""
    r = 6371.0
    total = 0.0
    lat1 = math.radians(37.7749)
    lon1 = math.radians(-122.4194)
    for i in range(count):
        lat2 = math.radians(30.0 + ((i + seed) % 2000) * 0.01)
        lon2 = math.radians(-125.0 + ((i * 3 + seed) % 2000) * 0.01)
        dlat = lat2 - lat1
        dlon = lon2 - lon1
        a = (
            math.sin(dlat * 0.5) ** 2
            + math.cos(lat1) * math.cos(lat2) * math.sin(dlon * 0.5) ** 2
        )
        total += 2.0 * r * math.asin(math.sqrt(a))
    if total <= 0.0:
        raise AssertionError("Unexpected non-positive distance sum")
    return count


def bench_python_cpu(rounds: int, threads: int, scale: float) -> list[BenchResult]:
    """Pure-Python haversine math: 1-thread vs N-thread (measures no-GIL scaling)."""
    total_pts = max(1_000, int(100_000 * scale))
    per_thread = max(250, total_pts // threads)
    actual_total = per_thread * threads

    units_1t, samples_1t = _measure(
        lambda: _haversine_batch(actual_total, 0),
        rounds=rounds,
    )
    res_1t = _summarize(
        name="python_haversine_1t",
        category="python_cpu",
        unit="pts",
        work_units=units_1t,
        threads=1,
        samples_ms=samples_1t,
    )

    def run_mt() -> int:
        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
            futs = [
                pool.submit(_haversine_batch, per_thread, tid) for tid in range(threads)
            ]
            return sum(f.result() for f in futs)

    units_mt, samples_mt = _measure(run_mt, rounds=rounds)
    med_mt = statistics.median(samples_mt)
    speedup = (res_1t.median_ms / med_mt) if med_mt > 0 else 0.0
    res_mt = _summarize(
        name=f"python_haversine_{threads}t",
        category="python_cpu",
        unit="pts",
        work_units=units_mt,
        threads=threads,
        samples_ms=samples_mt,
        speedup=speedup,
        detail=f"{speedup:.2f}x vs 1t",
    )
    return [res_1t, res_mt]


def bench_shapely_geos(rounds: int, threads: int, scale: float) -> list[BenchResult]:
    """GEOS geometry buffer + intersection + area (1-thread vs N-thread)."""
    shapely = importlib.import_module("shapely")
    np = importlib.import_module("numpy")

    n_geoms = max(100, int(4_000 * scale))
    xs = np.linspace(-120.0, -70.0, n_geoms)
    ys = np.linspace(25.0, 50.0, n_geoms)
    pts = shapely.points(xs, ys)
    clip = shapely.box(-110.0, 30.0, -80.0, 45.0)

    def work_slice(arr: Any) -> int:
        bufs = shapely.buffer(arr, 0.25, quad_segs=8)
        clipped = shapely.intersection(bufs, clip)
        _ = float(shapely.area(clipped).sum())
        return len(arr)

    units_1t, samples_1t = _measure(lambda: work_slice(pts), rounds=rounds)
    res_1t = _summarize(
        name="shapely_geos_1t",
        category="geos",
        unit="geoms",
        work_units=units_1t,
        threads=1,
        samples_ms=samples_1t,
    )

    chunks = np.array_split(pts, threads)

    def run_mt() -> int:
        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
            return sum(pool.map(work_slice, chunks))

    units_mt, samples_mt = _measure(run_mt, rounds=rounds)
    med_mt = statistics.median(samples_mt)
    speedup = (res_1t.median_ms / med_mt) if med_mt > 0 else 0.0
    res_mt = _summarize(
        name=f"shapely_geos_{threads}t",
        category="geos",
        unit="geoms",
        work_units=units_mt,
        threads=threads,
        samples_ms=samples_mt,
        speedup=speedup,
        detail=f"{speedup:.2f}x vs 1t",
    )
    return [res_1t, res_mt]


def bench_pyproj_transform(
    rounds: int, threads: int, scale: float
) -> list[BenchResult]:
    """PROJ batch coordinate reprojection EPSG:4326 -> 3857 -> 32610 (1t vs Nt)."""
    pyproj = importlib.import_module("pyproj")
    np = importlib.import_module("numpy")

    n_pts = max(1_000, int(200_000 * scale))
    lons = np.linspace(-124.0, -120.0, n_pts)
    lats = np.linspace(34.0, 42.0, n_pts)

    def transform_chunk(pair: tuple[Any, Any]) -> int:
        c_lons, c_lats = pair
        t1 = pyproj.Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
        t2 = pyproj.Transformer.from_crs("EPSG:3857", "EPSG:32610", always_xy=True)
        x1, y1 = t1.transform(c_lons, c_lats)
        _x2, _y2 = t2.transform(x1, y1)
        return len(c_lons)

    units_1t, samples_1t = _measure(
        lambda: transform_chunk((lons, lats)),
        rounds=rounds,
    )
    res_1t = _summarize(
        name="pyproj_transform_1t",
        category="proj",
        unit="pts",
        work_units=units_1t,
        threads=1,
        samples_ms=samples_1t,
    )

    lon_chunks = np.array_split(lons, threads)
    lat_chunks = np.array_split(lats, threads)
    chunk_pairs = list(zip(lon_chunks, lat_chunks, strict=True))

    def run_mt() -> int:
        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
            return sum(pool.map(transform_chunk, chunk_pairs))

    units_mt, samples_mt = _measure(run_mt, rounds=rounds)
    med_mt = statistics.median(samples_mt)
    speedup = (res_1t.median_ms / med_mt) if med_mt > 0 else 0.0
    res_mt = _summarize(
        name=f"pyproj_transform_{threads}t",
        category="proj",
        unit="pts",
        work_units=units_mt,
        threads=threads,
        samples_ms=samples_mt,
        speedup=speedup,
        detail=f"{speedup:.2f}x vs 1t",
    )
    return [res_1t, res_mt]


def bench_gdal_raster(rounds: int, _threads: int, scale: float) -> list[BenchResult]:
    """GDAL GeoTIFF ZSTD write + Warp reprojection + raster statistics."""
    gdal = importlib.import_module("osgeo.gdal")
    np = importlib.import_module("numpy")
    gdal.UseExceptions()

    side = max(128, int(1024 * math.sqrt(scale)))
    pixels = side * side
    data = (
        np.arange(pixels, dtype=np.float32).reshape((side, side)) / max(1, pixels)
    ) * 1000.0

    def run_once() -> int:
        with tempfile.TemporaryDirectory() as tmpdir:
            src_path = str(Path(tmpdir) / "src.tif")
            dst_path = str(Path(tmpdir) / "warped.tif")
            drv = gdal.GetDriverByName("GTiff")
            ds = drv.Create(
                src_path,
                side,
                side,
                1,
                gdal.GDT_Float32,
                options=["TILED=YES", "COMPRESS=ZSTD"],
            )
            ds.SetGeoTransform((-123.0, 0.001, 0.0, 38.0, 0.0, -0.001))
            ds.SetProjection("EPSG:4326")
            band = ds.GetRasterBand(1)
            band.WriteArray(data)
            ds.FlushCache()
            ds = None

            warped = gdal.Warp(
                dst_path,
                src_path,
                dstSRS="EPSG:3857",
                creationOptions=["TILED=YES", "COMPRESS=DEFLATE"],
            )
            stats = warped.GetRasterBand(1).ComputeStatistics(False)
            warped = None
            if stats[1] <= 0:
                raise AssertionError(f"Unexpected raster stats: {stats}")
        return pixels

    units, samples = _measure(run_once, rounds=rounds)
    return [
        _summarize(
            name="gdal_raster_warp_zstd",
            category="gdal",
            unit="px",
            work_units=units,
            threads=1,
            samples_ms=samples,
            detail=f"{side}x{side} Float32 ZSTD->DEFLATE Warp",
        )
    ]


def bench_geopandas_io(rounds: int, _threads: int, scale: float) -> list[BenchResult]:
    """GeoPandas GeoPackage (pyogrio/GDAL) and GeoParquet (PyArrow) I/O."""
    gpd = importlib.import_module("geopandas")
    shapely = importlib.import_module("shapely")
    np = importlib.import_module("numpy")

    n_rows = max(200, int(20_000 * scale))
    xs = np.linspace(-124.0, -70.0, n_rows)
    ys = np.linspace(25.0, 49.0, n_rows)
    gdf = gpd.GeoDataFrame(
        {
            "id": np.arange(n_rows, dtype=np.int64),
            "val": np.sin(xs) * 100.0,
            "label": [f"feat_{i % 100}" for i in range(n_rows)],
        },
        geometry=shapely.points(xs, ys),
        crs="EPSG:4326",
    )

    def gpkg_roundtrip() -> int:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "bench.gpkg"
            gdf.to_file(path, driver="GPKG", engine="pyogrio")
            out = gpd.read_file(path, engine="pyogrio")
            if len(out) != n_rows:
                raise AssertionError(f"Expected {n_rows} rows, got {len(out)}")
        return n_rows

    def parquet_roundtrip() -> int:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "bench.parquet"
            gdf.to_parquet(path)
            out = gpd.read_parquet(path)
            if len(out) != n_rows:
                raise AssertionError(f"Expected {n_rows} rows, got {len(out)}")
        return n_rows

    gpkg_units, gpkg_samples = _measure(gpkg_roundtrip, rounds=rounds)
    pq_units, pq_samples = _measure(parquet_roundtrip, rounds=rounds)

    return [
        _summarize(
            name="geopandas_gpkg_io",
            category="io",
            unit="rows",
            work_units=gpkg_units,
            threads=1,
            samples_ms=gpkg_samples,
            detail="pyogrio GPKG write+read",
        ),
        _summarize(
            name="geopandas_parquet_io",
            category="io",
            unit="rows",
            work_units=pq_units,
            threads=1,
            samples_ms=pq_samples,
            detail="pyarrow GeoParquet write+read",
        ),
    ]


def bench_geoarrow_wkb(rounds: int, _threads: int, scale: float) -> list[BenchResult]:
    """GeoArrow WKT->WKB encoding + PyArrow compute/Parquet pipeline."""
    ga = importlib.import_module("geoarrow.pyarrow")
    pa = importlib.import_module("pyarrow")
    pc = importlib.import_module("pyarrow.compute")
    pq = importlib.import_module("pyarrow.parquet")

    n_rows = max(200, int(25_000 * scale))
    wkts = [
        f"POINT ({-122.0 + (i % 1000) * 0.001:.4f} {37.0 + (i % 1000) * 0.001:.4f})"
        for i in range(n_rows)
    ]
    vals = pa.array([float(i % 500) for i in range(n_rows)], type=pa.float64())

    def run_once() -> int:
        wkb = ga.as_wkb(wkts)
        tbl = pa.table({"val": vals, "geom": wkb})
        filtered = tbl.filter(pc.greater(tbl["val"], 250.0))
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "geoarrow.parquet"
            pq.write_table(filtered, path)
            back = pq.read_table(path)
            if back.num_rows != filtered.num_rows:
                raise AssertionError("Row mismatch after Parquet roundtrip")
        return n_rows

    units, samples = _measure(run_once, rounds=rounds)
    return [
        _summarize(
            name="geoarrow_wkb_parquet",
            category="arrow",
            unit="geoms",
            work_units=units,
            threads=1,
            samples_ms=samples,
            detail="WKT->WKB + pyarrow.compute filter + Parquet I/O",
        )
    ]


BENCHMARKS: dict[str, Callable[[int, int, float], list[BenchResult]]] = {
    "python_cpu": bench_python_cpu,
    "shapely_geos": bench_shapely_geos,
    "pyproj_transform": bench_pyproj_transform,
    "gdal_raster": bench_gdal_raster,
    "geopandas_io": bench_geopandas_io,
    "geoarrow_wkb": bench_geoarrow_wkb,
}


def _collect_metadata(rounds: int, threads: int, scale: float) -> dict[str, Any]:
    versions: dict[str, str] = {}
    for mod_name, attr in (
        ("shapely", "geos_version_string"),
        ("pyproj", "proj_version_str"),
        ("osgeo.gdal", "__version__"),
        ("pyarrow", "__version__"),
        ("geopandas", "__version__"),
        ("numpy", "__version__"),
    ):
        try:
            mod = importlib.import_module(mod_name)
            versions[mod_name] = str(getattr(mod, attr, "unknown"))
        except Exception:  # noqa: BLE001
            versions[mod_name] = "unavailable"

    return {
        "python_version": platform.python_version(),
        "py_gil_disabled_build": bool(sysconfig.get_config_var("Py_GIL_DISABLED")),
        "gil_enabled_runtime": bool(getattr(sys, "_is_gil_enabled", lambda: True)()),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count() or 1,
        "rounds": rounds,
        "threads": threads,
        "scale": scale,
        "versions": versions,
    }


def run_benchmarks(
    *,
    rounds: int = 3,
    threads: int | None = None,
    scale: float = 1.0,
    selected: Sequence[str] | None = None,
) -> dict[str, Any]:
    n_threads = threads or min(4, os.cpu_count() or 1)
    names = list(selected) if selected else list(BENCHMARKS)
    unknown = [n for n in names if n not in BENCHMARKS]
    if unknown:
        raise ValueError(
            f"Unknown benchmark(s) {unknown!r}; expected subset of {list(BENCHMARKS)}"
        )

    results: list[BenchResult] = []
    for name in names:
        results.extend(BENCHMARKS[name](rounds, n_threads, scale))

    return {
        "metadata": _collect_metadata(rounds, n_threads, scale),
        "benchmarks": [asdict(r) for r in results],
    }


def format_report_table(report: dict[str, Any]) -> str:
    meta = report["metadata"]
    header = (
        f"Python {meta['python_version']} "
        f"(gil_disabled_build={meta['py_gil_disabled_build']}, "
        f"gil_enabled={meta['gil_enabled_runtime']}, "
        f"cpus={meta['cpu_count']}, threads={meta['threads']}, "
        f"rounds={meta['rounds']}, scale={meta['scale']})"
    )
    lines = [
        header,
        "",
        f"{'Benchmark':<26} {'Median (ms)':>12} {'Min (ms)':>10} {'Throughput':>16} {'Speedup':>9}",
        "-" * 78,
    ]
    for item in report["benchmarks"]:
        throughput = f"{item['ops_per_sec']:,.1f} {item['unit']}/s"
        speedup = f"{item['speedup']:.2f}x" if item.get("speedup") is not None else "-"
        lines.append(
            f"{item['name']:<26} {item['median_ms']:>12.2f} {item['min_ms']:>10.2f} "
            f"{throughput:>16} {speedup:>9}"
        )
    return "\n".join(lines)


def compare_reports(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    regression_threshold: float | None = None,
) -> tuple[str, list[str]]:
    """Compare two JSON benchmark reports and flag regressions above threshold.

    A positive delta means ``candidate`` took longer (slower) than ``baseline``;
    a negative delta means ``candidate`` was faster.
    """
    base_map = {b["name"]: b for b in baseline["benchmarks"]}
    cand_map = {b["name"]: b for b in candidate["benchmarks"]}
    shared = [name for name in base_map if name in cand_map]

    lines = [
        f"{'Benchmark':<26} {'Base (ms)':>11} {'Cand (ms)':>11} {'Delta':>10} {'Factor':>9}  Status",
        "-" * 82,
    ]
    regressions: list[str] = []
    for name in shared:
        b_ms = float(base_map[name]["median_ms"])
        c_ms = float(cand_map[name]["median_ms"])
        if b_ms <= 0:
            delta_pct = 0.0
            factor = 1.0
        else:
            delta_pct = (c_ms - b_ms) / b_ms
            factor = b_ms / c_ms if c_ms > 0 else float("inf")

        status = "ok"
        if regression_threshold is not None and delta_pct > regression_threshold:
            status = "REGRESSION"
            regressions.append(
                f"{name}: {b_ms:.2f}ms -> {c_ms:.2f}ms (+{delta_pct * 100:.1f}%)"
            )
        elif delta_pct < -0.10:
            status = "faster"

        lines.append(
            f"{name:<26} {b_ms:>11.2f} {c_ms:>11.2f} {delta_pct * 100:>+9.1f}% "
            f"{factor:>8.2f}x  {status}"
        )

    return "\n".join(lines), regressions


def docker_benchmark_command(
    image: str,
    *,
    rounds: int = 3,
    threads: int | None = None,
    scale: float = 1.0,
    only: Sequence[str] | None = None,
    force_nogil: bool = False,
) -> list[str]:
    cmd = ["docker", "run", "--rm", "-i", "-e", "MPLCONFIGDIR=/tmp/mpl"]
    if force_nogil:
        cmd.extend(["-e", "PYTHON_GIL=0"])
    cmd.extend(
        [image, "python", "-", "--json", "--rounds", str(rounds), "--scale", str(scale)]
    )
    if threads is not None:
        cmd.extend(["--threads", str(threads)])
    if only:
        cmd.extend(["--only", ",".join(only)])
    return cmd


def run_in_docker(
    image: str,
    *,
    rounds: int = 3,
    threads: int | None = None,
    scale: float = 1.0,
    only: Sequence[str] | None = None,
    force_nogil: bool = False,
) -> dict[str, Any]:
    cmd = docker_benchmark_command(
        image,
        rounds=rounds,
        threads=threads,
        scale=scale,
        only=only,
        force_nogil=force_nogil,
    )
    proc = subprocess.run(
        cmd,
        input=SCRIPT_PATH.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(
            f"Benchmark container {image!r} failed (exit={proc.returncode}):\n"
            f"{proc.stderr}"
        )
    report: dict[str, Any] = json.loads(proc.stdout)
    report["metadata"]["image"] = image
    report["metadata"]["forced_nogil"] = force_nogil
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run or compare geospatial/Arrow/no-GIL benchmarks for here-be-dragons."
    )
    parser.add_argument(
        "--image",
        help="Run the suite inside this Docker image from the host.",
    )
    parser.add_argument(
        "--compare-image",
        help="Also run inside a second Docker image and compare against --image.",
    )
    parser.add_argument(
        "--compare",
        nargs=2,
        metavar=("BASELINE_JSON", "CANDIDATE_JSON"),
        help="Compare two saved benchmark JSON reports.",
    )
    parser.add_argument(
        "--regression-threshold",
        type=float,
        default=None,
        help="Fail with exit 1 if any benchmark slows down more than this fraction (e.g. 0.25 = 25%%).",
    )
    parser.add_argument(
        "--force-nogil",
        action="store_true",
        help="Pass PYTHON_GIL=0 when running --image or --compare-image.",
    )
    parser.add_argument(
        "--rounds", type=int, default=3, help="Timed rounds per benchmark."
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=None,
        help="Worker threads for parallel benchmarks (default: min(4, cpu_count)).",
    )
    parser.add_argument(
        "--scale",
        type=float,
        default=1.0,
        help="Workload scale multiplier (e.g. 0.2 for quick runs, 1.0 default).",
    )
    parser.add_argument(
        "--only",
        help=f"Comma-separated subset of benchmarks ({','.join(BENCHMARKS)}).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write JSON report to this path.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print raw JSON report to stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    selected = (
        [s.strip() for s in args.only.split(",") if s.strip()] if args.only else None
    )

    if args.compare:
        base_path, cand_path = Path(args.compare[0]), Path(args.compare[1])
        baseline = json.loads(base_path.read_text(encoding="utf-8"))
        candidate = json.loads(cand_path.read_text(encoding="utf-8"))
        table, regressions = compare_reports(
            baseline,
            candidate,
            regression_threshold=args.regression_threshold,
        )
        print(table)
        if regressions:
            print("\nRegressions detected:", file=sys.stderr)
            for item in regressions:
                print(f"  - {item}", file=sys.stderr)
            return 1
        return 0

    if args.image:
        report = run_in_docker(
            args.image,
            rounds=args.rounds,
            threads=args.threads,
            scale=args.scale,
            only=selected,
            force_nogil=args.force_nogil and not args.compare_image,
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(report, indent=2) + "\n", encoding="utf-8"
            )

        if args.compare_image:
            cand = run_in_docker(
                args.compare_image,
                rounds=args.rounds,
                threads=args.threads,
                scale=args.scale,
                only=selected,
                force_nogil=args.force_nogil,
            )
            table, regressions = compare_reports(
                report,
                cand,
                regression_threshold=args.regression_threshold,
            )
            print(table)
            return 1 if regressions else 0

        print(
            json.dumps(report, indent=2) if args.json else format_report_table(report)
        )
        return 0

    report = run_benchmarks(
        rounds=args.rounds,
        threads=args.threads,
        scale=args.scale,
        selected=selected,
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2) if args.json else format_report_table(report))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
