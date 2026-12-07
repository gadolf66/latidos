#!/bin/bash
# Executa a validação do YAMNet dentro do container.
# Uso: bash tests/rodar_validacao.sh   (a partir da raiz do repositório)
set -e
cd "$(dirname "$0")/.."
exec docker run --rm \
  -v "$PWD/models:/app/models:ro" \
  -v "$PWD/samples:/app/samples:ro" \
  -v "$PWD/tests:/app/tests:ro" \
  latidos-detector:etapa2 python tests/run_yamnet.py
