"""Unit tests for scripts/benchmark_image.py."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import benchmark_image
import pytest


def test_run_benchmarks_smoke_subset() -> None:
    report = benchmark_image.run_benchmarks(
        rounds=2,
        threads=2,
        scale=0.02,
        selected=("python_cpu", "shapely_geos", "pyproj_transform"),
    )
    assert report["metadata"]["rounds"] == 2
    assert report["metadata"]["threads"] == 2
    names = [b["name"] for b in report["benchmarks"]]
    assert names == [
        "python_haversine_1t",
        "python_haversine_2t",
        "shapely_geos_1t",
        "shapely_geos_2t",
        "pyproj_transform_1t",
        "pyproj_transform_2t",
    ]
    for item in report["benchmarks"]:
        assert item["median_ms"] >= 0
        assert item["min_ms"] <= item["median_ms"] <= item["max_ms"]
        assert item["ops_per_sec"] >= 0

    table = benchmark_image.format_report_table(report)
    assert "python_haversine_1t" in table
    assert "shapely_geos_2t" in table


def test_run_benchmarks_unknown_raises() -> None:
    with pytest.raises(ValueError, match="Unknown benchmark"):
        benchmark_image.run_benchmarks(selected=("nonexistent",))


def test_compare_reports_and_regression_threshold() -> None:
    baseline = {
        "metadata": {},
        "benchmarks": [
            {"name": "alpha", "median_ms": 100.0},
            {"name": "beta", "median_ms": 200.0},
        ],
    }
    candidate = {
        "metadata": {},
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

    _, no_regressions = benchmark_image.compare_reports(
        baseline, candidate, regression_threshold=0.50
    )
    assert no_regressions == []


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


def test_main_image_mode_mocked_docker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_payload = {
        "metadata": {
            "python_version": "3.15.3",
            "py_gil_disabled_build": False,
            "gil_enabled_runtime": True,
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
                "median_ms": 12.5,
                "min_ms": 12.0,
                "max_ms": 13.0,
                "ops_per_sec": 80000.0,
                "speedup": None,
            }
        ],
    }
    proc = SimpleNamespace(returncode=0, stdout=json.dumps(fake_payload), stderr="")
    out_file = tmp_path / "out.json"
    with patch.object(benchmark_image.subprocess, "run", return_value=proc):
        rc = benchmark_image.main(
            [
                "--image",
                "localhost/here-be-dragons:latest",
                "--rounds",
                "2",
                "--scale",
                "0.1",
                "--output",
                str(out_file),
            ]
        )
    assert rc == 0
    assert out_file.is_file()
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["metadata"]["image"] == "localhost/here-be-dragons:latest"
    assert "python_haversine_1t" in capsys.readouterr().out
