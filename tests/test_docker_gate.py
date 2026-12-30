"""Unit tests for scripts/docker_gate.py command builders and orchestration.

These exercise the argv builders and phase wiring without a docker daemon:
the docker-dependent phases (build/verify/manifest/compose) are stubbed, so
only the pure command-construction logic is covered here.
"""

from __future__ import annotations

from unittest.mock import patch

import docker_gate
import pytest
from docker_gate import build_parser


# --------------------------------------------------------------------------- #
# Command builders: pure argv construction.
# --------------------------------------------------------------------------- #
def test_build_command_defaults() -> None:
    cmd = docker_gate.build_command("latest")
    assert cmd == [
        "python3",
        str(docker_gate.SCRIPTS / "docker_ops.py"),
        "build",
        "latest",
        "--namespace",
        "localhost/",
        "--arch",
        "amd64",
        "--parallel",
        "8",
    ]


def test_build_command_flags() -> None:
    cmd = docker_gate.build_command(
        "base",
        prod=True,
        push=False,
        namespace="ghcr.io/corbel-spatial/",
        arch="arm64",
        parallel=4,
        dry_run=True,
    )
    assert cmd == [
        "python3",
        str(docker_gate.SCRIPTS / "docker_ops.py"),
        "build",
        "base",
        "--prod",
        "--namespace",
        "ghcr.io/corbel-spatial/",
        "--arch",
        "arm64",
        "--parallel",
        "4",
        "--dry-run",
    ]


def test_push_command() -> None:
    cmd = docker_gate.push_command(
        "next",
        namespace="ghcr.io/corbel-spatial/here-be-dragons/",
        arch="arm64",
        dry_run=True,
    )
    assert cmd == [
        "python3",
        str(docker_gate.SCRIPTS / "docker_ops.py"),
        "push",
        "next",
        "--namespace",
        "ghcr.io/corbel-spatial/here-be-dragons/",
        "--arch",
        "arm64",
        "--dry-run",
    ]


def test_manifest_command() -> None:
    cmd = docker_gate.manifest_command("ghcr.io/corbel-spatial/here-be-dragons", "next")
    assert cmd == [
        "python3",
        str(docker_gate.SCRIPTS / "docker_ops.py"),
        "create-manifests",
        "ghcr.io/corbel-spatial/here-be-dragons",
        "next",
    ]


def test_post_build_command() -> None:
    cmd = docker_gate.post_build_command(
        "localhost/here-be-dragons:latest-amd64", "latest"
    )
    assert cmd == [
        "pixi",
        "run",
        "-e",
        "dev",
        "pytest",
        "-o",
        "addopts=",
        "-m",
        "post_build",
        "--image",
        "localhost/here-be-dragons:latest-amd64",
        "--variant",
        "latest",
        str(docker_gate.TESTS / "test_post_build.py"),
    ]


def test_base_verify_command() -> None:
    cmd = docker_gate.base_verify_command(
        "localhost/here-be-dragons:base-amd64",
        versions={"GEOS_VER": "3.15.1", "PROJ_VER": "9.9.1"},
    )
    # Structure: docker run --rm -e EXPECTED_GEOS -e EXPECTED_PROJ <image> bash -ec <probe>
    probe = cmd[-1]
    assert cmd[0:4] == ["docker", "run", "--rm", "-e"]
    assert cmd[4] == "EXPECTED_GEOS=3.15.1"
    assert cmd[5] == "-e"
    assert cmd[6] == "EXPECTED_PROJ=9.9.1"
    assert cmd[7] == "localhost/here-be-dragons:base-amd64"
    assert cmd[8:11] == ["bash", "-ec", probe]
    # The probe shell script must contain the expected version, grid, and single-line ldd probes.
    assert "geos-config --version" in probe
    assert '== *"$EXPECTED_GEOS"*' in probe
    assert '== *"$EXPECTED_PROJ"*' in probe
    assert "proj.db" in probe
    assert "*.tif" in probe
    assert "not found" in probe
    assert "exit 1" in probe
    ldd_lines = [line for line in probe.splitlines() if line.startswith("missing=")]
    assert len(ldd_lines) == 1
    assert 'grep "not found"' in ldd_lines[0]


def test_compose_validation_commands() -> None:
    base = docker_gate.compose_validation_command(prod=False)
    assert base == [
        "docker",
        "compose",
        "--project-directory",
        "docker",
        "--env-file",
        "versions.env",
        "config",
        "-q",
    ]
    prod = docker_gate.compose_validation_command(prod=True)
    assert prod[0:5] == ["docker", "compose", "--project-directory", "docker", "-f"]
    assert "docker/docker-compose.yml" in prod
    assert "docker/docker-compose.prod.yml" in prod


# --------------------------------------------------------------------------- #
# Orchestration: phase runners must invoke the right commands in order.
# --------------------------------------------------------------------------- #
def test_phase_checks_runs_check_and_network() -> None:
    with patch.object(docker_gate, "_run") as mock_run:
        assert docker_gate.phase_checks(skip=False) is True
    assert mock_run.call_count == 2


