import json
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
