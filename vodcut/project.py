"""The saved edit: which sections to keep, the effects, and what is where in the picture.

Lives in "<video name>.vodcut/" next to the video, with the caches that belong to it.
"""

import json
import math
import os
from pathlib import Path

import numpy as np

from . import speech
from .media import Media, MediaError

MIN_LENGTH = 0.05


def folder_for(video: Path) -> Path:
    return video.with_name(video.name + ".vodcut")


def new_sections(spans) -> list[dict]:
    return [{"start": a, "end": b, "keep": True} for a, b in spans]


def _number(value, low, high, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} must be a number")
    if not low <= value <= high:
        raise ValueError(f"{what} must be between {low:g} and {high:g}, not {value:g}")
    return float(value)


def check_settings(raw: dict) -> dict:
    limits = {"threshold": (0.05, 0.99), "min_silence": (0, 60), "min_speech": (0, 10),
              "pad_before": (0, 10), "pad_after": (0, 10)}
    return {k: _number(raw.get(k, speech.DEFAULTS[k]), *limits[k], k) for k in speech.DEFAULTS}


def _rect(rect, what):
    if len(rect) != 4:
        raise ValueError(f"{what} must be [x, y, width, height]")
    x, y, w, h = (_number(v, 0, 1, what) for v in rect)
    if w < 0.01 or h < 0.01 or x + w > 1.001 or y + h > 1.001:
        raise ValueError(f"{what} doesn't fit in the picture")
    return [x, y, w, h]


def _from_webcams(raw: dict) -> dict:
    """Projects saved before layouts existed had a list of webcams, chosen per effect."""
    webcams = raw["webcams"]
    main = next(iter(webcams), None)
    scenes, used = [], []
    for e in raw.get("effects", []):
        if e.get("webcam") in webcams and e["webcam"] != main:
            scenes += [{"start": e["start"], "layout": e["webcam"]}, {"start": e["end"], "layout": main}]
        renamed = {"webcam_zoom": "zoom", "webcam_punch": "punch_in"}.get(e["preset"], e["preset"])
        used.append({"preset": renamed, "start": e["start"], "end": e["end"], "box": "webcam"})
    layouts = {name: {"webcam": rect} for name, rect in webcams.items()}
    return {**{k: v for k, v in raw.items() if k != "webcams"}, "layouts": layouts, "scenes": scenes, "effects": used}


def check(raw: dict, duration: float) -> dict:
    """Validate a project and return a clean copy. Raises ValueError."""
    if "webcams" in raw:
        raw = _from_webcams(raw)
    layouts = {str(name): {str(box): _rect(rect, f"the {box} box") for box, rect in boxes.items()}
               for name, boxes in raw.get("layouts", {}).items()} or {"Main": {}}
    # Each scene lasts until the next one starts, and the first starts the video.
    scenes = []
    for s in sorted(raw.get("scenes", []), key=lambda s: s["start"]):
        if s["layout"] not in layouts:
            raise ValueError(f"there is no layout called {s['layout']}")
        start = _number(s["start"], 0, duration + 0.1, "scene start")
        if scenes and scenes[-1]["start"] == start:
            scenes.pop()
        if not scenes or scenes[-1]["layout"] != s["layout"]:
            scenes.append({"start": start, "layout": s["layout"]})
    if not scenes or scenes[0]["start"] > 0:
        scenes.insert(0, {"start": 0.0, "layout": next(iter(layouts))})
    sections = []
    for s in raw["sections"]:
        start = _number(s["start"], 0, duration + 0.1, "section start")
        end = _number(s["end"], 0, duration + 0.1, "section end")
        if end <= start:
            raise ValueError(f"section at {start:.2f}s ends before it starts")
        sections.append({"start": start, "end": end, "keep": bool(s.get("keep", True))})
    sections.sort(key=lambda s: s["start"])
    kept = [s for s in sections if s["keep"]]
    for a, b in zip(kept, kept[1:]):
        if b["start"] < a["end"] - 0.001:
            raise ValueError(f"sections overlap at {b['start']:.2f}s")
    used = []
    for e in raw.get("effects", []):
        start = _number(e["start"], 0, duration + 0.1, "effect start")
        end = _number(e["end"], 0, duration + 0.1, "effect end")
        if end <= start:
            raise ValueError(f"effect at {start:.2f}s ends before it starts")
        box = e.get("box")
        used.append({"preset": str(e["preset"]), "start": start, "end": end, "box": str(box) if box else None})
    used.sort(key=lambda e: e["start"])
    corrections = {str(int(k)): str(v) for k, v in raw.get("corrections", {}).items()}
    return {"version": 1, "settings": check_settings(raw.get("settings", {})),
            "layouts": layouts, "scenes": scenes, "sections": sections, "effects": used,
            "subtitles": bool(raw.get("subtitles", False)), "corrections": corrections}


class Store:
    """Reads and writes the project folder of one video."""

    def __init__(self, media: Media):
        self.media = media
        self.folder = folder_for(media.path)
        self.file = self.folder / "project.json"
        self.transcript = self.folder / "transcript.json"
        try:
            self.folder.mkdir(exist_ok=True)
        except OSError as error:
            raise MediaError(f"Can't create {self.folder}: {error}")

    def analysis(self, on_progress=None):
        """Speech probabilities and waveform peaks, computed once per video."""
        stat = self.media.path.stat()
        file = self.folder / f"analysis-{stat.st_size}-{stat.st_mtime_ns}.npz"
        if file.exists():
            with np.load(file) as saved:
                return saved["speech"], saved["peaks"]
        probabilities, peaks = speech.analyse(self.media, on_progress)
        partial = file.with_suffix(".partial.npz")
        np.savez_compressed(partial, speech=probabilities, peaks=peaks)
        os.replace(partial, file)
        return probabilities, peaks

    def load(self) -> dict | None:
        if not self.file.exists():
            return None
        try:
            return check(json.loads(self.file.read_text("utf-8")), self.media.duration)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise MediaError(f"{self.file} is damaged ({error}). Fix it, or delete it to start over.")

    def save(self, project: dict) -> dict:
        project = check(project, self.media.duration)
        partial = self.file.with_suffix(".partial")
        partial.write_text(json.dumps(project, indent=1), "utf-8")
        os.replace(partial, self.file)
        return project

    def detect(self, probabilities, settings: dict) -> list[dict]:
        return new_sections(speech.find_sections(probabilities, self.media.duration, settings))
