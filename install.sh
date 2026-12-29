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
serve_state() {
    sudo tailscale serve status --json | python3 -c '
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
' "$dns" "$target"
}
route=$(serve_state)

# A failed or incomplete answer must never pass for a stopped or absent service.
query() {
    local out line
    load='' active='' file_state=''
    out=$(systemctl show -p LoadState -p ActiveState -p UnitFileState "$unit") || return 1
    while IFS= read -r line; do
        case $line in
            LoadState=*) load=${line#*=} ;;
            ActiveState=*) active=${line#*=} ;;
            UnitFileState=*) file_state=${line#*=} ;;
        esac
    done <<<"$out"
    [[ -n $load && -n $active ]]
}
stopped() { query && [[ $active == inactive || $active == failed ]]; }

query || { echo "Cannot read the state of $unit. Nothing was changed." >&2; exit 1; }
code=0
enabled=$(systemctl is-enabled "$unit" 2>/dev/null) || code=$?
case "$active/$load" in
    active/loaded) was_active=yes ;;
    inactive/loaded|failed/loaded|inactive/not-found|failed/not-found) was_active=no ;;
    *) echo "Unsupported state of $unit: $active, $load. Nothing was changed." >&2; exit 1 ;;
esac
case "$load/$file_state/$enabled/$code" in
    not-found//not-found/4|loaded/disabled/disabled/1) was_enabled=no ;;
    loaded/enabled/enabled/0) was_enabled=yes ;;
    *) echo "Unsupported enablement of $unit: ${enabled:-unknown}. Nothing was changed." >&2; exit 1 ;;
esac

unit_file=/etc/systemd/system/$unit
link=
for path in "$app" "$unit_file" "$models"; do
    if [[ -L $path ]]; then link=$path; fi
done
if [[ -z $link && -e $app ]]; then link=$(sudo find "$app" -type l -print -quit); fi
[[ -z $link ]] || { echo "Refusing to replace or follow symbolic link: $link" >&2; exit 1; }

if [[ $was_active == no ]]; then
    python3 -c 'import socket
with socket.socket() as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 28443))'
fi
(umask 077; mkdir -p "$models")

backup=
saved=()
halted=no
replaced=no
new_route=no
new_enablement=no
ready=no
finish() {
    local status=$? now path restored=yes files=yes
    trap '' INT TERM HUP
    set +e
    if [[ $ready == no ]]; then
        echo 'Installation failed. Restoring the previous state.' >&2
        if [[ $new_route == yes ]]; then
            # The port was free just before this run, so only an exact match is ours to remove.
            now=$(serve_state) || now=
            if [[ $now == keep ]]; then
                sudo tailscale serve --https=28443 off
                now=$(serve_state) || now=
            fi
            [[ $now == add ]] || restored=no
        fi
        if [[ $new_enablement == yes ]]; then
            sudo systemctl disable --quiet "$unit" || restored=no
        fi
        if [[ $replaced == yes ]]; then
            sudo systemctl stop "$unit"
            if stopped; then
                for path in "$app" "$unit_file"; do sudo rm -rf -- "$path" || files=no; done
                for path in "${saved[@]}"; do sudo mv -T -- "$backup$path" "$path" || files=no; done
                sudo systemctl daemon-reload || files=no
            else
                echo "Cannot confirm that $unit stopped. It may still be running, so its files were not replaced." >&2
                files=no
            fi
        fi
        if [[ $files == no ]]; then
            restored=no
        elif [[ $halted == yes ]]; then
            sudo systemctl start "$unit"
            query && [[ $active == active ]] || restored=no
        fi
        if [[ $restored == no ]]; then
            echo "Rollback incomplete. Check $unit and Tailscale port 28443." >&2
            if [[ -n $backup ]]; then echo "Previous files not yet restored are in $backup" >&2; fi
            exit "$status"
        fi
        echo 'Previous state restored.' >&2
    fi
    if [[ -n $backup ]]; then
        sudo rm -rf -- "$backup" || echo "Could not remove the backup in $backup" >&2
    fi
    exit "$status"
}
trap finish EXIT
trap 'exit 130' INT TERM HUP

# Root-only copy with the original permissions, kept until the new version is verified.
backup=$(sudo mktemp -d /opt/.models-cloud-lab.XXXXXXXX)
for path in "$app" "$unit_file"; do
    if [[ -e $path ]]; then
        sudo cp -a --parents -- "$path" "$backup"
        saved+=("$path")
    fi
done
if [[ $was_active == yes ]]; then
    halted=yes
    sudo systemctl stop "$unit"
    stopped || { echo "Cannot confirm that $unit stopped." >&2; exit 1; }
fi
replaced=yes
sudo install -d -m 0755 "$app/static"
sudo install -m 0644 dashboard.py inventory.py "$app/"
sudo install -m 0644 static/index.html static/app.js static/style.css "$app/static/"
sudo tee "$unit_file" >/dev/null <<UNIT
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
sudo systemctl restart "$unit"
if ! response=$(curl --noproxy '*' -fs --retry 5 --retry-connrefused --retry-delay 1 \
    --max-time 5 "$target/api/models"); then
    echo "Inventory unavailable. Check journalctl -u $unit." >&2
    exit 1
fi
# Require the timestamp format of dashboard.py and the model fields the page needs.
python3 -c '
import json, sys
from datetime import datetime

def usable(model):
    return (isinstance(model["name"], str) and isinstance(model["format"], str) and
            isinstance(model["size"], int) and isinstance(model["files"], list) and
            bool(model["files"]))

try:
    data = json.load(sys.stdin)
    models, stamp = data["models"], data["scanned_at"]
    time = datetime.fromisoformat(stamp)
    valid = (isinstance(models, list) and all(map(usable, models)) and
             time.tzinfo is not None and time.isoformat(timespec="seconds") == stamp)
except (KeyError, RecursionError, TypeError, ValueError):
    valid = False
if not valid:
    sys.exit("Unexpected inventory response.")
print(len(models), "model variants")' <<<"$response"
query && [[ $active == active ]] || { echo "$unit is not running." >&2; exit 1; }

# Another process may have claimed or changed the port since the first check.
current=$(serve_state)
[[ $current == "$route" ]] || { echo 'Tailscale port 28443 changed during installation.' >&2; exit 1; }
if [[ $route == add ]]; then
    new_route=yes
    sudo tailscale serve --bg --https=28443 "$target"
    current=$(serve_state)
    [[ $current == keep ]] || { echo 'Tailscale did not publish port 28443.' >&2; exit 1; }
fi
if [[ $was_enabled == no ]]; then
    new_enablement=yes
    sudo systemctl enable "$unit"
fi
ready=yes
printf 'Model library: https://%s:28443/\n' "$dns"
