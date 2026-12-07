"""Testes da captura contínua: leitura parcial de blocos, EOF, timeout,
fila limitada, máscara de credenciais e montagem do comando FFmpeg."""
from __future__ import annotations

import os
import queue
import tempfile
import time
import unittest
import wave

from app.audio import AudioCapture, FFmpegPcmReader, build_ffmpeg_cmd
from app.config import Config, load, mask_credentials

CFG = Config(rtsp_url="rtsp://usuario:senha@192.168.1.20:554/stream2")


def sine_wav(seconds: float, rate: int = 16000) -> str:
    import math
    import struct

    path = tempfile.mktemp(suffix=".wav")
    n = int(seconds * rate)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / rate)))
            for i in range(n)
        )
        w.writeframes(frames)
    return path


def wav_to_pcm_cmd(wav_path: str, block_bytes: int = 4096) -> tuple[list[str], FFmpegPcmReader]:
    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-i", wav_path,
        "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
        "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1",
    ]
    return cmd, FFmpegPcmReader(cmd, block_bytes=block_bytes, read_timeout_s=10.0)


class TestMaskCredentials(unittest.TestCase):
    def test_mascara_url_com_credenciais(self):
        url = "rtsp://gustavo:supersecreta@192.168.1.20:554/stream2"
        masked = mask_credentials(url)
        self.assertEqual(masked, "rtsp://***@192.168.1.20:554/stream2")
        self.assertNotIn("supersecreta", masked)
        self.assertNotIn("gustavo", masked)

    def test_url_sem_credenciais_inalterada(self):
        url = "rtsp://192.168.1.20:554/stream2"
        self.assertEqual(mask_credentials(url), url)


class TestBuildCmd(unittest.TestCase):
    def test_comando_ffmpeg(self):
        cmd = build_ffmpeg_cmd(CFG)
        self.assertIn("-nostdin", cmd)
        self.assertIn("-rtsp_transport", cmd)
        self.assertEqual(cmd[cmd.index("-rtsp_transport") + 1], "tcp")
        self.assertIn("-map", cmd)
        self.assertEqual(cmd[cmd.index("-map") + 1], "0:a:0")
        self.assertIn("-vn", cmd)
        self.assertEqual(cmd[cmd.index("-ar") + 1], "16000")
        self.assertIn("pcm_s16le", cmd)
        self.assertIn("pipe:1", cmd)
        self.assertIn(CFG.rtsp_url, cmd)


class TestReader(unittest.TestCase):
    def test_blocos_completos_e_eof(self):
        wav = sine_wav(2.0)
        try:
            cmd, reader = wav_to_pcm_cmd(wav)
            reader.open()
            blocks = []
            while True:
                block = reader.read_block()
                if block is None:
                    break
                blocks.append(block)
            reader.close()
            total = sum(len(b) for b in blocks)
            self.assertTrue(all(len(b) == 4096 for b in blocks))
            self.assertGreaterEqual(len(blocks), 15)          # 64000 bytes -> 15 blocos
            self.assertLessEqual(64000 - total, 4096)         # restante é cauda parcial
        finally:
            os.unlink(wav)

    def test_timeout_sem_dados(self):
        # sleep não produz dados e permanece vivo — exercita o timeout de leitura
        reader = FFmpegPcmReader(["sleep", "30"], block_bytes=4096, read_timeout_s=0.5)
        reader.open()
        t0 = time.monotonic()
        block = reader.read_block()
        elapsed = time.monotonic() - t0
        reader.close()
        self.assertIsNone(block)
        self.assertGreaterEqual(elapsed, 0.5)
        self.assertLess(elapsed, 5.0)

    def test_processo_morto_retorna_none(self):
        reader = FFmpegPcmReader(["false"], block_bytes=4096, read_timeout_s=5.0)
        reader.open()
        self.assertIsNone(reader.read_block())
        reader.close()


class TestBoundedQueue(unittest.TestCase):
    def test_fila_limitada_descarta_mais_antigo(self):
        q: "queue.Queue[bytes]" = queue.Queue(maxsize=4)
        stop = __import__("threading").Event()
        cap = AudioCapture(CFG, q, stop)
        for i in range(10):
            cap._put_bounded(b"x" * 4096)
        self.assertEqual(q.qsize(), 4)
        self.assertEqual(cap.blocks_dropped, 6)


class TestConfig(unittest.TestCase):
    def test_sem_url_obrigatoria(self):
        with self.assertRaises(ValueError):
            load({})

    def test_padroes(self):
        cfg = load({"RTSP_URL": "rtsp://u:p@h/stream2"})
        self.assertEqual(cfg.sample_rate, 16000)
        self.assertEqual(cfg.rtsp_transport, "tcp")
        self.assertIn("***", cfg.masked_url)


if __name__ == "__main__":
    unittest.main()
