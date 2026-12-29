"""Find speech with the Silero VAD model, and turn it into sections to keep."""

import subprocess
import tempfile
from pathlib import Path

import numpy as np

from .media import Media, MediaError

RATE = 16000
WINDOW = 512            # samples per model step, fixed by the model
CONTEXT = 64            # samples of the previous window the model also wants
STEP = WINDOW / RATE    # 0.032 s
MODEL = Path(__file__).parent / "models" / "silero_vad.onnx"

DEFAULTS = {
    "threshold": 0.5,     # how sure the model must be that it hears speech
    "min_silence": 0.7,   # shorter pauses than this stay in
    "min_speech": 0.15,   # shorter blips than this are ignored
    "pad_before": 0.15,   # extra kept before speech
    "pad_after": 0.25,    # extra kept after speech
}


def analyse(media: Media, on_progress=None):
    """Return (speech probability, waveform peak), one uint8 of each per STEP seconds."""
    import onnxruntime

    options = onnxruntime.SessionOptions()
    options.inter_op_num_threads = options.intra_op_num_threads = 1
    options.log_severity_level = 3
    session = onnxruntime.InferenceSession(str(MODEL), options, providers=["CPUExecutionProvider"])
    state = np.zeros((2, 1, 128), np.float32)
    rate = np.array(RATE, np.int64)
    frame = np.zeros((1, CONTEXT + WINDOW), np.float32)
    probabilities, peaks = bytearray(), bytearray()
    total = max(1, int(media.duration / STEP))

    with tempfile.TemporaryFile() as errors:
        # first_pts/async keep audio time equal to video time across gaps in the VOD.
        process = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-nostdin", "-i", str(media.file), "-map", "0:a:0",
             "-af", f"aresample={RATE}:async=1:first_pts=0", "-ac", "1", "-f", "s16le", "pipe:1"],
            stdout=subprocess.PIPE, stderr=errors)
        try:
            while chunk := process.stdout.read(WINDOW * 2):
                samples = np.zeros(WINDOW, np.float32)
                data = np.frombuffer(chunk[:len(chunk) // 2 * 2], np.int16)
                samples[:len(data)] = data / 32768
                frame[0, :CONTEXT] = frame[0, -CONTEXT:].copy()
                frame[0, CONTEXT:] = samples
                out, state = session.run(None, {"input": frame, "state": state, "sr": rate})
                probabilities.append(round(float(out[0, 0]) * 255))
                peaks.append(round(min(1.0, float(np.abs(samples).max())) * 255))
                if on_progress and len(peaks) % 2000 == 0:
                    on_progress(min(1.0, len(peaks) / total))
            code = process.wait()
        except BaseException:
            process.kill()
            process.wait()
            raise
        finally:
            process.stdout.close()
        if code:
            errors.seek(0)
            raise MediaError("ffmpeg couldn't read the audio:\n" + errors.read().decode("utf-8", "replace")[-3000:])
    return np.frombuffer(bytes(probabilities), np.uint8), np.frombuffer(bytes(peaks), np.uint8)


def find_sections(probabilities, duration: float, settings: dict) -> list[tuple[float, float]]:
    """Turn per-step speech probabilities into (start, end) times worth keeping."""
    s = {**DEFAULTS, **settings}
    p = np.asarray(probabilities, np.float32) / 255
    enter, leave = s["threshold"], max(0.01, s["threshold"] - 0.15)

    # Speech starts at `enter` and only stops below `leave`, so it doesn't flicker.
    runs, start = [], None
    for i in np.flatnonzero(np.diff(np.r_[-1, np.where(p >= enter, 2, np.where(p >= leave, 1, 0))])):
        level = 2 if p[i] >= enter else 1 if p[i] >= leave else 0
        if start is None and level == 2:
            start = i
        elif start is not None and level == 0:
            runs.append((start * STEP, i * STEP))
            start = None
    if start is not None:
        runs.append((start * STEP, len(p) * STEP))

    def merge(spans, gap):
        merged = []
        for a, b in spans:
            if merged and a - merged[-1][1] < gap:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        return merged

    # Join first, so a word said in short bursts isn't dropped as blips.
    runs = [r for r in merge(runs, 0.1) if r[1] - r[0] >= s["min_speech"]]
    runs = merge(runs, s["min_silence"])
    padded = [(max(0.0, a - s["pad_before"]), min(duration, b + s["pad_after"])) for a, b in runs]
    return [(round(a, 3), round(b, 3)) for a, b in merge(padded, 0.001) if b > a]
