"""Configuração e validação do detector de latidos."""
from __future__ import annotations

import os
from dataclasses import dataclass


def mask_credentials(url: str) -> str:
    """Remove usuário e senha de uma URL para uso em logs."""
    if "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    if "@" not in rest:
        return url
    _userinfo, host = rest.split("@", 1)
    return f"{scheme}://***@{host}"


@dataclass(frozen=True)
class Config:
    rtsp_url: str
    rtsp_transport: str = "tcp"
    sample_rate: int = 16000
    channels: int = 1
    block_bytes: int = 4096
    queue_max_blocks: int = 64
    reconnect_backoff_s: float = 5.0
    read_timeout_s: float = 15.0
    log_level: str = "INFO"

    @property
    def masked_url(self) -> str:
        return mask_credentials(self.rtsp_url)


def load(env: dict | None = None) -> Config:
    env = os.environ if env is None else env
    url = env.get("RTSP_URL", "").strip()
    if not url:
        raise ValueError("RTSP_URL é obrigatória (ex.: rtsp://usuario:senha@ip:554/stream2)")
    return Config(
        rtsp_url=url,
        rtsp_transport=env.get("RTSP_TRANSPORT", "tcp"),
        sample_rate=int(env.get("AUDIO_SAMPLE_RATE", "16000")),
        block_bytes=int(env.get("BLOCK_BYTES", "4096")),
        queue_max_blocks=int(env.get("QUEUE_MAX_BLOCKS", "64")),
        reconnect_backoff_s=float(env.get("RECONNECT_BACKOFF_S", "5")),
        read_timeout_s=float(env.get("READ_TIMEOUT_S", "15")),
        log_level=env.get("LOG_LEVEL", "INFO"),
    )
