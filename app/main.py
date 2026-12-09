"""Inicialização e coordenação do detector.

Modo serviço (padrão): roda continuamente até receber SIGTERM/SIGINT.
Para execuções de validação, CAPTURE_SECONDS > 0 limita a duração.
"""
from __future__ import annotations

import logging
import os
import queue
import signal
import threading
import time

import numpy as np

from .audio import AudioCapture
from .config import load
from .events import EventStateMachine, WindowDecision, classificar, decide
from .loudness import BackgroundTracker, EventMeter
from .model import INDEX_BARK, INDEX_HOWL, StreamWindowor, YamnetModel
from .notifiers import Notification, NotificationService, build_notifier

log = logging.getLogger("main")


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    cfg = load()
    seconds = float(os.environ.get("CAPTURE_SECONDS", "0"))  # 0 = contínuo
    health_path = os.environ.get("HEALTH_FILE", "/tmp/detector.health")

    model = YamnetModel(cfg.model_path, num_threads=cfg.model_num_threads)
    hop_samples = int(cfg.hop_seconds * cfg.sample_rate)
    windowor = StreamWindowor(model.window_samples, hop_samples)
    meter = EventMeter(frame_samples=int(cfg.sample_rate * cfg.frame_ms / 1000),
                       active_margin_db=cfg.active_margin_db)
    fundo = BackgroundTracker(alpha=cfg.background_alpha,
                              spike_guard_db=cfg.background_spike_guard_db)
    maquina = EventStateMachine(
        detections_required=cfg.detections_required,
        detection_window=cfg.detection_window,
        event_end_misses=cfg.event_end_misses,
        alert_cooldown_s=cfg.alert_cooldown_s,
    )
    notifier = build_notifier(cfg)
    servico_notif = (NotificationService(
        notifier, queue_max=cfg.notify_queue_max,
        max_attempts=cfg.notify_max_attempts,
        backoff_s=cfg.notify_backoff_s) if notifier else None)
    if servico_notif:
        servico_notif.start()

    pcm_queue: "queue.Queue[bytes]" = queue.Queue(maxsize=cfg.queue_max_blocks)
    stop = threading.Event()

    def _parar(signum, _frame):
        log.info("sinal %d recebido — encerrando", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _parar)
    signal.signal(signal.SIGINT, _parar)

    capture = AudioCapture(cfg, pcm_queue, stop)
    capture.start()

    log.info("pipeline ativo%s: janela=%d (%.3fs), hop=%d (%.3fs)",
             f" por {seconds:.0f}s" if seconds else " em modo contínuo",
             model.window_samples, model.window_samples / cfg.sample_rate,
             hop_samples, cfg.hop_seconds)

    t0 = time.monotonic()
    windows = 0
    inf_ms: list[float] = []
    bark_max = 0.0
    howl_max = 0.0
    candidatos = 0
    backlog_resets = 0
    last_report = t0
    last_health = t0
    block_bytes_samples = cfg.block_bytes // 2
    report_bark_max = 0.0
    report_howl_max = 0.0
    report_rms_max = -120.0

    while not stop.is_set():
        if seconds and time.monotonic() - t0 >= seconds:
            break
        # arquivo de saúde para o healthcheck do Docker
        now0 = time.monotonic()
        if now0 - last_health >= 15.0:
            try:
                with open(health_path, "w") as fh:
                    fh.write(f"{time.time():.0f} janelas={windows} "
                             f"reconexoes={capture.reconnects}")
            except OSError as e:
                log.warning("não foi possível escrever o health file: %s", e)
            last_health = now0
        # relatório periódico de saúde do pipeline
        now = time.monotonic()
        if now - last_report >= 5.0:
            backlog_s = pcm_queue.qsize() * block_bytes_samples / cfg.sample_rate
            avg_ms = (sum(inf_ms) / len(inf_ms)) if inf_ms else 0.0
            log.info("saúde: janelas=%d inf=%.1fms(méd) backlog=%.1fs "
                     "descartes_prod=%d reconexões=%d bark_max=%.2f howl_max=%.2f "
                     "rms_max=%.1fdBFS",
                     windows, avg_ms, backlog_s,
                     capture.blocks_dropped, capture.reconnects,
                     report_bark_max, report_howl_max, report_rms_max)
            report_bark_max = 0.0
            report_howl_max = 0.0
            report_rms_max = -120.0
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
            report_bark_max = max(report_bark_max, bark)
            report_howl_max = max(report_howl_max, howl)

            m = meter.measure(w, fundo.current())
            report_rms_max = max(report_rms_max, m.rms_evento_dbfs)
            fundo_db = fundo.current()
            contraste = (m.rms_evento_dbfs - fundo_db) if fundo_db is not None else None
            candidato = decide(
                bark, howl, m.rms_evento_dbfs, contraste,
                bark_threshold=cfg.bark_threshold,
                howl_threshold=cfg.howl_threshold,
                loudness_threshold_dbfs=cfg.loudness_threshold_dbfs,
                snr_threshold_db=cfg.snr_threshold_db,
            )
            tipo = classificar(
                bark, howl,
                bark_threshold=cfg.bark_threshold,
                howl_threshold=cfg.howl_threshold,
            ) if candidato else None
            if candidato:
                candidatos += 1
                log.info(
                    "observação: bark=%.2f howl=%.2f rms_evento=%.1fdBFS "
                    "pico=%.1fdBFS rms_fundo=%.1fdBFS contraste=%.1fdB "
                    "clipped=%d",
                    bark, howl, m.rms_evento_dbfs, m.pico_dbfs,
                    fundo_db if fundo_db is not None else float("nan"),
                    contraste if contraste is not None else float("nan"),
                    m.clipped)
            # o fundo congela durante um evento ativo (plano: fundo é
            # calculado em períodos sem evento)
            if not maquina.in_event:
                fundo.update(m.rms_janela_dbfs)

            evento = maquina.update(WindowDecision(
                candidato=candidato, tipo=tipo, bark=bark, howl=howl,
                rms_evento_dbfs=m.rms_evento_dbfs, pico_dbfs=m.pico_dbfs,
                contraste_db=contraste, clipped=m.clipped))
            if evento is not None:
                if evento.alertado:
                    log.info(
                        "ALERTA: %s confirmado (bark=%.2f howl=%.2f "
                        "rms=%.1fdBFS pico=%.1fdBFS contraste=%.1fdB clipped=%d)",
                        evento.tipo.replace("_", " "),
                        evento.bark_max, evento.howl_max, evento.rms_evento_max_dbfs,
                        evento.pico_max_dbfs,
                        evento.contraste_max_db if evento.contraste_max_db is not None else float("nan"),
                        evento.clipped_total)
                    if servico_notif is not None:
                        n = Notification(
                            tipo=evento.tipo,
                            quando=time.strftime("%Y-%m-%dT%H:%M:%S"),
                            bark=evento.bark_max, howl=evento.howl_max,
                            rms_evento_dbfs=evento.rms_evento_max_dbfs,
                            pico_dbfs=evento.pico_max_dbfs,
                            contraste_db=evento.contraste_max_db,
                            clipped=evento.clipped_total)
                        if not servico_notif.enqueue(n):
                            log.warning("fila de notificações cheia — alerta perdido")
                else:
                    log.info("evento confirmado (%s), alerta suprimido (cooldown)",
                             evento.tipo)

    stop.set()
    capture.join(timeout=15)
    if servico_notif is not None:
        servico_notif.stop()
        servico_notif.join(timeout=20)

    avg_ms = (sum(inf_ms) / len(inf_ms)) if inf_ms else 0.0
    p95_ms = float(np.percentile(inf_ms, 95)) if inf_ms else 0.0
    log.info("fim: %d janelas em %.0fs | inferência média=%.1fms p95=%.1fms",
             windows, seconds, avg_ms, p95_ms)
    log.info("scores: bark máx=%.2f howl máx=%.2f (%d candidatos)",
             bark_max, howl_max, candidatos)
    log.info("eventos: abertos=%d alertas=%d suprimidos=%d",
             maquina.events_opened, maquina.alerts, maquina.alerts_suppressed)
    if servico_notif is not None:
        log.info("notificações: enviadas=%d falhas=%d descartadas=%d "
                 "fila_cheia=%d agrupadas=%d",
                 servico_notif.sent, servico_notif.failed,
                 servico_notif.dropped, servico_notif.discarded_queue_full,
                 servico_notif.agrupadas_total)
    log.info("produtor: %d blocos lidos, %d descartados, %d reconexões | "
             "drenagens de atraso: %d",
             capture.blocks_read, capture.blocks_dropped, capture.reconnects,
             backlog_resets)
    log.info("orçamento por hop: %.0fms | folga: %.1fx",
             cfg.hop_seconds * 1000,
             (cfg.hop_seconds * 1000 / avg_ms) if avg_ms else float("inf"))


if __name__ == "__main__":
    main()
