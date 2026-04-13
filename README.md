# ctx Host Tools

Host-side management for `ctx` on machines where we do not control the `ctx.rs` daemon source.

This repo exists so the operational behavior is explicit and reproducible:

- what extra logic we run around `ctx`
- why we run it
- how it is installed on a machine
- how to verify that it is active

## What this repo currently does

It installs a conservative orphan-task reaper for `ctx`.

The reaper deletes a task only when all of the following are true:

1. every referenced worktree row is missing from the daemon database, or the recorded worktree path is gone on disk
2. there are no live processes running under any referenced worktree path
3. every attached session reports `is_working=false`
4. the task is older than the configured grace window

That covers the stale metadata leak we saw on this host: tasks and sessions surviving after the worktree had already been removed.

This repo does **not** patch the `ctx` daemon itself. It is a deterministic host-side shim until the equivalent cleanup lives in the daemon.

## Repo layout

- `scripts/ctx_orphan_reaper.py`: reaper implementation
- `tests/test_ctx_orphan_reaper.py`: focused decision tests
- `systemd/ctx-orphan-reaper.service.in`: user service template
- `systemd/ctx-orphan-reaper.timer`: user timer
- `scripts/install_user_units.sh`: install or refresh the systemd units from this checkout

## Requirements

- Linux with `systemd --user`
- `python3`
- a running `ctx` daemon with auth material in `~/.ctx-data/daemon_auth.json`
- the `ctx` database at `~/.ctx-data/db/db.sqlite`

## Install On A New Machine

Clone this repo wherever you want, then run:

```bash
~/code/ctx-host-tools/scripts/install_user_units.sh
```

That installer will:

1. render the service file with the real checkout path
2. copy the timer and service into `~/.config/systemd/user`
3. reload the user systemd daemon
4. enable and start the timer
5. run the reaper once immediately

## Verify

Run:

```bash
python3 -m unittest -v tests/test_ctx_orphan_reaper.py
python3 scripts/ctx_orphan_reaper.py --dry-run --report-dir ~/.ctx-data/logs
systemctl --user status --no-pager ctx-orphan-reaper.timer
systemctl --user status --no-pager ctx-orphan-reaper.service
```

Expected behavior:

- tests pass
- the dry run prints a JSON summary
- the timer is `active (waiting)`
- the service shows recent successful runs

## Operational Notes

- Reports are written to `~/.ctx-data/logs/`
- the default grace window is `30` minutes
- the default cadence is every `15` minutes with a small randomized delay
- the service is intentionally conservative; if session head data is unavailable, it skips deletion
