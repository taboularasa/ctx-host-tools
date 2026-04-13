#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


TERMINAL_SESSION_STATES = {"completed", "failed", "cancelled", "interrupted"}


@dataclass(frozen=True)
class WorktreeState:
    worktree_id: str
    root_path: str | None
    row_exists: bool
    path_exists: bool
    process_count: int

    @property
    def is_missing(self) -> bool:
        return (not self.row_exists) or (self.root_path is not None and not self.path_exists)


@dataclass(frozen=True)
class SessionState:
    session_id: str
    status: str | None
    updated_at: datetime | None
    last_turn_status: str | None
    running_turn_count: int | None
    snapshot_updated_at: datetime | None
    is_working: bool | None
    head_status: str | None
    head_error: str | None
    worktree_id: str | None


@dataclass(frozen=True)
class TaskAssessment:
    eligible: bool
    reason: str
    newest_activity_at: datetime | None


def parse_args() -> argparse.Namespace:
    home = Path.home()
    default_data_dir = home / ".ctx-data"
    parser = argparse.ArgumentParser(
        description="Delete stale ctx tasks whose worktree rows or worktree paths are missing."
    )
    parser.add_argument(
        "--data-dir",
        default=str(default_data_dir),
        help="ctx data dir containing daemon_auth.json and db/db.sqlite",
    )
    parser.add_argument(
        "--grace-minutes",
        type=int,
        default=30,
        help="minimum age before an orphan task becomes eligible for deletion",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="maximum number of tasks to delete in one run",
    )
    parser.add_argument(
        "--report-dir",
        default=None,
        help="optional directory for a JSON report",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report candidates without deleting them",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="suppress per-task logging and only print the final summary",
    )
    return parser.parse_args()


def parse_ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    return datetime.fromisoformat(raw).astimezone(timezone.utc)


def iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def load_daemon_auth(data_dir: Path) -> tuple[str, str]:
    auth_path = data_dir / "daemon_auth.json"
    with auth_path.open() as handle:
        auth = json.load(handle)
    return auth["daemon_url"].rstrip("/"), auth["token"]


class CtxApiClient:
    def __init__(self, base_url: str, token: str) -> None:
        self.base_url = base_url
        self.token = token

    def _request(self, method: str, path: str) -> Any:
        req = urllib.request.Request(
            self.base_url + path,
            method=method,
            headers={"Authorization": f"Bearer {self.token}"},
        )
        with urllib.request.urlopen(req, timeout=30) as response:
            body = response.read()
            if not body:
                return None
            return json.loads(body)

    def get(self, path: str) -> Any:
        return self._request("GET", path)

    def delete(self, path: str) -> Any:
        return self._request("DELETE", path)


def load_proc_cwds() -> list[str]:
    proc_cwds: list[str] = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            proc_cwds.append(os.readlink(f"/proc/{entry}/cwd"))
        except OSError:
            continue
    return proc_cwds


def count_processes_under(root_path: str | None, proc_cwds: list[str]) -> int:
    if not root_path:
        return 0
    normalized = root_path.rstrip("/")
    if not normalized:
        return 0
    count = 0
    deleted_prefix = normalized + " (deleted)"
    child_prefix = normalized + "/"
    child_deleted_prefix = normalized + "/"
    for cwd in proc_cwds:
        if cwd == normalized or cwd.startswith(child_prefix):
            count += 1
            continue
        if cwd == deleted_prefix or cwd.startswith(child_deleted_prefix):
            count += 1
    return count


