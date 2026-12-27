import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import verify_image


@pytest.mark.parametrize(
    ("raw", "fallback", "expected"),
    [
        ("v3.15.3", "", "3.15.3"),
        ("v3.16.0a3", "", "3.16.0a3"),
        ("v3.14.0beta2", "", "3.14.0beta2"),
        ("apache-arrow-27.0.0", "", "27.0.0"),
        ("apache-arrow-28.0.0.dev", "", "28.0.0.dev"),
        ("3.15.1", "", "3.15.1"),
        ("main", "3.17", "3.17"),
        ("main", "3.17.0-dev", "3.17.0"),
        ("main", "", ""),
        ("", "", ""),
    ],
)
def test_normalize_expected_version(raw: str, fallback: str, expected: str) -> None:
    assert (
        verify_image.normalize_expected_version(raw, fallback_tag=fallback) == expected
    )


@pytest.mark.parametrize(
    ("actual", "expected_raw", "fallback", "core_only", "should_match"),
    [
        ("3.15.3", "v3.15.3", "", False, True),
        ("3.16.0a3", "v3.16.0a3", "", False, True),
        ("3.17.0a0", "main", "3.17", False, True),
        ("3.16.0", "main", "3.17", False, False),
        ("3.15.1-CAPI-1.21.0", "3.15.1", "", False, True),
        ("Rel. 9.9.1, March 1st, 2026", "9.9.1", "", False, True),
        ("3.14.0beta2", "v3.14.0beta2", "", False, True),
        ("3.14.0b2", "v3.14.0beta2", "", False, True),
        ("3.13.4", "v3.14.0beta2", "", False, False),
        ("27.0.0", "apache-arrow-27.0.0", "", True, True),
        ("28.0.0.dev123", "apache-arrow-28.0.0.dev", "", True, True),
        ("28.0.0-SNAPSHOT", "apache-arrow-28.0.0.dev", "", True, True),
        ("27.10.0", "apache-arrow-27.10.0", "", True, True),
        ("27.1.0", "apache-arrow-27.10.0", "", True, False),
        ("27.0.10", "apache-arrow-27.0.1", "", True, False),
        ("not-a-version", "apache-arrow-27.0.1", "", True, False),
        ("27.0.0", "apache-arrow-main", "", True, False),
        ("3.15.10", "3.15.1", "", False, False),
        ("3.16.0a10", "v3.16.0a1", "", False, False),
        ("3.15.3a1", "v3.15.3", "", False, False),
        ("3.14.0beta2", "v3.14.0", "", False, False),
        ("0.26.12", "0.26.1", "", False, False),
        ("0.26.1", "0.26.1", "", False, True),
        ("3.15.3", "", "", False, False),
    ],
)
def test_version_matches(
    actual: str,
    expected_raw: str,
    fallback: str,
    core_only: bool,
    should_match: bool,
) -> None:
    assert (
        verify_image.version_matches(
            actual,
            expected_raw,
            fallback_tag=fallback,
            core_only=core_only,
        )
        is should_match
    )


def test_run_all_checks_catches_exceptions() -> None:
    def check_ok() -> verify_image.CheckResult:
        return verify_image.CheckResult("ok", True, "all good")

    def check_boom() -> verify_image.CheckResult:
        raise RuntimeError("kaboom")

    with patch.object(
        verify_image, "ALL_CHECKS", (("ok", check_ok), ("boom", check_boom))
    ):
        results = verify_image.run_all_checks()

    assert len(results) == 2
    assert results[0] == verify_image.CheckResult("ok", True, "all good")
    assert results[1].name == "boom"
    assert results[1].passed is False
    assert "RuntimeError: kaboom" in results[1].detail


def test_main_json_output(capsys: pytest.CaptureFixture[str]) -> None:
    fake_results = [
        verify_image.CheckResult("alpha", True, "ok"),
        verify_image.CheckResult("beta", False, "bad"),
    ]
    with patch.object(verify_image, "run_all_checks", return_value=fake_results):
        rc = verify_image.main(["--json"])

    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is False
    assert len(payload["checks"]) == 2
    assert payload["checks"][0]["name"] == "alpha"
    assert payload["checks"][1]["passed"] is False