def test_phase_checks_skip_network_keeps_code_checks() -> None:
    with patch.object(docker_gate, "_run") as mock_run:
        assert docker_gate.phase_checks(skip=False, skip_network=True) is True
    mock_run.assert_called_once_with(["pixi", "run", "check"])


def test_phase_checks_skip() -> None:
    with patch.object(docker_gate, "_run") as mock_run:
        assert docker_gate.phase_checks(skip=True) is True
    mock_run.assert_not_called()


def test_phase_compose_skips_without_docker() -> None:
    with patch.object(docker_gate, "shutil") as mock_shutil:
        mock_shutil.which = lambda _x: None  # type: ignore[method-assign]
        assert docker_gate.phase_compose(skip=False) is True


def test_require_docker_reports_missing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(docker_gate.shutil, "which", lambda _x: None)  # type: ignore[method-assign]
    assert docker_gate._require_docker() is False
    err = capsys.readouterr().err
    assert "docker" in err and "ERROR" in err


def test_require_docker_reports_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docker_gate.shutil, "which", lambda _x: "/usr/bin/docker")  # type: ignore[method-assign]
    assert docker_gate._require_docker() is True


def test_phase_docker_missing_docker_fails_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(docker_gate.shutil, "which", lambda _x: None)  # type: ignore[method-assign]
    assert (
        docker_gate.phase_docker(docker_gate.TARGETS, build_parser().parse_args([]))
        is False
    )
    err = capsys.readouterr().err
    assert "ERROR" in err and "not on PATH" in err


def test_phase_docker_dry_run_prints_each(capsys: pytest.CaptureFixture) -> None:
    # Dry-run prints the build/manifest commands without needing docker or _run.
    assert (
        docker_gate.phase_docker(
            docker_gate.TARGETS, build_parser().parse_args(["--dry-run"])
        )
        is True
    )
    out = capsys.readouterr().out
    assert "[dry-run]" in out
    assert "Phase 3" in out
    for t in docker_gate.TARGETS:
        assert t in out


def test_phase_docker_local_skips_manifest_and_push_does_not_double_push(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(docker_gate.shutil, "which", lambda _x: "/usr/bin/docker")  # type: ignore[method-assign]

    local_args = build_parser().parse_args(["--target", "base"])
    with patch.object(docker_gate, "_run") as mock_run:
        assert docker_gate.phase_docker(["base"], local_args) is True
    cmds = [call.args[0] for call in mock_run.call_args_list]
    assert len(cmds) == 2  # build + base_verify, NO create-manifests
    assert cmds[0][2:4] == ["build", "base"]
    assert cmds[1][0:2] == ["docker", "run"]

    push_base_args = build_parser().parse_args(["--target", "base", "--push"])
    with patch.object(docker_gate, "_run") as mock_run:
        assert docker_gate.phase_docker(["base"], push_base_args) is True
    cmds = [call.args[0] for call in mock_run.call_args_list]
    assert (
        len(cmds) == 1
    )  # internal base: build --push only, NO manifest, NO double push
    assert "--push" in cmds[0]

    push_var_args = build_parser().parse_args(["--target", "latest", "--push"])
    with patch.object(docker_gate, "_run") as mock_run:
        assert docker_gate.phase_docker(["latest"], push_var_args) is True
    cmds = [call.args[0] for call in mock_run.call_args_list]
    assert len(cmds) == 2  # user-facing variant: build --push + create-manifests
    assert "--push" in cmds[0]
    assert cmds[1][2:4] == ["create-manifests", push_var_args.repo]


def test_verify_base_cli_dry_run(capsys: pytest.CaptureFixture) -> None:
    rc = docker_gate.main(
        ["--verify-base", "localhost/here-be-dragons:base", "--dry-run"]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "[dry-run]" in out
    assert "localhost/here-be-dragons:base" in out


def test_verify_deps_and_variant_cli_dry_run(capsys: pytest.CaptureFixture) -> None:
    rc_deps = docker_gate.main(
        [
            "--verify-deps",
            "localhost/here-be-dragons:deps-latest",
            "--track",
            "latest",
            "--dry-run",
        ]
    )
    assert rc_deps == 0
    out_deps = capsys.readouterr().out
    assert "EXPECTED_GDAL=" in out_deps
    assert "localhost/here-be-dragons:deps-latest" in out_deps

    rc_var = docker_gate.main(
        [
            "--verify-variant",
            "localhost/here-be-dragons:latest-nogil",
            "--variant",
            "latest-nogil",
            "--dry-run",
        ]
    )
    assert rc_var == 0
    out_var = capsys.readouterr().out
    assert "EXPECTED_GIL_DISABLED=1" in out_var
    assert "verify_image.py" in out_var


def test_phase_docker_single_target_dry_run(capsys: pytest.CaptureFixture) -> None:
    only = build_parser().parse_args(["--target", "latest", "--dry-run"])
    docker_gate.phase_docker(["latest"], only)
    out = capsys.readouterr().out
    assert "latest" in out
    assert "base" not in out