def load_session_snapshot(conn: sqlite3.Connection, session_id: str) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT last_turn_status, running_turn_count, updated_at
        FROM session_snapshot_summaries
        WHERE session_id = ?
        """,
        (session_id,),
    ).fetchone()


def load_worktree_state(
    conn: sqlite3.Connection, worktree_id: str, proc_cwds: list[str]
) -> WorktreeState:
    row = conn.execute(
        """
        SELECT root_path
        FROM worktrees
        WHERE id = ?
        """,
        (worktree_id,),
    ).fetchone()
    if row is None:
        return WorktreeState(
            worktree_id=worktree_id,
            root_path=None,
            row_exists=False,
            path_exists=False,
            process_count=0,
        )
    root_path = row["root_path"]
    path_exists = bool(root_path) and Path(root_path).exists()
    process_count = count_processes_under(root_path, proc_cwds)
    return WorktreeState(
        worktree_id=worktree_id,
        root_path=root_path,
        row_exists=True,
        path_exists=path_exists,
        process_count=process_count,
    )


def load_session_state(
    conn: sqlite3.Connection, client: CtxApiClient, session_payload: dict[str, Any]
) -> SessionState:
    session_id = session_payload["id"]
    snapshot = load_session_snapshot(conn, session_id)
    is_working = None
    head_status = None
    head_error = None
    try:
        head_payload = client.get(f"/api/sessions/{session_id}/head")
        activity = head_payload.get("activity") or {}
        is_working = activity.get("is_working")
        head_status = (head_payload.get("session") or {}).get("status")
    except urllib.error.HTTPError as exc:
        head_error = f"http_{exc.code}"
    except Exception as exc:  # pragma: no cover - defensive logging path
        head_error = str(exc)
    return SessionState(
        session_id=session_id,
        status=session_payload.get("status"),
        updated_at=parse_ts(session_payload.get("updated_at")),
        last_turn_status=snapshot["last_turn_status"] if snapshot else None,
        running_turn_count=snapshot["running_turn_count"] if snapshot else None,
        snapshot_updated_at=parse_ts(snapshot["updated_at"]) if snapshot else None,
        is_working=is_working,
        head_status=head_status,
        head_error=head_error,
        worktree_id=session_payload.get("worktree_id"),
    )


def assess_task(
    task_created_at: datetime | None,
    task_updated_at: datetime | None,
    sessions: list[SessionState],
    worktrees: list[WorktreeState],
    grace: timedelta,
    now: datetime,
) -> TaskAssessment:
    if not worktrees:
        return TaskAssessment(False, "no_worktree_refs", newest_activity_at=task_updated_at)
    if not all(worktree.is_missing for worktree in worktrees):
        return TaskAssessment(False, "worktree_still_present", newest_activity_at=task_updated_at)
    if any(worktree.process_count > 0 for worktree in worktrees):
        return TaskAssessment(False, "live_process_in_worktree", newest_activity_at=task_updated_at)

    activity_points = [ts for ts in (task_created_at, task_updated_at) if ts is not None]
    for session in sessions:
        if session.head_error:
            return TaskAssessment(False, "session_head_unavailable", newest_activity_at=max(activity_points) if activity_points else None)
        if session.is_working is not False:
            return TaskAssessment(False, "session_still_working_or_unknown", newest_activity_at=max(activity_points + [ts for ts in (session.updated_at, session.snapshot_updated_at) if ts is not None]) if activity_points or session.updated_at or session.snapshot_updated_at else None)
        if (session.running_turn_count or 0) > 0:
            return TaskAssessment(False, "running_turn_count_nonzero", newest_activity_at=max(activity_points + [ts for ts in (session.updated_at, session.snapshot_updated_at) if ts is not None]))
        activity_points.extend(ts for ts in (session.updated_at, session.snapshot_updated_at) if ts is not None)

    newest_activity_at = max(activity_points) if activity_points else None
    if newest_activity_at is None:
        return TaskAssessment(False, "missing_activity_timestamp", newest_activity_at=None)
    if newest_activity_at > now - grace:
        return TaskAssessment(False, "within_grace_window", newest_activity_at=newest_activity_at)
    return TaskAssessment(True, "orphaned_missing_worktree", newest_activity_at=newest_activity_at)


def build_report_path(report_dir: Path, dry_run: bool) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = "ctx-orphan-reaper-dry-run" if dry_run else "ctx-orphan-reaper"
    return report_dir / f"{prefix}-{stamp}.json"


def main() -> int:
    args = parse_args()
    data_dir = Path(args.data_dir).expanduser()
    db_path = data_dir / "db" / "db.sqlite"
    grace = timedelta(minutes=args.grace_minutes)
    now = datetime.now(timezone.utc)

    if not db_path.exists():
        print(f"ctx orphan reaper: db not found at {db_path}", file=sys.stderr)
        return 0

    try:
        daemon_url, token = load_daemon_auth(data_dir)
    except FileNotFoundError:
        print("ctx orphan reaper: daemon_auth.json not found; skipping")
        return 0

    client = CtxApiClient(daemon_url, token)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    proc_cwds = load_proc_cwds()

    try:
        workspaces = client.get("/api/workspaces")
    except Exception as exc:
        print(f"ctx orphan reaper: daemon unavailable; skipping ({exc})")
        return 0

    candidates: list[dict[str, Any]] = []
    deleted: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for workspace in workspaces:
        workspace_id = workspace["id"]
        tasks = client.get(f"/api/workspaces/{workspace_id}/tasks")
        for task in tasks:
            task_created_at = parse_ts(task.get("created_at"))
            task_updated_at = parse_ts(task.get("updated_at"))
            sessions_payload = client.get(f"/api/tasks/{task['id']}/sessions")
            sessions = [load_session_state(conn, client, payload) for payload in sessions_payload]

            referenced_worktree_ids = []
            if task.get("primary_worktree_id"):
                referenced_worktree_ids.append(task["primary_worktree_id"])
            referenced_worktree_ids.extend(
                session.worktree_id for session in sessions if session.worktree_id
            )
            referenced_worktree_ids = list(dict.fromkeys(referenced_worktree_ids))
            worktrees = [
                load_worktree_state(conn, worktree_id, proc_cwds)
                for worktree_id in referenced_worktree_ids
            ]
            assessment = assess_task(
                task_created_at=task_created_at,
                task_updated_at=task_updated_at,
                sessions=sessions,
                worktrees=worktrees,
                grace=grace,
                now=now,
            )

            entry = {
                "workspace_id": workspace_id,
                "workspace_name": workspace.get("name"),
                "task_id": task["id"],
                "task_title": task.get("title"),
                "task_status": task.get("status"),
                "task_created_at": iso_utc(task_created_at),
                "task_updated_at": iso_utc(task_updated_at),
                "newest_activity_at": iso_utc(assessment.newest_activity_at),
                "assessment_reason": assessment.reason,
                "session_count": len(sessions),
                "worktrees": [
                    {
                        "worktree_id": worktree.worktree_id,
                        "root_path": worktree.root_path,
                        "row_exists": worktree.row_exists,
                        "path_exists": worktree.path_exists,
                        "process_count": worktree.process_count,
                    }
                    for worktree in worktrees
                ],
                "sessions": [
                    {
                        "session_id": session.session_id,
                        "status": session.status,
                        "updated_at": iso_utc(session.updated_at),
                        "last_turn_status": session.last_turn_status,
                        "running_turn_count": session.running_turn_count,
                        "snapshot_updated_at": iso_utc(session.snapshot_updated_at),
                        "is_working": session.is_working,
                        "head_status": session.head_status,
                        "head_error": session.head_error,
                        "worktree_id": session.worktree_id,
                    }
                    for session in sessions
                ],
            }

            if assessment.eligible:
                candidates.append(entry)
            else:
                skipped.append(entry)

    for entry in candidates[: args.limit]:
        if args.dry_run:
            deleted.append({**entry, "delete_status": "dry_run"})
            continue
        try:
            client.delete(f"/api/tasks/{entry['task_id']}")
            deleted.append({**entry, "delete_status": "deleted"})
        except urllib.error.HTTPError as exc:
            deleted.append(
                {
                    **entry,
                    "delete_status": f"http_{exc.code}",
                    "delete_error": exc.read().decode("utf-8", "replace"),
                }
            )
        except Exception as exc:  # pragma: no cover - defensive logging path
            deleted.append({**entry, "delete_status": "error", "delete_error": str(exc)})

    report = {
        "generated_at": iso_utc(now),
        "dry_run": args.dry_run,
        "grace_minutes": args.grace_minutes,
        "limit": args.limit,
        "workspace_count": len(workspaces),
        "candidate_count": len(candidates),
        "deleted_count": sum(1 for entry in deleted if entry["delete_status"] in {"deleted", "dry_run"}),
        "skipped_count": len(skipped),
        "deleted": deleted,
        "skipped": skipped,
    }

    if args.report_dir:
        report_dir = Path(args.report_dir).expanduser()
        report_dir.mkdir(parents=True, exist_ok=True)
        report_path = build_report_path(report_dir, args.dry_run)
        report_path.write_text(json.dumps(report, indent=2) + "\n")
        report["report_path"] = str(report_path)

    if not args.quiet:
        for entry in deleted:
            print(
                f"{entry['delete_status']}: {entry['workspace_name']} {entry['task_id']} {entry['task_title']}"
            )
        for entry in skipped:
            if entry["assessment_reason"] in {"within_grace_window", "worktree_still_present"}:
                continue
            print(
                f"skip({entry['assessment_reason']}): {entry['workspace_name']} {entry['task_id']} {entry['task_title']}"
            )

    summary = {
        "candidates": len(candidates),
        "deleted": sum(1 for entry in deleted if entry["delete_status"] in {"deleted", "dry_run"}),
        "errors": sum(
            1 for entry in deleted if entry["delete_status"] not in {"deleted", "dry_run"}
        ),
        "skipped": len(skipped),
    }
    if report.get("report_path"):
        summary["report_path"] = report["report_path"]
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
