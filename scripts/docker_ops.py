"""Docker build, registry, and manifest CLI for here-be-dragons CI and local workflows.

Uses only the Python standard library so it can run directly with ``python3``
inside GitHub Actions build jobs without installing extra dependencies.

Subcommands:
    build             Build (and optionally push) one of the 5 targets via ``docker buildx bake``.
    push              Push already-built local tags for a target to a container registry.
    create-manifests  Create and push multi-arch manifests for a target.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
DOCKER_DIR = REPO_ROOT / "docker"
DEFAULT_VERSIONS_ENV = REPO_ROOT / "versions.env"
IMAGE_BASENAME = "here-be-dragons"


@dataclass(frozen=True)
class TargetSpec:
    name: str
    aliases: tuple[str, ...]
    track: str | None = None  # "LATEST", "NEXT", or None for base
    nogil: bool = False


TARGET_SPECS: dict[str, TargetSpec] = {
    "base": TargetSpec("base", ("base",)),
    "deps-latest": TargetSpec("deps-latest", ("deps-latest",)),
    "deps-next": TargetSpec("deps-next", ("deps-next",)),
    "latest": TargetSpec("latest", ("latest", "stable"), track="LATEST", nogil=False),
    "latest-nogil": TargetSpec(
        "latest-nogil",
        ("latest-nogil", "nogil", "stable-nogil"),
        track="LATEST",
        nogil=True,
    ),
    "next": TargetSpec("next", ("next", "experimental"), track="NEXT", nogil=False),
    "next-nogil": TargetSpec(
        "next-nogil",
        ("next-nogil", "experimental-nogil"),
        track="NEXT",
        nogil=True,
    ),
}

BUILD_TARGETS: tuple[str, ...] = tuple(TARGET_SPECS)
PYTHON_VARIANTS: tuple[str, ...] = tuple(
    name for name, spec in TARGET_SPECS.items() if spec.track is not None
)


def is_act_mode() -> bool:
    """Return True when running under nektos/act (``ACT=true``)."""
    return os.environ.get("ACT", "").lower() == "true"


def parse_versions_env(path: Path = DEFAULT_VERSIONS_ENV) -> dict[str, str]:
    """Parse key=value pairs from ``versions.env`` using stdlib only."""
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def format_freethreaded_tag(tag: str) -> str:
    """Format a Python version tag with the PEP 703 ``t`` ABI suffix.

    Inserts ``t`` before ``-dev`` on synthetic branch tags (``3.17.0-dev`` -> ``3.17.0t-dev``)
    and appends ``t`` otherwise (``3.15.3`` -> ``3.15.3t``, ``3.16.0a3`` -> ``3.16.0a3t``).
    """
    if "-" in tag:
        head, tail = tag.split("-", 1)
        return f"{head}t-{tail}"
    return f"{tag}t"


def format_py_tag(tag: str, *, nogil: bool = False) -> str:
    """Format a ``py<version>`` image tag for GIL or free-threaded variants."""
    version_token = format_freethreaded_tag(tag) if nogil else tag
    return f"py{version_token}"


def tags_for_target(
    target: str,
    versions: dict[str, str],
    *,
    arch: str = "",
) -> list[str]:
    """Return all image tags for ``target`` (with optional ``-<arch>`` suffix)."""
    if target not in TARGET_SPECS:
        raise ValueError(f"Unknown target {target!r}; expected one of {BUILD_TARGETS}")
    spec = TARGET_SPECS[target]
    arch_suffix = f"-{arch.lstrip('-')}" if arch else ""

    if spec.track is None:
        base_tags = list(spec.aliases)
    else:
        full_tag = versions[f"{spec.track}_TAG"]
        short_tag = versions[f"{spec.track}_TAG_SHORT"]
        base_tags = [
            *spec.aliases,
            format_py_tag(full_tag, nogil=spec.nogil),
            format_py_tag(short_tag, nogil=spec.nogil),
        ]

    return [f"{tag}{arch_suffix}" for tag in base_tags]


# Backwards-compatible alias for callers expecting Python-variant tag lookup
tags_for_variant = tags_for_target


def build_image(
    target: str,
    *,
    prod: bool = False,
    push: bool = False,
    namespace: str = "localhost/",
    arch: str = "",
    parallel: int = 8,
    versions_env: Path = DEFAULT_VERSIONS_ENV,
    docker_dir: Path = DOCKER_DIR,
    dry_run: bool = False,
) -> list[str]:
    """Build ``target`` via ``docker buildx bake``.

    Loads ``versions.env`` (plus computed ``LATEST_TAG_T`` / ``NEXT_TAG_T``)
    into the subprocess environment so Compose variable interpolation matches
    ``tags_for_target`` identically.
    """
    if target not in TARGET_SPECS:
        raise ValueError(
            f"Unknown build target {target!r}; expected one of {BUILD_TARGETS}"
        )

    arch_suffix = f"-{arch.lstrip('-')}" if arch else ""
    parsed_versions = parse_versions_env(versions_env)

    env = os.environ.copy()
    env.update(parsed_versions)
    if "LATEST_TAG" in parsed_versions:
        env["LATEST_TAG_T"] = format_freethreaded_tag(parsed_versions["LATEST_TAG"])
    if "NEXT_TAG" in parsed_versions:
        env["NEXT_TAG_T"] = format_freethreaded_tag(parsed_versions["NEXT_TAG"])
    env["NAMESPACE"] = namespace
    env["ARCH_SUFFIX"] = arch_suffix
    env["PARALLEL"] = str(parallel)

    cmd = ["docker", "buildx", "bake", "-f", "docker-compose.yml"]
    if prod:
        cmd.extend(["-f", "docker-compose.prod.yml"])
    if push:
        cmd.append("--push")
    else:
        cmd.append("--load")
    cmd.append(target)

    if dry_run:
        print(
            f"[dry-run] (cwd={docker_dir}, NAMESPACE={namespace}, "
            f"ARCH_SUFFIX={arch_suffix}) {' '.join(cmd)}"
        )
        return cmd

    subprocess.run(cmd, cwd=docker_dir, env=env, check=True)
    return cmd


def push_image(
    target: str,
    *,
    namespace: str = "localhost/",
    arch: str = "",
    versions_env: Path = DEFAULT_VERSIONS_ENV,
    dry_run: bool = False,
) -> list[list[str]]:
    """Push all locally loaded tags for ``target`` to ``namespace``."""
    versions = parse_versions_env(versions_env)
    tags = tags_for_target(target, versions, arch=arch)

    commands: list[list[str]] = []
    for tag in tags:
        ref = f"{namespace}{IMAGE_BASENAME}:{tag}"
        cmd = ["docker", "push", ref]
        commands.append(cmd)
        if dry_run:
            print(f"[dry-run] {' '.join(cmd)}")
        else:
            print(f"Pushing {ref}...")
            subprocess.run(cmd, check=True)
    return commands


def create_manifests(
    image_repo: str,
    target: str,
    *,
    versions_env: Path = DEFAULT_VERSIONS_ENV,
    arches: tuple[str, ...] = ("amd64", "arm64"),
    dry_run: bool = False,
) -> list[list[str]]:
    """Create and push multi-arch manifests for ``target`` across ``arches``.

    Returns the list of ``docker buildx imagetools create`` commands executed
    (or planned, when ``dry_run=True``).
    """
    versions = parse_versions_env(versions_env)
    tags = tags_for_target(target, versions)
    sources = [f"{image_repo}:{target}-{arch}" for arch in arches]

    commands: list[list[str]] = []
    for tag in tags:
        cmd = [
            "docker",
            "buildx",
            "imagetools",
            "create",
            "-t",
            f"{image_repo}:{tag}",
            *sources,
        ]
        commands.append(cmd)
        if dry_run:
            print(f"[dry-run] {' '.join(cmd)}")
        else:
            print(f"Creating manifest for {tag}...")
            subprocess.run(cmd, check=True)
            print(f"Created manifest for {tag}")

    return commands


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Docker build, push, and manifest helpers for here-be-dragons."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    build_parser = subparsers.add_parser(
        "build",
        help="Build (and optionally push) an image target via docker buildx bake.",
    )
    build_parser.add_argument(
        "target",
        choices=BUILD_TARGETS,
        help="Compose target to build.",
    )
    build_parser.add_argument(
        "--prod",
        action="store_true",
        help="Include docker-compose.prod.yml for registry build caching.",
    )
    build_parser.add_argument(
        "--push",
        action="store_true",
        help="Push built image tags directly instead of loading locally.",
    )
    build_parser.add_argument(
        "--namespace",
        default="localhost/",
        help="Image namespace prefix (default: localhost/).",
    )
    build_parser.add_argument(
        "--arch",
        default="",
        help="Optional architecture tag (e.g. amd64 or arm64; sets ARCH_SUFFIX).",
    )
    build_parser.add_argument("--parallel", type=int, default=8)
    build_parser.add_argument(
        "--versions-env",
        type=Path,
        default=DEFAULT_VERSIONS_ENV,
        help="Path to versions.env.",
    )
    build_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=is_act_mode(),
        help="Print bake command without running (defaults to True when ACT=true).",
    )

    push_parser = subparsers.add_parser(
        "push",
        help="Push locally built tags for an image target.",
    )
    push_parser.add_argument(
        "target",
        choices=BUILD_TARGETS,
        help="Target whose tags should be pushed.",
    )
    push_parser.add_argument(
        "--namespace",
        default="localhost/",
        help="Image namespace prefix (default: localhost/).",
    )
    push_parser.add_argument(
        "--arch",
        default="",
        help="Optional architecture suffix (e.g. amd64 or arm64).",
    )
    push_parser.add_argument(
        "--versions-env",
        type=Path,
        default=DEFAULT_VERSIONS_ENV,
        help="Path to versions.env.",
    )
    push_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=is_act_mode(),
        help="Print push commands without running (defaults to True when ACT=true).",
    )

    manifest_parser = subparsers.add_parser(
        "create-manifests",
        help="Create and push multi-arch manifests from versions.env.",
    )
    manifest_parser.add_argument(
        "image_repo",
        help="Registry + image name, e.g. ghcr.io/corbel-spatial/here-be-dragons",
    )
    manifest_parser.add_argument(
        "target",
        choices=BUILD_TARGETS,
        help="Image target to create manifests for.",
    )
    manifest_parser.add_argument(
        "--versions-env",
        type=Path,
        default=DEFAULT_VERSIONS_ENV,
        help="Path to versions.env.",
    )
    manifest_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=is_act_mode(),
        help="Print commands without pushing (defaults to True when ACT=true).",
    )

    args = parser.parse_args(argv)

    if args.command == "build":
        build_image(
            args.target,
            prod=args.prod,
            push=args.push,
            namespace=args.namespace,
            arch=args.arch,
            parallel=args.parallel,
            versions_env=args.versions_env,
            dry_run=args.dry_run,
        )
        return 0

    if args.command == "push":
        push_image(
            args.target,
            namespace=args.namespace,
            arch=args.arch,
            versions_env=args.versions_env,
            dry_run=args.dry_run,
        )
        return 0

    if args.command == "create-manifests":
        create_manifests(
            args.image_repo,
            args.target,
            versions_env=args.versions_env,
            dry_run=args.dry_run,
        )
        return 0

    return 2  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
