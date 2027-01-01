#!/usr/bin/env python3
"""Local orchestrator that runs the here-be-dragons gate off GitHub Actions.

Runs the same checks CI runs (code checks, network tests, Compose/Bake
validation) plus the full build -> verify -> manifest pipeline for every
Docker target, so you can exercise the whole CI locally against a real
docker daemon instead of waiting on GitHub Actions.

Usage:
    # Full gate: code checks + network + compose/bake + build/verify/manifest
    python3 scripts/docker_gate.py

    # Only the fast, docker-free half of the gate
    python3 scripts/docker_gate.py --skip-docker

    # One target, single arch, loaded locally and post_build-verified
    python3 scripts/docker_gate.py --target latest --arch amd64

    # All five targets, publish to a registry namespace
    python3 scripts/docker_gate.py --prod --repo ghcr.io/corbel-spatial/here-be-dragons
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import docker_ops

REPO_ROOT = Path(__file__).parent.parent
SCRIPTS = REPO_ROOT / "scripts"
TESTS = REPO_ROOT / "tests"
DOCKER_DIR = REPO_ROOT / "docker"
VERSIONS_ENV = REPO_ROOT / "versions.env"

# Dependency order: ``base`` -> ``deps-*`` -> Python variants.
TARGETS: tuple[str, ...] = (
    "base",
    "deps-latest",
    "deps-next",
    "latest",
    "latest-nogil",
    "next",
    "next-nogil",
)
VARIANT_TARGETS = tuple(
    t for t in TARGETS if t not in {"base", "deps-latest", "deps-next"}
)


# --------------------------------------------------------------------------- #
# Testable command builders (pure functions returning argv lists).
# --------------------------------------------------------------------------- #
def build_command(
    target: str,
    *,
    prod: bool = False,
    namespace: str = "localhost/",
    arch: str = "amd64",
    push: bool = False,
    parallel: int = 8,
    dry_run: bool = False,
) -> list[str]:
    cmd = ["python3", str(SCRIPTS / "docker_ops.py"), "build", target]
    if prod:
        cmd.append("--prod")
    if push:
        cmd.append("--push")
    cmd += ["--namespace", namespace, "--arch", arch, "--parallel", str(parallel)]
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def push_command(
    target: str,
    *,
    namespace: str = "localhost/",
    arch: str = "amd64",
    dry_run: bool = False,
) -> list[str]:
    cmd = [
        "python3",
        str(SCRIPTS / "docker_ops.py"),
        "push",
        target,
        "--namespace",
        namespace,
        "--arch",
        arch,
    ]
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def manifest_command(
    image_repo: str,
    target: str,
    *,
    dry_run: bool = False,
) -> list[str]:
    # No --arches: the CLI defaults to (amd64, arm64) for CI parity.
    cmd = [
        "python3",
        str(SCRIPTS / "docker_ops.py"),
        "create-manifests",
        image_repo,
        target,
    ]
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def post_build_command(
    image: str,
    variant: str,
    *,
    arch: str = "amd64",
) -> list[str]:
    return [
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
        image,
        "--variant",
        variant,
        str(TESTS / "test_post_build.py"),
    ]


_BASE_VERIFY_PROBE = (
    'actual_geos="$(geos-config --version)"\n'
    'proj_banner="$(proj 2>&1)"\n'
    "actual_proj=\"${proj_banner%%$'\\n'*}\"\n"
    'echo "GEOS=$actual_geos | PROJ=$actual_proj" >&2\n'
    '[[ "$actual_geos" == *"$EXPECTED_GEOS"* ]]\n'
    '[[ "$actual_proj" == *"$EXPECTED_PROJ"* ]]\n'
    "test -f /usr/local/share/proj/proj.db\n"
    "test -n \"$(find /usr/local/share/proj -maxdepth 1 -name '*.tif' -print -quit)\"\n"
    'missing="$({ find /usr/local/lib -name "*.so*" -type f; '
    "find /usr/local/bin -type f -executable; } | "
    'while IFS= read -r b; do ldd "$b" 2>/dev/null || true; done | '
    'grep "not found" || true)"\n'
    'if [ -n "$missing" ]; then echo "Missing shared libraries:" >&2; '
    'echo "$missing" >&2; exit 1; fi'
)


def base_verify_command(
    image: str,
    *,
    arch: str = "amd64",
    versions: dict[str, str],
) -> list[str]:
    """Mirror CI's inline base verification (GEOS/PROJ versions + grids + ldd)."""
    geos = versions.get("GEOS_VER", "")
    proj = versions.get("PROJ_VER", "")
    return [
        "docker",
        "run",
        "--rm",
        "-e",
        f"EXPECTED_GEOS={geos}",
        "-e",
        f"EXPECTED_PROJ={proj}",
        image,
        "bash",
        "-ec",
        _BASE_VERIFY_PROBE,
    ]


