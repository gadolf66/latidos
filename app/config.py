"""Configuração e validação do detector de latidos e uivos."""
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
    model_path: str = "models/yamnet.tflite"
    model_num_threads: int = 2
    hop_seconds: float = 0.48
    max_backlog_seconds: float = 10.0
    frame_ms: int = 30
    active_margin_db: float = 10.0
    background_alpha: float = 0.1
    background_spike_guard_db: float = 15.0
    bark_threshold: float = 0.5
    howl_threshold: float = 0.5
    loudness_threshold_dbfs: float = -40.0
    snr_threshold_db: float = 25.0
    detections_required: int = 2
    detection_window: int = 3
    event_end_misses: int = 3
    alert_cooldown_s: float = 60.0
    notifier: str = "none"
    ntfy_url: str = "https://ntfy.sh"
    ntfy_topic: str = ""
    ntfy_token: str = ""
    webhook_url: str = ""
    notify_timeout_s: float = 10.0
    notify_queue_max: int = 5
    notify_max_attempts: int = 3
    notify_backoff_s: float = 5.0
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
        model_path=env.get("MODEL_PATH", "models/yamnet.tflite"),
        model_num_threads=int(env.get("MODEL_NUM_THREADS", "2")),
        hop_seconds=float(env.get("HOP_SECONDS", "0.48")),
        max_backlog_seconds=float(env.get("MAX_BACKLOG_SECONDS", "10")),
        frame_ms=int(env.get("FRAME_MS", "30")),
        active_margin_db=float(env.get("ACTIVE_MARGIN_DB", "10")),
        background_alpha=float(env.get("BACKGROUND_ALPHA", "0.1")),
        background_spike_guard_db=float(env.get("BACKGROUND_SPIKE_GUARD_DB", "15")),
        bark_threshold=float(env.get("BARK_THRESHOLD", "0.5")),
        howl_threshold=float(env.get("HOWL_THRESHOLD", "0.5")),
        loudness_threshold_dbfs=float(env.get("LOUDNESS_THRESHOLD_DBFS", "-40")),
        snr_threshold_db=float(env.get("SNR_THRESHOLD_DB", "25")),
        detections_required=int(env.get("DETECTIONS_REQUIRED", "2")),
        detection_window=int(env.get("DETECTION_WINDOW", "3")),
        event_end_misses=int(env.get("EVENT_END_MISSES", "3")),
        alert_cooldown_s=float(env.get("ALERT_COOLDOWN_SECONDS", "60")),
        notifier=env.get("NOTIFIER", "none"),
        ntfy_url=env.get("NTFY_URL", "https://ntfy.sh"),
        ntfy_topic=env.get("NTFY_TOPIC", ""),
        ntfy_token=env.get("NTFY_TOKEN", ""),
        webhook_url=env.get("WEBHOOK_URL", ""),
        notify_timeout_s=float(env.get("NOTIFY_TIMEOUT_S", "10")),
        notify_queue_max=int(env.get("NOTIFY_QUEUE_MAX", "5")),
        notify_max_attempts=int(env.get("NOTIFY_MAX_ATTEMPTS", "3")),
        notify_backoff_s=float(env.get("NOTIFY_BACKOFF_S", "5")),
        log_level=env.get("LOG_LEVEL", "INFO"),
    )
