from pathlib import Path
from unittest.mock import MagicMock, patch

import gh_ops
import pytest


def test_evaluate_build_runs_manual_dispatch(tmp_path: Path) -> None:
    out = tmp_path / "github_output"
    with patch("gh_ops._gh_json") as mock_gh:
        ok = gh_ops.evaluate_build_runs(
            repo="org/repo",
            sha="abc123",
            event_name="workflow_dispatch",
            github_output=out,
        )
    assert ok is True
    mock_gh.assert_not_called()
    assert out.read_text() == "run_tests=true\n"


@pytest.mark.parametrize(
    ("latest_run", "next_run", "expected"),
    [
        (
            [{"status": "completed", "conclusion": "success"}],
            [{"status": "completed", "conclusion": "success"}],
            True,
        ),
        (
            [{"status": "completed", "conclusion": "failure"}],
            [{"status": "completed", "conclusion": "success"}],
            False,
        ),
        (
            [{"status": "completed", "conclusion": "success"}],
            [{"status": "in_progress", "conclusion": None}],
            False,
        ),
        (
            [{"status": "queued", "conclusion": None}],
            [{"status": "completed", "conclusion": "success"}],
            False,
        ),
    ],
)
def test_evaluate_build_runs_workflow_run(
    tmp_path: Path,
    latest_run: list[dict],
    next_run: list[dict],
    expected: bool,
) -> None:
    out = tmp_path / "github_output"
    with patch("gh_ops._gh_json", side_effect=[latest_run, next_run]):
        result = gh_ops.evaluate_build_runs(
            repo="org/repo",
            sha="abc123",
            event_name="workflow_run",
            github_output=out,
        )
    assert result is expected
    assert out.read_text() == f"run_tests={str(expected).lower()}\n"


def test_cleanup_orphan_runs_deletes_other_runs() -> None:
    runs = [{"databaseId": 100}, {"databaseId": 200}, {"databaseId": 300}]
    with (
        patch("gh_ops._gh_json", return_value=runs),
        patch("gh_ops.subprocess.run") as mock_run,
    ):
        deleted = gh_ops.cleanup_orphan_runs(
            repo="org/repo",
            workflow="Test Image Versions",
            sha="abc123",
            current_run_id="200",
        )

    assert deleted == ["100", "300"]
    assert mock_run.call_count == 2
    assert "/repos/org/repo/actions/runs/100" in mock_run.call_args_list[0].args[0]
    assert "/repos/org/repo/actions/runs/300" in mock_run.call_args_list[1].args[0]


def test_cleanup_orphan_runs_dry_run() -> None:
    with (
        patch("gh_ops._gh_json") as mock_gh,
        patch("gh_ops.subprocess.run") as mock_run,
    ):
        deleted = gh_ops.cleanup_orphan_runs(
            repo="org/repo",
            workflow="Test Image Versions",
            sha="abc123",
            current_run_id="200",
            dry_run=True,
        )
    assert deleted == []
    mock_gh.assert_not_called()
    mock_run.assert_not_called()


def test_open_version_pr_no_changes() -> None:
    with patch("gh_ops.subprocess.run", return_value=MagicMock(returncode=0)):
        assert gh_ops.open_version_pr() == "no_changes"


def test_open_version_pr_dry_run() -> None:
    with patch(
        "gh_ops.subprocess.run", return_value=MagicMock(returncode=1)
    ) as mock_run:
        assert gh_ops.open_version_pr(dry_run=True) == "dry_run"
    assert mock_run.call_count == 1  # only git diff --quiet


def test_open_version_pr_creates_new_pr() -> None:
    diff_changed = MagicMock(returncode=1)
    ok = MagicMock(returncode=0)
    with (
        patch(
            "gh_ops.subprocess.run",
            side_effect=[diff_changed, ok, ok, ok, ok, ok, ok, ok],
        ) as mock_run,
        patch("gh_ops._gh_json", return_value=[]),
    ):
        assert gh_ops.open_version_pr() == "created"
    assert mock_run.call_args_list[-1].args[0][:3] == ["gh", "pr", "create"]


def test_open_version_pr_updates_existing_pr() -> None:
    diff_changed = MagicMock(returncode=1)
    ok = MagicMock(returncode=0)
    with (
        patch(
            "gh_ops.subprocess.run",
            side_effect=[diff_changed, ok, ok, ok, ok, ok, ok],
        ) as mock_run,
        patch("gh_ops._gh_json", return_value=[{"number": 42}]),
    ):
        assert gh_ops.open_version_pr() == "updated"
    assert mock_run.call_count == 7  # no gh pr create call
