#!/bin/bash
# Captura ao vivo da câmera por CAPTURE_SECONDS segundos (padrão 20), com
# credenciais lidas de ~/.config/latidos/camera.env (fora do repositório).
# Uso: bash tests/rodar_captura_real.sh
set -euo pipefail
cd "$(dirname "$0")/.."
source ~/.config/latidos/camera.env
export RTSP_URL="rtsp://${RTSP_USER}:${RTSP_PASSWORD}@192.168.1.20:554/stream2"
export CAPTURE_SECONDS="${CAPTURE_SECONDS:-20}"
exec docker run --rm \
  -e RTSP_URL -e CAPTURE_SECONDS -e LOG_LEVEL \
  -v "$PWD/app:/app/app:ro" \
  -v "$PWD/models:/app/models:ro" \
  ${IMAGE:-latidos-detector:etapa3} python -m app.main
