"""Unit tests for scripts/benchmark_image.py."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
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
        "shapely_geos_1t",
        "shapely_geos_2t",
        "geopandas_sjoin",
        "pyproj_transform_1t",
        "pyproj_transform_2t",
    ]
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
    assert cmd == [
        "docker",
        "run",
        "--rm",
        "-i",
        "-e",
        "MPLCONFIGDIR=/tmp/mpl",
        "-e",
        "PYTHON_GIL=0",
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
    ]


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
        is_nogil = "PYTHON_GIL=0" in cmd
        ms = 16.0 if is_nogil else 56.0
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
                    "speedup": 3.5 if is_nogil else 1.0,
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
    assert m_run.call_count == 4
    # Verify auto-detection passed PYTHON_GIL=0 only to *-nogil variants
    nogil_flags = ["PYTHON_GIL=0" in c.args[0] for c in m_run.call_args_list]
    assert nogil_flags == [False, True, False, True]
    assert out_json.is_file()
    assert summary_md.is_file()
    assert report_md.is_file()
    doc = report_md.read_text(encoding="utf-8")
    assert "# 📊 Here Be Dragons — Benchmarks" in doc
    assert "## 🏆 Overall Relative Speed" in doc
    assert "**Fastest overall:**" in doc
    assert "## 🧪 Tested Variants" in doc
    assert "## 🧵 Multi-Thread Scaling" in doc
    assert "## 🚀 Throughput Summary" in doc
    assert "**3.50x**" in doc
    assert "**3.50x**" in capsys.readouterr().out
