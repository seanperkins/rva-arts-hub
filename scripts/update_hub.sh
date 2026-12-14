#!/usr/bin/env bash
# Refresh site/data. HUB_MODE is local, remote or auto; --check also runs the tests.
set -euo pipefail

check=false
for arg in "$@"; do
  case "$arg" in
    --check) check=true ;;
    *) echo "usage: $0 [--check]" >&2; exit 2 ;;
  esac
done

cd "$(dirname "${BASH_SOURCE[0]}")/.."
python3 scripts/aggregate.py --mode "${HUB_MODE:-auto}"
if "$check"; then
  python3 -m unittest discover -s tests -v
fi