_DEPS_VERIFY_PROBE = (
    'actual_gdal="$(gdal-config --version)"\n'
    'echo "GDAL=$actual_gdal" >&2\n'
    'expected_core="${EXPECTED_GDAL#v}"\n'
    '[[ "$actual_gdal" == *"$expected_core"* ]]\n'
    'raster_formats="$(gdalinfo --formats)"\n'
    'vector_formats="$(ogrinfo --formats)"\n'
    'grep -q "GTiff" <<<"$raster_formats"\n'
    'grep -q "GPKG" <<<"$raster_formats"\n'
    'grep -q "HTTP" <<<"$raster_formats"\n'
    'grep -q "PostgreSQL" <<<"$vector_formats"\n'
    "test -n \"$(find /usr/local/lib -maxdepth 1 -name 'libarrow.so*' -print -quit)\"\n"
    "test -n \"$(find /usr/local/lib -maxdepth 1 -name 'libparquet.so*' -print -quit)\"\n"
    'missing="$({ find /usr/local/lib -name "*.so*" -type f; '
    "find /usr/local/bin -type f -executable; } | "
    'while IFS= read -r b; do ldd "$b" 2>/dev/null || true; done | '
    'grep "not found" || true)"\n'
    'if [ -n "$missing" ]; then echo "Missing shared libraries:" >&2; '
    'echo "$missing" >&2; exit 1; fi'
)


def deps_verify_command(
    image: str,
    *,
    track: str,
    versions: dict[str, str],
) -> list[str]:
    """Verify an internal deps-{latest,next} image (GDAL + CURL/PG + Arrow + ldd)."""
    suffix = track.upper()
    if suffix not in {"LATEST", "NEXT"}:
        raise ValueError(f"Unknown track {track!r}; expected 'latest' or 'next'")
    gdal = versions.get(f"GDAL_VER_{suffix}", "")
    return [
        "docker",
        "run",
        "--rm",
        "-e",
        f"EXPECTED_GDAL={gdal}",
        image,
        "bash",
        "-ec",
        _DEPS_VERIFY_PROBE,
    ]


def expected_env_for_variant(
    variant: str,
    versions: dict[str, str],
) -> dict[str, str]:
    """Build EXPECTED_* environment variables for in-container verify_image.py."""
    if variant not in docker_ops.TARGET_SPECS:
        raise ValueError(f"Unknown variant {variant!r}")
    spec = docker_ops.TARGET_SPECS[variant]
    if spec.track is None:
        raise ValueError(f"Target {variant!r} is not a Python image variant")
    suffix = spec.track
    return {
        "EXPECTED_GEOS": versions.get("GEOS_VER", ""),
        "EXPECTED_PROJ": versions.get("PROJ_VER", ""),
        "EXPECTED_GDAL": versions.get(f"GDAL_VER_{suffix}", ""),
        "EXPECTED_ARROW": versions.get(f"ARROW_VER_{suffix}", ""),
        "EXPECTED_PYTHON": versions.get(f"PYTHON_VER_{suffix}", ""),
        "EXPECTED_PYTHON_FALLBACK": versions.get(f"{suffix}_TAG_SHORT", ""),
        "EXPECTED_MARIMO": versions.get("MARIMO_VER", ""),
        "EXPECTED_GIL_DISABLED": "1" if spec.nogil else "0",
    }


def variant_verify_command(
    image: str,
    *,
    variant: str,
    versions: dict[str, str],
) -> list[str]:
    """Stdlib docker command running scripts/verify_image.py --json inside ``image``."""
    env_vars = expected_env_for_variant(variant, versions)
    cmd = ["docker", "run", "--rm", "-i", "-e", "MPLCONFIGDIR=/tmp/mpl"]
    for key, val in env_vars.items():
        cmd.extend(["-e", f"{key}={val}"])
    cmd.extend([image, "python", "-", "--json"])
    return cmd


def compose_validation_command(
    *, namespace: str = "localhost/", prod: bool = False
) -> list[str]:
    """The two Compose/Bake validation commands from ci.yml.

    ``env`` is intentionally not embedded here: a trailing dict in an argv
    list would be consumed by ``subprocess.run`` as its ``env`` kwarg.
    """
    if not prod:
        return [
            "docker",
            "compose",
            "--project-directory",
            "docker",
            "--env-file",
            "versions.env",
            "config",
            "-q",
        ]
    return [
        "docker",
        "compose",
        "--project-directory",
        "docker",
        "-f",
        "docker/docker-compose.yml",
        "-f",
        "docker/docker-compose.prod.yml",
        "--env-file",
        "versions.env",
        "config",
        "-q",
    ]


