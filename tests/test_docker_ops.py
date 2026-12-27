from pathlib import Path
from unittest.mock import MagicMock, patch

import docker_ops
import pytest


def test_parse_versions_env(tmp_path: Path) -> None:
    env_file = tmp_path / "versions.env"
    env_file.write_text(
        "# comment\n"
        "\n"
        "LATEST_TAG=3.15.3\n"
        'LATEST_TAG_SHORT="3.15"\n'
        "NEXT_TAG=3.16.0a3\n"
        "NEXT_TAG_SHORT=3.16\n"
    )
    parsed = docker_ops.parse_versions_env(env_file)
    assert parsed == {
        "LATEST_TAG": "3.15.3",
        "LATEST_TAG_SHORT": "3.15",
        "NEXT_TAG": "3.16.0a3",
        "NEXT_TAG_SHORT": "3.16",
    }


def test_tags_for_variant() -> None:
    versions = {
        "LATEST_TAG": "3.15.3",
        "LATEST_TAG_SHORT": "3.15",
        "NEXT_TAG": "3.16.0a3",
        "NEXT_TAG_SHORT": "3.16",
    }
    assert docker_ops.tags_for_variant("latest", versions) == [
        "latest",
        "stable",
        "py3.15.3",
        "py3.15",
    ]
    assert docker_ops.tags_for_variant("next", versions) == [
        "next",
        "experimental",
        "py3.16.0a3",
        "py3.16",
    ]
    with pytest.raises(ValueError, match="Unknown variant"):
        docker_ops.tags_for_variant("invalid", versions)


def test_wait_for_image_dry_run() -> None:
    with patch("docker_ops.subprocess.run") as mock_run:
        assert docker_ops.wait_for_image("ghcr.io/org/img:base-amd64", dry_run=True)
    mock_run.assert_not_called()


def test_wait_for_image_retries_then_succeeds() -> None:
    fail = MagicMock(returncode=1)
    ok = MagicMock(returncode=0)
    sleeps: list[float] = []

    with patch("docker_ops.subprocess.run", side_effect=[fail, fail, ok]) as mock_run:
        assert docker_ops.wait_for_image(
            "ghcr.io/org/img:base-amd64",
            max_retries=5,
            retry_delay=2.0,
            sleep_fn=sleeps.append,
        )

    assert mock_run.call_count == 3
    assert sleeps == [2.0, 2.0]


def test_wait_for_image_timeout() -> None:
    fail = MagicMock(returncode=1)
    sleeps: list[float] = []

    with patch("docker_ops.subprocess.run", return_value=fail) as mock_run:
        assert not docker_ops.wait_for_image(
            "ghcr.io/org/img:base-amd64",
            max_retries=3,
            retry_delay=1.0,
            sleep_fn=sleeps.append,
        )

    assert mock_run.call_count == 3
    assert sleeps == [1.0, 1.0]


def test_create_manifests_dry_run(tmp_path: Path) -> None:
    env_file = tmp_path / "versions.env"
    env_file.write_text("LATEST_TAG=3.15.3\nLATEST_TAG_SHORT=3.15\n")

    with patch("docker_ops.subprocess.run") as mock_run:
        cmds = docker_ops.create_manifests(
            "ghcr.io/corbel-spatial/here-be-dragons",
            "latest",
            versions_env=env_file,
            dry_run=True,
        )

    mock_run.assert_not_called()
    assert len(cmds) == 4
    assert cmds[0] == [
        "docker",
        "buildx",
        "imagetools",
        "create",
        "-t",
        "ghcr.io/corbel-spatial/here-be-dragons:latest",
        "ghcr.io/corbel-spatial/here-be-dragons:latest-amd64",
        "ghcr.io/corbel-spatial/here-be-dragons:latest-arm64",
    ]
    assert cmds[2][5] == "ghcr.io/corbel-spatial/here-be-dragons:py3.15.3"
    assert cmds[3][5] == "ghcr.io/corbel-spatial/here-be-dragons:py3.15"


def test_create_manifests_executes_commands(tmp_path: Path) -> None:
    env_file = tmp_path / "versions.env"
    env_file.write_text("NEXT_TAG=3.16.0a3\nNEXT_TAG_SHORT=3.16\n")

    with patch("docker_ops.subprocess.run") as mock_run:
        cmds = docker_ops.create_manifests(
            "ghcr.io/corbel-spatial/here-be-dragons",
            "next",
            versions_env=env_file,
            dry_run=False,
        )

    assert len(cmds) == 4
    assert mock_run.call_count == 4


def test_build_image_prod_push_passes_env(tmp_path: Path) -> None:
    env_file = tmp_path / "versions.env"
    env_file.write_text("GEOS_VER=3.15.1\nPROJ_VER=9.9.1\n")

    with patch("docker_ops.subprocess.run") as mock_run:
        cmd = docker_ops.build_image(
            "base",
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
        "base",
    ]
    mock_run.assert_called_once()
    kwargs = mock_run.call_args.kwargs
    assert kwargs["cwd"] == tmp_path
    assert kwargs["env"]["GEOS_VER"] == "3.15.1"
    assert kwargs["env"]["PROJ_VER"] == "9.9.1"
    assert kwargs["env"]["NAMESPACE"] == "ghcr.io/corbel-spatial/"
    assert kwargs["env"]["ARCH_SUFFIX"] == "-amd64"
    assert kwargs["env"]["PARALLEL"] == "4"


def test_build_image_local_dry_run(tmp_path: Path) -> None:
    env_file = tmp_path / "versions.env"
    env_file.write_text("GEOS_VER=3.15.1\n")

    with patch("docker_ops.subprocess.run") as mock_run:
        cmd = docker_ops.build_image(
            "latest",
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
        "latest",
    ]

    with pytest.raises(ValueError, match="Unknown build target"):
        docker_ops.build_image("invalid", versions_env=env_file, dry_run=True)


def test_main_respects_act_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ACT", "true")
    env_file = tmp_path / "versions.env"
    env_file.write_text("LATEST_TAG=3.15.3\nLATEST_TAG_SHORT=3.15\n")

    with patch("docker_ops.subprocess.run") as mock_run:
        assert docker_ops.main(["wait-image", "ghcr.io/org/img:base-amd64"]) == 0
        assert (
            docker_ops.main(
                [
                    "create-manifests",
                    "ghcr.io/org/img",
                    "latest",
                    "--versions-env",
                    str(env_file),
                ]
            )
            == 0
        )

    mock_run.assert_not_called()
