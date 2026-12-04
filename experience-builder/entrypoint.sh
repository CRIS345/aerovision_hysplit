#!/bin/bash
set -e

echo "=== Iniciando ArcGIS Experience Builder v1.21 en Docker ==="

cd /app

if [ ! -f "/app/server/package.json" ]; then
  echo "ERROR: /app/server/package.json no existe."
  sleep 5
  exit 1
fi

# Instalar dependencias de server con pnpm ci
if [ ! -f "/app/server/node_modules/.installed" ]; then
  echo "Instalando dependencias de server con pnpm ci..."
  cd /app/server
  rm -rf node_modules/* 2>/dev/null || true
  pnpm ci
  touch node_modules/.installed
fi

# Instalar dependencias de client con pnpm ci
if [ ! -f "/app/client/node_modules/.installed" ]; then
  echo "Instalando dependencias de client con pnpm ci..."
  cd /app/client
  rm -rf node_modules/* 2>/dev/null || true
  pnpm ci
  touch node_modules/.installed
fi

echo "=== Arrancando Server (3001) y Client (3000) ==="
cd /app
exec concurrently \
  --names "SERVER,CLIENT" \
  --prefix-colors "blue,green" \
  "cd /app/server && pnpm start" \
  "cd /app/client && pnpm start"
