#!/usr/bin/env bash
# WRC SHIRONO broker - start script for Linux.
# First run: creates a Python environment, installs packages, and creates .env from .env.example.
set -euo pipefail
cd "$(dirname "$0")"

command -v python3 >/dev/null || { echo "Python 3.10 or newer is required (sudo apt install python3 python3-venv)"; exit 1; }

if [ ! -d .venv ]; then
  echo "Creating Python environment..."
  python3 -m venv .venv
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet -r requirements.txt
fi

if [ ! -f .env ]; then
  cp .env.example .env
  key="$(.venv/bin/python -m shirono_broker.keygen)"
  sed -i "s|^SHIRONO_SECRET_KEY=.*|SHIRONO_SECRET_KEY=${key}|" .env
  echo "Created .env with a new secret key. Fill in the sign-in (SSO) settings in .env, then run this script again."
  exit 0
fi

# Load .env as plain KEY=VALUE lines (no shell expansion, so values like <tenant-id> are safe)
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in ''|\#*) continue ;; esac
  key="${line%%=*}"; value="${line#*=}"
  if [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then export "$key=$value"; fi
done < .env
PORT="${SHIRONO_PORT:-8080}"
ARGS=(shirono_broker.main:app --host 0.0.0.0 --port "${PORT}" --proxy-headers)
# HTTPS directly from the broker: set both paths in .env (PEM files)
if [ -n "${SHIRONO_SSL_CERTFILE:-}" ] && [ -n "${SHIRONO_SSL_KEYFILE:-}" ]; then
  for f in "$SHIRONO_SSL_CERTFILE" "$SHIRONO_SSL_KEYFILE"; do
    [ -f "$f" ] || { echo "Certificate file not found: $f"; exit 1; }
  done
  ARGS+=(--ssl-certfile "$SHIRONO_SSL_CERTFILE" --ssl-keyfile "$SHIRONO_SSL_KEYFILE")
  echo "WRC SHIRONO broker starting on https://0.0.0.0:${PORT} ..."
else
  echo "WRC SHIRONO broker starting on http://0.0.0.0:${PORT} (no HTTPS certificate set) ..."
fi
exec .venv/bin/uvicorn "${ARGS[@]}"