def load_versions_env(path: Path = VERSIONS_ENV) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


# --------------------------------------------------------------------------- #
# Phase runners.
# --------------------------------------------------------------------------- #
def _run(cmd: list[str], *, env: dict | None = None) -> subprocess.CompletedProcess:
    print(f"$ {' '.join(cmd)}")
    return subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, check=True)


def phase_checks(skip: bool = False, *, skip_network: bool = False) -> bool:
    if skip:
        print("[skip] code checks (lint, typecheck, unit tests, marimo)")
        return True
    print("== Phase 1: code checks ==")
    _run(["pixi", "run", "check"])
    if skip_network:
        print("[skip] network tests")
    else:
        _run(["pixi", "run", "test-network"])
    print("code checks OK")
    return True


def phase_compose(skip: bool) -> bool:
    if skip or shutil.which("docker") is None:
        print("[skip] Compose/Bake validation")
        return True
    print("== Phase 2: Compose/Bake validation ==")
    for prod in (False, True):
        cmd = compose_validation_command(prod=prod)
        env = os.environ.copy()
        if prod:
            env["NAMESPACE"] = "localhost/"
        rc = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, check=False)
        if rc.returncode != 0:
            print(f"FAILED: compose validation (prod={prod})")
            return False
    print("compose validation OK")
    return True


def _require_docker() -> bool:
    """Return True if the docker CLI is available.

    Prints a clear error message (not a raw ``FileNotFoundError`` traceback) when
    it is missing, so a local run without docker fails loudly instead of silently.
    """
    if shutil.which("docker") is None:
        print(
            "ERROR: the 'docker' CLI is not on PATH. This phase needs a real docker "
            "daemon (docker CLI + Buildx). Install docker and re-run, or pass "
            "--dry-run to preview the build/manifest commands without a daemon.",
            file=sys.stderr,
        )
        return False
    return True


def _phase_docker_preview(targets: Sequence[str], args: argparse.Namespace) -> None:
    """Print the build/manifest commands without executing them (no docker needed)."""
    print(f"== Phase 3: build -> verify -> manifest ({args.arch}) [dry-run] ==")
    for target in targets:
        print(f"--- {target} ---")
        cmd = build_command(
            target,
            prod=args.prod,
            namespace=args.namespace,
            arch=args.arch,
            push=args.push,
        )
        print(f"[dry-run] {' '.join(cmd)}")


def phase_docker(targets: Sequence[str], args: argparse.Namespace) -> bool:
    versions = load_versions_env()
    ok = True
    if args.dry_run:
        _phase_docker_preview(targets, args)
        return ok

    if not _require_docker():
        return False

    print(f"== Phase 3: build -> verify -> manifest ({args.arch}) ==")
    arch_suffix = f"-{args.arch}" if args.arch else ""
    for target in targets:
        print(f"--- {target} ---")
        cmd = build_command(
            target,
            prod=args.prod,
            namespace=args.namespace,
            arch=args.arch,
            push=args.push,
        )
        _run(cmd)

        if args.push:
            print("[skip] post_build verify (image pushed directly via buildx --push)")
        elif target == "base":
            image = f"{args.namespace}here-be-dragons:base{arch_suffix}"
            _run(base_verify_command(image, arch=args.arch, versions=versions))
        elif target in {"deps-latest", "deps-next"}:
            track = target.removeprefix("deps-")
            image = f"{args.namespace}here-be-dragons:{target}{arch_suffix}"
            _run(deps_verify_command(image, track=track, versions=versions))
        else:
            image = f"{args.namespace}here-be-dragons:{target}{arch_suffix}"
            _run(post_build_command(image, variant=target, arch=args.arch))

        if (
            args.push
            and not args.skip_manifest
            and target in docker_ops.PYTHON_VARIANTS
        ):
            _run(manifest_command(args.repo, target))

        print(f"{target} OK\n")
    return ok


def verify_base_image(image: str, *, dry_run: bool = False) -> bool:
    """Verify an already-built base image against versions.env."""
    versions = load_versions_env()
    cmd = base_verify_command(image, versions=versions)
    if dry_run:
        print(f"[dry-run] {' '.join(cmd)}")
        return True
    if not _require_docker():
        return False
    _run(cmd)
    return True


def verify_deps_image(image: str, *, track: str, dry_run: bool = False) -> bool:
    """Verify an already-built deps-{latest,next} image against versions.env."""
    versions = load_versions_env()
    cmd = deps_verify_command(image, track=track, versions=versions)
    if dry_run:
        print(f"[dry-run] {' '.join(cmd)}")
        return True
    if not _require_docker():
        return False
    _run(cmd)
    return True


