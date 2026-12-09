#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$project_dir"

if ! command -v uv >/dev/null 2>&1; then
    printf '%s\n' "未找到 uv，请先安装 uv。" >&2
    exit 1
fi

export PYTHONUNBUFFERED=1
export UV_PROJECT_ENVIRONMENT=.venv
viper_command=(uv run --locked --no-active python -m viper.cli "$@")

if [[ -t 0 && -t 1 && ( ${TERM_PROGRAM:-} == mintty || $(tty) == /dev/pty* ) ]] &&
    command -v winpty >/dev/null 2>&1; then
    exec winpty "${viper_command[@]}"
fi

exec "${viper_command[@]}"
