from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from ctx_orphan_reaper import SessionState, TaskAssessment, WorktreeState, assess_task


class AssessTaskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 4, 13, 19, 0, tzinfo=timezone.utc)
        self.grace = timedelta(minutes=30)

    def test_reaps_missing_worktree_when_sessions_inactive_and_stale(self) -> None:
        assessment = assess_task(
            task_created_at=self.now - timedelta(hours=3),
            task_updated_at=self.now - timedelta(hours=2),
            sessions=[
                SessionState(
                    session_id="s1",
                    status="active",
                    updated_at=self.now - timedelta(hours=2),
                    last_turn_status=None,
                    running_turn_count=0,
                    snapshot_updated_at=self.now - timedelta(hours=2),
                    is_working=False,
                    head_status="active",
                    head_error=None,
                    worktree_id="wt1",
                )
            ],
            worktrees=[
                WorktreeState(
                    worktree_id="wt1",
                    root_path=None,
                    row_exists=False,
                    path_exists=False,
                    process_count=0,
                )
            ],
            grace=self.grace,
            now=self.now,
        )
        self.assertEqual(
            assessment,
            TaskAssessment(
                eligible=True,
                reason="orphaned_missing_worktree",
                newest_activity_at=self.now - timedelta(hours=2),
            ),
        )

    def test_does_not_reap_recent_missing_worktree(self) -> None:
        assessment = assess_task(
            task_created_at=self.now - timedelta(minutes=20),
            task_updated_at=self.now - timedelta(minutes=10),
            sessions=[],
            worktrees=[
                WorktreeState(
                    worktree_id="wt1",
                    root_path=None,
                    row_exists=False,
                    path_exists=False,
                    process_count=0,
                )
            ],
            grace=self.grace,
            now=self.now,
        )
        self.assertFalse(assessment.eligible)
        self.assertEqual(assessment.reason, "within_grace_window")

    def test_does_not_reap_when_session_is_still_working(self) -> None:
        assessment = assess_task(
            task_created_at=self.now - timedelta(hours=3),
            task_updated_at=self.now - timedelta(hours=2),
            sessions=[
                SessionState(
                    session_id="s1",
                    status="active",
                    updated_at=self.now - timedelta(hours=2),
                    last_turn_status="running",
                    running_turn_count=1,
                    snapshot_updated_at=self.now - timedelta(hours=2),
                    is_working=True,
                    head_status="active",
                    head_error=None,
                    worktree_id="wt1",
                )
            ],
            worktrees=[
                WorktreeState(
                    worktree_id="wt1",
                    root_path=None,
                    row_exists=False,
                    path_exists=False,
                    process_count=0,
                )
            ],
            grace=self.grace,
            now=self.now,
        )
        self.assertFalse(assessment.eligible)
        self.assertEqual(assessment.reason, "session_still_working_or_unknown")

    def test_does_not_reap_when_worktree_path_still_exists(self) -> None:
        assessment = assess_task(
            task_created_at=self.now - timedelta(hours=3),
            task_updated_at=self.now - timedelta(hours=2),
            sessions=[],
            worktrees=[
                WorktreeState(
                    worktree_id="wt1",
                    root_path="/tmp/worktree",
                    row_exists=True,
                    path_exists=True,
                    process_count=0,
                )
            ],
            grace=self.grace,
            now=self.now,
        )
        self.assertFalse(assessment.eligible)
        self.assertEqual(assessment.reason, "worktree_still_present")


if __name__ == "__main__":
    unittest.main()
