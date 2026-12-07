#!/usr/bin/env python3
"""Validação do YAMNet: inspeciona o modelo, verifica o mapa de classes e
executa inferência nos trechos rotulados dos WAVs de calibração.

Uso (dentro do container):
    python tests/run_yamnet.py
"""

import csv
import io
import sys
import time
import wave
import zipfile
import resource

import numpy as np
try:
    from ai_edge_litert.interpreter import Interpreter
except ImportError:  # fallback para CPUs sem as instruções exigidas pelo ai-edge-litert
    from tflite_runtime.interpreter import Interpreter

MODEL_PATH = "models/yamnet.tflite"
CLASS_MAP_PATH = "models/yamnet_class_map.csv"
LABELS_PATH = "samples/rotulos_20261207_172342.csv"

CLASSES_OF_INTEREST = {"Bark": 70, "Howl": 72, "Yip": 71, "Whimper (dog)": 75, "Dog": 69}

HOP_SECONDS = 0.48


def load_wav(path):
    with wave.open(path, "rb") as w:
        assert w.getnchannels() == 1, "esperado mono"
        assert w.getsampwidth() == 2, "esperado 16-bit"
        sr = w.getframerate()
        pcm = w.readframes(w.getnframes())
    samples = np.frombuffer(pcm, dtype=np.int16)
    return samples, sr


def main():
    print("=== 1. Carregando modelo ===")
    t0 = time.perf_counter()
    interpreter = Interpreter(model_path=MODEL_PATH)
    interpreter.allocate_tensors()
    print(f"Carregado e alocado em {time.perf_counter() - t0:.2f}s")

    input_details = interpreter.get_input_details()
    output_details = interpreter.get_output_details()
    print("\n=== 2. Input details ===")
    for d in input_details:
        print(f"  name={d['name']} shape={d['shape']} dtype={d['dtype']} "
              f"quant={d.get('quantization')}")
    print("=== 3. Output details ===")
    for d in output_details:
        print(f"  name={d['name']} shape={d['shape']} dtype={d['dtype']}")

    win_samples = int(input_details[0]["shape"][-1])
    print(f"\nJanela do modelo: {win_samples} amostras "
          f"({win_samples / 16000:.3f}s @16kHz); hop usado: {HOP_SECONDS}s")

    print("\n=== 4. Verificação do mapa de classes ===")
    with open(CLASS_MAP_PATH, newline="") as f:
        rows = list(csv.DictReader(f))
    names = [r["display_name"] for r in rows]
    print(f"  classes no CSV: {len(names)}")
    for cls, idx in CLASSES_OF_INTEREST.items():
        ok = names[idx] == cls
        print(f"  [{idx}] CSV='{names[idx]}' esperado='{cls}' -> {'OK' if ok else 'FALHA'}")
        if not ok:
            sys.exit(1)

    with zipfile.ZipFile(MODEL_PATH) as zf:
        with zf.open("yamnet_label_list.txt") as f:
            embedded = io.TextIOWrapper(f, encoding="utf-8").read().splitlines()
    csv_names = [n.strip('"') for n in names]
    mismatches = [i for i, (a, b) in enumerate(zip(embedded, csv_names)) if a != b]
    print(f"  label list embutido vs CSV: {len(embedded)} vs {len(csv_names)} entradas; "
          f"{len(mismatches)} divergências")
    if len(embedded) != len(csv_names) or mismatches:
        print(f"  PRIMEIRAS DIVERGÊNCIAS: {[(i, embedded[i], csv_names[i]) for i in mismatches[:5]]}")
        sys.exit(1)

    print("\n=== 5. Inferência nos trechos rotulados ===")
    interpreter2 = Interpreter(model_path=MODEL_PATH)
    interpreter2.allocate_tensors()
    inp = interpreter2.get_input_details()[0]
    out = interpreter2.get_output_details()[0]

    timings = []
    rows_out = []
    with open(LABELS_PATH, newline="") as f:
        for row in csv.DictReader(f):
            wav_path = f"samples/{row['arquivo']}"
            samples, sr = load_wav(wav_path)
            t0, t1 = float(row["t_inicio_s"]), float(row["t_fim_s"])
            seg = samples[int(t0 * sr):int(t1 * sr)]
            audio = seg.astype(np.float32) / 32768.0

            hop = int(HOP_SECONDS * sr)
            bark_scores, howl_scores = [], []
            for start in range(0, max(1, len(audio) - win_samples + 1), hop):
                window = audio[start:start + win_samples]
                if len(window) < win_samples:
                    window = np.pad(window, (0, win_samples - len(window)))
                t_start = time.perf_counter()
                interpreter2.set_tensor(inp["index"], window.astype(np.float32))
                interpreter2.invoke()
                timings.append(time.perf_counter() - t_start)
                scores = interpreter2.get_tensor(out["index"])[0]
                bark_scores.append(float(scores[70]))
                howl_scores.append(float(scores[72]))

            bark, howl = np.array(bark_scores), np.array(howl_scores)
            line = (f"  {row['rotulo']:<28} {t0:>5}-{t1:<5} janelas={len(bark_scores):>2} "
                    f"bark(max/med)={bark.max():.2f}/{np.median(bark):.2f} "
                    f"howl(max/med)={howl.max():.2f}/{np.median(howl):.2f}")
            print(line)
            rows_out.append((row["rotulo"], round(float(bark.max()), 3), round(float(np.median(bark)), 3),
                             round(float(howl.max()), 3), round(float(np.median(howl)), 3)))

    print("\n=== 6. Tempo de inferência e memória ===")
    t = np.array(timings)
    print(f"  inferências: {len(t)} | média {t.mean()*1000:.1f} ms | "
          f"mediana {np.median(t)*1000:.1f} ms | máx {t.max()*1000:.1f} ms")
    print(f"  p95 {np.percentile(t, 95)*1000:.1f} ms | orçamento por hop de 0.48s: 480 ms")
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(f"  RSS máx do processo: {rss_kb/1024:.1f} MB")

    print("\n=== RESUMO CSV ===")
    print("rotulo,bark_max,bark_mediana,howl_max,howl_mediana")
    for r in rows_out:
        print(",".join(str(x) for x in r))


if __name__ == "__main__":
    main()
