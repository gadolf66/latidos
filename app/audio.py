"""Captura contínua de áudio: subprocesso FFmpeg -> blocos PCM -> fila limitada.

Garantias:
- leitura acumula bytes parciais até completar cada bloco;
- detecção de EOF, morte do FFmpeg e ausência prolongada de dados;
- fila estritamente limitada (sem backlog ilimitado);
- reconexão com espera progressiva (sem loop acelerado);
- logs sem credenciais.
"""
from __future__ import annotations

import collections
import logging
import os
import queue
import selectors
import subprocess
import threading
import time

from .config import Config, mask_credentials

log = logging.getLogger("audio")

FFMPEG_BINARY = "ffmpeg"
MAX_BACKOFF_S = 60.0


def build_ffmpeg_cmd(cfg: Config) -> list[str]:
    """Comando equivalente a:
    ffmpeg -nostdin -rtsp_transport tcp -i URL -map 0:a:0 -vn -ac 1 -ar 16000 \
        -c:a pcm_s16le -f s16le pipe:1
    """
    return [
        FFMPEG_BINARY, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", cfg.rtsp_transport,
        "-use_wallclock_as_timestamps", "1",
        "-i", cfg.rtsp_url,
        "-map", "0:a:0", "-vn",
        "-ac", str(cfg.channels), "-ar", str(cfg.sample_rate),
        "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1",
    ]


class FFmpegPcmReader:
    """Subprocesso FFmpeg que entrega blocos PCM de tamanho fixo."""

    def __init__(self, cmd: list[str], block_bytes: int, read_timeout_s: float,
                 stderr_tail: int = 10):
        self._cmd = cmd
        self._block = block_bytes
        self._timeout = read_timeout_s
        self._proc: subprocess.Popen | None = None
        self._sel: selectors.BaseSelector | None = None
        self._stderr_tail: collections.deque[str] = collections.deque(maxlen=stderr_tail)

    def open(self) -> None:
        self._proc = subprocess.Popen(
            self._cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
        )
        self._sel = selectors.DefaultSelector()
        self._sel.register(self._proc.stdout, selectors.EVENT_READ)

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def read_block(self) -> bytes | None:
        """Um bloco completo de block_bytes, ou None em EOF/falha/timeout."""
        buf = bytearray()
        while len(buf) < self._block:
            if not self.is_alive():
                self._collect_stderr()
                return None
            events = self._sel.select(self._timeout)
            if not events:
                log.error("ausência de dados há %.0fs — encerrando o FFmpeg", self._timeout)
                self.close()
                return None
            chunk = os.read(self._proc.stdout.fileno(), self._block - len(buf))
            if not chunk:  # EOF
                self._collect_stderr()
                return None
            buf += chunk
        return bytes(buf)

    def _collect_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        if proc.poll() is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        data = proc.stderr.read() or b""
        for line in data.decode(errors="replace").splitlines():
            self._stderr_tail.append(mask_credentials(line))
        for line in self._stderr_tail:
            log.error("ffmpeg: %s", line)

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if self._sel is not None:
            self._sel.close()
            self._sel = None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()


class AudioCapture(threading.Thread):
    """Thread produtora: blocos PCM para uma fila limitada, com reconexão."""

    def __init__(self, cfg: Config, out: "queue.Queue[bytes]", stop: threading.Event,
                 cmd: list[str] | None = None):
        super().__init__(name="audio-capture", daemon=True)
        self._cfg = cfg
        self._out = out
        self._stop_event = stop
        self._cmd = cmd or build_ffmpeg_cmd(cfg)
        self.blocks_read = 0
        self.blocks_dropped = 0
        self.reconnects = 0

    def run(self) -> None:
        attempts = 0
        while not self._stop_event.is_set():
            reader = FFmpegPcmReader(self._cmd, self._cfg.block_bytes, self._cfg.read_timeout_s)
            log.info("conectando ao stream %s", self._cfg.masked_url)
            try:
                reader.open()
            except OSError as e:
                log.error("falha ao iniciar o FFmpeg: %s", e)
            else:
                while not self._stop_event.is_set():
                    block = reader.read_block()
                    if block is None:
                        break
                    # sessão entregando dados: o backoff volta ao início;
                    # sem dados (ex.: câmera offline), o contador cresce e
                    # a espera entre tentativas progride
                    attempts = 0
                    self.blocks_read += 1
                    self._put_bounded(block)
            finally:
                reader.close()
            if self._stop_event.is_set():
                break
            self.reconnects += 1
            attempts += 1
            delay = min(self._cfg.reconnect_backoff_s * attempts, MAX_BACKOFF_S)
            log.warning("stream interrompido; reconectando em %.0fs (tentativa %d)",
                        delay, attempts)
            self._stop_event.wait(delay)

    def _put_bounded(self, block: bytes) -> None:
        """Insere na fila limitada; em saturação, descarta o bloco mais antigo."""
        try:
            self._out.put(block, timeout=1.0)
        except queue.Full:
            try:
                self._out.get_nowait()
                self.blocks_dropped += 1
                self._out.put_nowait(block)
            except queue.Empty:
                pass  # o consumidor esvaziou a fila entre as operações
