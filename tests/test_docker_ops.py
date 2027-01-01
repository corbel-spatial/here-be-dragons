from pathlib import Path
from unittest.mock import patch

import docker_ops
import pytest


def test_parse_versions_env(tmp_path: Path) -> None:
    env_file = tmp_path / "versions.env"
    env_file.write_text(
        "# comment\n"
        "\n"
        "UBUNTU_TAG=rolling\n"
        "LATEST_TAG=3.15.3\n"
        'LATEST_TAG_SHORT="3.15"\n'
        "NEXT_TAG=3.16.0a3\n"
        "NEXT_TAG_SHORT=3.16\n"
    )
    parsed = docker_ops.parse_versions_env(env_file)
    assert parsed == {
        "UBUNTU_TAG": "rolling",
        "LATEST_TAG": "3.15.3",
        "LATEST_TAG_SHORT": "3.15",
        "NEXT_TAG": "3.16.0a3",
        "NEXT_TAG_SHORT": "3.16",
    }


def test_format_freethreaded_tag() -> None:
    assert docker_ops.format_freethreaded_tag("3.15.3") == "3.15.3t"
    assert docker_ops.format_freethreaded_tag("3.15") == "3.15t"
    assert docker_ops.format_freethreaded_tag("3.16.0a3") == "3.16.0a3t"
    assert docker_ops.format_freethreaded_tag("3.17.0-dev") == "3.17.0t-dev"


def test_tags_for_all_five_targets() -> None:
    versions = {
        "LATEST_TAG": "3.15.3",
        "LATEST_TAG_SHORT": "3.15",
        "NEXT_TAG": "3.17.0-dev",
        "NEXT_TAG_SHORT": "3.17",
    }
    assert docker_ops.tags_for_target("base", versions) == ["base"]
    assert docker_ops.tags_for_target("base", versions, arch="amd64") == ["base-amd64"]
    assert docker_ops.tags_for_target("deps-latest", versions) == ["deps-latest"]
    assert docker_ops.tags_for_target("deps-latest", versions, arch="amd64") == [
        "deps-latest-amd64"
    ]
    assert docker_ops.tags_for_target("deps-next", versions, arch="arm64") == [
        "deps-next-arm64"
    ]
    assert "deps-latest" not in docker_ops.PYTHON_VARIANTS
    assert "deps-next" not in docker_ops.PYTHON_VARIANTS

    assert docker_ops.tags_for_target("latest", versions) == [
        "latest",
        "stable",
        "py3.15.3",
        "py3.15",
    ]
    assert docker_ops.tags_for_target("latest-nogil", versions) == [
        "latest-nogil",
        "nogil",
        "stable-nogil",
        "py3.15.3t",
        "py3.15t",
    ]
    assert docker_ops.tags_for_target("next", versions) == [
        "next",
        "experimental",
        "py3.17.0-dev",
        "py3.17",
    ]
    assert docker_ops.tags_for_target("next-nogil", versions, arch="arm64") == [
        "next-nogil-arm64",
        "experimental-nogil-arm64",
        "py3.17.0t-dev-arm64",
        "py3.17t-arm64",
    ]
    with pytest.raises(ValueError, match="Unknown target"):
        docker_ops.tags_for_target("invalid", versions)


def test_create_manifests_dry_run_and_exec(tmp_path: Path) -> None:
    env_file = tmp_path / "versions.env"
    env_file.write_text(
        "LATEST_TAG=3.15.3\nLATEST_TAG_SHORT=3.15\n"
        "NEXT_TAG=3.16.0a3\nNEXT_TAG_SHORT=3.16\n"
    )

    with patch("docker_ops.subprocess.run") as mock_run:
        base_cmds = docker_ops.create_manifests(
            "ghcr.io/corbel-spatial/here-be-dragons",
            "base",
            versions_env=env_file,
            dry_run=True,
        )
        nogil_cmds = docker_ops.create_manifests(
            "ghcr.io/corbel-spatial/here-be-dragons",
            "latest-nogil",
            versions_env=env_file,
            dry_run=True,
        )

    mock_run.assert_not_called()
    assert base_cmds == [
        [
            "docker",
            "buildx",
            "imagetools",
            "create",
            "-t",
            "ghcr.io/corbel-spatial/here-be-dragons:base",
            "ghcr.io/corbel-spatial/here-be-dragons:base-amd64",
            "ghcr.io/corbel-spatial/here-be-dragons:base-arm64",
        ]
    ]
    assert len(nogil_cmds) == 5
    assert nogil_cmds[0][5] == "ghcr.io/corbel-spatial/here-be-dragons:latest-nogil"
    assert nogil_cmds[1][5] == "ghcr.io/corbel-spatial/here-be-dragons:nogil"
    assert nogil_cmds[3][5] == "ghcr.io/corbel-spatial/here-be-dragons:py3.15.3t"
    assert (
        nogil_cmds[0][6] == "ghcr.io/corbel-spatial/here-be-dragons:latest-nogil-amd64"
    )

    with patch("docker_ops.subprocess.run") as mock_run:
        exec_cmds = docker_ops.create_manifests(
            "ghcr.io/corbel-spatial/here-be-dragons",
            "next-nogil",
            versions_env=env_file,
            dry_run=False,
        )
    assert len(exec_cmds) == 4
    assert mock_run.call_count == 4


