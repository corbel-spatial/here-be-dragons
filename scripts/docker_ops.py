"""Docker registry & manifest helper CLI for here-be-dragons CI and local workflows.

Uses only the Python standard library so it can run directly with ``python3``
inside GitHub Actions build jobs without installing extra dependencies.

Subcommands:
    build             Build (and optionally push) a target via ``docker buildx bake``.
    wait-image        Poll ``docker pull`` until an image becomes available.
    create-manifests  Create and push multi-arch manifests for ``latest`` or ``next``.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
DOCKER_DIR = REPO_ROOT / "docker"
DEFAULT_VERSIONS_ENV = REPO_ROOT / "versions.env"

BUILD_TARGETS = ("base", "latest", "next")

VARIANT_ALIASES: dict[str, tuple[str, str]] = {
    "latest": ("latest", "stable"),
    "next": ("next", "experimental"),
}


def is_act_mode() -> bool:
    """Return True when running under nektos/act (``ACT=true``)."""
    return os.environ.get("ACT", "").lower() == "true"


def parse_versions_env(path: Path = DEFAULT_VERSIONS_ENV) -> dict[str, str]:
    """Parse key=value pairs from ``versions.env`` using stdlib only."""
    values: dict[str, str] = {}
    for raw_line in path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def tags_for_variant(
    variant: str,
    versions: dict[str, str],
) -> list[str]:
    """Return the full list of manifest tags for ``latest`` or ``next``."""
    if variant not in VARIANT_ALIASES:
        raise ValueError(
            f"Unknown variant {variant!r}; expected one of {tuple(VARIANT_ALIASES)}"
        )
    prefix = variant.upper()
    full_tag = versions[f"{prefix}_TAG"]
    short_tag = versions[f"{prefix}_TAG_SHORT"]
    return [*VARIANT_ALIASES[variant], f"py{full_tag}", f"py{short_tag}"]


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
    """Build ``target`` (``base``, ``latest``, or ``next``) via ``docker buildx bake``.

    Loads ``versions.env`` into the subprocess environment so Compose variable
    interpolation matches local ``docker compose`` runs identically.
    """
    if target not in BUILD_TARGETS:
        raise ValueError(
            f"Unknown build target {target!r}; expected one of {BUILD_TARGETS}"
        )

    arch_suffix = f"-{arch.lstrip('-')}" if arch else ""
    env = os.environ.copy()
    env.update(parse_versions_env(versions_env))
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


def wait_for_image(
    image: str,
    *,
    max_retries: int = 60,
    retry_delay: float = 5.0,
    dry_run: bool = False,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> bool:
    """Wait until ``image`` can be pulled via ``docker pull``.

    In ``dry_run`` mode (or under ``ACT=true``), logs the planned pull and
    returns True without contacting a registry.
    """
    if dry_run:
        print(f"[dry-run] Would wait for image: {image}")
        return True

    print(f"Waiting for image: {image}")
    for attempt in range(1, max_retries + 1):
        proc = subprocess.run(
            ["docker", "pull", image],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            print(f"Image available: {image}")
            return True
        if attempt == max_retries:
            total = int(max_retries * retry_delay)
            print(
                f"Timeout waiting for {image} after {total}s",
                file=sys.stderr,
            )
            return False
        print(f"Attempt {attempt}/{max_retries}: {image} not yet available. Waiting...")
        sleep_fn(retry_delay)

    return False


def create_manifests(
    image_repo: str,
    variant: str,
    *,
    versions_env: Path = DEFAULT_VERSIONS_ENV,
    arches: tuple[str, ...] = ("amd64", "arm64"),
    dry_run: bool = False,
) -> list[list[str]]:
    """Create and push multi-arch manifests for ``variant`` (``latest`` or ``next``).

    Returns the list of ``docker buildx imagetools create`` commands executed
    (or planned, when ``dry_run=True``).
    """
    versions = parse_versions_env(versions_env)
    tags = tags_for_variant(variant, versions)
    sources = [f"{image_repo}:{variant}-{arch}" for arch in arches]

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
        description="Docker registry & manifest helpers for here-be-dragons."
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
        help="Push built image tags to the registry instead of loading locally.",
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

    wait_parser = subparsers.add_parser(
        "wait-image",
        help="Wait until a Docker image can be pulled.",
    )
    wait_parser.add_argument("image", help="Full image reference to pull.")
    wait_parser.add_argument("--max-retries", type=int, default=60)
    wait_parser.add_argument("--retry-delay", type=float, default=5.0)
    wait_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=is_act_mode(),
        help="Skip registry pull (defaults to True when ACT=true).",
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
        "variant",
        choices=("latest", "next"),
        help="Image variant to create manifests for.",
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

    if args.command == "wait-image":
        ok = wait_for_image(
            args.image,
            max_retries=args.max_retries,
            retry_delay=args.retry_delay,
            dry_run=args.dry_run,
        )
        return 0 if ok else 1

    if args.command == "create-manifests":
        create_manifests(
            args.image_repo,
            args.variant,
            versions_env=args.versions_env,
            dry_run=args.dry_run,
        )
        return 0

    return 2  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