def test_main_text_output(capsys: pytest.CaptureFixture[str]) -> None:
    fake_results = [verify_image.CheckResult("alpha", True, "ok")]
    with patch.object(verify_image, "run_all_checks", return_value=fake_results):
        rc = verify_image.main([])

    assert rc == 0
    assert "[PASS] alpha: ok" in capsys.readouterr().out


def test_check_python_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXPECTED_PYTHON", "main")
    monkeypatch.delenv("EXPECTED_PYTHON_FALLBACK", raising=False)
    with patch.object(verify_image, "_run_cmd", return_value="Python 3.17.0a0"):
        res = verify_image.check_python_version()
    assert res.passed is False
    assert "without EXPECTED_PYTHON_FALLBACK" in res.detail

    monkeypatch.setenv("EXPECTED_PYTHON_FALLBACK", "3.17")
    with (
        patch.object(verify_image, "_run_cmd", return_value="Python 3.17.0a0"),
        patch.object(verify_image.platform, "python_version", return_value="3.17.0a0"),
    ):
        res = verify_image.check_python_version()
    assert res.passed is True


def test_check_component_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXPECTED_GEOS", "3.15.1")
    monkeypatch.setenv("EXPECTED_PROJ", "9.9.1")
    monkeypatch.setenv("EXPECTED_GDAL", "v3.13.4")
    monkeypatch.setenv("EXPECTED_ARROW", "apache-arrow-27.0.0")
    monkeypatch.setenv("EXPECTED_MARIMO", "0.26.1")

    fake_modules = {
        "shapely": SimpleNamespace(geos_version_string="3.15.1-CAPI-1.21.0"),
        "pyproj": SimpleNamespace(proj_version_str="9.9.1"),
        "osgeo.gdal": SimpleNamespace(__version__="3.13.4"),
        "pyarrow": SimpleNamespace(__version__="27.0.0", cpp_version="27.0.0"),
        "marimo": SimpleNamespace(__version__="0.26.1"),
    }

    def fake_run(cmd: list[str]) -> str:
        outputs = {
            ("geos-config", "--version"): "3.15.1",
            ("proj",): "Rel. 9.9.1, March 1st, 2026\nusage: proj ...",
            ("gdal-config", "--version"): "3.13.4",
            ("marimo", "--version"): "0.26.1",
            ("uv", "--version"): "uv 0.13.0",
            ("pixi", "--version"): "pixi 0.87.0",
        }
        return outputs[tuple(cmd)]

    with (
        patch.object(verify_image, "_run_cmd", side_effect=fake_run),
        patch.object(
            verify_image.importlib,
            "import_module",
            side_effect=lambda name: fake_modules[name],
        ),
    ):
        assert verify_image.check_geos_version().passed is True
        assert verify_image.check_proj_version().passed is True
        assert verify_image.check_gdal_version().passed is True
        assert verify_image.check_arrow_version().passed is True
        assert verify_image.check_marimo_version().passed is True
        assert verify_image.check_tools_uv_pixi().passed is True


def test_check_core_imports_and_runtime_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_import(name: str) -> SimpleNamespace:
        if name == "fiona":
            raise ModuleNotFoundError("No module named 'fiona'")
        return SimpleNamespace()

    with patch.object(verify_image.importlib, "import_module", side_effect=fake_import):
        res = verify_image.check_core_imports()
    assert res.passed is True
    assert "fiona" in res.detail

    notebook = tmp_path / "here-be-dragons.py"
    notebook.write_text("# marimo\n")
    monkeypatch.setenv("GDAL_DATA", "/usr/local/share/gdal")
    with (
        patch.object(verify_image.os, "getuid", return_value=1000),
        patch.object(verify_image, "Path", return_value=notebook),
    ):
        assert verify_image.check_runtime_env().passed is True


def test_shapely_and_pyproj_smoke_and_proj_cli(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert verify_image.check_shapely_smoke().passed is True
    assert verify_image.check_pyproj_smoke().passed is True
    assert verify_image.check_tools_uv_pixi().passed is True

    import pyproj

    monkeypatch.setenv("EXPECTED_PROJ", str(pyproj.proj_version_str))
    assert verify_image.check_proj_version().passed is True
