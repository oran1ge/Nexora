#!/usr/bin/env bash
set -euo pipefail

if [[ $(id -u) -ne 0 ]]; then
    printf '%s\n' 'Run this installer as root on the dedicated demonstration server.' >&2
    exit 1
fi

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
unit=nexora-ict-demo
service_user=nexora-ict
install_root=/opt/nexora-ict-demo
state_root=/var/lib/nexora-ict-demo
release_root="$install_root/release"
runtime_root="$install_root/runtime"
database="$state_root/nexora.sqlite3"

test -s "$repo_root/web/dist/index.html"
if ! command -v curl >/dev/null 2>&1; then
    apt-get update -qq && apt-get install -y -qq curl
fi
python3 -c 'import sys; assert sys.version_info >= (3, 12), "Python 3.12+ is required"'
if ! id "$service_user" >/dev/null 2>&1; then
    useradd --system --user-group --home-dir "$state_root" --shell /usr/sbin/nologin "$service_user"
fi
install -d -m 0755 "$install_root" "$release_root"
install -d -m 0750 -o "$service_user" -g "$service_user" "$state_root" "$runtime_root"
install -d -m 0750 /etc/nexora-ict-demo
install -d -m 0755 "$release_root/web"
cp -R "$repo_root/nexora" "$repo_root/scripts" "$release_root/"
cp -R "$repo_root/web/dist" "$release_root/web/"

uv_bin="$runtime_root/bin/uv"
if [[ ! -x "$uv_bin" ]]; then
    bootstrap="$runtime_root/install-uv.sh"
    curl --proto '=https' --fail --silent --show-error --location --retry 2 \
        https://astral.sh/uv/0.11.17/install.sh -o "$bootstrap"
    chmod 0644 "$bootstrap"
    runuser -u "$service_user" -- env HOME="$state_root" UV_UNMANAGED_INSTALL="$runtime_root/bin" sh "$bootstrap"
    rm -f -- "$bootstrap"
fi
venv="$runtime_root/venv"
if [[ ! -x "$venv/bin/python" ]]; then
    runuser -u "$service_user" -- env --chdir="$state_root" HOME="$state_root" \
        UV_CACHE_DIR="$runtime_root/cache" UV_PYTHON_DOWNLOADS=never \
        "$uv_bin" venv --no-config --python /usr/bin/python3 "$venv"
fi

requirements="$repo_root/deploy/requirements.txt"
test -s "$requirements"
installed=0
for index in \
    https://mirrors.huaweicloud.com/repository/pypi/simple \
    https://mirrors.aliyun.com/pypi/simple \
    https://pypi.tuna.tsinghua.edu.cn/simple
do
    printf 'Installing dependencies from %s\n' "$index"
    if runuser -u "$service_user" -- env --chdir="$state_root" HOME="$state_root" \
        UV_CACHE_DIR="$runtime_root/cache" UV_PYTHON_DOWNLOADS=never \
        "$uv_bin" pip install --no-config --python "$venv/bin/python" \
        --index-url "$index" -r "$requirements"; then
        installed=1
        break
    fi
    printf 'Mirror failed, trying the next one.\n'
done
if [[ "$installed" -ne 1 ]]; then
    printf '%s\n' 'Every configured package mirror failed.' >&2
    exit 1
fi

if [[ ! -s "$database" ]]; then
    runuser -u "$service_user" -- "$runtime_root/venv/bin/python" \
        "$release_root/scripts/seed_workboard_demo.py" --database "$database"
fi

cat >/etc/systemd/system/"$unit".service <<'UNIT'
[Unit]
Description=Nexora ICT cloud demonstration
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=nexora-ict
Group=nexora-ict
WorkingDirectory=/opt/nexora-ict-demo/release
Environment="HOME=/var/lib/nexora-ict-demo"
Environment="NEXORA_DATABASE=/var/lib/nexora-ict-demo/nexora.sqlite3"
EnvironmentFile=-/etc/nexora-ict-demo/nexora.env
ExecStart=/opt/nexora-ict-demo/runtime/venv/bin/uvicorn nexora.app:app --host 0.0.0.0 --port 8765 --workers 1 --timeout-graceful-shutdown 5
Restart=on-failure
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/var/lib/nexora-ict-demo
UMask=0077

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable "$unit"
systemctl restart "$unit"
bash "$repo_root/deploy/verify-ecs-demo.sh"
