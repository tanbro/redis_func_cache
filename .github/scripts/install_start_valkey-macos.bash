#!/usr/bin/env bash
set -euo pipefail

# Installs valkey via Homebrew and starts a daemonized valkey-server on port
# 6390 — port 6379 belongs to redis in the same job (see
# install_start_redis-macos.bash). The suite's valkey backend run binds this
# port via FUNC_CACHE_TEST_BACKEND=valkey + VALKEY_URL.

echo "Installing valkey via Homebrew"
if ! command -v brew >/dev/null 2>&1; then
    echo "Homebrew not found in PATH; cannot install valkey." >&2
    exit 2
fi

if ! brew list valkey >/dev/null 2>&1; then
    brew update || true
    # valkey and redis install conflicting redis-* binaries; unlink redis first.
    # The redis *service* keeps running off its own keg path.
    brew unlink redis || true
    brew install valkey
else
    echo "valkey already installed via Homebrew"
fi

VALKEY_LOG="$(brew --prefix)/var/log/valkey-6390.log"
valkey-server --port 6390 --daemonize yes --logfile "${VALKEY_LOG}"

echo "Waiting for valkey:6390 to become available (up to ~30s)"
UP=false
for i in {1..30}; do
    sleep 1
    echo "check attempt $i"
    if valkey-cli -p 6390 ping >/dev/null 2>&1; then
        echo "valkey:6390 is up"
        UP=true
        break
    fi
done

if [ "$UP" != true ]; then
    echo "=== valkey:6390 did not become reachable within timeout ===" >&2
    if [ -f "$VALKEY_LOG" ]; then
        echo "--- valkey log (tail) ---"
        tail -n 200 "$VALKEY_LOG" || true
    else
        echo "valkey log not found at $VALKEY_LOG"
    fi
    exit 1
fi
