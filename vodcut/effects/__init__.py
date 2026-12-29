"""Effect presets. Every .py file in this folder, or in ~/.vodcut/effects, is one preset.

See "Writing an effect" in the README, and webcam_zoom.py for an example.
Files are read again for every render, so you can edit one while vodcut is running.
"""

import traceback
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import count
from pathlib import Path
from types import ModuleType

BUILT_IN = Path(__file__).parent
PERSONAL = Path.home() / ".vodcut" / "effects"


@dataclass(frozen=True)
class Rect:
    """A rectangle in source pixels."""
    x: float
    y: float
    w: float
    h: float


@dataclass
class Context:
    """What an effect knows about the stretch of video it is applied to.

    An effect that runs across a cut is called once per piece. `elapsed` is how many of its
    frames came before this piece, so use `n` rather than ffmpeg's own counters to animate.
    """
    width: int
    height: int
    fps: Fraction
    frames: int          # length of the whole effect, cuts not counted
    elapsed: int         # frames of it that came before this piece
    webcam: Rect | None  # None only if the effect doesn't set NEEDS_WEBCAM
    _ids: count = field(default_factory=count, repr=False)

    @property
    def duration(self) -> float:
        return float(self.frames / self.fps)

    def n(self, counter="n") -> str:
        """The effect's frame number as an ffmpeg expression. Some filters call the counter `on`."""
        return f"({counter}+{self.elapsed})"

    def label(self, name="tmp") -> str:
        """A unique [label], for effects that split and overlay."""
        return f"[{name}{next(self._ids)}]"

    def framing(self, rect: Rect, margin=0.0) -> Rect:
        """The smallest video-shaped rectangle that shows all of rect, kept inside the picture."""
        w = max(rect.w, rect.h * self.width / self.height) * (1 + 2 * margin)
        w = min(w, self.width)
        h = w * self.height / self.width
        x = min(max(rect.x + rect.w / 2 - w / 2, 0), self.width - w)
        y = min(max(rect.y + rect.h / 2 - h / 2, 0), self.height - h)
        return Rect(x, y, w, h)


def load() -> tuple[dict[str, ModuleType], list[str]]:
    """All presets by id (the file name), and a message for each file that failed to load."""
    found, problems = {}, []
    for folder in (BUILT_IN, PERSONAL):
        for file in sorted(folder.glob("*.py")) if folder.is_dir() else []:
            if file.name.startswith("_"):
                continue
            module = ModuleType(f"vodcut_effect_{file.stem}")
            module.__file__ = str(file)
            try:
                exec(compile(file.read_text("utf-8"), str(file), "exec"), module.__dict__)
                if not (hasattr(module, "video") or hasattr(module, "audio")):
                    raise TypeError("it defines neither video(ctx) nor audio(ctx)")
            except Exception as error:
                problems.append(f"{file.name}: {traceback.format_exception_only(error)[-1].strip()}")
                continue
            found[file.stem] = module
    return found, problems


def describe() -> dict:
    found, problems = load()
    return {
        "effects": [{"id": k, "name": getattr(m, "NAME", k.replace("_", " ").capitalize()),
                     "needsWebcam": bool(getattr(m, "NEEDS_WEBCAM", False))} for k, m in found.items()],
        "problems": problems,
    }