def test_build_image_prod_passes_computed_freethreaded_env(tmp_path: Path) -> None:
    env_file = tmp_path / "versions.env"
    env_file.write_text(
        "GEOS_VER=3.15.1\nPROJ_VER=9.9.1\nLATEST_TAG=3.15.3\nNEXT_TAG=3.17.0-dev\n"
    )

    with patch("docker_ops.subprocess.run") as mock_run:
        cmd = docker_ops.build_image(
            "next-nogil",
            prod=True,
            push=True,
            namespace="ghcr.io/corbel-spatial/",
            arch="amd64",
            parallel=4,
            versions_env=env_file,
            docker_dir=tmp_path,
            dry_run=False,
        )

    assert cmd == [
        "docker",
        "buildx",
        "bake",
        "-f",
        "docker-compose.yml",
        "-f",
        "docker-compose.prod.yml",
        "--push",
        "next-nogil",
    ]
    mock_run.assert_called_once()
    kwargs = mock_run.call_args.kwargs
    assert kwargs["cwd"] == tmp_path
    assert kwargs["env"]["GEOS_VER"] == "3.15.1"
    assert kwargs["env"]["LATEST_TAG_T"] == "3.15.3t"
    assert kwargs["env"]["NEXT_TAG_T"] == "3.17.0t-dev"
    assert kwargs["env"]["NAMESPACE"] == "ghcr.io/corbel-spatial/"
    assert kwargs["env"]["ARCH_SUFFIX"] == "-amd64"
    assert kwargs["env"]["PARALLEL"] == "4"


def test_build_image_local_dry_run_and_invalid(tmp_path: Path) -> None:
    env_file = tmp_path / "versions.env"
    env_file.write_text("GEOS_VER=3.15.1\n")

    with patch("docker_ops.subprocess.run") as mock_run:
        cmd = docker_ops.build_image(
            "latest-nogil",
            versions_env=env_file,
            dry_run=True,
        )

    mock_run.assert_not_called()
    assert cmd == [
        "docker",
        "buildx",
        "bake",
        "-f",
        "docker-compose.yml",
        "--load",
        "latest-nogil",
    ]

    with pytest.raises(ValueError, match="Unknown build target"):
        docker_ops.build_image("invalid", versions_env=env_file, dry_run=True)


def test_push_image_exec_and_dry_run(tmp_path: Path) -> None:
    env_file = tmp_path / "versions.env"
    env_file.write_text("LATEST_TAG=3.15.3\nLATEST_TAG_SHORT=3.15\n")

    with patch("docker_ops.subprocess.run") as mock_run:
        dry_cmds = docker_ops.push_image(
            "latest-nogil",
            namespace="ghcr.io/corbel-spatial/",
            arch="amd64",
            versions_env=env_file,
            dry_run=True,
        )
    mock_run.assert_not_called()
    assert dry_cmds[0] == [
        "docker",
        "push",
        "ghcr.io/corbel-spatial/here-be-dragons:latest-nogil-amd64",
    ]
    assert len(dry_cmds) == 5

    with patch("docker_ops.subprocess.run") as mock_run:
        exec_cmds = docker_ops.push_image(
            "base",
            namespace="ghcr.io/corbel-spatial/",
            arch="arm64",
            versions_env=env_file,
            dry_run=False,
        )
    assert exec_cmds == [
        ["docker", "push", "ghcr.io/corbel-spatial/here-be-dragons:base-arm64"]
    ]
    mock_run.assert_called_once()


def test_main_cli_subcommands_respect_act_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ACT", "true")
    env_file = tmp_path / "versions.env"
    env_file.write_text(
        "LATEST_TAG=3.15.3\nLATEST_TAG_SHORT=3.15\n"
        "NEXT_TAG=3.16.0a3\nNEXT_TAG_SHORT=3.16\n"
    )

    with patch("docker_ops.subprocess.run") as mock_run:
        assert (
            docker_ops.main(["build", "latest-nogil", "--versions-env", str(env_file)])
            == 0
        )
        assert (
            docker_ops.main(
                [
                    "push",
                    "next-nogil",
                    "--arch",
                    "amd64",
                    "--versions-env",
                    str(env_file),
                ]
            )
            == 0
        )
        assert (
            docker_ops.main(
                [
                    "create-manifests",
                    "ghcr.io/org/img",
                    "latest-nogil",
                    "--versions-env",
                    str(env_file),
                ]
            )
            == 0
        )

    mock_run.assert_not_called()


