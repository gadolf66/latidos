"""Testes do parser e da saída do painel diário."""
from __future__ import annotations

import json
import re
import unittest
from datetime import date

from app.dashboard import BLOCKS_PER_DAY, parse_log, render_html


def line(local: str, message: str, utc: str = "2026-12-08T03:00:00.000000000Z") -> str:
    return f"{utc} {local} INFO main {message}\n"


def observation(local: str, bark: float, howl: float) -> str:
    return line(
        local,
        f"observação: bark={bark:.2f} howl={howl:.2f} rms_evento=-25.0dBFS "
        "pico=-12.0dBFS rms_fundo=-60.0dBFS contraste=35.0dB clipped=0",
    )


def closure(local: str, bark: float, howl: float | None = None,
            kind: str | None = None) -> str:
    fields = "evento encerrado:"
    if kind is not None:
        fields += f" tipo={kind}"
    fields += f" janelas=2 bark_max={bark:.2f}"
    if howl is not None:
        fields += f" howl_max={howl:.2f}"
    fields += " rms_max=-25.0dBFS contraste_max=35.0dB clipped=0"
    return line(local, fields)


class TestDashboardParser(unittest.TestCase):
    def test_episodios_suprimidos_e_observacoes_sao_agregados(self):
        lines = [
            "linha de inicialização sem timestamp local\n",
            observation("2026-12-08 00:00:01,000", 0.60, 0.20),
            observation("2026-12-08 00:00:01,480", 0.80, 0.30),
            line("2026-12-08 00:00:01,490",
                 "ALERTA: latido confirmado (bark=0.80 howl=0.30 rms=-25.0dBFS "
                 "pico=-12.0dBFS contraste=35.0dB clipped=0)"),
            observation("2026-12-08 00:00:01,960", 0.70, 0.90),
            closure("2026-12-08 00:00:03,500", 0.80),
            observation("2026-12-08 00:10:01,000", 0.70, 0.10),
            observation("2026-12-08 00:10:01,480", 0.75, 0.15),
            line("2026-12-08 00:10:01,490",
                 "evento confirmado, alerta suprimido (cooldown)"),
            closure("2026-12-08 00:10:03,000", 0.75),
            line("2026-12-08 00:00:05,000",
                 "saúde: janelas=10 inf=200.0ms(méd) backlog=0.0s "
                 "descartes_prod=0 reconexões=0 bark_max=0.80 howl_max=0.40 rms_max=-25.0dBFS"),
            line("2026-12-08 00:00:10,000",
                 "saúde: janelas=20 inf=200.0ms(méd) backlog=0.0s "
                 "descartes_prod=0 reconexões=0 bark_max=0.80 howl_max=0.60 rms_max=-25.0dBFS"),
            line("2026-12-08 00:10:05,000",
                 "saúde: janelas=30 inf=200.0ms(méd) backlog=0.0s "
                 "descartes_prod=0 reconexões=0 bark_max=0.75 howl_max=0.20 rms_max=-25.0dBFS"),
            line("2026-12-08 00:20:05,000",
                 "saúde: janelas=40 inf=200.0ms(méd) backlog=0.0s "
                 "descartes_prod=0 reconexões=0 bark_max=0.01 howl_max=0.00 rms_max=-60.0dBFS"),
        ]

        dashboard = parse_log(lines, date(2026, 12, 8))

        self.assertEqual(len(dashboard.episodes), 2)
        self.assertEqual(dashboard.alerts_emitted, 1)
        self.assertEqual(dashboard.alerts_suppressed, 1)
        self.assertEqual(dashboard.observation_count, 5)
        self.assertEqual(dashboard.health_record_count, 4)
        self.assertEqual(len(dashboard.blocks), BLOCKS_PER_DAY)
        self.assertEqual(dashboard.blocks[0].episode_count, 1)
        self.assertEqual(dashboard.blocks[0].howl_max, 0.60)
        self.assertEqual(dashboard.blocks[1].episode_count, 1)
        self.assertEqual(dashboard.blocks[2].episode_count, 0)
        self.assertTrue(dashboard.blocks[2].monitored)
        self.assertFalse(dashboard.blocks[3].monitored)
        self.assertIsNone(dashboard.blocks[3].howl_max)
        first = dashboard.episodes[0]
        self.assertEqual(first.start.isoformat(), "2026-12-08T00:00:01")
        self.assertEqual(first.howl_max, 0.90)
        self.assertEqual(first.observation_count, 3)
        self.assertEqual(first.howl_source, "observacoes")
        self.assertFalse(dashboard.episodes[1].alert_emitted)

    def test_filtra_pelo_timestamp_local_e_nao_pelo_utc(self):
        lines = [
            observation("2026-12-08 23:59:50,000", 0.80, 0.10),
            line("2026-12-08 23:59:50,100",
                 "ALERTA: latido confirmado (bark=0.80 howl=0.10 rms=-25.0dBFS "
                 "pico=-12.0dBFS contraste=35.0dB clipped=0)",
                 utc="2026-12-09T02:59:50.100000000Z"),
            closure("2026-12-08 23:59:52,000", 0.80),
            line("2026-12-09 00:00:01,000",
                 "saúde: janelas=1 inf=200.0ms(méd) backlog=0.0s "
                 "descartes_prod=0 reconexões=0 bark_max=0.10 howl_max=0.99 rms_max=-50.0dBFS",
                 utc="2026-12-09T03:00:01.000000000Z"),
            line("2026-12-08 23:59:55,000",
                 "saúde: janelas=1 inf=200.0ms(méd) backlog=0.0s "
                 "descartes_prod=0 reconexões=0 bark_max=0.80 howl_max=0.10 rms_max=-25.0dBFS",
                 utc="2026-12-09T02:59:55.000000000Z"),
        ]

        dashboard = parse_log(lines, date(2026, 12, 8))

        self.assertEqual(len(dashboard.episodes), 1)
        self.assertEqual(dashboard.observation_count, 1)
        self.assertEqual(dashboard.health_record_count, 1)
        self.assertEqual(dashboard.blocks[-1].howl_max, 0.10)

    def test_formato_recente_preserva_tipo_e_howl_do_encerramento(self):
        lines = [
            line("2026-12-08 10:00:01,000",
                 "ALERTA: uivo confirmado (bark=0.10 howl=0.80 rms=-25.0dBFS "
                 "pico=-12.0dBFS contraste=35.0dB clipped=0)"),
            closure("2026-12-08 10:00:03,000", 0.10, howl=0.80, kind="uivo"),
            observation("2026-12-08 11:00:01,000", 0.90, 0.95),
            line("2026-12-08 11:00:01,100",
                 "evento confirmado (latido e uivo), alerta suprimido (cooldown)"),
            closure("2026-12-08 11:00:03,000", 0.90, howl=0.90,
                    kind="latido_e_uivo"),
        ]

        dashboard = parse_log(lines, date(2026, 12, 8))

        self.assertEqual(dashboard.episodes[0].kind, "uivo")
        self.assertEqual(dashboard.episodes[0].howl_max, 0.80)
        self.assertEqual(dashboard.episodes[0].howl_source, "encerramento")
        self.assertIsNone(dashboard.episodes[0].start)
        self.assertEqual(dashboard.episodes[1].kind, "latido_e_uivo")
        self.assertEqual(dashboard.episodes[1].howl_max, 0.95)
        self.assertEqual(dashboard.episodes[1].howl_source,
                         "observacoes_e_encerramento")

    def test_encerramento_sem_confirmacao_nao_vira_alerta_suprimido(self):
        dashboard = parse_log(
            [closure("2026-12-08 08:00:00,000", 0.70)],
            date(2026, 12, 8),
        )

        self.assertEqual(len(dashboard.episodes), 1)
        self.assertEqual(dashboard.alerts_emitted, 0)
        self.assertEqual(dashboard.alerts_suppressed, 0)
        self.assertIsNone(dashboard.episodes[0].alert_emitted)
        self.assertIsNone(dashboard.episodes[0].howl_max)
        self.assertEqual(dashboard.closures_without_confirmation, 1)

    def test_html_contem_dados_mas_nao_linhas_ou_credenciais_do_log(self):
        lines = [
            line("2026-12-08 08:00:00,000",
                 "audio conectando ao stream rtsp://usuario:senha@192.0.2.1/stream2"),
            observation("2026-12-08 08:00:01,000", 0.80, 0.40),
            line("2026-12-08 08:00:01,100",
                 "ALERTA: latido confirmado (bark=0.80 howl=0.40 rms=-25.0dBFS "
                 "pico=-12.0dBFS contraste=35.0dB clipped=0)"),
            closure("2026-12-08 08:00:03,000", 0.80),
            line("2026-12-08 08:00:05,000",
                 "saúde: janelas=1 inf=200.0ms(méd) backlog=0.0s "
                 "descartes_prod=0 reconexões=0 bark_max=0.80 howl_max=0.40 rms_max=-25.0dBFS"),
        ]
        dashboard = parse_log(lines, date(2026, 12, 8))

        page = render_html(dashboard, "/caminho/privado/latidos.log")

        self.assertIn("Probabilidade máxima de uivo", page)
        self.assertIn("Episódios confirmados encerrados", page)
        self.assertNotIn("rtsp://", page)
        self.assertNotIn("usuario:senha", page)
        self.assertNotIn("/caminho/privado", page)
        match = re.search(
            r'<script id="dashboard-data" type="application/json">(.*?)</script>',
            page,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        payload = json.loads(match.group(1))
        self.assertEqual(len(payload["blocks"]), 144)
        self.assertEqual(len(payload["episodes"]), 1)
        self.assertEqual(payload["counts"]["episodes"], 1)


if __name__ == "__main__":
    unittest.main()
