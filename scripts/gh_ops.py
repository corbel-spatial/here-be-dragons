"""GitHub Actions / PR orchestration helpers for here-be-dragons workflows.

Pure-stdlib CLI replacing inline ``gh`` / ``jq`` / ``git`` bash blocks in
``.github/workflows/test-versions.yml`` and ``update-versions.yml``.

Subcommands:
    eval-builds      Decide whether post-build tests should run for a commit.
    cleanup-orphans  Delete earlier runs of the same workflow for a commit.
    open-version-pr  Commit ``versions.env`` updates and open/update a PR.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

FAILED_CONCLUSIONS = frozenset({"failure", "cancelled", "startup_failure"})
PENDING_STATUSES = frozenset({"in_progress", "queued"})

DEFAULT_BUILD_WORKFLOWS = ("Build Latest Image", "Build Next Image")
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


def _write_github_output(key: str, value: str, output_file: Path | None) -> None:
    if output_file is not None:
        with output_file.open("a", encoding="utf-8") as fh:
            fh.write(f"{key}={value}\n")


def evaluate_build_runs(
    *,
    repo: str,
    sha: str,
    event_name: str,
    workflows: tuple[str, ...] = DEFAULT_BUILD_WORKFLOWS,
    github_output: Path | None = None,
    dry_run: bool = False,
) -> bool:
    """Evaluate whether dependent build workflows succeeded for ``sha``.

    Writes ``run_tests=true|false`` to ``github_output`` when provided.
    """
    if event_name == "workflow_dispatch" or dry_run:
        reason = "dry-run/ACT" if dry_run else "manual trigger"
        print(f"{reason} detected. Proceeding to tests.")
        _write_github_output("run_tests", "true", github_output)
        return True

    print(f"Evaluating build statuses for commit: {sha}")
    statuses: list[tuple[str, str, str]] = []
    for wf in workflows:
        runs = _gh_json(
            [
                "run",
                "list",
                "--repo",
                repo,
                "--workflow",
                wf,
                "--commit",
                sha,
                "--json",
                "status,conclusion",
            ]
        )
        latest = runs[0] if runs else {}
        status = str(latest.get("status") or "null")
        conclusion = str(latest.get("conclusion") or "null")
        print(f"{wf} -> Status: {status}, Conclusion: {conclusion}")
        statuses.append((wf, status, conclusion))

    if any(conclusion in FAILED_CONCLUSIONS for _, _, conclusion in statuses):
        print("A dependent workflow failed. Aborting tests.")
        _write_github_output("run_tests", "false", github_output)
        return False

    if any(status in PENDING_STATUSES for _, status, _ in statuses):
        print("A dependent workflow is still running. Skipping tests for now.")
        _write_github_output("run_tests", "false", github_output)
        return False

    print("All triggered workflows completed successfully. Proceeding with tests.")
    _write_github_output("run_tests", "true", github_output)
    return True


def cleanup_orphan_runs(
    *,
    repo: str,
    workflow: str,
    sha: str,
    current_run_id: str,
    dry_run: bool = False,
) -> list[str]:
    """Delete earlier runs of ``workflow`` for ``sha`` other than ``current_run_id``.

    Returns the list of deleted (or planned, in ``dry_run``) run IDs.
    """
    if dry_run:
        print(
            f"[dry-run] Would check/delete orphaned runs of {workflow!r} for {sha} "
            f"(keeping {current_run_id})"
        )
        return []

    print(f"Looking for previous runs of {workflow!r} for commit {sha!r}...")
    runs = _gh_json(
        [
            "run",
            "list",
            "--repo",
            repo,
            "--workflow",
            workflow,
            "--commit",
            sha,
            "--json",
            "databaseId",
        ]
    )

    deleted: list[str] = []
    for run in runs:
        run_id = str(run["databaseId"])
        if run_id == str(current_run_id):
            continue
        print(f"Found orphaned run: {run_id}. Deleting...")
        subprocess.run(
            [
                "gh",
                "api",
                "--method",
                "DELETE",
                "-H",
                "Accept: application/vnd.github+json",
                "-H",
                "X-GitHub-Api-Version: 2022-11-28",
                f"/repos/{repo}/actions/runs/{run_id}",
            ],
            check=True,
        )
        deleted.append(run_id)

    if not deleted:
        print("No orphaned runs found for this commit.")
    return deleted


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
        ["git", "diff", "--quiet", versions_file],
        check=False,
    )
    if diff.returncode == 0:
        print(f"No changes detected in {versions_file}.")
        return "no_changes"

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
    subprocess.run(["git", "add", versions_file], check=True)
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
        description="GitHub Actions / PR orchestration helpers."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    eval_parser = subparsers.add_parser(
        "eval-builds",
        help="Evaluate Build Latest / Build Next statuses for a commit.",
    )
    eval_parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    eval_parser.add_argument("--sha", default=os.environ.get("SHA", ""))
    eval_parser.add_argument(
        "--event-name", default=os.environ.get("GITHUB_EVENT_NAME", "")
    )
    eval_parser.add_argument(
        "--github-output",
        type=Path,
        default=Path(os.environ["GITHUB_OUTPUT"])
        if os.environ.get("GITHUB_OUTPUT")
        else None,
    )
    eval_parser.add_argument("--dry-run", action="store_true", default=is_act_mode())

    cleanup_parser = subparsers.add_parser(
        "cleanup-orphans",
        help="Delete earlier runs of this workflow for the same commit.",
    )
    cleanup_parser.add_argument(
        "--repo", default=os.environ.get("GITHUB_REPOSITORY", "")
    )
    cleanup_parser.add_argument(
        "--workflow", default=os.environ.get("GITHUB_WORKFLOW", "")
    )
    cleanup_parser.add_argument("--sha", default=os.environ.get("SHA", ""))
    cleanup_parser.add_argument(
        "--current-run-id", default=os.environ.get("GITHUB_RUN_ID", "")
    )
    cleanup_parser.add_argument("--dry-run", action="store_true", default=is_act_mode())

    pr_parser = subparsers.add_parser(
        "open-version-pr",
        help="Commit versions.env changes and create/update the version PR.",
    )
    pr_parser.add_argument("--versions-file", default="versions.env")
    pr_parser.add_argument("--branch", default=VERSION_PR_BRANCH)
    pr_parser.add_argument("--base", default="main")
    pr_parser.add_argument("--dry-run", action="store_true", default=is_act_mode())

    args = parser.parse_args(argv)

    if args.command == "eval-builds":
        evaluate_build_runs(
            repo=args.repo,
            sha=args.sha,
            event_name=args.event_name,
            github_output=args.github_output,
            dry_run=args.dry_run,
        )
        return 0

    if args.command == "cleanup-orphans":
        cleanup_orphan_runs(
            repo=args.repo,
            workflow=args.workflow,
            sha=args.sha,
            current_run_id=args.current_run_id,
            dry_run=args.dry_run,
        )
        return 0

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
