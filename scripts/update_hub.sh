#!/usr/bin/env bash
# Refresh site/data. HUB_MODE is local, remote or auto.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
python3 scripts/aggregate.py --mode "${HUB_MODE:-auto}"
