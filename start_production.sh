#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
if [[ -f .env ]]; then
    set -a
    source .env
    set +a
fi
if [[ ! -x .venv/bin/gunicorn ]]; then
    echo 'Install dependencies in .venv first; see deploy/README.md.' >&2
    exit 1
fi
export PATH="$SCRIPT_DIR/.venv/bin:/home/tyoon/htk_install/bin:/usr/local/bin:/usr/bin:/bin:/home/tyoon/miniconda3/envs/espnet/bin"
# Single worker: the aligner shares its temporary directory and local dictionary.
exec .venv/bin/gunicorn --bind "127.0.0.1:${PORT:-5021}" --workers 1 \
    --timeout 300 --access-logfile - --error-logfile - "$@" webapp.app:app
