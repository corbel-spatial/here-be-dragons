"""GitHub PR automation helper for here-be-dragons workflows.

Pure-stdlib CLI used by ``.github/workflows/update-versions.yml``.

Subcommands:
    open-version-pr  Commit ``versions.env`` updates and open/update a PR.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any

VERSION_PR_BRANCH = "update-versions"
VERSION_PR_TITLE = "chore: update `versions.env` with new tags"
VERSION_PR_BODY = (
    "This is an automated pull request to update the version tags in `versions.env`."
)


def is_act_mode() -> bool:
    """Return True when running under nektos/act (``ACT=true``)."""
    return os.environ.get("ACT", "").lower() == "true"


def _gh_json(args: list[str]) -> Any:
    proc = subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout or "[]")


def open_version_pr(
    *,
    versions_file: str = "versions.env",
    branch: str = VERSION_PR_BRANCH,
    base: str = "main",
    title: str = VERSION_PR_TITLE,
    body: str = VERSION_PR_BODY,
    dry_run: bool = False,
) -> str:
    """Commit changes to ``versions_file`` and open/update a PR.

    Returns one of ``"no_changes"``, ``"dry_run"``, ``"created"``, or ``"updated"``.
    """
    diff = subprocess.run(
        ["git", "diff", "--quiet", "--", versions_file],
        check=False,
    )
    if diff.returncode == 0:
        print(f"No changes detected in {versions_file}.")
        return "no_changes"
    if diff.returncode != 1:
        raise subprocess.CalledProcessError(diff.returncode, diff.args)

    if dry_run:
        print(
            f"[dry-run] Changes detected in {versions_file}; "
            f"would commit to {branch!r} and open/update PR against {base!r}."
        )
        return "dry_run"

    print(f"Changes detected in {versions_file}. Preparing pull request...")
    subprocess.run(["git", "config", "user.name", "github-actions[bot]"], check=True)
    subprocess.run(
        [
            "git",
            "config",
            "user.email",
            "github-actions[bot]@users.noreply.github.com",
        ],
        check=True,
    )
    subprocess.run(["git", "checkout", "-B", branch], check=True)
    subprocess.run(["git", "add", "--", versions_file], check=True)
    subprocess.run(["git", "commit", "-m", title], check=True)
    subprocess.run(["git", "push", "origin", branch, "--force"], check=True)

    existing = _gh_json(
        [
            "pr",
            "list",
            "--head",
            branch,
            "--base",
            base,
            "--json",
            "number",
        ]
    )
    if existing:
        pr_number = existing[0]["number"]
        print(f"Pull request already exists for this branch: #{pr_number}")
        return "updated"

    subprocess.run(
        [
            "gh",
            "pr",
            "create",
            "--title",
            title,
            "--body",
            body,
            "--head",
            branch,
            "--base",
            base,
        ],
        check=True,
    )
    print("Pull request created successfully.")
    return "created"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="GitHub PR orchestration helpers for here-be-dragons."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    pr_parser = subparsers.add_parser(
        "open-version-pr",
        help="Commit versions.env changes and create/update the version PR.",
    )
    pr_parser.add_argument("--versions-file", default="versions.env")
    pr_parser.add_argument("--branch", default=VERSION_PR_BRANCH)
    pr_parser.add_argument("--base", default="main")
    pr_parser.add_argument("--dry-run", action="store_true", default=is_act_mode())

    args = parser.parse_args(argv)

    if args.command == "open-version-pr":
        open_version_pr(
            versions_file=args.versions_file,
            branch=args.branch,
            base=args.base,
            dry_run=args.dry_run,
        )
        return 0

    return 2  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
