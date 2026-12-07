"""Inicialização e coordenação do detector.

Etapa 3 — modo de validação: captura por CAPTURE_SECONDS segundos e
imprime estatísticas (blocos consumidos, descartes, reconexões).
"""
from __future__ import annotations

import logging
import os
import queue
import threading
import time

from .audio import AudioCapture
from .config import load

log = logging.getLogger("main")


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    cfg = load()
    seconds = float(os.environ.get("CAPTURE_SECONDS", "15"))

    pcm_queue: "queue.Queue[bytes]" = queue.Queue(maxsize=cfg.queue_max_blocks)
    stop = threading.Event()
    capture = AudioCapture(cfg, pcm_queue, stop)
    capture.start()

    log.info("capturando por %.0fs a partir de %s", seconds, cfg.masked_url)
    t0 = time.monotonic()
    consumed = 0
    bytes_total = 0
    while time.monotonic() - t0 < seconds:
        try:
            block = pcm_queue.get(timeout=1.0)
        except queue.Empty:
            continue
        consumed += 1
        bytes_total += len(block)

    stop.set()
    capture.join(timeout=15)

    expected_bytes = seconds * cfg.sample_rate * 2
    ratio = bytes_total / expected_bytes if expected_bytes else 0.0
    log.info("fim: %d blocos consumidos (%d bytes), %.1f%% do áudio esperado",
             consumed, bytes_total, ratio * 100)
    log.info("produtor: %d blocos lidos, %d descartados, %d reconexões",
             capture.blocks_read, capture.blocks_dropped, capture.reconnects)
    if ratio < 0.9:
        log.warning("captura abaixo de 90% do esperado — verificar rede/câmera")


if __name__ == "__main__":
    main()
