"""Testes das notificações: formato, envio, retry, deduplicação e fila limitada."""
from __future__ import annotations

import json
import threading
import unittest
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.config import Config
from app.notifiers import (Notification, NotificationService, NtfyNotifier,
                           WebhookNotifier, build_notifier, format_message)


def make_notification(tipo: str = "latido") -> Notification:
    return Notification(tipo=tipo, quando="2026-12-07T22:00:00",
                        bark=0.85, howl=0.08, rms_evento_dbfs=-7.2,
                        pico_dbfs=0.0, contraste_db=45.4, clipped=25)


class FakeNotifier:
    def __init__(self, falhar: int = 0):
        self.falhar = falhar          # quantas primeiras entregas falham
        self.chamadas = 0
        self.mensagens: list[tuple[str, str]] = []
        self.tags: list[str] = []

    def send(self, message: str, title: str, tags: str = "") -> bool:
        self.chamadas += 1
        if self.chamadas <= self.falhar:
            return False
        self.mensagens.append((message, title))
        self.tags.append(tags)
        return True


class RecordingHandler(BaseHTTPRequestHandler):
    recebidos: list[dict] = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.__class__.recebidos.append({
            "path": self.path,
            "title": self.headers.get("Title"),
            "authorization": self.headers.get("Authorization"),
            "tags": self.headers.get("Tags"),
            "body": body.decode(),
        })
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


class TestFormat(unittest.TestCase):
    def test_mensagem_sem_audio_somente_metricas(self):
        msg = format_message(make_notification())
        self.assertIn("bark=0.85", msg)
        self.assertIn("rms_evento=-7.2 dBFS", msg)
        self.assertIn("contraste=45.4 dB", msg)
        self.assertIn("clipped=25", msg)
        self.assertIn("2026-12-07", msg)

    def test_mensagem_contraste_desconhecido(self):
        n = make_notification()
        n = Notification(**{**n.__dict__, "contraste_db": None})
        self.assertIn("contraste=n/d", format_message(n))

    def test_agrupamento_na_mensagem(self):
        msg = format_message(make_notification(), agrupados=3)
        self.assertIn("+3 alertas agrupados", msg)


class TestBuildNotifier(unittest.TestCase):
    def base_cfg(self, **kw):
        defaults = dict(rtsp_url="x", notifier="none")
        defaults.update(kw)
        return Config(**defaults)

    def test_none_desativa(self):
        self.assertIsNone(build_notifier(self.base_cfg(notifier="none")))

    def test_ntfy_sem_topico_falha(self):
        with self.assertRaises(ValueError):
            build_notifier(self.base_cfg(notifier="ntfy"))

    def test_ntfy_com_token(self):
        cfg = self.base_cfg(notifier="ntfy", ntfy_topic="alertas-caes",
                            ntfy_token="tk_secreto")
        notifier = build_notifier(cfg)
        self.assertIsInstance(notifier, NtfyNotifier)
        self.assertEqual(notifier._token, "tk_secreto")

    def test_webhook_sem_url_falha(self):
        with self.assertRaises(ValueError):
            build_notifier(self.base_cfg(notifier="webhook"))

    def test_desconhecido_falha(self):
        with self.assertRaises(ValueError):
            build_notifier(self.base_cfg(notifier="telegram"))


