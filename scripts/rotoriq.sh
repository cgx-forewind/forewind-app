#!/usr/bin/env sh
# Thin wrapper: ./scripts/rotoriq.sh <command>   (see scripts/rotoriq.py for the command list)
exec "${PYTHON:-python3}" "$(dirname "$0")/rotoriq.py" "$@"
