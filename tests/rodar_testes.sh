#!/bin/bash
# Executa os testes unitários dentro do container.
# Uso: bash tests/rodar_testes.sh   (a partir da raiz do repositório)
set -e
cd "$(dirname "$0")/.."
exec docker run --rm \
  -v "$PWD/app:/app/app:ro" \
  -v "$PWD/tests:/app/tests:ro" \
  -v "$PWD/models:/app/models:ro" \
  -v "$PWD/samples:/app/samples:ro" \
  ${IMAGE:-latidos-detector:etapa3} python -m unittest discover -s tests -p 'test_*.py' -v
