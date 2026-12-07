"""Inicialização e coordenação do detector.

Etapa 4 — pipeline completo em modo de observação: captura PCM -> janelas
sobrepostas -> inferência YAMNet. Registra periodicamente o tempo de
inferência e o atraso de processamento; se o atraso crescer além do
limite, descarta o acúmulo em vez de deixar a fila inflar.
"""
from __future__ import annotations

import logging
import os
import queue
import threading
import time

import numpy as np

from .audio import AudioCapture
from .config import load
from .loudness import BackgroundTracker, EventMeter
from .model import INDEX_BARK, INDEX_HOWL, StreamWindowor, YamnetModel

log = logging.getLogger("main")


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    cfg = load()
    seconds = float(os.environ.get("CAPTURE_SECONDS", "15"))

    model = YamnetModel(cfg.model_path, num_threads=cfg.model_num_threads)
    hop_samples = int(cfg.hop_seconds * cfg.sample_rate)
    windowor = StreamWindowor(model.window_samples, hop_samples)
    meter = EventMeter(frame_samples=int(cfg.sample_rate * cfg.frame_ms / 1000),
                       active_margin_db=cfg.active_margin_db)
    fundo = BackgroundTracker(alpha=cfg.background_alpha)

    pcm_queue: "queue.Queue[bytes]" = queue.Queue(maxsize=cfg.queue_max_blocks)
    stop = threading.Event()
    capture = AudioCapture(cfg, pcm_queue, stop)
    capture.start()

    log.info("pipeline ativo por %.0fs: janela=%d (%.3fs), hop=%d (%.3fs)",
             seconds, model.window_samples, model.window_samples / cfg.sample_rate,
             hop_samples, cfg.hop_seconds)

    t0 = time.monotonic()
    windows = 0
    inf_ms: list[float] = []
    bark_max = 0.0
    howl_max = 0.0
    bark_detections = 0
    backlog_resets = 0
    last_report = t0
    block_bytes_samples = cfg.block_bytes // 2

    while time.monotonic() - t0 < seconds:
        # relatório periódico de saúde do pipeline
        now = time.monotonic()
        if now - last_report >= 5.0:
            backlog_s = pcm_queue.qsize() * block_bytes_samples / cfg.sample_rate
            avg_ms = (sum(inf_ms) / len(inf_ms)) if inf_ms else 0.0
            log.info("saúde: janelas=%d inf=%.1fms(méd) backlog=%.1fs "
                     "descartes_prod=%d reconexões=%d",
                     windows, avg_ms, backlog_s,
                     capture.blocks_dropped, capture.reconnects)
            last_report = now

        try:
            block = pcm_queue.get(timeout=1.0)
        except queue.Empty:
            continue

        # controle de atraso crescente: se o acúmulo passar do limite,
        # drena a fila em vez de processar áudio cada vez mais velho
        backlog_s = pcm_queue.qsize() * block_bytes_samples / cfg.sample_rate
        if backlog_s > cfg.max_backlog_seconds:
            drained = 0
            while True:
                try:
                    pcm_queue.get_nowait()
                    drained += 1
                except queue.Empty:
                    break
            backlog_resets += 1
            log.warning("atraso crescente (%.1fs): %d blocos descartados, "
                        "recomeçando do áudio mais recente", backlog_s, drained)

        for w in windowor.feed(block):
            audio = w.astype(np.float32) / 32768.0
            t_start = time.perf_counter()
            scores = model.infer(audio)
            inf_ms.append((time.perf_counter() - t_start) * 1000.0)
            bark = float(scores[INDEX_BARK])
            howl = float(scores[INDEX_HOWL])
            windows += 1
            bark_max = max(bark_max, bark)
            howl_max = max(howl_max, howl)

            m = meter.measure(w, fundo.current())
            candidato = bark >= cfg.obs_bark_threshold
            if candidato:
                bark_detections += 1
                contraste = (m.rms_evento_dbfs - fundo.current()
                             if fundo.current() is not None else float("nan"))
                log.info(
                    "observação: bark=%.2f howl=%.2f rms_evento=%.1fdBFS "
                    "pico=%.1fdBFS rms_fundo=%.1fdBFS contraste=%.1fdB "
                    "clipped=%d",
                    bark, howl, m.rms_evento_dbfs, m.pico_dbfs,
                    fundo.current() if fundo.current() is not None else float("nan"),
                    contraste, m.clipped)
            else:
                fundo.update(m.rms_janela_dbfs)

    stop.set()
    capture.join(timeout=15)

    avg_ms = (sum(inf_ms) / len(inf_ms)) if inf_ms else 0.0
    p95_ms = float(np.percentile(inf_ms, 95)) if inf_ms else 0.0
    log.info("fim: %d janelas em %.0fs | inferência média=%.1fms p95=%.1fms",
             windows, seconds, avg_ms, p95_ms)
    log.info("scores: bark máx=%.2f (%dx >= %.2f) howl máx=%.2f",
             bark_max, bark_detections, cfg.obs_bark_threshold, howl_max)
    log.info("produtor: %d blocos lidos, %d descartados, %d reconexões | "
             "drenagens de atraso: %d",
             capture.blocks_read, capture.blocks_dropped, capture.reconnects,
             backlog_resets)
    log.info("orçamento por hop: %.0fms | folga: %.1fx",
             cfg.hop_seconds * 1000,
             (cfg.hop_seconds * 1000 / avg_ms) if avg_ms else float("inf"))


if __name__ == "__main__":
    main()
