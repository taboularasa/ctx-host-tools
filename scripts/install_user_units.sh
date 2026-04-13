#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
USER_UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE_TEMPLATE="${REPO_ROOT}/systemd/ctx-orphan-reaper.service.in"
SERVICE_TARGET="${USER_UNIT_DIR}/ctx-orphan-reaper.service"
TIMER_SOURCE="${REPO_ROOT}/systemd/ctx-orphan-reaper.timer"
TIMER_TARGET="${USER_UNIT_DIR}/ctx-orphan-reaper.timer"

mkdir -p "${USER_UNIT_DIR}"
sed "s#__REPO_ROOT__#${REPO_ROOT}#g" "${SERVICE_TEMPLATE}" > "${SERVICE_TARGET}"
install -m 0644 "${TIMER_SOURCE}" "${TIMER_TARGET}"

systemctl --user daemon-reload
systemctl --user enable --now ctx-orphan-reaper.timer
systemctl --user start ctx-orphan-reaper.service
