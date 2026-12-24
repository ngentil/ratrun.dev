#!/bin/sh
# Ratrun installer.
#
#   Scheduler (any x86-64 Linux box):
#     sudo ./install.sh server
#
#   Worker (OpenStick; get the token from `ratrun worker add <name>` first):
#     sudo ./install.sh worker http://<server-tailscale-ip>:8700 rrw_xxxxx [slots]
set -e
cd "$(dirname "$0")"
ROLE=$1
mkdir -p /etc/ratrun /opt/ratrun

case "$ROLE" in
server)
    command -v python3 >/dev/null || { echo "Ratrun needs python3"; exit 1; }
    command -v systemctl >/dev/null || { echo "Ratrun needs a Linux with systemd"; exit 1; }
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo "Ratrun needs Python 3.9 or newer"; exit 1; }
    id ratrun >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin ratrun
    if [ ! -x /opt/ratrun/venv/bin/pip ]; then
        python3 -m venv --clear /opt/ratrun/venv >/dev/null 2>&1 || {
            command -v apt-get >/dev/null || { echo "Install Python's venv module, then run this again"; exit 1; }
            apt-get update -qq && apt-get install -y -qq python3-venv >/dev/null
            python3 -m venv --clear /opt/ratrun/venv
        }
    fi
    /opt/ratrun/venv/bin/pip install -q --disable-pip-version-check -r server/requirements.txt
    rm -rf /opt/ratrun/server.new && cp -r server /opt/ratrun/server.new
    rm -rf /opt/ratrun/server && mv /opt/ratrun/server.new /opt/ratrun/server
    chmod -R a+rX /opt/ratrun/server /opt/ratrun/venv && chmod a+rx /opt/ratrun
    install -m 755 cli/ratrun.py /usr/local/bin/ratrun
    if [ ! -f /etc/ratrun/server.env ]; then
        ADMIN=$(head -c 32 /dev/urandom | base64 | tr -d '/+=\n')
        (umask 077; printf 'RATRUN_ADMIN_TOKEN=%s\nRATRUN_DB=/var/lib/ratrun/ratrun.db\n' "$ADMIN" > /etc/ratrun/server.env)
    fi
    mkdir -p /var/lib/ratrun && chown -R ratrun: /var/lib/ratrun && chmod 700 /var/lib/ratrun
    cp systemd/ratrun-server.service /etc/systemd/system/
    systemctl daemon-reload && systemctl enable -q ratrun-server && systemctl restart ratrun-server
    n=0
    until python3 -c 'import urllib.request as u; u.urlopen("http://127.0.0.1:8700/hello", timeout=2)' 2>/dev/null; do
        n=$((n + 1))
        [ $n -lt 40 ] || { echo "Ratrun didn't start. See why with: journalctl -u ratrun-server -n 50"; exit 1; }
        sleep 1
    done
    IP=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')
    echo
    echo "Ratrun is running, and starts by itself when this machine does."
    echo
    echo "On your phone, on the same Wi-Fi, open the Ratrun app and enter this code."
    echo
    echo "  Address: http://${IP:-this-machine}:8700"
    echo "  $(env -u RATRUN_SERVER -u RATRUN_ADMIN_TOKEN /usr/local/bin/ratrun pair)"
    echo
    echo "Need another code later? Run: sudo ratrun pair"
    if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
        echo "This machine has a firewall on. If your phone can't connect, run: sudo ufw allow 8700/tcp"
    fi
    ;;
worker)
    SERVER=$2; TOKEN=$3; SLOTS=${4:-1}
    [ -n "$SERVER" ] && [ -n "$TOKEN" ] || { echo "usage: $0 worker <server-url> <worker-token> [slots]"; exit 1; }
    install -m 755 worker/worker.py /opt/ratrun/worker.py
    printf 'RATRUN_SERVER=%s\nRATRUN_WORKER_TOKEN=%s\nRATRUN_SLOTS=%s\nRATRUN_WORKDIR=/var/tmp/ratrun\n' \
        "$SERVER" "$TOKEN" "$SLOTS" > /etc/ratrun/worker.env
    chmod 600 /etc/ratrun/worker.env
    cp systemd/ratrun-worker.service /etc/systemd/system/
    systemctl daemon-reload && systemctl enable --now ratrun-worker
    echo "Worker up. Logs: journalctl -u ratrun-worker -f"
    ;;
*)
    echo "usage: $0 server | worker <server-url> <worker-token> [slots]"; exit 1 ;;
esac
