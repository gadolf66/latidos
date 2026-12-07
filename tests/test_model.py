"""Testes do janelamento e da inferência YAMNet."""
from __future__ import annotations

import unittest

import numpy as np

from app.model import (INDEX_BARK, INDEX_HOWL, NUM_CLASSES, StreamWindowor,
                       YamnetModel)

MODEL_PATH = "models/yamnet.tflite"
WINDOW = 15600
HOP = 7680


class TestStreamWindowor(unittest.TestCase):
    def setUp(self):
        self.n = WINDOW + HOP * 3 + 1234  # 4 janelas completas + resto
        self.samples = np.arange(self.n, dtype=np.int16)
        self.pcm = self.samples.tobytes()

    def collect(self, chunk_bytes: int):
        win = StreamWindowor(WINDOW, HOP)
        out = []
        for i in range(0, len(self.pcm), chunk_bytes):
            out.extend(win.feed(self.pcm[i:i + chunk_bytes]))
        return out, win

    def test_janelas_alinhadas_e_sobrepostas(self):
        for chunk in (2, 700, 4096, len(self.pcm)):
            windows, win = self.collect(chunk)
            self.assertEqual(len(windows), 4, f"chunk={chunk}")
            for i, w in enumerate(windows):
                expected = self.samples[i * HOP: i * HOP + WINDOW]
                np.testing.assert_array_equal(w, expected, err_msg=f"janela {i}")
            self.assertEqual(win.buffered_samples, self.n - len(windows) * HOP)

    def test_sem_janela_ate_dados_suficientes(self):
        win = StreamWindowor(WINDOW, HOP)
        self.assertEqual(win.feed(self.pcm[: WINDOW * 2 - 2]), [])
        w = win.feed(self.pcm[WINDOW * 2 - 2: WINDOW * 2])
        self.assertEqual(len(w), 1)

    def test_hop_invalido(self):
        with self.assertRaises(ValueError):
            StreamWindowor(WINDOW, WINDOW)
        with self.assertRaises(ValueError):
            StreamWindowor(WINDOW, 0)


class TestYamnetModel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = YamnetModel(MODEL_PATH, num_threads=1)

    def test_assinatura_validada(self):
        self.assertEqual(self.model.window_samples, WINDOW)

    def test_inferencia_formato(self):
        scores = self.model.infer(np.zeros(WINDOW, dtype=np.float32))
        self.assertEqual(scores.shape, (NUM_CLASSES,))
        self.assertTrue(np.isfinite(scores).all())

    def test_sem_normalizacao_interna(self):
        # janela silenciosa vs a mesma janela amplificada: o modelo NÃO deve
        # igualar as duas (prova que não há normalização pelo pico)
        rng = np.random.default_rng(42)
        base = rng.integers(-100, 100, WINDOW).astype(np.float32) / 32768.0
        loud = np.clip(base * 100, -1.0, 1.0)
        s_quiet = self.model.infer(base.copy())
        s_loud = self.model.infer(loud.copy())
        self.assertFalse(np.allclose(s_quiet, s_loud, atol=1e-4))

    def test_nao_modifica_entrada(self):
        w = np.zeros(WINDOW, dtype=np.float32)
        antes = w.copy()
        self.model.infer(w)
        np.testing.assert_array_equal(w, antes)

    def test_rejeita_janela_invalida(self):
        with self.assertRaises(ValueError):
            self.model.infer(np.zeros(100, dtype=np.float32))
        with self.assertRaises(ValueError):
            self.model.infer(np.zeros(WINDOW, dtype=np.int16))


if __name__ == "__main__":
    unittest.main()
