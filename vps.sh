#!/usr/bin/env bash
set -eu
umask 077
cd -P -- "$(dirname -- "$0")"
exec python3 -I -B ./vps.py "$@"
