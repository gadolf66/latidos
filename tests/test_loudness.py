"""Testes de intensidade: RMS/pico, medidor por quadros, fundo móvel,
e validação contra os WAVs rotulados da Etapa 1."""
from __future__ import annotations

import csv
import math
import os
import unittest
import wave

import numpy as np

from app.loudness import (SILENCE_DB, BackgroundTracker, EventMeter,
                          peak_dbfs, rms_dbfs)

SAMPLES_DIR = "samples"
ROTULOS = os.path.join(SAMPLES_DIR, "rotulos_20261207_172342.csv")
WAV = os.path.join(SAMPLES_DIR, "latido_simulado_20261207_172342.wav")


def load_wav(path):
    with wave.open(path, "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


def sine(n, amp, freq=440.0, rate=16000):
    t = np.arange(n) / rate
    return (amp * np.sin(2 * math.pi * freq * t)).astype(np.int16)


class TestBasicMeasures(unittest.TestCase):
    def test_rms_senide_conhecida(self):
        amp = 10000
        s = sine(16000, amp)
        esperado = 20 * math.log10(amp / math.sqrt(2) / 32768.0)
        self.assertAlmostEqual(rms_dbfs(s), esperado, places=1)

    def test_silencio(self):
        s = np.zeros(4800, dtype=np.int16)
        self.assertEqual(rms_dbfs(s), SILENCE_DB)
        self.assertEqual(peak_dbfs(s), SILENCE_DB)

    def test_pico(self):
        s = np.zeros(4800, dtype=np.int16)
        s[100] = -32768
        self.assertAlmostEqual(peak_dbfs(s), 0.0, places=2)
        self.assertEqual(int(np.count_nonzero(np.abs(s.astype(np.int32)) >= 32767)), 1)


class TestEventMeter(unittest.TestCase):
    def setUp(self):
        self.meter = EventMeter(frame_samples=480, active_margin_db=10.0)

    def test_latido_curto_nao_diluido(self):
        # janela com 0,8s de silêncio + 0,175s de latido forte + resto silêncio
        n = 15600
        janela = np.zeros(n, dtype=np.int16)
        burst = sine(2800, 12000)
        janela[6400:6400 + 2800] = burst
        esperado_burst = 20 * math.log10(12000 / math.sqrt(2) / 32768.0)

        m = self.meter.measure(janela, background_db=-62.0)
        self.assertAlmostEqual(m.rms_evento_dbfs, esperado_burst, delta=1.5)
        # RMS da janela inteira seria muito menor (diluição)
        self.assertLess(m.rms_janela_dbfs, m.rms_evento_dbfs - 6.0)
        self.assertGreater(m.quadros_ativos, 0)
        self.assertLess(m.quadros_ativos, m.quadros_total)

    def test_sem_background_usa_percentil(self):
        janela = sine(15600, 8000)
        m = self.meter.measure(janela, background_db=None)
        esperado = 20 * math.log10(8000 / math.sqrt(2) / 32768.0)
        self.assertAlmostEqual(m.rms_evento_dbfs, esperado, delta=1.5)

    def test_conta_clipping(self):
        janela = np.zeros(15600, dtype=np.int16)
        janela[::100] = 32767
        m = self.meter.measure(janela, background_db=-62.0)
        self.assertEqual(m.clipped, 156)


class TestBackgroundTracker(unittest.TestCase):
    def test_media_movel(self):
        bg = BackgroundTracker(alpha=0.5)
        self.assertIsNone(bg.current())
        bg.update(-60.0)
        self.assertAlmostEqual(bg.current(), -60.0, places=3)
        bg.update(-50.0)
        # EMA em energia: a média de -60 e -50 dB fica em ~-52,6 dB
        self.assertAlmostEqual(bg.current(), -52.6, delta=0.3)

    def test_suavizacao_e_spike_guard(self):
        bg = BackgroundTracker(alpha=0.1, spike_guard_db=15.0)
        for _ in range(50):
            bg.update(-62.0)
        self.assertAlmostEqual(bg.current(), -62.0, delta=0.5)
        # spike (evento isolado) é ignorado — não contamina o fundo
        self.assertFalse(bg.update(-40.0))
        self.assertAlmostEqual(bg.current(), -62.0, delta=0.5)
        # variação legítima dentro da margem é absorvida
        self.assertTrue(bg.update(-55.0))
        self.assertGreater(bg.current(), -62.0)


@unittest.skipUnless(os.path.exists(WAV), "amostras rotuladas não presentes")
class TestLabeledWavs(unittest.TestCase):
    """Valida o medidor contra as medições manuais da Etapa 1."""

    @classmethod
    def setUpClass(cls):
        cls.samples = load_wav(WAV)
        cls.meter = EventMeter(frame_samples=480, active_margin_db=10.0)
        with open(ROTULOS, newline="") as f:
            cls.rows = list(csv.DictReader(f))

    def segment(self, row):
        t0, t1 = float(row["t_inicio_s"]), float(row["t_fim_s"])
        return self.samples[int(t0 * 16000): int(t1 * 16000)]

    def test_picos_batem_com_etapa1(self):
        for row in self.rows:
            with self.subTest(rotulo=row["rotulo"]):
                pico = peak_dbfs(self.segment(row))
                esperado = float(row["pico_dbfs"])
                self.assertAlmostEqual(pico, esperado, delta=1.5)

    def test_contraste_cao_vs_vizinho(self):
        fundo_db = np.mean([
            rms_dbfs(self.segment(r)) for r in self.rows if r["rotulo"] == "fundo"])
        contrastes = {}
        for row in self.rows:
            if row["rotulo"] in ("fundo", "humano_simulando_proximo", "barulho_moveis"):
                continue
            m = self.meter.measure(self.segment(row), background_db=fundo_db)
            contrastes[row["rotulo"]] = m.rms_evento_dbfs - fundo_db
        # âncoras de regressão a partir dos dados reais rotulados (2026-12-07):
        # cão do usuário 38,6–53,2 dB acima do fundo; vizinhos 16,1–20,3 dB.
        self.assertGreaterEqual(contrastes["cao_usuario_quarto_clipado"], 30.0)
        self.assertGreaterEqual(contrastes["cao_usuario_quarto"], 30.0)
        self.assertLess(contrastes["vizinho_fino_fraco"], 25.0)
        self.assertLess(contrastes["vizinho_grosso_distante"], 25.0)
        # a separação mínima observada entre os dois contextos é ~18 dB
        self.assertGreater(
            min(contrastes["cao_usuario_quarto_clipado"], contrastes["cao_usuario_quarto"])
            - max(contrastes["vizinho_fino_fraco"], contrastes["vizinho_grosso_distante"]),
            12.0)


if __name__ == "__main__":
    unittest.main()