def test_push_image_primary_only(tmp_path: Path) -> None:
    env_file = tmp_path / "versions.env"
    env_file.write_text("LATEST_TAG=3.15.3\nLATEST_TAG_SHORT=3.15\n")
    with patch("docker_ops.subprocess.run") as mock_run:
        cmds = docker_ops.push_image(
            "latest-nogil",
            namespace="ghcr.io/corbel-spatial/",
            arch="amd64",
            primary_only=True,
            versions_env=env_file,
            dry_run=True,
        )
    mock_run.assert_not_called()
    assert cmds == [
        [
            "docker",
            "push",
            "ghcr.io/corbel-spatial/here-be-dragons:latest-nogil-amd64",
        ]
    ]


def test_plan_targets_selective_change_detection() -> None:
    # MARIMO_VER only -> rebuild only the 4 Python variants (skip base & deps-*)
    marimo_plan = docker_ops.plan_targets(["versions.env"], ["MARIMO_VER"])
    assert marimo_plan == {
        "base": False,
        "deps_latest": False,
        "deps_next": False,
        "latest": True,
        "latest_nogil": True,
        "next": True,
        "next_nogil": True,
    }

    # PYTHON_VER_NEXT only -> rebuild only next + next-nogil
    py_next_plan = docker_ops.plan_targets(["versions.env"], ["PYTHON_VER_NEXT"])
    assert py_next_plan == {
        "base": False,
        "deps_latest": False,
        "deps_next": False,
        "latest": False,
        "latest_nogil": False,
        "next": True,
        "next_nogil": True,
    }

    # GDAL_VER_LATEST -> rebuild deps-latest + latest + latest-nogil
    gdal_latest_plan = docker_ops.plan_targets(["versions.env"], ["GDAL_VER_LATEST"])
    assert gdal_latest_plan == {
        "base": False,
        "deps_latest": True,
        "deps_next": False,
        "latest": True,
        "latest_nogil": True,
        "next": False,
        "next_nogil": False,
    }

    # PROJ_VER -> full rebuild of all 7 targets
    proj_plan = docker_ops.plan_targets(["versions.env"], ["PROJ_VER"])
    assert all(proj_plan.values())

    # workflow_dispatch for single target
    dispatch_plan = docker_ops.plan_targets([], [], dispatch_target="deps-next")
    assert dispatch_plan["deps_next"] is True
    assert sum(dispatch_plan.values()) == 1


def test_detect_changes_cli_writes_github_output(tmp_path: Path) -> None:
    gh_out = tmp_path / "github_output.txt"
    rc = docker_ops.main(
        ["detect-changes", "--target", "latest-nogil", "--github-output", str(gh_out)]
    )
    assert rc == 0
    lines = dict(
        line.split("=", 1) for line in gh_out.read_text(encoding="utf-8").splitlines()
    )
    assert lines["latest_nogil"] == "true"
    assert lines["base"] == "false"
    assert lines["deps_latest"] == "false"


def test_python_version_changed() -> None:
    base = (
        "PYTHON_VER_LATEST=v3.15.3\n"
        "PYTHON_VER_NEXT=v3.16.0a3\n"
        "GDAL_VER_LATEST=v3.13.4\n"
        "ARROW_VER_NEXT=apache-arrow-28.0.0.dev\n"
        "MARIMO_VER=0.26.1\n"
    )
    assert docker_ops.python_version_changed(base, base.replace("v3.15.3", "v3.15.4"))
    assert docker_ops.python_version_changed(
        base, base.replace("v3.16.0a3", "v3.16.0a4")
    )
    assert not docker_ops.python_version_changed(
        base, base.replace("v3.13.4", "v3.13.5")
    )
    assert not docker_ops.python_version_changed(base, base.replace("0.26.1", "0.26.2"))


def test_detect_python_change_cli_writes_github_output(tmp_path: Path) -> None:
    gh_out = tmp_path / "github_output.txt"
    with patch("docker_ops.detect_python_change", return_value=True):
        assert (
            docker_ops.main(["detect-python-change", "--github-output", str(gh_out)])
            == 0
        )
    assert gh_out.read_text(encoding="utf-8").strip() == "python_changed=true"
