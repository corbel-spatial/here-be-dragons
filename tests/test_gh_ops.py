import subprocess
from unittest.mock import MagicMock, patch

import gh_ops
import pytest


def test_gh_json_parses_output() -> None:
    proc = MagicMock(stdout='[{"number": 7}]')
    with patch("gh_ops.subprocess.run", return_value=proc) as mock_run:
        assert gh_ops._gh_json(["pr", "list"]) == [{"number": 7}]
    assert mock_run.call_args.args[0] == ["gh", "pr", "list"]


def test_open_version_pr_no_changes_and_git_error() -> None:
    with patch("gh_ops.subprocess.run", return_value=MagicMock(returncode=0)):
        assert gh_ops.open_version_pr() == "no_changes"

    bad = MagicMock(returncode=128, args=["git", "diff"])
    with (
        patch("gh_ops.subprocess.run", return_value=bad),
        pytest.raises(subprocess.CalledProcessError),
    ):
        gh_ops.open_version_pr()


def test_open_version_pr_dry_run() -> None:
    with patch(
        "gh_ops.subprocess.run", return_value=MagicMock(returncode=1)
    ) as mock_run:
        assert gh_ops.open_version_pr(dry_run=True) == "dry_run"
    assert mock_run.call_count == 1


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
    assert mock_run.call_count == 7


def test_main_open_version_pr_respects_act(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACT", "true")
    with patch(
        "gh_ops.subprocess.run", return_value=MagicMock(returncode=1)
    ) as mock_run:
        assert gh_ops.main(["open-version-pr"]) == 0
    assert mock_run.call_count == 1
