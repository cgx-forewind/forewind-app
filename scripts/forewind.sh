#!/usr/bin/env sh
# Thin wrapper: ./scripts/forewind.sh <command>   (see scripts/forewind.py for the command list)
exec "${PYTHON:-python3}" "$(dirname "$0")/forewind.py" "$@"
