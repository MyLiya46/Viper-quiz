#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$project_dir"

if [[ ! -f .env ]]; then
    printf '%s\n' "未找到 .env，请先复制 .env.example 并填写配置。" >&2
    exit 1
fi

if ! command -v uv >/dev/null 2>&1; then
    printf '%s\n' "未找到 uv，请先安装 uv。" >&2
    exit 1
fi

export PYTHONUNBUFFERED=1
printf '%s\n' "Viper 微信模式正在启动，请稍候..."
exec uv run viper start "$@"
