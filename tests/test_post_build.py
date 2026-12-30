"""Host-side pytest wrapper for post-build Docker image verification.

Runs ``scripts/verify_image.py --json`` once inside the target container and
reports every individual check as a separate pytest test case.

Usage:
    pixi run verify-latest
    pixi run verify-latest-nogil
    pixi run verify-next
    pixi run verify-next-nogil
    pixi run -e dev pytest -o addopts="" -m post_build \
        --image ghcr.io/corbel-spatial/here-be-dragons:latest-nogil --variant latest-nogil
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import docker_ops
import pytest
import verify_image

REPO_ROOT = Path(__file__).parent.parent
VERSIONS_ENV = REPO_ROOT / "versions.env"
VERIFY_SCRIPT = REPO_ROOT / "scripts" / "verify_image.py"

CHECK_NAMES = [name for name, _ in verify_image.ALL_CHECKS]


def _expected_env_for_variant(
    variant: str,
    versions_env: Path = VERSIONS_ENV,
) -> dict[str, str]:
    if variant not in docker_ops.TARGET_SPECS:
        raise ValueError(f"Unknown variant {variant!r}")
    spec = docker_ops.TARGET_SPECS[variant]
    if spec.track is None:
        raise ValueError(f"Target {variant!r} is not a Python image variant")

    vers = docker_ops.parse_versions_env(versions_env)
    suffix = spec.track
    return {
        "EXPECTED_GEOS": vers.get("GEOS_VER", ""),
        "EXPECTED_PROJ": vers.get("PROJ_VER", ""),
        "EXPECTED_GDAL": vers.get(f"GDAL_VER_{suffix}", ""),
        "EXPECTED_ARROW": vers.get(f"ARROW_VER_{suffix}", ""),
        "EXPECTED_PYTHON": vers.get(f"PYTHON_VER_{suffix}", ""),
        "EXPECTED_PYTHON_FALLBACK": vers.get(f"{suffix}_TAG_SHORT", ""),
        "EXPECTED_MARIMO": vers.get("MARIMO_VER", ""),
        "EXPECTED_GIL_DISABLED": "1" if spec.nogil else "0",
    }


@pytest.fixture(scope="module")
def image_report(request: pytest.FixtureRequest) -> dict[str, dict[str, Any]]:
    image: str = request.config.getoption("--image")
    variant: str = request.config.getoption("--variant")
    env_vars = _expected_env_for_variant(variant)

    cmd = ["docker", "run", "--rm", "-i", "-e", "MPLCONFIGDIR=/tmp/mpl"]
    for key, val in env_vars.items():
        cmd.extend(["-e", f"{key}={val}"])
    cmd.extend([image, "python", "-", "--json"])

    proc = subprocess.run(
        cmd,
        input=VERIFY_SCRIPT.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        check=False,
    )

    if not proc.stdout.strip():
        pytest.fail(
            f"Container {image!r} produced no JSON output (exit={proc.returncode}).\n"
            f"stderr:\n{proc.stderr}"
        )

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        pytest.fail(
            f"Container {image!r} emitted invalid JSON ({exc}, exit={proc.returncode}).\n"
            f"stdout:\n{proc.stdout}\n"
            f"stderr:\n{proc.stderr}"
        )
    return {item["name"]: item for item in payload["checks"]}


@pytest.mark.post_build
@pytest.mark.parametrize("check_name", CHECK_NAMES)
def test_post_build_check(
    check_name: str,
    image_report: dict[str, dict[str, Any]],
) -> None:
    assert check_name in image_report, (
        f"Missing check {check_name!r} in container report"
    )
    result = image_report[check_name]
    assert result["passed"], f"{check_name} failed: {result['detail']}"