def verify_variant_image(image: str, *, variant: str, dry_run: bool = False) -> bool:
    """Verify a built Python variant image via stdlib verify_image.py (no Pixi/pytest)."""
    versions = load_versions_env()
    cmd = variant_verify_command(image, variant=variant, versions=versions)
    if dry_run:
        print(f"[dry-run] {' '.join(cmd)} < {SCRIPTS / 'verify_image.py'}")
        return True
    if not _require_docker():
        return False

    print(f"$ {' '.join(cmd)} < scripts/verify_image.py")
    proc = subprocess.run(
        cmd,
        input=(SCRIPTS / "verify_image.py").read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        check=False,
    )
    if not proc.stdout.strip():
        print(
            f"ERROR: {image!r} produced no JSON output (exit={proc.returncode}):\n"
            f"{proc.stderr}",
            file=sys.stderr,
        )
        return False

    payload = json.loads(proc.stdout)
    all_passed = True
    for item in payload["checks"]:
        status = "PASS" if item["passed"] else "FAIL"
        print(f"[{status}] {item['name']}: {item['detail']}")
        if not item["passed"]:
            all_passed = False
    return all_passed and proc.returncode == 0


# --------------------------------------------------------------------------- #
# Entry point.
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_argument_group("targets")
    g.add_argument("--target", help="Run only this target (default: all 5).")
    g.add_argument("--arch", default="amd64", help="Architecture (default: amd64).")
    g.add_argument(
        "--verify-base",
        metavar="IMAGE",
        help="Verify an already-built base image against versions.env and exit.",
    )
    g.add_argument(
        "--verify-deps",
        metavar="IMAGE",
        help="Verify an already-built deps-{latest,next} image against versions.env and exit.",
    )
    g.add_argument(
        "--track",
        choices=("latest", "next"),
        help="Track for --verify-deps (latest or next).",
    )
    g.add_argument(
        "--verify-variant",
        metavar="IMAGE",
        help="Verify an already-built Python variant image using stdlib verify_image.py.",
    )
    g.add_argument(
        "--variant",
        choices=docker_ops.PYTHON_VARIANTS,
        help="Variant name for --verify-variant.",
    )

    o = p.add_argument_group("output")
    o.add_argument(
        "--prod",
        action="store_true",
        help="Include docker-compose.prod.yml for registry build caching.",
    )
    o.add_argument(
        "--push",
        action="store_true",
        help="Push built tags to the registry instead of loading locally "
        "(skips post_build verify).",
    )
    o.add_argument(
        "--namespace",
        default="localhost/",
        help="Image namespace prefix (default: localhost/).",
    )
    o.add_argument(
        "--repo",
        default="ghcr.io/corbel-spatial/here-be-dragons",
        help="Registry + image name for manifest creation.",
    )
    o.add_argument(
        "--dry-run",
        action="store_true",
        help="Print build/manifest commands without running them.",
    )

    s = p.add_argument_group("skip")
    s.add_argument(
        "--skip-check", action="store_true", help="Skip code checks and network tests."
    )
    s.add_argument(
        "--skip-network",
        action="store_true",
        help="Skip network tests (keep code checks).",
    )
    s.add_argument(
        "--skip-docker",
        action="store_true",
        help="Skip compose/bake validation, build, verify, and manifests.",
    )
    s.add_argument(
        "--skip-manifest",
        action="store_true",
        help="Skip create-manifests (needs both amd64/arm64 images).",
    )

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.verify_base:
        return 0 if verify_base_image(args.verify_base, dry_run=args.dry_run) else 1

    if args.verify_deps:
        if not args.track:
            print(
                "ERROR: --verify-deps requires --track (latest|next)", file=sys.stderr
            )
            return 2
        return (
            0
            if verify_deps_image(
                args.verify_deps, track=args.track, dry_run=args.dry_run
            )
            else 1
        )

    if args.verify_variant:
        if not args.variant:
            print("ERROR: --verify-variant requires --variant", file=sys.stderr)
            return 2
        return (
            0
            if verify_variant_image(
                args.verify_variant, variant=args.variant, dry_run=args.dry_run
            )
            else 1
        )

    only_target = args.target is not None

    if only_target:
        targets = [args.target]
    else:
        targets = TARGETS

    checks = phase_checks(skip=args.skip_check, skip_network=args.skip_network)
    if args.skip_docker:
        print("[skip] compose/bake validation, build, verify, and manifest")
        return 0 if checks else 1

    if not phase_compose(skip=False):
        print("Compose/Bake validation failed")
        return 1

    if not phase_docker(targets, args):
        print("Docker pipeline failed")
        return 1

    print("local-gate: all targets passed")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
