#!/bin/bash
set -euo pipefail

# Finder can start Terminal with a shorter PATH than an interactive shell.
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"

nexora_root="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$nexora_root/demo"

nexora_port="${NEXORA_PORT:-8765}"
if [[ ! "$nexora_port" =~ ^[0-9]{1,5}$ ]] || (( 10#$nexora_port < 1 || 10#$nexora_port > 65535 )); then
    printf 'NEXORA_PORT 必须是 1 到 65535 之间的端口号。\n' >&2
    exit 1
fi
nexora_port=$((10#$nexora_port))
nexora_url="http://127.0.0.1:$nexora_port/"

nexora_openapi="$(curl --noproxy '*' --silent --fail --max-time 2 "${nexora_url}openapi.json" || true)"
if [[ "$nexora_openapi" == *'"title":"Nexora 本地工作区"'* ]]; then
    printf 'Nexora 已在运行。打开 %s\n' "$nexora_url"
    exit 0
fi
if command -v lsof >/dev/null && lsof -nP -iTCP:"$nexora_port" -sTCP:LISTEN >/dev/null; then
    printf '端口 %s 已被占用。可以设置 NEXORA_PORT 后再启动。\n' "$nexora_port" >&2
    exit 1
fi

for nexora_tool in uv node npm; do
    if ! command -v "$nexora_tool" >/dev/null; then
        printf '当前终端找不到 %s。请先安装或将其加入 PATH。\n' "$nexora_tool" >&2
        exit 1
    fi
done

nexora_lock_stamp="web/node_modules/.nexora-package-lock.json"
if [[ ! -x web/node_modules/.bin/vite ]] || ! cmp -s web/package-lock.json "$nexora_lock_stamp"; then
    printf '正在安装前端依赖…\n'
    npm --prefix web ci --prefer-offline --no-audit --no-fund
    cp web/package-lock.json "$nexora_lock_stamp"
fi

printf '正在构建前端…\n'
npm --prefix web run build

printf '\nNexora 工作区 %s\n启动完成后打开以上地址。按 Ctrl+C 停止服务。\n\n' "$nexora_url"
exec uv run --locked uvicorn nexora_demo.app:app --host 127.0.0.1 --port "$nexora_port" --workers 1 --timeout-graceful-shutdown 5