class TestNotificationService(unittest.TestCase):
    def start_service(self, notifier, **kw):
        svc = NotificationService(notifier, poll_s=0.05, **kw)
        svc.start()
        self.addCleanup(lambda: (svc.stop(), svc.join(timeout=5)))
        return svc

    def wait_for(self, cond, timeout=5.0):
        t0 = time.monotonic()
        while not cond():
            if time.monotonic() - t0 > timeout:
                self.fail("condição não atingida no prazo")
            time.sleep(0.02)

    def test_entrega(self):
        fake = FakeNotifier()
        svc = self.start_service(fake)
        svc.enqueue(make_notification())
        self.wait_for(lambda: fake.chamadas > 0)
        self.assertEqual(svc.sent, 1)
        self.assertEqual(fake.mensagens[0][1], "Latido detectado")

    def test_entrega_uivo(self):
        fake = FakeNotifier()
        svc = self.start_service(fake)
        svc.enqueue(make_notification(tipo="uivo"))
        self.wait_for(lambda: fake.chamadas > 0)
        self.assertEqual(svc.sent, 1)
        self.assertEqual(fake.mensagens[0][1], "Uivo detectado")

    def test_entrega_evento_misto(self):
        fake = FakeNotifier()
        svc = self.start_service(fake)
        svc.enqueue(make_notification(tipo="latido_e_uivo"))
        self.wait_for(lambda: fake.chamadas > 0)
        self.assertEqual(svc.sent, 1)
        self.assertEqual(fake.mensagens[0][1], "Latido e uivo detectados")

    def test_tags_distintas_por_tipo(self):
        for tipo, tag_esperada in [("latido", "dog"), ("uivo", "wolf"),
                                   ("latido_e_uivo", "dog,wolf")]:
            with self.subTest(tipo=tipo):
                fake = FakeNotifier()
                svc = self.start_service(fake)
                svc.enqueue(make_notification(tipo=tipo))
                self.wait_for(lambda: svc.sent == 1)
                self.assertEqual(fake.tags, [tag_esperada])

    def test_retry_progressivo_ate_sucesso(self):
        fake = FakeNotifier(falhar=2)
        svc = self.start_service(fake, max_attempts=3, backoff_s=0.05)
        svc.enqueue(make_notification())
        self.wait_for(lambda: svc.sent == 1)
        self.assertEqual(fake.chamadas, 3)
        self.assertEqual(svc.failed, 2)

    def test_desiste_apos_max_tentativas(self):
        fake = FakeNotifier(falhar=99)
        svc = self.start_service(fake, max_attempts=2, backoff_s=0.02)
        svc.enqueue(make_notification())
        self.wait_for(lambda: svc.dropped == 1)
        self.assertEqual(fake.chamadas, 2)

    def test_dedup_agrupa_mesmo_tipo_pendente(self):
        fake = FakeNotifier(falhar=99)  # nada é entregue: tudo fica pendente
        svc = self.start_service(fake, max_attempts=1)
        self.assertTrue(svc.enqueue(make_notification()))
        self.assertTrue(svc.enqueue(make_notification()))
        self.assertTrue(svc.enqueue(make_notification(tipo="uivo")))
        self.assertEqual(svc.agrupadas_total, 1)
        self.assertEqual(svc._q.qsize(), 2)  # latido (com 1 agrupado) + uivo

    def test_fila_limitada_descarta_mais_antigo(self):
        svc = NotificationService(FakeNotifier(), queue_max=2, poll_s=60)
        svc.enqueue(make_notification(tipo="latido"))
        svc.enqueue(make_notification(tipo="uivo"))
        svc.enqueue(make_notification(tipo="latido"))  # agrupa, não enche
        fake_n = make_notification()
        fake_n = Notification(**{**fake_n.__dict__, "tipo": "outro"})
        svc.enqueue(fake_n)  # fila cheia: descarta o mais antigo
        self.assertEqual(svc.discarded_queue_full, 1)
        self.assertEqual(svc._q.qsize(), 2)


class TestHttpIntegration(unittest.TestCase):
    """Envio real HTTP para servidor local — valida NtfyNotifier e
    WebhookNotifier de ponta a ponta, sem depender de serviço externo."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), RecordingHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        RecordingHandler.recebidos = []

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_ntfy_post(self):
        n = NtfyNotifier(f"http://127.0.0.1:{self.port}", "topico-secreto-longo")
        self.assertTrue(n.send("corpo da msg", "Latido detectado"))
        rec = RecordingHandler.recebidos[-1]
        self.assertEqual(rec["path"], "/topico-secreto-longo")
        self.assertEqual(rec["title"], "Latido detectado")
        self.assertEqual(rec["body"], "corpo da msg")
        self.assertIsNone(rec["authorization"])

    def test_ntfy_post_com_token_e_tags(self):
        n = NtfyNotifier(f"http://127.0.0.1:{self.port}", "alertas-caes",
                         token="tk_secreto")
        self.assertTrue(n.send("corpo", "Uivo detectado", tags="wolf"))
        rec = RecordingHandler.recebidos[-1]
        self.assertEqual(rec["authorization"], "Bearer tk_secreto")
        self.assertEqual(rec["tags"], "wolf")

    def test_falha_http_nao_vaza_token_nos_logs(self):
        class FailingHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(403)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), FailingHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        token = "tk_super_secreto_nao_logar"
        n = NtfyNotifier(f"http://127.0.0.1:{port}", "alertas-caes", token=token)
        with self.assertLogs("notifier", level="WARNING") as logs:
            self.assertFalse(n.send("corpo", "Latido detectado"))
        self.assertNotIn(token, "\n".join(logs.output))
        self.assertNotIn("Authorization", "\n".join(logs.output))

    def test_webhook_post_json(self):
        w = WebhookNotifier(f"http://127.0.0.1:{self.port}/hook")
        self.assertTrue(w.send("corpo", "Título"))
        rec = RecordingHandler.recebidos[-1]
        payload = json.loads(rec["body"])
        self.assertEqual(payload, {"title": "Título", "message": "corpo"})

    def test_destino_indisponivel_retorna_false(self):
        n = NtfyNotifier("http://127.0.0.1:1", "topico", timeout_s=0.5)
        self.assertFalse(n.send("x", "y"))


if __name__ == "__main__":
    unittest.main()
