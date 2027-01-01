"""Unit tests for scripts/benchmark_image.py."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import benchmark_image
import pytest


def test_is_nogil_image_and_short_label() -> None:
    assert benchmark_image.is_nogil_image("localhost/here-be-dragons:latest-nogil")
    assert benchmark_image.is_nogil_image(
        "ghcr.io/corbel-spatial/here-be-dragons:nogil"
    )
    assert benchmark_image.is_nogil_image("localhost/here-be-dragons:next-nogil-amd64")
    assert benchmark_image.is_nogil_image("localhost/here-be-dragons:py3.15.3t")
    assert not benchmark_image.is_nogil_image("localhost/here-be-dragons:latest")
    assert not benchmark_image.is_nogil_image("localhost/here-be-dragons:next")
    assert not benchmark_image.is_nogil_image("localhost/here-be-dragons:py3.15.3")

    assert (
        benchmark_image.short_image_label(
            "ghcr.io/corbel-spatial/here-be-dragons:next-nogil"
        )
        == "next-nogil"
    )


def test_run_benchmarks_smoke_subset() -> None:
    report = benchmark_image.run_benchmarks(
        rounds=2,
        threads=2,
        scale=0.02,
        selected=(
            "python_cpu",
            "shapely_objects",
            "shapely_geos",
            "geopandas_sjoin",
            "pyproj_transform",
        ),
    )
    assert report["metadata"]["rounds"] == 2
    assert report["metadata"]["threads"] == 2
    names = [b["name"] for b in report["benchmarks"]]
    assert names == [
        "python_haversine_1t",
        "python_haversine_2t",
        "shapely_objects_1t",
        "shapely_objects_2t",
        "shapely_objects_2p",
        "shapely_geos_1t",
        "shapely_geos_2t",
        "geopandas_sjoin",
        "pyproj_transform_1t",
        "pyproj_transform_2t",
        "pyproj_datum_grid_1t",
        "pyproj_datum_grid_2t",
    ]
    by_name = {b["name"]: b for b in report["benchmarks"]}
    assert by_name["shapely_objects_2p"]["category"] == "multiprocess"
    assert by_name["shapely_objects_2p"]["speedup"] > 0
    for item in report["benchmarks"]:
        assert item["median_ms"] >= 0
        assert item["min_ms"] <= item["median_ms"] <= item["max_ms"]
        assert item["stdev_ms"] >= 0
        assert item["cv_pct"] >= 0
        assert item["ops_per_sec"] >= 0

    table = benchmark_image.format_report_table(report)
    assert "python_haversine_1t" in table
    assert "shapely_objects_2t" in table
    assert "geopandas_sjoin" in table

    md_table = benchmark_image.format_report_table(report, markdown=True)
    assert "| Benchmark | Median (ms) |" in md_table
    assert "| `geopandas_sjoin` |" in md_table


def test_run_benchmarks_unknown_raises() -> None:
    with pytest.raises(ValueError, match="Unknown benchmark"):
        benchmark_image.run_benchmarks(selected=("nonexistent",))


def test_compare_reports_and_regression_threshold() -> None:
    baseline = {
        "metadata": {"image": "localhost/here-be-dragons:latest"},
        "benchmarks": [
            {"name": "alpha", "median_ms": 100.0},
            {"name": "beta", "median_ms": 200.0},
        ],
    }
    candidate = {
        "metadata": {"image": "localhost/here-be-dragons:latest-nogil"},
        "benchmarks": [
            {"name": "alpha", "median_ms": 50.0},  # 2x faster
            {"name": "beta", "median_ms": 260.0},  # +30% slower
        ],
    }
    table, regressions = benchmark_image.compare_reports(
        baseline, candidate, regression_threshold=0.25
    )
    assert "faster" in table
    assert "REGRESSION" in table
    assert len(regressions) == 1
    assert "beta" in regressions[0]

    md_table, _ = benchmark_image.compare_reports(
        baseline, candidate, regression_threshold=0.25, markdown=True
    )
    assert "| `latest` (ms) |" in md_table
    assert "| `latest-nogil` (ms) |" in md_table

    _, no_regressions = benchmark_image.compare_reports(
        baseline, candidate, regression_threshold=0.50
    )
    assert no_regressions == []


def test_compare_matrix_four_variants() -> None:
    reports = [
        (
            "latest",
            {
                "benchmarks": [
                    {"name": "haversine_4t", "median_ms": 60.0, "cv_pct": 1.2}
                ]
            },
        ),
        (
            "latest-nogil",
            {
                "benchmarks": [
                    {"name": "haversine_4t", "median_ms": 18.0, "cv_pct": 2.0}
                ]
            },
        ),
        (
            "next",
            {
                "benchmarks": [
                    {"name": "haversine_4t", "median_ms": 58.0, "cv_pct": 1.5}
                ]
            },
        ),
        (
            "next-nogil",
            {
                "benchmarks": [
                    {"name": "haversine_4t", "median_ms": 80.0, "cv_pct": 1.8}
                ]
            },
        ),
    ]
    md, regs = benchmark_image.compare_matrix(
        reports, regression_threshold=0.25, markdown=True
    )
    assert "| `latest` (ms) |" in md
    assert "**3.33x**" in md
    assert "**REGR**" in md
    assert len(regs) == 1
    assert "next-nogil/haversine_4t" in regs[0]

    plain, _ = benchmark_image.compare_matrix(reports, markdown=False)
    assert "latest-nogil" in plain
    assert "3.33x" in plain


def test_docker_benchmark_command() -> None:
    cmd = benchmark_image.docker_benchmark_command(
        "localhost/here-be-dragons:latest-nogil",
        rounds=5,
        threads=4,
        scale=0.5,
        only=("python_cpu", "shapely_geos"),
        force_nogil=True,
    )
    assert cmd[:4] == ["docker", "run", "--rm", "-i"]
    assert cmd[4:6] == ["--tmpfs", "/tmp:rw,size=512m"]
    for env_flag in (
        "MPLCONFIGDIR=/tmp/mpl",
        "OMP_NUM_THREADS=1",
        "OPENBLAS_NUM_THREADS=1",
        "MKL_NUM_THREADS=1",
        "GDAL_NUM_THREADS=1",
        "RAYON_NUM_THREADS=1",
        "PYTHON_GIL=0",
    ):
        assert env_flag in cmd
    assert (
        cmd[-11:]
        == [
            "localhost/here-be-dragons:latest-nogil",
            "python",
            "-",
            "--json",
            "--rounds",
            "5",
            "--scale",
            "0.5",
            "--threads",
            "4",
            "--only",
            "python_cpu,shapely_geos",
        ][-11:]
    )
    cmd_gil1 = benchmark_image.docker_benchmark_command(
        "localhost/here-be-dragons:latest-nogil",
        gil_env="1",
    )
    assert "PYTHON_GIL=1" in cmd_gil1
    assert "PYTHON_GIL=0" not in cmd_gil1

    cmd_default = benchmark_image.docker_benchmark_command(
        "localhost/here-be-dragons:latest",
        gil_env=None,
    )
    assert all(not part.startswith("PYTHON_GIL=") for part in cmd_default)

    cmd_cpus = benchmark_image.docker_benchmark_command(
        "localhost/here-be-dragons:latest",
        cpus=4.0,
    )
    assert "--cpus" in cmd_cpus
    assert "4.0" in cmd_cpus

    with pytest.raises(ValueError, match="cpus must be > 0"):
        benchmark_image.docker_benchmark_command(
            "localhost/here-be-dragons:latest",
            cpus=0,
        )


def test_main_compare_json_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base_file = tmp_path / "base.json"
    cand_file = tmp_path / "cand.json"
    base_file.write_text(
        json.dumps({"metadata": {}, "benchmarks": [{"name": "x", "median_ms": 10.0}]}),
        encoding="utf-8",
    )
    cand_file.write_text(
        json.dumps({"metadata": {}, "benchmarks": [{"name": "x", "median_ms": 15.0}]}),
        encoding="utf-8",
    )

    rc_ok = benchmark_image.main(["--compare", str(base_file), str(cand_file)])
    assert rc_ok == 0
    assert "+50.0%" in capsys.readouterr().out

    rc_fail = benchmark_image.main(
        [
            "--compare",
            str(base_file),
            str(cand_file),
            "--regression-threshold",
            "0.25",
        ]
    )
    assert rc_fail == 1


def test_main_matrix_mode_mocked_docker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        is_forced_nogil = "PYTHON_GIL=0" in cmd
        is_nogil_img = any(
            part.endswith("-nogil") for part in cmd if "here-be-dragons:" in part
        )
        ms = 16.0 if is_forced_nogil else 56.0
        payload = {
            "metadata": {
                "python_version": "3.15.3",
                "py_gil_disabled_build": is_nogil_img,
                "gil_enabled_runtime": not is_forced_nogil,
                "gil_reenabled_by": (
                    ["osgeo.gdal"] if (is_nogil_img and not is_forced_nogil) else []
                ),
                "cpu_count": 4,
                "threads": 4,
                "rounds": 2,
                "scale": 0.1,
            },
            "benchmarks": [
                {
                    "name": "python_haversine_4t",
                    "category": "python_cpu",
                    "unit": "pts",
                    "work_units": 1000,
                    "threads": 4,
                    "rounds": 2,
                    "median_ms": ms,
                    "min_ms": ms,
                    "max_ms": ms,
                    "stdev_ms": 0.0,
                    "cv_pct": 0.0,
                    "ops_per_sec": 1000.0,
                    "speedup": 3.5 if is_forced_nogil else 1.0,
                }
            ],
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    out_json = tmp_path / "matrix.json"
    summary_md = tmp_path / "summary.md"
    report_md = tmp_path / "BENCHMARKS.md"
    with patch.object(benchmark_image.subprocess, "run", side_effect=fake_run) as m_run:
        rc = benchmark_image.main(
            [
                "--matrix",
                "--rounds",
                "2",
                "--passes",
                "1",
                "--scale",
                "0.1",
                "--markdown",
                "--output",
                str(out_json),
                "--summary-file",
                str(summary_md),
                "--markdown-report",
                str(report_md),
            ]
        )
    assert rc == 0
    assert m_run.call_count == 6
    # Default --matrix runs 6 columns: latest, latest-nogil (default),
    # latest-nogil (GIL=0), next, next-nogil (default), next-nogil (GIL=0)
    nogil_flags = ["PYTHON_GIL=0" in c.args[0] for c in m_run.call_args_list]
    assert nogil_flags == [False, False, True, False, False, True]
    assert out_json.is_file()
    saved = json.loads(out_json.read_text(encoding="utf-8"))
    assert list(saved.keys()) == [
        "latest",
        "latest-nogil (default)",
        "latest-nogil (GIL=0)",
        "next",
        "next-nogil (default)",
        "next-nogil (GIL=0)",
    ]
    assert summary_md.is_file()
    assert report_md.is_file()
    doc = report_md.read_text(encoding="utf-8")
    assert "# Here Be Dragons — Benchmarks" in doc
    assert "## Summary" in doc
    assert "## Multi-Thread Scaling" in doc
    assert "###" not in doc
    assert "Benchmark Breakdown" in doc
    assert "✅ **3.50x**" in doc
    assert "| Benchmark | Description |" in doc
    assert "Pure-Python haversine math" in doc
    assert "`latest` (`3.15.3`, base)" in doc
    assert "`latest-nogil (default)` (`3.15.3t`)" in doc
    assert "`latest-nogil (GIL=0)` (`3.15.3t`)" in doc
    assert "`PYTHON_GIL=0`" in doc
    assert "> [!WARNING] GIL re-enabled on import without `PYTHON_GIL=0`:" in doc
    assert "`osgeo.gdal`" in doc
    for verbose_heading in (
        "Overall Ranking",
        "Throughput Summary",
        "Tested Variants",
        "Methodology & Reproduction",
    ):
        assert verbose_heading not in doc
    for old_emoji in ("📊", "🏆", "🧪", "⚡", "🧵", "🚀", "🔬", "🟢", "🔴"):
        assert old_emoji not in doc
    assert "**3.50x**" in capsys.readouterr().out

    # --no-dual-nogil falls back to the 4-variant matrix
    with patch.object(
        benchmark_image.subprocess, "run", side_effect=fake_run
    ) as m_run4:
        rc4 = benchmark_image.main(
            ["--matrix", "--no-dual-nogil", "--rounds", "2", "--passes", "1"]
        )
    assert rc4 == 0
    assert m_run4.call_count == 4
    assert ["PYTHON_GIL=0" in c.args[0] for c in m_run4.call_args_list] == [
        False,
        True,
        False,
        True,
    ]


def test_gil_ablation_mode_mocked_docker(tmp_path: Path) -> None:
    seen_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        seen_cmds.append(cmd)
        is_gil0 = "PYTHON_GIL=0" in cmd
        ms = 18.0 if is_gil0 else 60.0
        payload = {
            "metadata": {
                "python_version": "3.15.3",
                "py_gil_disabled_build": True,
                "gil_enabled_runtime": not is_gil0,
            },
            "benchmarks": [
                {
                    "name": "python_haversine_4t",
                    "category": "python_cpu",
                    "unit": "pts",
                    "work_units": 1000,
                    "threads": 4,
                    "rounds": 2,
                    "median_ms": ms,
                    "min_ms": ms,
                    "max_ms": ms,
                    "stdev_ms": 0.0,
                    "cv_pct": 0.0,
                    "ops_per_sec": 1000.0,
                }
            ],
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    out_json = tmp_path / "ablation.json"
    summary_md = tmp_path / "summary.md"
    with patch.object(benchmark_image.subprocess, "run", side_effect=fake_run):
        rc = benchmark_image.main(
            [
                "--gil-ablation",
                "localhost/here-be-dragons:latest-nogil",
                "--passes",
                "1",
                "--rounds",
                "2",
                "--markdown",
                "--output",
                str(out_json),
                "--summary-file",
                str(summary_md),
            ]
        )
    assert rc == 0
    assert len(seen_cmds) == 2
    assert "PYTHON_GIL=1" in seen_cmds[0]
    assert "PYTHON_GIL=0" in seen_cmds[1]
    assert list(json.loads(out_json.read_text(encoding="utf-8")).keys()) == [
        "latest-nogil (GIL=1)",
        "latest-nogil (GIL=0)",
    ]
    summary_text = summary_md.read_text(encoding="utf-8")
    assert "## PYTHON_GIL=1 vs PYTHON_GIL=0 Ablation (`latest-nogil`)" in summary_text
    assert "`latest-nogil (GIL=1)` (ms)" in summary_text
    assert "`latest-nogil (GIL=0)` (ms)" in summary_text


def test_format_benchmarks_doc_ranking_and_indicators() -> None:
    reports = [
        (
            "latest",
            {
                "metadata": {
                    "machine": "x86_64",
                    "cpu_count": 8,
                    "threads": 4,
                    "rounds": 5,
                    "scale": 1.0,
                    "python_version": "3.15.3",
                    "py_gil_disabled_build": False,
                    "gil_enabled_runtime": True,
                    "versions": {
                        "shapely": "3.15.1-CAPI-1.20",
                        "pyproj": "9.9.1",
                        "osgeo.gdal": "3.13.4",
                        "pyarrow": "27.0.0",
                        "geopandas": "1.2.1",
                    },
                },
                "benchmarks": [
                    {
                        "name": "cpu_1t",
                        "category": "python_cpu",
                        "threads": 1,
                        "median_ms": 100.0,
                    },
                    {
                        "name": "cpu_4t",
                        "category": "python_cpu",
                        "threads": 4,
                        "median_ms": 100.0,
                        "speedup": 0.92,
                    },
                ],
            },
        ),
        (
            "slow",
            {
                "metadata": {
                    "python_version": "3.15.3",
                    "py_gil_disabled_build": False,
                    "gil_enabled_runtime": True,
                    "versions": {
                        "shapely": "3.15.1-CAPI-1.20",
                        "pyproj": "9.9.1",
                        "osgeo.gdal": "3.13.4",
                        "pyarrow": "27.0.0",
                        "geopandas": "1.2.1",
                    },
                },
                "benchmarks": [
                    {
                        "name": "cpu_1t",
                        "category": "python_cpu",
                        "threads": 1,
                        "median_ms": 102.0,  # ~0.98x neutral
                    },
                    {
                        "name": "cpu_4t",
                        "category": "python_cpu",
                        "threads": 4,
                        "median_ms": 140.0,  # +40% regression
                        "speedup": 1.10,
                    },
                ],
            },
        ),
        (
            "fast-nogil",
            {
                "metadata": {
                    "python_version": "3.16.0a3",
                    "py_gil_disabled_build": True,
                    "gil_enabled_runtime": False,
                    "versions": {
                        "shapely": "3.15.1-CAPI-1.20",
                        "pyproj": "9.9.1",
                        "osgeo.gdal": "3.14.0beta2",
                        "pyarrow": "28.0.0.dev0",
                        "geopandas": "1.2.1",
                    },
                },
                "benchmarks": [
                    {
                        "name": "cpu_1t",
                        "category": "python_cpu",
                        "threads": 1,
                        "median_ms": 110.0,  # ~0.91x slower
                    },
                    {
                        "name": "cpu_4t",
                        "category": "python_cpu",
                        "threads": 4,
                        "median_ms": 25.0,  # 4.00x faster
                        "speedup": 3.80,
                    },
                ],
            },
        ),
    ]

    doc = benchmark_image.format_benchmarks_doc(
        reports, regression_threshold=0.25, generated_date="2026-12-30"
    )
    assert "`2026-12-30` (UTC)" in doc
    assert "Category-weighted geomean vs `latest` (`3.15.3`, `1.00x`)" in doc
    assert "## Summary" in doc
    # Preserves input variant order
    latest_pos = doc.index("| `latest` *(base)* | `3.15.3` |")
    slow_pos = doc.index("| `slow` | `3.15.3` |")
    fast_pos = doc.index("| `fast-nogil` | `3.16.0a3t` |")
    assert latest_pos < slow_pos < fast_pos
    assert "> **Stack:** GEOS `3.15.1` · PROJ `9.9.1` · GeoPandas `1.2.1`" in doc
    assert "`latest`/`slow`: GDAL `3.13.4`, PyArrow `27.0.0`" in doc
    assert "`fast-nogil`: GDAL `3.14.0beta2`, PyArrow `28.0.0.dev0`" in doc
    # Python versions appear in table headers too
    assert (
        "| `latest` (`3.15.3`) | `slow` (`3.15.3`) | `fast-nogil` (`3.16.0a3t`) |"
        in doc
    )
    assert (
        "| Benchmark | Description | `latest` (`3.15.3`, base) | `slow` (`3.15.3`) | `fast-nogil` (`3.16.0a3t`) |"
        in doc
    )
    # Scaling indicators
    assert "❌ 0.92x" in doc
    assert "✅ **3.80x**" in doc
    # Breakdown indicators: neutral has no emoji, regression has REGR
    assert "| `cpu_1t` | - | 100.0 ms | 0.98x | ❌ 0.91x |" in doc
    assert "| `cpu_4t` | - | 100.0 ms | ❌ **0.71x** (REGR) | ✅ **4.00x** |" in doc
    assert "🟢" not in doc
    assert "🔴" not in doc

    # Stack line omitted when no versions metadata is present
    no_versions = [
        (
            "a",
            {
                "metadata": {"threads": 4},
                "benchmarks": [{"name": "x", "median_ms": 10.0}],
            },
        ),
        (
            "b",
            {
                "metadata": {"threads": 4},
                "benchmarks": [{"name": "x", "median_ms": 10.0}],
            },
        ),
    ]
    assert "> **Stack:**" not in benchmark_image.format_benchmarks_doc(no_versions)


def test_clear_sindex_invalidates_geometry_array_cache() -> None:
    gpd = pytest.importorskip("geopandas")
    shapely = pytest.importorskip("shapely")
    gdf = gpd.GeoDataFrame(
        {"id": [1, 2]},
        geometry=shapely.points([0.0, 1.0], [0.0, 1.0]),
        crs="EPSG:4326",
    )
    _ = gdf.sindex
    sindex_attr = "_sindex"
    assert getattr(gdf.geometry.array, sindex_attr) is not None
    benchmark_image._clear_sindex(gdf)
    assert getattr(gdf.geometry.array, sindex_attr) is None


def test_shapely_geos_strided_chunks_balanced() -> None:
    np = pytest.importorskip("numpy")
    shapely = pytest.importorskip("shapely")
    n_geoms = 400
    pts = shapely.points(
        np.linspace(-120.0, -70.0, n_geoms),
        np.linspace(25.0, 50.0, n_geoms),
    )
    clip = shapely.box(-110.0, 30.0, -80.0, 45.0)
    chunks = [pts[i::4] for i in range(4)]
    counts = [
        int(
            (
                ~shapely.is_empty(shapely.intersection(shapely.buffer(c, 0.25), clip))
            ).sum()
        )
        for c in chunks
    ]
    assert max(counts) - min(counts) <= 1


def test_interleaved_passes_rotate_and_merge() -> None:
    call_order: list[str] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        img = next(
            part for part in cmd if part.startswith("localhost/here-be-dragons:")
        )
        call_order.append(img.rsplit(":", 1)[-1])
        is_nogil = "PYTHON_GIL=0" in cmd
        base_ms = 20.0 if is_nogil else 60.0
        payload = {
            "metadata": {
                "python_version": "3.15.3",
                "py_gil_disabled_build": is_nogil,
                "gil_enabled_runtime": not is_nogil,
                "cpu_count": 4,
                "threads": 4,
                "rounds": 2,
                "scale": 0.1,
            },
            "benchmarks": [
                {
                    "name": "python_haversine_1t",
                    "category": "python_cpu",
                    "unit": "pts",
                    "work_units": 1000,
                    "threads": 1,
                    "rounds": 2,
                    "median_ms": 50.0,
                    "min_ms": 50.0,
                    "max_ms": 50.0,
                    "stdev_ms": 0.0,
                    "cv_pct": 0.0,
                    "ops_per_sec": 20000.0,
                    "samples_ms": [50.0, 50.0],
                },
                {
                    "name": "python_haversine_4t",
                    "category": "python_cpu",
                    "unit": "pts",
                    "work_units": 1000,
                    "threads": 4,
                    "rounds": 2,
                    "median_ms": base_ms,
                    "min_ms": base_ms,
                    "max_ms": base_ms,
                    "stdev_ms": 0.0,
                    "cv_pct": 0.0,
                    "ops_per_sec": 1000.0,
                    "speedup": 50.0 / base_ms,
                    "samples_ms": [base_ms, base_ms],
                    "detail": f"{50.0 / base_ms:.2f}x vs 1t",
                },
            ],
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    with patch.object(benchmark_image.subprocess, "run", side_effect=fake_run):
        parser = benchmark_image.build_parser()
        args = parser.parse_args(["--matrix", "--passes", "3", "--rounds", "6"])
        images = [
            f"localhost/here-be-dragons:{v}"
            for v in benchmark_image.DEFAULT_MATRIX_VARIANTS
        ]
        collected = benchmark_image._run_interleaved_images(
            images, args=args, selected=None
        )

    assert len(call_order) == 12
    assert call_order[:4] == ["latest", "latest-nogil", "next", "next-nogil"]
    assert call_order[4:8] == ["latest-nogil", "next", "next-nogil", "latest"]
    assert call_order[8:12] == ["next", "next-nogil", "latest", "latest-nogil"]
    for _lbl, rep in collected:
        assert rep["metadata"]["passes"] == 3
        assert rep["metadata"]["rounds"] == 6
        assert len(rep["benchmarks"][0]["samples_ms"]) == 6
        assert len(rep["benchmarks"][1]["samples_ms"]) == 6


def test_gil_mode_resolution_and_symmetry() -> None:
    parser = benchmark_image.build_parser()

    auto_args = parser.parse_args(["--image", "a", "--compare-image", "b"])
    assert (
        benchmark_image._resolve_gil_env("localhost/here-be-dragons:latest", auto_args)
        is None
    )
    assert (
        benchmark_image._resolve_gil_env(
            "localhost/here-be-dragons:latest-nogil", auto_args
        )
        == "0"
    )

    force_args = parser.parse_args(
        ["--image", "custom-a", "--compare-image", "custom-b", "--force-nogil"]
    )
    assert benchmark_image._resolve_gil_env("custom-a", force_args) == "0"
    assert benchmark_image._resolve_gil_env("custom-b", force_args) == "0"

    gil1_args = parser.parse_args(["--gil-mode", "1"])
    assert (
        benchmark_image._resolve_gil_env(
            "localhost/here-be-dragons:latest-nogil", gil1_args
        )
        == "1"
    )

    default_args = parser.parse_args(["--gil-mode", "default"])
    assert (
        benchmark_image._resolve_gil_env(
            "localhost/here-be-dragons:latest-nogil", default_args
        )
        is None
    )


def test_variance_gating_suppresses_noisy_badges() -> None:
    overlapping_base = {
        "name": "x",
        "median_ms": 100.0,
        "samples_ms": [90.0, 98.0, 102.0, 110.0],
    }
    overlapping_cand = {
        "name": "x",
        "median_ms": 106.0,  # 0.94x ratio, but IQRs overlap heavily
        "samples_ms": [96.0, 104.0, 108.0, 116.0],
    }
    separated_base = {
        "name": "x",
        "median_ms": 100.0,
        "samples_ms": [99.0, 99.5, 100.5, 101.0],
    }
    separated_cand = {
        "name": "x",
        "median_ms": 106.0,  # 0.94x ratio, tight non-overlapping IQR
        "samples_ms": [105.0, 105.5, 106.5, 107.0],
    }
    assert not benchmark_image._is_statistically_separated(
        overlapping_base, overlapping_cand
    )
    assert benchmark_image._is_statistically_separated(separated_base, separated_cand)

    reports_overlap = [
        ("base", {"metadata": {}, "benchmarks": [overlapping_base]}),
        ("cand", {"metadata": {}, "benchmarks": [overlapping_cand]}),
    ]
    doc_overlap = benchmark_image.format_benchmarks_doc(reports_overlap)
    assert "| `x` | - | 100.0 ms | 0.94x |" in doc_overlap
    assert "❌ 0.94x" not in doc_overlap

    reports_sep = [
        ("base", {"metadata": {}, "benchmarks": [separated_base]}),
        ("cand", {"metadata": {}, "benchmarks": [separated_cand]}),
    ]
    doc_sep = benchmark_image.format_benchmarks_doc(reports_sep)
    assert "❌ 0.94x" in doc_sep.split("## Summary", 1)[1].split("## ", 1)[0]
    assert "❌ 0.94x" in doc_sep.split("## Benchmark Breakdown", 1)[1]


def test_best_base_prevents_gil_contention_inflation() -> None:
    reports = [
        (
            "latest",
            {
                "metadata": {"python_version": "3.15.3", "threads": 4},
                "benchmarks": [
                    {
                        "name": "python_haversine_1t",
                        "category": "python_cpu",
                        "threads": 1,
                        "median_ms": 50.0,
                    },
                    {
                        "name": "python_haversine_4t",
                        "category": "python_cpu",
                        "threads": 4,
                        "median_ms": 60.0,  # slower than 1t due to GIL contention
                        "speedup": 0.83,
                    },
                ],
            },
        ),
        (
            "latest-nogil",
            {
                "metadata": {
                    "python_version": "3.15.3",
                    "py_gil_disabled_build": True,
                    "gil_enabled_runtime": False,
                    "python_gil_env": "0",
                    "threads": 4,
                },
                "benchmarks": [
                    {
                        "name": "python_haversine_1t",
                        "category": "python_cpu",
                        "threads": 1,
                        "median_ms": 50.0,
                    },
                    {
                        "name": "python_haversine_4t",
                        "category": "python_cpu",
                        "threads": 4,
                        "median_ms": 15.0,
                        "speedup": 3.33,
                    },
                ],
            },
        ),
    ]
    doc = benchmark_image.format_benchmarks_doc(reports)
    # Summary compares 15ms against min(50ms, 60ms) = 50ms -> 3.33x (not 4.00x)
    assert "3.33x" in doc
    assert "`3.15.3t` (`PYTHON_GIL=0`)" in doc


def test_compare_matrix_json_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old_matrix = tmp_path / "old_matrix.json"
    new_matrix = tmp_path / "new_matrix.json"
    old_data = {
        "latest": {
            "metadata": {},
            "benchmarks": [{"name": "alpha", "median_ms": 10.0}],
        },
        "latest-nogil": {
            "metadata": {},
            "benchmarks": [{"name": "alpha", "median_ms": 5.0}],
        },
    }
    new_data = {
        "latest": {
            "metadata": {},
            "benchmarks": [{"name": "alpha", "median_ms": 10.5}],
        },
        "latest-nogil": {
            "metadata": {},
            "benchmarks": [{"name": "alpha", "median_ms": 8.0}],  # +60% regression
        },
    }
    old_matrix.write_text(json.dumps(old_data), encoding="utf-8")
    new_matrix.write_text(json.dumps(new_data), encoding="utf-8")

    # Single matrix JSON renders matrix comparison table
    rc_single = benchmark_image.main(["--compare", str(old_matrix)])
    assert rc_single == 0
    assert "latest-nogil" in capsys.readouterr().out

    # Two matrix JSONs compare per-variant and catch regressions
    rc_pair = benchmark_image.main(
        [
            "--compare",
            str(old_matrix),
            str(new_matrix),
            "--regression-threshold",
            "0.25",
        ]
    )
    assert rc_pair == 1
    out = capsys.readouterr().out
    assert "=== latest ===" in out
    assert "=== latest-nogil ===" in out
    assert "REGRESSION" in out


def test_gdal_tile_plan_constant_work_across_threads() -> None:
    side = 1024
    budgets = []
    for threads in (1, 2, 4, 8):
        n_tiles, tile_side = benchmark_image._gdal_tile_plan(side, threads)
        budgets.append(n_tiles * tile_side * tile_side)
    assert len(set(budgets)) == 1
    assert abs(budgets[0] - side * side) / (side * side) < 0.01


def test_geopandas_io_polygons_and_multithreaded_gpkg_read(
    tmp_path: Path,
) -> None:
    gpd = pytest.importorskip("geopandas")
    captured_geoms: list[str] = []

    def fake_to_parquet(self: Any, _path: object) -> None:
        geom_col = self.geometry
        captured_geoms.extend(str(g) for g in geom_col.geom_type.unique())

    def fake_read_parquet(_path: object) -> object:
        # Return the last written polygon GDF size via a minimal frame
        return gpd.GeoDataFrame({"id": list(range(200))})

    with (
        patch.object(gpd.GeoDataFrame, "to_parquet", fake_to_parquet),
        patch.object(gpd, "read_parquet", fake_read_parquet),
    ):
        results = benchmark_image.bench_geopandas_io(rounds=2, threads=2, scale=0.02)

    names = [r.name for r in results]
    assert names == [
        "geopandas_gpkg_write",
        "geopandas_gpkg_read_1t",
        "geopandas_gpkg_read_2t",
        "geopandas_parquet_write",
        "geopandas_parquet_read",
    ]
    assert "Polygon" in captured_geoms
    assert "MultiPolygon" in captured_geoms
    by_name = {r.name: r for r in results}
    assert by_name["geopandas_gpkg_read_2t"].speedup is not None
    assert by_name["geopandas_gpkg_read_2t"].speedup > 0
    _ = tmp_path


def test_geoarrow_wkb_split_stages_mocked() -> None:
    class FakeArray:
        def __init__(self, data: list[Any]) -> None:
            self.data = data

        def __len__(self) -> int:
            return len(self.data)

    class FakeTable:
        def __init__(self, cols: dict[str, FakeArray]) -> None:
            self.cols = cols
            first = next(iter(cols.values()))
            self.num_rows = len(first)

        def __getitem__(self, key: str) -> FakeArray:
            return self.cols[key]

        def filter(self, mask: list[bool]) -> FakeTable:
            return FakeTable(
                {
                    k: FakeArray([v for v, keep in zip(arr.data, mask) if keep])
                    for k, arr in self.cols.items()
                }
            )

    seen_wkts: list[str] = []

    class FakeGA:
        @staticmethod
        def as_wkb(arr: FakeArray) -> FakeArray:
            seen_wkts.extend(str(x) for x in arr.data)
            return FakeArray([f"WKB:{x}" for x in arr.data])

    class FakePA:
        @staticmethod
        def string() -> str:
            return "string"

        @staticmethod
        def float64() -> str:
            return "float64"

        @staticmethod
        def array(data: list[object], type: str | None = None) -> FakeArray:
            _ = type
            return FakeArray(list(data))

        @staticmethod
        def table(cols: dict[str, FakeArray]) -> FakeTable:
            return FakeTable(cols)

    class FakePC:
        @staticmethod
        def greater(arr: FakeArray, thresh: float) -> list[bool]:
            return [float(x) > thresh for x in arr.data]

    stored: dict[str, FakeTable] = {}

    class FakePQ:
        @staticmethod
        def write_table(tbl: FakeTable, path: Path) -> None:
            stored[str(path)] = tbl

        @staticmethod
        def read_table(path: Path, use_threads: bool = True) -> FakeTable:
            assert use_threads is False
            return stored[str(path)]

    mods: dict[str, object] = {
        "geoarrow.pyarrow": FakeGA,
        "pyarrow": FakePA,
        "pyarrow.compute": FakePC,
        "pyarrow.parquet": FakePQ,
    }
    orig_import = benchmark_image.importlib.import_module

    def fake_import(name: str, package: str | None = None) -> object:
        if name in mods:
            return mods[name]
        return orig_import(name, package)

    with patch.object(
        benchmark_image.importlib, "import_module", side_effect=fake_import
    ):
        results = benchmark_image.bench_geoarrow_wkb(rounds=2, threads=2, scale=0.02)

    assert [r.name for r in results] == [
        "geoarrow_wkb_encode_1t",
        "geoarrow_wkb_encode_2t",
        "geoarrow_parquet_1t",
        "geoarrow_parquet_2t",
    ]
    assert any(w.startswith("POLYGON ") for w in seen_wkts)
    assert any(w.startswith("MULTIPOLYGON ") for w in seen_wkts)
    assert results[1].speedup is not None
    assert results[3].speedup is not None


def test_process_pool_excluded_from_multithread_summary_and_labeled_in_scaling() -> (
    None
):
    reports = [
        (
            "latest",
            {
                "metadata": {"python_version": "3.15.3", "threads": 4},
                "benchmarks": [
                    {
                        "name": "shapely_objects_1t",
                        "category": "geos_python",
                        "threads": 1,
                        "median_ms": 100.0,
                    },
                    {
                        "name": "shapely_objects_4t",
                        "category": "geos_python",
                        "threads": 4,
                        "median_ms": 80.0,
                        "speedup": 1.25,
                    },
                    {
                        "name": "shapely_objects_4p",
                        "category": "multiprocess",
                        "threads": 4,
                        "median_ms": 30.0,
                        "speedup": 3.33,
                    },
                ],
            },
        ),
        (
            "latest-nogil",
            {
                "metadata": {
                    "python_version": "3.15.3",
                    "py_gil_disabled_build": True,
                    "gil_enabled_runtime": False,
                    "python_gil_env": "0",
                    "threads": 4,
                },
                "benchmarks": [
                    {
                        "name": "shapely_objects_1t",
                        "category": "geos_python",
                        "threads": 1,
                        "median_ms": 100.0,
                    },
                    {
                        "name": "shapely_objects_4t",
                        "category": "geos_python",
                        "threads": 4,
                        "median_ms": 25.0,
                        "speedup": 4.0,
                    },
                    {
                        "name": "shapely_objects_4p",
                        "category": "multiprocess",
                        "threads": 4,
                        "median_ms": 35.0,
                        "speedup": 2.86,
                    },
                ],
            },
        ),
    ]
    doc = benchmark_image.format_benchmarks_doc(reports)
    summary_section = doc.split("## Summary", 1)[1].split("## ", 1)[0]
    # Multi-Thread / GIL-Sensitive compare 25ms vs min(100, 80)=80ms -> 3.20x
    assert "3.20x" in summary_section
    assert "`shapely_objects (4p proc)`" in doc
    assert "Row-wise Shapely buffer/clip loop (ProcessPool)" in doc

    # Verify _merge_pass_reports recomputes speedup for _4p against _1t
    merged = benchmark_image._merge_pass_reports([reports[0][1], reports[1][1]])
    by_name = {b["name"]: b for b in merged["benchmarks"]}
    assert by_name["shapely_objects_4p"]["detail"].endswith("(ProcessPool)")
    assert by_name["shapely_objects_4p"]["speedup"] is not None


def test_breakdown_displays_candidate_cv_pct() -> None:
    reports = [
        (
            "latest",
            {
                "metadata": {"python_version": "3.15.3", "threads": 4},
                "benchmarks": [
                    {
                        "name": "alpha",
                        "median_ms": 100.0,
                        "cv_pct": 2.0,
                    }
                ],
            },
        ),
        (
            "cand",
            {
                "metadata": {"python_version": "3.15.3", "threads": 4},
                "benchmarks": [
                    {
                        "name": "alpha",
                        "median_ms": 50.0,
                        "cv_pct": 6.2,
                    }
                ],
            },
        ),
    ]
    doc = benchmark_image.format_benchmarks_doc(reports)
    assert "✅ **2.00x** (±6%)" in doc
