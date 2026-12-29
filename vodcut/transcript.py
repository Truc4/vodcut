"""Words with their times, from Whisper running on this computer."""

import json
import os
import re
import subprocess
from pathlib import Path

import numpy as np

from . import speech
from .media import Cancelled, Media, MediaError

RATE = 16000
CHUNK = 120.0  # seconds handed to Whisper at a time; also how often progress is saved


def _read_audio(media: Media, start: float, end: float) -> np.ndarray:
    done = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(media.file),
         "-map", "0:a:0", "-af", f"aresample={RATE}:async=1:first_pts=0", "-ac", "1", "-f", "s16le", "pipe:1"],
        capture_output=True)
    if done.returncode:
        raise MediaError("ffmpeg couldn't read the audio:\n" + done.stderr.decode("utf-8", "replace")[-3000:])
    return np.frombuffer(done.stdout, np.int16).astype(np.float32) / 32768


def _load_model(name: str, device: str):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise MediaError('Subtitles need one more package. Run: pip install faster-whisper')
    try:
        return WhisperModel(name, device=device, compute_type="int8" if device == "cpu" else "auto")
    except Exception as error:
        raise MediaError(f"Couldn't load the Whisper model '{name}'. The first use needs internet to download it.\n{error}")


def chunks(spans, longest=CHUNK):
    """Group speech into stretches of about `longest` seconds, only ever split at a pause."""
    grouped = []
    for a, b in spans:
        if grouped and b - grouped[-1][0] <= longest:
            grouped[-1][1] = b
        else:
            grouped.append([a, b])
    return grouped


def transcribe(media: Media, probabilities, model_name: str, on_progress, cancel) -> list[dict]:
    spans = chunks(speech.find_sections(probabilities, media.duration, {"threshold": 0.35}))
    model = _load_model(model_name, "auto")
    words, total, done, language = [], sum(b - a for a, b in spans) or 1, 0.0, None

    def listen(audio, offset, length):
        segments, info = model.transcribe(
            audio, language=language, word_timestamps=True, vad_filter=True, condition_on_previous_text=False)
        found = []
        for segment in segments:  # lazy: the work happens here
            if cancel.is_set():
                raise Cancelled()
            for w in segment.words or []:
                if text := w.word.strip():
                    found.append({"start": round(offset + float(w.start), 3), "end": round(offset + float(w.end), 3), "text": text})
            on_progress(min(1.0, (done + min(length, segment.end)) / total))
        return found, info

    for a, b in spans:
        if cancel.is_set():
            raise Cancelled()
        audio = _read_audio(media, a, b)
        try:
            found, info = listen(audio, a, b - a)
        except RuntimeError as error:
            if done:
                raise MediaError(f"Whisper failed: {error}")
            # A graphics card without the CUDA libraries only fails on first use.
            print(f"Whisper can't use the graphics card ({error}); using the processor.")
            model = _load_model(model_name, "cpu")
            found, info = listen(audio, a, b - a)
        if found and language is None and info.language_probability > 0.8:
            language = info.language  # stick to it, so one mumble doesn't switch languages
        words += found
        done += b - a
        on_progress(done / total)
    # Whisper's times can touch or cross slightly; everything after this expects order.
    words.sort(key=lambda w: w["start"])
    for i, w in enumerate(words):
        w["end"] = max(w["start"] + 0.02, w["end"])
        if i + 1 < len(words):
            w["end"] = max(w["start"] + 0.01, min(w["end"], words[i + 1]["start"]))
    return words


def save(file: Path, words):
    partial = file.with_suffix(".partial")
    partial.write_text(json.dumps(words, ensure_ascii=False), "utf-8")
    os.replace(partial, file)


def load(file: Path) -> list[dict] | None:
    return json.loads(file.read_text("utf-8")) if file.exists() else None


# ---------- subtitles ----------

MAX_CHARS = 42      # per subtitle
MAX_SECONDS = 5.0
PAUSE = 0.6         # a pause this long starts a new subtitle
LINGER = 0.3        # keep a subtitle up this long after its last word

# Size, margins and outline are for a 1080-pixel-high picture and scale with it.
STYLE = {"font": "Arial", "size": 64, "outline": 4, "margin": 70}


def cues(words, corrections: dict, spans) -> list[dict]:
    """Group the words inside the kept (start, end) spans into subtitles, in source time."""
    result, i = [], 0
    for start, end in spans:
        current = None
        while i < len(words) and (words[i]["start"] + words[i]["end"]) / 2 < start:
            i += 1
        while i < len(words) and (words[i]["start"] + words[i]["end"]) / 2 < end:
            w, text = words[i], corrections.get(str(i), words[i]["text"]).strip()
            i += 1
            if not text:
                continue
            a, b = max(start, w["start"]), min(end, w["end"])
            if current and (len(current["text"]) + 1 + len(text) > MAX_CHARS or a - current["end"] > PAUSE
                            or b - current["start"] > MAX_SECONDS or re.search(r"[.!?…]$", current["text"])):
                current = None
            if current:
                current["text"] += " " + text
                current["end"] = b
            else:
                current = {"start": a, "end": b, "text": text, "limit": end}
                result.append(current)
    for this, following in zip(result, result[1:] + [None]):
        limit = this.pop("limit")
        if following and following["start"] >= this["start"]:
            limit = min(limit, following["start"])
        this["end"] = max(this["end"], min(this["end"] + LINGER, limit))
    return result


def _stamp(seconds, separator, digits):
    scale = 10 ** digits
    n = max(0, round(seconds * scale))
    s = n // scale
    return s // 3600, s // 60 % 60, s % 60, separator, n % scale


def srt(items) -> str:
    """items: (start, end, text) in output time."""
    def t(seconds):
        return "%02d:%02d:%02d%s%03d" % _stamp(seconds, ",", 3)
    return "".join(f"{n}\n{t(a)} --> {t(b)}\n{text}\n\n" for n, (a, b, text) in enumerate(items, 1))


def ass(items, width, height) -> str:
    def t(seconds):
        return "%d:%02d:%02d%s%02d" % _stamp(seconds, ".", 2)
    k = height / 1080
    head = (
        f"[Script Info]\nScriptType: v4.00+\nPlayResX: {width}\nPlayResY: {height}\nWrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\n"
        f"Style: Default,{STYLE['font']},{STYLE['size'] * k:.1f},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,"
        f"100,100,0,0,1,{STYLE['outline'] * k:.1f},0,2,{60 * k:.0f},{60 * k:.0f},{STYLE['margin'] * k:.0f},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")

    def clean(text):  # braces and backslashes are commands in this format
        return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")
    return head + "".join(f"Dialogue: 0,{t(a)},{t(b)},Default,,0,0,0,,{clean(text)}\n" for a, b, text in items)
