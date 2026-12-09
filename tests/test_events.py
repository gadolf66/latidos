"""Testes da confirmação temporal, encerramento de evento e cooldown."""
from __future__ import annotations

import unittest

from app.events import EventStateMachine, WindowDecision, classificar, decide


def make_decision(candidato: bool, bark: float = 0.8, rms: float = -20.0,
                  contraste: float = 35.0, howl: float = 0.0,
                  tipo: str | None = None) -> WindowDecision:
    if candidato and tipo is None:
        tipo = "uivo" if howl >= 0.5 and bark < 0.5 else "latido"
    return WindowDecision(candidato=candidato, tipo=tipo if candidato else None,
                          bark=bark if candidato else 0.1,
                          howl=howl if candidato else 0.0, rms_evento_dbfs=rms,
                          pico_dbfs=rms + 10,
                          contraste_db=contraste if candidato else 5.0,
                          clipped=0)


class FakeClock:
    def __init__(self, t0: float = 1000.0):
        self.t = t0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class TestDecide(unittest.TestCase):
    TH = dict(bark_threshold=0.5, howl_threshold=0.5,
              loudness_threshold_dbfs=-40.0, snr_threshold_db=25.0)

    def test_candidato_completo(self):
        self.assertTrue(decide(0.8, 0.0, -20.0, 35.0, **self.TH))

    def test_cao_frase_silenciosa_rejeitada(self):
        # som de cão mas fraco/distante: não é candidato
        self.assertFalse(decide(0.8, 0.0, -50.0, 15.0, **self.TH))
        self.assertFalse(decide(0.8, 0.0, -20.0, 15.0, **self.TH))

    def test_forte_mas_nao_cao_rejeitado(self):
        # barulho de móveis: forte, mas score de cão baixo
        self.assertFalse(decide(0.1, 0.1, -21.0, 30.0, **self.TH))

    def test_sem_contraste_conhecido_rejeitado(self):
        self.assertFalse(decide(0.9, 0.0, -20.0, None, **self.TH))

    def test_howl_conta(self):
        self.assertTrue(decide(0.1, 0.7, -30.0, 30.0, **self.TH))

    def test_uivo_fraco_ou_sem_contraste_rejeitado(self):
        self.assertFalse(decide(0.1, 0.7, -50.0, 30.0, **self.TH))
        self.assertFalse(decide(0.1, 0.7, -30.0, 15.0, **self.TH))

    def test_classificacao_por_limiar(self):
        self.assertEqual(classificar(0.8, 0.1, bark_threshold=0.5,
                                     howl_threshold=0.5), "latido")
        self.assertEqual(classificar(0.1, 0.7, bark_threshold=0.5,
                                     howl_threshold=0.5), "uivo")
        self.assertEqual(classificar(0.8, 0.7, bark_threshold=0.5,
                                     howl_threshold=0.5), "latido_e_uivo")
        self.assertIsNone(classificar(0.1, 0.1, bark_threshold=0.5,
                                      howl_threshold=0.5))


class TestStateMachine(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.sm = EventStateMachine(detections_required=3, detection_window=5,
                                    event_end_misses=3, alert_cooldown_s=60.0,
                                    clock=self.clock)

    def feed(self, seq: str, tipo: str = "latido") -> list:
        """Alimenta sequência 'TTTFFF'; retorna eventos não nulos."""
        events = []
        for ch in seq:
            ev = self.sm.update(make_decision(ch == "T", tipo=tipo))
            if ev is not None:
                events.append(ev)
            self.clock.advance(0.48)
        return events

    def test_dispara_apos_3_em_5(self):
        self.assertEqual(self.feed("TT"), [])
        events = self.feed("T")
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0].alertado)

    def test_uivo_confirmado_conserva_tipo(self):
        events = self.feed("TTT", tipo="uivo")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].tipo, "uivo")

    def test_classes_diferentes_na_confirmacao_formam_evento_misto(self):
        events = []
        for tipo in ("latido", "uivo", "latido"):
            ev = self.sm.update(make_decision(True, tipo=tipo))
            if ev is not None:
                events.append(ev)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].tipo, "latido_e_uivo")

    def test_candidato_sem_tipo_falha(self):
        with self.assertRaises(ValueError):
            self.sm.update(WindowDecision(
                candidato=True, tipo=None, bark=0.8, howl=0.0,
                rms_evento_dbfs=-20.0, pico_dbfs=-10.0,
                contraste_db=35.0, clipped=0))

    def test_um_alerta_por_evento(self):
        self.feed("TTT")
        events = self.feed("TTTT")  # continua no evento: sem novos alertas
        self.assertEqual(events, [])
        self.assertEqual(self.sm.alerts, 1)

    def test_encerramento_por_missses(self):
        self.feed("TTT")
        self.assertTrue(self.sm.in_event)
        self.feed("FF")
        self.assertTrue(self.sm.in_event)
        self.feed("F")
        self.assertFalse(self.sm.in_event)

    def test_cooldown_suprime_segundo_alerta(self):
        self.feed("TTTFFF")       # evento 1: alerta
        events = self.feed("TTT")  # evento 2 dentro do cooldown
        self.assertEqual(len(events), 1)
        self.assertFalse(events[0].alertado)
        self.assertEqual(self.sm.alerts, 1)
        self.assertEqual(self.sm.alerts_suppressed, 1)

    def test_alerta_apos_cooldown(self):
        self.feed("TTTFFF")
        self.feed("TTT")
        self.clock.advance(60.0)
        events = self.feed("FFF")  # encerra evento 2
        self.assertFalse(self.sm.in_event)
        events = self.feed("TTT")
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0].alertado)
        self.assertEqual(self.sm.alerts, 2)

    def test_janela_deslizante(self):
        # candidatos antigos saem da janela sem disparar
        self.assertEqual(self.feed("TTF"), [])
        self.assertEqual(self.feed("FF"), [])  # últimos 5: T,T,F,F,F -> 2
        self.assertFalse(self.sm.in_event)

    def test_disparo_deslizante(self):
        events = self.feed("FTFTT")  # últimos 5: F,T,F,T,T -> 3
        self.assertEqual(len(events), 1)

    def test_validacao_de_parametros(self):
        with self.assertRaises(ValueError):
            EventStateMachine(detections_required=6, detection_window=5)


if __name__ == "__main__":
    unittest.main()
