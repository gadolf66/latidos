"""Adaptação da entrada e inferência YAMNet.

- O modelo recebe PCM mono 16 kHz: janela única de 15600 amostras
  float32 (0,975 s), sem dimensão de batch.
- A conversão int16 -> float32 é sempre s/32768.0; nunca se normaliza
  a janela pelo próprio pico (preserva a diferença de intensidade).
"""
from __future__ import annotations

import logging

import numpy as np

log = logging.getLogger("model")

INDEX_BARK = 70
INDEX_HOWL = 72
NUM_CLASSES = 521


def _load_interpreter_class():
    try:
        from ai_edge_litert.interpreter import Interpreter
    except ImportError:
        from tflite_runtime.interpreter import Interpreter
    return Interpreter


class YamnetModel:
    """Wrapper do YAMNet com validação de assinatura do modelo."""

    def __init__(self, model_path: str, num_threads: int = 2):
        interpreter_cls = _load_interpreter_class()
        kwargs = {"model_path": model_path}
        if num_threads:
            kwargs["num_threads"] = num_threads
        self._interp = interpreter_cls(**kwargs)
        self._interp.allocate_tensors()

        inp = self._interp.get_input_details()[0]
        out = self._interp.get_output_details()[0]
        if inp["dtype"] != np.float32:
            raise ValueError(f"esperado input float32, veio {inp['dtype']}")
        if len(inp["shape"]) != 1:
            raise ValueError(f"esperado input 1-D (sem batch), veio shape {inp['shape']}")
        if int(out["shape"][-1]) != NUM_CLASSES:
            raise ValueError(f"esperado {NUM_CLASSES} classes, veio {out['shape']}")

        self.window_samples = int(inp["shape"][0])
        self._input_index = inp["index"]
        self._output_index = out["index"]
        log.info("modelo carregado: janela=%d amostras (%.3fs), %d classes",
                 self.window_samples, self.window_samples / 16000, NUM_CLASSES)

    def infer(self, window: np.ndarray) -> np.ndarray:
        """Recebe float32 [window_samples] em [-1, 1]; retorna scores [521]."""
        if window.dtype != np.float32 or window.shape != (self.window_samples,):
            raise ValueError(f"janela inválida: dtype={window.dtype} shape={window.shape}")
        self._interp.set_tensor(self._input_index, window)
        self._interp.invoke()
        scores = self._interp.get_tensor(self._output_index)[0]
        return scores


class StreamWindowor:
    """Consome bytes PCM int16 e produz janelas sobrepostas de int16.

    Cada janela tem window_samples; a cada feed são emitidas zero ou mais
    janelas, avançando hop_samples entre elas. O restante fica em buffer.
    """

    def __init__(self, window_samples: int, hop_samples: int):
        if not (0 < hop_samples < window_samples):
            raise ValueError("hop deve ser menor que a janela")
        self.window_samples = window_samples
        self.hop_samples = hop_samples
        self._buf = bytearray()

    def feed(self, pcm: bytes) -> list[np.ndarray]:
        self._buf += pcm
        w_bytes = self.window_samples * 2
        h_bytes = self.hop_samples * 2
        windows = []
        while len(self._buf) >= w_bytes:
            arr = np.frombuffer(bytes(self._buf[:w_bytes]), dtype=np.int16)
            windows.append(arr.copy())
            del self._buf[:h_bytes]
        return windows

    @property
    def buffered_samples(self) -> int:
        return len(self._buf) // 2
