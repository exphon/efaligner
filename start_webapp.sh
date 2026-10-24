#!/usr/bin/env bash
# Run the same validated loopback server as the production service.
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$SCRIPT_DIR/start_production.sh" "$@"
