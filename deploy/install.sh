#!/usr/bin/env bash
# Install the prepared deployment on this server. Run with sudo.
set -euo pipefail
cd /var/www/html/efaligner
if [[ $EUID -ne 0 ]]; then
    echo 'Run: sudo bash /var/www/html/efaligner/deploy/install.sh' >&2
    exit 1
fi
for command in nginx certbot systemctl curl sox; do
    command -v "$command" >/dev/null
done
test -x .venv/bin/gunicorn
test -f .env
test -x /home/tyoon/htk_install/bin/HCopy
test -x /home/tyoon/htk_install/bin/HVite
nginx -t

backup_dir=$(mktemp -d /var/backups/efaligner.XXXXXXXX)
site=/etc/nginx/sites-available/efaligner
enabled=/etc/nginx/sites-enabled/efaligner
default_site=$(readlink -f /etc/nginx/sites-enabled/default)
echo "Configuration backup: $backup_dir"
if [[ -e $site ]]; then cp -a "$site" "$backup_dir/efaligner"; fi
if [[ -e /etc/systemd/system/efaligner.service ]]; then
    cp -a /etc/systemd/system/efaligner.service "$backup_dir/"
fi

# The parent site's document root contains this repository and user data.
# Block direct file downloads before enabling the application subdomain.
cp -a "$default_site" "$backup_dir/default"
python3 - "$default_site" <<'PY'
import pathlib
import sys
path = pathlib.Path(sys.argv[1])
text = path.read_text()
marker = '    # EFaligner: serve only through the application subdomain.'
if marker not in text:
    anchor = '    root /var/www/html;'
    if text.count(anchor) != 1:
        raise SystemExit('Parent Nginx configuration changed; review its document root before installing.')
    text = text.replace(anchor, marker + '\n'
        '    location = /efaligner { return 404; }\n'
        '    location ^~ /efaligner/ { return 404; }\n\n' + anchor)
    path.write_text(text)
PY
if ! nginx -t; then
    cp -a "$backup_dir/default" "$default_site"
    exit 1
fi
systemctl reload nginx

install -m 0644 deploy/efaligner.service /etc/systemd/system/efaligner.service
# Stop only this application's manually started daemon before binding its port.
python3 - <<'STOP'
from pathlib import Path
import os, signal, time
p=Path('webapp/server.pid')
if p.exists():
    raw=p.read_text().strip()
    if not raw.isdecimal() or int(raw)<=1:
        raise SystemExit('Invalid webapp/server.pid; inspect it before installing.')
    pid=int(raw); proc=Path(f'/proc/{pid}')
    if proc.exists():
        cmd=(proc/'cmdline').read_bytes()
        if b'webapp.app:app' not in cmd or (proc/'cwd').resolve()!=Path.cwd():
            raise SystemExit('PID belongs to a different process; refusing to stop it.')
        os.kill(pid,signal.SIGTERM)
        for _ in range(310):
            try:
                if (proc/'stat').read_text().split(') ',1)[1].split()[0]=='Z': break
            except FileNotFoundError:
                break
            time.sleep(1)
        else:
            raise SystemExit('Existing server did not stop; please inspect it.')
STOP
systemctl daemon-reload
systemctl enable efaligner.service
systemctl restart efaligner.service
curl --retry 15 --retry-delay 1 --retry-connrefused --fail --silent --show-error \
    --max-time 10 http://127.0.0.1:5021/login -o /dev/null

install -d -m 0755 /var/lib/letsencrypt
if [[ ! -f /etc/letsencrypt/live/efaligner.tyoon.net/fullchain.pem ]]; then
    install -m 0644 deploy/nginx-bootstrap.conf "$site"
    ln -sfn "$site" "$enabled"
    nginx -t
    systemctl reload nginx
fi
# Reuse the existing Let's Encrypt account on this server.
certbot certonly --webroot -w /var/lib/letsencrypt \
    --cert-name efaligner.tyoon.net -d efaligner.tyoon.net \
    --non-interactive --agree-tos --keep-until-expiring
install -d -m 0755 /etc/letsencrypt/renewal-hooks/deploy
install -m 0755 deploy/renew-hook.sh /etc/letsencrypt/renewal-hooks/deploy/efaligner-nginx
install -m 0644 deploy/nginx.conf "$site"
ln -sfn "$site" "$enabled"
nginx -t
systemctl reload nginx
systemctl enable --now certbot.timer
curl --fail --silent --show-error --max-time 20 https://efaligner.tyoon.net/login -o /dev/null
echo 'Ready: https://efaligner.tyoon.net'
