"""Confirmação temporal e cooldown — máquina de estados de eventos.

Decisão por janela (plano §5):
    tipo          = latido, uivo ou latido_e_uivo conforme os limiares
    som_proximo   = rms_evento >= LOUDNESS_THRESHOLD e contraste >= SNR_THRESHOLD
    candidato     = tipo presente e som_proximo

Evento abre após DETECTIONS_REQUIRED candidatos entre as últimas
DETECTION_WINDOW análises; encerra após EVENT_END_MISSES janelas sem
candidato; um alerta por evento, respeitado cooldown global.
A classe genérica "Dog" nunca dispara alerta sozinha (só entra via
Bark/Howl, conforme plano §6).
"""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Iterable

log = logging.getLogger("events")


@dataclass(frozen=True)
class WindowDecision:
    candidato: bool
    tipo: str | None
    bark: float
    howl: float
    rms_evento_dbfs: float
    pico_dbfs: float
    contraste_db: float | None
    clipped: int


def classificar(bark: float, howl: float, *, bark_threshold: float,
                howl_threshold: float) -> str | None:
    """Identifica as classes que atingiram seus limiares, sem considerar volume."""
    latido = bark >= bark_threshold
    uivo = howl >= howl_threshold
    if latido and uivo:
        return "latido_e_uivo"
    if latido:
        return "latido"
    if uivo:
        return "uivo"
    return None


def decide(bark: float, howl: float, rms_evento_dbfs: float, contraste_db: float | None,
           *, bark_threshold: float, howl_threshold: float,
           loudness_threshold_dbfs: float, snr_threshold_db: float) -> bool:
    """Regra combinada do plano: classe E intensidade E contraste."""
    som_de_cao = classificar(
        bark, howl,
        bark_threshold=bark_threshold, howl_threshold=howl_threshold,
    ) is not None
    som_proximo = (rms_evento_dbfs >= loudness_threshold_dbfs
                   and contraste_db is not None
                   and contraste_db >= snr_threshold_db)
    return som_de_cao and som_proximo


def _combinar_tipos(tipos: Iterable[str | None]) -> str:
    presentes = {tipo for tipo in tipos if tipo is not None}
    if not presentes:
        raise ValueError("evento confirmado sem classe de origem")
    if presentes == {"latido"}:
        return "latido"
    if presentes == {"uivo"}:
        return "uivo"
    return "latido_e_uivo"


@dataclass(frozen=True)
class Event:
    """Evento confirmado; `alertado=False` indica supressão por cooldown."""
    started_at: float
    tipo: str
    bark_max: float
    howl_max: float
    rms_evento_max_dbfs: float
    pico_max_dbfs: float
    contraste_max_db: float | None
    clipped_total: int
    janelas: int
    alertado: bool


@dataclass
class _Accum:
    started_at: float = 0.0
    bark_max: float = 0.0
    howl_max: float = 0.0
    rms_evento_max_dbfs: float = -120.0
    pico_max_dbfs: float = -120.0
    contraste_max_db: float | None = None
    clipped_total: int = 0
    janelas: int = 0


class EventStateMachine:
    def __init__(self, detections_required: int = 3, detection_window: int = 5,
                 event_end_misses: int = 3, alert_cooldown_s: float = 60.0,
                 clock: Callable[[], float] = time.monotonic):
        if not (0 < detections_required <= detection_window):
            raise ValueError("detections_required deve estar em (0, detection_window]")
        self._required = detections_required
        self._window = detection_window
        self._end_misses = event_end_misses
        self._cooldown = alert_cooldown_s
        self._clock = clock
        self._history: deque[str | None] = deque(maxlen=detection_window)
        self._in_event = False
        self._misses = 0
        self._tipo: str | None = None
        self._acc = _Accum()
        self._last_alert: float | None = None
        self.events_opened = 0
        self.alerts = 0
        self.alerts_suppressed = 0

    @property
    def in_event(self) -> bool:
        return self._in_event

    def update(self, d: WindowDecision) -> Event | None:
        """Alimenta uma decisão de janela; retorna Event ao confirmar um
        evento (alertado ou suprimido por cooldown), senão None."""
        now = self._clock()
        if d.candidato and d.tipo not in {"latido", "uivo", "latido_e_uivo"}:
            raise ValueError("candidato deve ter tipo latido, uivo ou latido_e_uivo")
        self._history.append(d.tipo if d.candidato else None)

        if not self._in_event:
            if sum(tipo is not None for tipo in self._history) >= self._required:
                self._in_event = True
                self._misses = 0
                self._tipo = _combinar_tipos(self._history)
                self.events_opened += 1
                self._acc = _Accum(started_at=now)
                self._accumulate(d)
                return self._confirm(now)
            return None

        if d.candidato:
            self._misses = 0
            self._accumulate(d)
            return None

        self._misses += 1
        if self._misses >= self._end_misses:
            self._in_event = False
            self._misses = 0
            log.info("evento encerrado: tipo=%s janelas=%d bark_max=%.2f howl_max=%.2f "
                     "rms_max=%.1fdBFS contraste_max=%.1fdB clipped=%d",
                     self._tipo, self._acc.janelas, self._acc.bark_max, self._acc.howl_max,
                     self._acc.rms_evento_max_dbfs,
                     self._acc.contraste_max_db if self._acc.contraste_max_db is not None else float("nan"),
                     self._acc.clipped_total)
            self._tipo = None
        return None

    def _accumulate(self, d: WindowDecision) -> None:
        a = self._acc
        a.janelas += 1
        a.bark_max = max(a.bark_max, d.bark)
        a.howl_max = max(a.howl_max, d.howl)
        a.rms_evento_max_dbfs = max(a.rms_evento_max_dbfs, d.rms_evento_dbfs)
        a.pico_max_dbfs = max(a.pico_max_dbfs, d.pico_dbfs)
        if d.contraste_db is not None:
            a.contraste_max_db = (d.contraste_db if a.contraste_max_db is None
                                  else max(a.contraste_max_db, d.contraste_db))
        a.clipped_total += d.clipped

    def _confirm(self, now: float) -> Event:
        permitido = (self._last_alert is None
                     or now - self._last_alert >= self._cooldown)
        alertado = permitido
        if permitido:
            self._last_alert = now
            self.alerts += 1
        else:
            self.alerts_suppressed += 1
        return Event(
            started_at=self._acc.started_at,
            tipo=self._tipo,
            bark_max=self._acc.bark_max,
            howl_max=self._acc.howl_max,
            rms_evento_max_dbfs=self._acc.rms_evento_max_dbfs,
            pico_max_dbfs=self._acc.pico_max_dbfs,
            contraste_max_db=self._acc.contraste_max_db,
            clipped_total=self._acc.clipped_total,
            janelas=self._acc.janelas,
            alertado=alertado,
        )
