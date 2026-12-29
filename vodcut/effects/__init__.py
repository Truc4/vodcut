"""Effect presets. Every .py file in this folder, or in ~/.vodcut/effects, is one preset.

See "Writing an effect" in the README, and zoom.py for an example.
Files are read again for every render, so you can edit one while vodcut is running.
"""

import re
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


def _mix(a, b, amount):
    """a when amount is 0, b when it is 1. Each may be a number or an ffmpeg expression."""
    if all(isinstance(v, (int, float)) for v in (a, b, amount)):
        return a + (b - a) * amount
    return f"({_text(a)}*(1-{_text(amount)})+{_text(b)}*{_text(amount)})"


def _text(v):
    return f"{v:.4f}" if isinstance(v, (int, float)) else f"({v})"


@dataclass(frozen=True)
class View:
    """The part of the picture that fills the screen. Its numbers may be ffmpeg expressions of n."""
    x: float | str
    y: float | str
    w: float | str
    h: float | str

    def toward(self, rect: Rect, amount=1) -> "View":
        """Move to rect: amount 0 stays here, 1 arrives."""
        return View(_mix(self.x, rect.x, amount), _mix(self.y, rect.y, amount),
                    _mix(self.w, rect.w, amount), _mix(self.h, rect.h, amount))

    def closer(self, zoom: float, pin: tuple[float, float], amount=1) -> "View":
        """Magnify by zoom (1.05 is 5%). pin, from Context.pin, is the spot that holds still."""
        def shrink(size):
            if isinstance(size, (int, float)) and isinstance(amount, (int, float)):
                return size / (1 + (zoom - 1) * amount)
            return f"({_text(size)}/(1+{zoom - 1:.5f}*{_text(amount)}))"

        def shift(start, size, smaller, at):
            if all(isinstance(v, (int, float)) for v in (start, size, smaller)):
                return start + (size - smaller) * at
            return f"({_text(start)}+({_text(size)}-{_text(smaller)})*{at:.5f})"
        w, h = shrink(self.w), shrink(self.h)
        return View(shift(self.x, self.w, w, pin[0]), shift(self.y, self.h, h, pin[1]), w, h)

    def filters(self, width, height) -> list[str]:
        parts = (self.x, self.y, self.w, self.h)
        if parts == (0, 0, width, height):
            return []
        if all(isinstance(v, (int, float)) for v in parts):
            return [f"crop={self.w:.0f}:{self.h:.0f}:{self.x:.0f}:{self.y:.0f}:exact=1,scale={width}:{height}:flags=lanczos"]
        # perspective moves by fractions of a pixel, so slow moves don't jitter like zoompan's do.
        # It counts frames in `on`, starting from 1.
        x, y, w, h = (re.sub(r"\bn\b", "(on-1)", _text(v)) for v in parts)
        return [f"perspective=x0='{x}':y0='{y}':x1='{x}+{w}':y1='{y}':x2='{x}':y2='{y}+{h}':x3='{x}+{w}':y3='{y}+{h}'"
                ":interpolation=cubic:sense=source:eval=frame"]


@dataclass
class Context:
    """What an effect knows about the stretch of video it is applied to.

    An effect that runs across a cut or a change of scene is called once per piece. `elapsed` is
    how many of its frames came before this piece, so animate with `n()` or `ease()`.
    """
    width: int
    height: int
    fps: Fraction
    frames: int             # length of the whole effect, cuts not counted
    elapsed: int            # frames of it that came before this piece
    boxes: dict[str, Rect]  # everything drawn in this scene's layout, by name
    box: Rect | None        # the box this effect is aimed at
    cut: int                # how many cuts come before this piece in the finished video
    _ids: count = field(default_factory=count, repr=False)

    @property
    def duration(self) -> float:
        return float(self.frames / self.fps)

    def n(self) -> str:
        """The effect's frame number, as an ffmpeg expression."""
        return f"(n+{self.elapsed})"

    def ease(self, seconds_in: float, seconds_out: float = 0) -> str:
        """An expression that goes softly from 0 to 1, and back to 0 at the end if seconds_out is set."""
        def soft(p):
            return f"({p}*{p}*(3-2*{p}))"
        def steps(seconds, share):
            return max(1, round(min(seconds, self.duration * share) * self.fps))
        share = 0.5 if seconds_out else 1
        rise = soft(f"min({self.n()}/{steps(seconds_in, share)},1)")
        if not seconds_out:
            return rise
        return f"({rise}*{soft(f'clip(({self.frames}-1-{self.n()})/{steps(seconds_out, share)},0,1)')})"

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

    def pin(self, rect: Rect | None) -> tuple[float, float]:
        """The spot to grow around so that rect stays completely visible. The centre without a rect.

        A box in a corner is pinned to that corner, a centred one to the middle.
        """
        def at(start, size, whole):
            return 0.5 if whole - size < 1 else min(max(start / (whole - size), 0.0), 1.0)
        if rect is None:
            return 0.5, 0.5
        return at(rect.x, rect.w, self.width), at(rect.y, rect.h, self.height)


HOOKS = ("video", "camera", "screen", "audio")


def name_of(id: str, preset) -> str:
    return getattr(preset, "NAME", id.replace("_", " ").capitalize())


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
                if not any(hasattr(module, hook) for hook in HOOKS):
                    raise TypeError("it defines none of: " + ", ".join(HOOKS))
                if getattr(module, "BOX", None) not in (None, "required", "optional"):
                    raise ValueError('BOX must be "required" or "optional"')
            except Exception as error:
                problems.append(f"{file.name}: {traceback.format_exception_only(error)[-1].strip()}")
                continue
            found[file.stem] = module
    return found, problems


def describe() -> dict:
    found, problems = load()
    return {
        "effects": [{"id": k, "name": name_of(k, m), "box": getattr(m, "BOX", None)} for k, m in found.items()],
        "problems": problems,
    }
