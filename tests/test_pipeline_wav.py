"""Validação de ponta a ponta com o WAV rotulado: o caminho completo de
produção (janelamento -> YAMNet -> medição -> decisão -> máquina de
estados) deve alertar nos latidos do cão do usuário e não nos demais sons."""
from __future__ import annotations

import os
import unittest
import wave

from app.config import Config
from app.events import EventStateMachine, WindowDecision, classificar, decide
from app.loudness import BackgroundTracker, EventMeter
from app.model import INDEX_BARK, INDEX_HOWL, StreamWindowor, YamnetModel

WAV = "samples/latido_simulado_20261207_172342.wav"


@unittest.skipUnless(os.path.exists(WAV), "amostra rotulada não presente")
class TestPipelineReal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = YamnetModel("models/yamnet.tflite", num_threads=1)

    def test_cao_alerta_vizinhanca_nao(self):
        cfg = Config(rtsp_url="rtsp://placeholder")
        with wave.open(WAV, "rb") as w:
            pcm = w.readframes(w.getnframes())

        windowor = StreamWindowor(self.model.window_samples,
                                  int(cfg.hop_seconds * 16000))
        meter = EventMeter(frame_samples=int(16000 * cfg.frame_ms / 1000),
                           active_margin_db=cfg.active_margin_db)
        fundo = BackgroundTracker(alpha=cfg.background_alpha,
                                  spike_guard_db=cfg.background_spike_guard_db)
        maquina = EventStateMachine(detections_required=cfg.detections_required,
                                    detection_window=cfg.detection_window,
                                    event_end_misses=cfg.event_end_misses,
                                    alert_cooldown_s=cfg.alert_cooldown_s)

        alertas, suprimidos = 0, 0
        for i in range(0, len(pcm), 4096):
            for w in windowor.feed(pcm[i:i + 4096]):
                scores = self.model.infer(w.astype("float32") / 32768.0)
                m = meter.measure(w, fundo.current())
                fundo_db = fundo.current()
                contraste = (m.rms_evento_dbfs - fundo_db) if fundo_db is not None else None
                candidato = decide(
                    float(scores[INDEX_BARK]), float(scores[INDEX_HOWL]),
                    m.rms_evento_dbfs, contraste,
                    bark_threshold=cfg.bark_threshold,
                    howl_threshold=cfg.howl_threshold,
                    loudness_threshold_dbfs=cfg.loudness_threshold_dbfs,
                    snr_threshold_db=cfg.snr_threshold_db,
                )
                tipo = classificar(
                    float(scores[INDEX_BARK]), float(scores[INDEX_HOWL]),
                    bark_threshold=cfg.bark_threshold,
                    howl_threshold=cfg.howl_threshold,
                ) if candidato else None
                if not maquina.in_event:
                    fundo.update(m.rms_janela_dbfs)
                ev = maquina.update(WindowDecision(
                    candidato=candidato, tipo=tipo,
                    bark=float(scores[INDEX_BARK]), howl=float(scores[INDEX_HOWL]),
                    rms_evento_dbfs=m.rms_evento_dbfs, pico_dbfs=m.pico_dbfs,
                    contraste_db=contraste, clipped=m.clipped))
                if ev is not None:
                    if ev.alertado:
                        alertas += 1
                    else:
                        suprimidos += 1

        # o cão do usuário dispara ao menos um alerta; nenhum outro som do
        # arquivo (humano simulando, móveis, vizinhos) gera evento;
        # cooldown garante: alertas + suprimidos == eventos abertos
        self.assertGreaterEqual(maquina.events_opened, 1)
        self.assertEqual(alertas, 1)
        self.assertEqual(alertas + suprimidos, maquina.events_opened)


if __name__ == "__main__":
    unittest.main()
