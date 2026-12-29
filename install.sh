#!/bin/bash
set -euo pipefail
cd -- "$(dirname -- "$0")"

unit=models-cloud-lab.service
app=/opt/models-cloud-lab
target=http://127.0.0.1:28443
models="$HOME/.local/share/basalt-cloud-lab/models"
user=$(id -un)
[[ $EUID != 0 && $HOME == "/home/$user" ]] || { echo 'Run as the regular lab user.' >&2; exit 1; }
sudo -n true 2>/dev/null || sudo -v
dns=$(tailscale status --json | python3 -c '
import json, sys
status = json.load(sys.stdin)
host = status["Self"]["DNSName"].rstrip(".")
if status.get("BackendState") != "Running" or host not in (status.get("CertDomains") or []):
    sys.exit("Connect Tailscale and enable tailnet HTTPS first.")
print(host)')

# Only accept the existing rule when this port is already ours and private.
route=$(sudo tailscale serve status --json | python3 -c '
import json, sys
config = json.load(sys.stdin) or {}
host = sys.argv[1] + ":28443"
for entry in [config, *(config.get("Foreground") or {}).values()]:
    tcp = (entry.get("TCP") or {}).get("28443")
    web = (entry.get("Web") or {}).get(host)
    if (entry.get("AllowFunnel") or {}).get(host):
        sys.exit("Funnel is enabled on 28443. Refusing to publish.")
    if tcp is None and web is None:
        continue
    if (entry is not config or tcp != {"HTTPS": True} or
            (web or {}).get("Handlers") != {"/": {"Proxy": sys.argv[2]}}):
        sys.exit("Tailscale port 28443 is already in use.")
print("keep" if "28443" in (config.get("TCP") or {}) else "add")
' "$dns" "$target")

if ! systemctl is-active --quiet "$unit"; then
    python3 -c 'import socket
with socket.socket() as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 28443))'
fi
(umask 077; mkdir -p "$models")
sudo install -d -m 0755 "$app/static"
sudo install -m 0644 dashboard.py inventory.py "$app/"
sudo install -m 0644 static/index.html static/app.js static/style.css "$app/static/"
sudo tee "/etc/systemd/system/$unit" >/dev/null <<UNIT
[Unit]
Description=Read-only model library
After=local-fs.target

[Service]
User=$user
ExecStart=/usr/bin/python3 -Bs $app/dashboard.py
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=tmpfs
BindReadOnlyPaths=$models
RestrictAddressFamilies=AF_INET AF_UNIX

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable "$unit"
sudo systemctl restart "$unit"
if ! response=$(curl --noproxy '*' -fs --retry 5 --retry-connrefused --retry-delay 1 \
    --max-time 5 "$target/api/models"); then
    echo "Inventory unavailable. Check journalctl -u $unit." >&2
    exit 1
fi
python3 -c '
import json, sys
data = json.load(sys.stdin)
print(len(data["models"]), "model variants")' <<<"$response"
if [[ $route == add ]]; then
    sudo tailscale serve --bg --https=28443 "$target"
fi
printf 'Model library: https://%s:28443/\n' "$dns"
