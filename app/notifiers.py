"""Notificações assíncronas — separadas do loop de captura.

- fila pequena e estritamente limitada (o detector nunca bloqueia);
- timeout em todas as requisições;
- tentativas limitadas com espera progressiva;
- alertas do mesmo tipo já pendentes são agrupados;
- sem áudio — só data, tipo e pontuações/medições.

ntfy é o canal inicial; o tópico funciona como segredo e nunca é
logado integralmente. Outros canais (ex.: Telegram) podem ser
adicionados implementando o protocolo `Notifier`.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass
from typing import Protocol

import requests

log = logging.getLogger("notifier")

TITLES = {
    "latido": "Latido detectado",
    "uivo": "Uivo detectado",
    "latido_e_uivo": "Latido e uivo detectados",
}

TAGS = {
    "latido": "dog",
    "uivo": "wolf",
    "latido_e_uivo": "dog,wolf",
}


@dataclass(frozen=True)
class Notification:
    tipo: str            # "latido" | "uivo" | "latido_e_uivo"
    quando: str          # ISO-8601 local
    bark: float
    howl: float
    rms_evento_dbfs: float
    pico_dbfs: float
    contraste_db: float | None
    clipped: int


def format_message(n: Notification, agrupados: int = 0) -> str:
    linhas = [
        f"bark={n.bark:.2f} howl={n.howl:.2f}",
        f"rms_evento={n.rms_evento_dbfs:.1f} dBFS pico={n.pico_dbfs:.1f} dBFS",
        f"contraste={n.contraste_db:.1f} dB" if n.contraste_db is not None else "contraste=n/d",
        f"clipped={n.clipped}",
        n.quando,
    ]
    if agrupados:
        linhas.insert(0, f"+{agrupados} alertas agrupados")
    return "\n".join(linhas)


class Notifier(Protocol):
    def send(self, message: str, title: str, tags: str = "") -> bool: ...


def _mask_topic(topic: str) -> str:
    return topic[:3] + "…" if len(topic) > 6 else "***"


class NtfyNotifier:
    def __init__(self, base_url: str, topic: str, timeout_s: float = 10.0,
                 token: str = ""):
        self._url = f"{base_url.rstrip('/')}/{topic}"
        self._timeout = timeout_s
        self._topic = topic
        self._token = token

    def send(self, message: str, title: str, tags: str = "") -> bool:
        headers = {"Title": title, "Priority": "high"}
        if tags:
            headers["Tags"] = tags
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            resp = requests.post(
                self._url, data=message.encode("utf-8"),
                headers=headers,
                timeout=self._timeout,
            )
            ok = 200 <= resp.status_code < 300
            if not ok:
                log.warning("ntfy respondeu %d", resp.status_code)
            return ok
        except requests.RequestException as e:
            log.warning("ntfy %s indisponível: %s", _mask_topic(self._topic),
                        type(e).__name__)
            return False


class WebhookNotifier:
    def __init__(self, url: str, timeout_s: float = 10.0):
        self._url = url
        self._timeout = timeout_s

    def send(self, message: str, title: str, tags: str = "") -> bool:
        try:
            resp = requests.post(
                self._url,
                json={"title": title, "message": message},
                timeout=self._timeout,
            )
            ok = 200 <= resp.status_code < 300
            if not ok:
                log.warning("webhook respondeu %d", resp.status_code)
            return ok
        except requests.RequestException as e:
            log.warning("webhook indisponível: %s", type(e).__name__)
            return False


def build_notifier(cfg) -> Notifier | None:
    """Cria o notificador conforme config; None desativa notificações."""
    kind = cfg.notifier.lower()
    if kind in ("", "none"):
        return None
    if kind == "ntfy":
        if not cfg.ntfy_topic:
            raise ValueError("NOTIFIER=ntfy exige NTFY_TOPIC")
        return NtfyNotifier(cfg.ntfy_url, cfg.ntfy_topic, cfg.notify_timeout_s,
                            token=cfg.ntfy_token)
    if kind == "webhook":
        if not cfg.webhook_url:
            raise ValueError("NOTIFIER=webhook exige WEBHOOK_URL")
        return WebhookNotifier(cfg.webhook_url, cfg.notify_timeout_s)
    raise ValueError(f"NOTIFIER desconhecido: {cfg.notifier}")


class NotificationService(threading.Thread):
    """Consumidor assíncrono: entrega com retry progressivo, sem bloquear
    o detector e sem crescer fila indefinidamente."""

    def __init__(self, notifier: Notifier, queue_max: int = 5,
                 max_attempts: int = 3, backoff_s: float = 5.0,
                 poll_s: float = 0.5):
        super().__init__(name="notifier", daemon=True)
        self._notifier = notifier
        self._q: "queue.Queue[Notification]" = queue.Queue(maxsize=queue_max)
        self._max_attempts = max_attempts
        self._backoff = backoff_s
        self._poll = poll_s
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._pending_kinds: set[str] = set()
        self._agrupados: dict[str, int] = {}
        self.sent = 0
        self.dropped = 0
        self.failed = 0
        self.discarded_queue_full = 0
        self.agrupadas_total = 0

    def enqueue(self, n: Notification) -> bool:
        """Não-bloqueante. Retorna True se a notificação foi aceita
        (incluindo agrupamento com pendente do mesmo tipo)."""
        with self._lock:
            if n.tipo in self._pending_kinds:
                self._agrupados[n.tipo] = self._agrupados.get(n.tipo, 0) + 1
                self.agrupadas_total += 1
                return True
            if self._q.full():
                try:
                    mais_antiga = self._q.get_nowait()
                    self._pending_kinds.discard(mais_antiga.tipo)
                    self.discarded_queue_full += 1
                    log.warning("fila de notificações cheia: %s descartado",
                                mais_antiga.tipo)
                except queue.Empty:
                    pass
            try:
                self._q.put_nowait(n)
                self._pending_kinds.add(n.tipo)
                return True
            except queue.Full:
                return False

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                n = self._q.get(timeout=self._poll)
            except queue.Empty:
                continue
            with self._lock:
                self._pending_kinds.discard(n.tipo)
                agrupados = self._agrupados.pop(n.tipo, 0)
            self._deliver(n, agrupados)

    def _deliver(self, n: Notification, agrupados: int) -> None:
        message = format_message(n, agrupados)
        title = TITLES.get(n.tipo, "Evento de cão")
        tags = TAGS.get(n.tipo, "dog")
        for attempt in range(1, self._max_attempts + 1):
            if self._notifier.send(message, title, tags=tags):
                self.sent += 1
                log.info("notificação enviada (%s)", n.tipo)
                return
            self.failed += 1
            if attempt < self._max_attempts:
                espera = self._backoff * attempt
                log.warning("envio falhou (tentativa %d/%d); nova tentativa em %.0fs",
                            attempt, self._max_attempts, espera)
                self._stop_event.wait(espera)
        self.dropped += 1
        log.error("notificação descartada após %d tentativas (%s)",
                  self._max_attempts, n.tipo)

    def stop(self) -> None:
        self._stop_event.set()
