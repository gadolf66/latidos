"""Medição de intensidade e ruído de fundo a partir do PCM int16 preservado.

- RMS e pico em dBFS;
- RMS do evento calculado em quadros curtos, agregando apenas os quadros
  ativos — um latido curto não é diluído pelo silêncio da janela;
- fundo móvel atualizado apenas em períodos sem evento;
- contraste = RMS do evento - fundo.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

log = logging.getLogger("loudness")

FULL_SCALE = 32768.0
SILENCE_DB = -120.0
CLIP_LEVEL = 32767  # amostras >= este módulo indicam saturação


def _energy_to_db(mean_energy: float) -> float:
    if mean_energy <= 0:
        return SILENCE_DB
    return 10.0 * np.log10(mean_energy / (FULL_SCALE * FULL_SCALE))


def rms_dbfs(samples: np.ndarray) -> float:
    """RMS de todo o array em dBFS."""
    if samples.size == 0:
        return SILENCE_DB
    return _energy_to_db(float(np.mean(samples.astype(np.float64) ** 2)))


def peak_dbfs(samples: np.ndarray) -> float:
    """Pico absoluto em dBFS."""
    if samples.size == 0:
        return SILENCE_DB
    peak = int(np.max(np.abs(samples.astype(np.int32))))
    if peak == 0:
        return SILENCE_DB
    return 20.0 * np.log10(peak / FULL_SCALE)


@dataclass(frozen=True)
class EventMetrics:
    rms_evento_dbfs: float
    pico_dbfs: float
    rms_janela_dbfs: float
    quadros_ativos: int
    quadros_total: int
    clipped: int


class EventMeter:
    """Mede intensidade de uma janela usando quadros curtos.

    `measure` precisa do fundo atual para decidir quais quadros são ativos;
    sem fundo conhecido, usa o percentil 80 dos quadros da própria janela.
    """

    def __init__(self, frame_samples: int = 480, active_margin_db: float = 10.0):
        self.frame_samples = frame_samples
        self.active_margin_db = active_margin_db

    def frames_db(self, samples: np.ndarray) -> np.ndarray:
        """RMS em dBFS de cada quadro completo (o restante é descartado)."""
        n = len(samples) // self.frame_samples
        if n == 0:
            return np.empty(0)
        frames = samples[: n * self.frame_samples].reshape(n, self.frame_samples)
        energy = np.mean(frames.astype(np.float64) ** 2, axis=1)
        return np.array([_energy_to_db(e) for e in energy])

    def measure(self, samples: np.ndarray, background_db: float | None) -> EventMetrics:
        frames_db = self.frames_db(samples)
        quadros_total = len(frames_db)
        clipped = int(np.count_nonzero(np.abs(samples.astype(np.int32)) >= CLIP_LEVEL))

        if quadros_total == 0:
            return EventMetrics(rms_dbfs(samples), peak_dbfs(samples), rms_dbfs(samples),
                                0, 0, clipped)

        # RMS da janela inteira (todos os quadros) — usado para o fundo
        energy = np.mean(samples.astype(np.float64) ** 2)
        rms_janela = _energy_to_db(float(energy))

        if background_db is not None:
            limiar = background_db + self.active_margin_db
        else:
            limiar = float(np.percentile(frames_db, 80))
        ativos = frames_db[frames_db >= limiar]

        if ativos.size == 0:
            # sem quadros acima do limiar: usa percentil alto como fallback
            alvo = np.percentile(frames_db, 80)
            ativos = frames_db[frames_db >= alvo]
        if ativos.size == 0:
            ativos = frames_db

        # energia média dos quadros ativos (média em domínio linear)
        energias = 10.0 ** (ativos / 10.0) * FULL_SCALE * FULL_SCALE
        rms_evento = _energy_to_db(float(np.mean(energias)))

        return EventMetrics(rms_evento, peak_dbfs(samples), rms_janela,
                            int(ativos.size), quadros_total, clipped)


class BackgroundTracker:
    """Nível de fundo móvel, atualizado apenas em períodos sem evento.

    Proteção contra spikes: janelas com RMS muito acima do fundo atual
    são ignoradas — tipicamente contêm o próprio evento e não devem
    inflar o fundo (o que destruiria o contraste das janelas seguintes).
    """

    def __init__(self, alpha: float = 0.1, spike_guard_db: float = 15.0):
        self.alpha = alpha
        self.spike_guard_db = spike_guard_db
        self._energy: float | None = None

    def update(self, window_rms_dbfs: float) -> bool:
        """Registra uma janela sem evento; retorna False se foi ignorada."""
        if self._energy is not None:
            atual = self.current()
            if window_rms_dbfs > atual + self.spike_guard_db:
                return False
        e = 10.0 ** (window_rms_dbfs / 10.0) * FULL_SCALE * FULL_SCALE
        if self._energy is None:
            self._energy = e
        else:
            self._energy = (1 - self.alpha) * self._energy + self.alpha * e
        return True

    def current(self) -> float | None:
        if self._energy is None:
            return None
        return _energy_to_db(self._energy)
