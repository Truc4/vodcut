"""Turn a project into a video file.

Each clip (a kept section, or part of one between effect changes) is rendered on its own to an exact number of frames plus raw audio. The
video parts are then joined without re-encoding, and the audio is cut to the exact same
length and encoded once, so sound can't drift from picture however many cuts there are.
"""

import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import effects, transcript
from .media import Cancelled, Media, MediaError, has_subtitles, run_ffmpeg

AUDIO_RATE = 48000
FADE = 240  # samples (5 ms) at each cut, so cuts don't click

ENCODERS = {
    "x264": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19"],
    "nvenc": ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"],
    "videotoolbox": ["-c:v", "h264_videotoolbox", "-q:v", "65"],
    "qsv": ["-c:v", "h264_qsv", "-global_quality", "21"],
    "amf": ["-c:v", "h264_amf", "-rc", "cqp", "-qp_i", "20", "-qp_p", "22"],
}
QUICK = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "24"]


@dataclass
class Applied:
    """One effect, as seen by one clip."""
    preset: str
    webcam: list | None
    elapsed: int
    total: int


@dataclass
class Clip:
    """A run of source frames in which the same effects apply throughout."""
    first: int
    frames: int
    effects: list[Applied]
    fade_in: bool = True    # False where it continues straight from the clip before
    fade_out: bool = True

    @property
    def end(self):
        return self.first + self.frames


def kept_frames(media: Media, project: dict) -> list[tuple[int, int]]:
    """Kept sections as (first, end) frame numbers. Sections that touch become one."""
    last, runs = max(1, int(media.duration * media.fps)), []
    for s in project["sections"]:
        if not s["keep"]:
            continue
        first = max(runs[-1][1] if runs else 0, round(s["start"] * media.fps))
        end = min(last, round(s["end"] * media.fps))
        if end > first:
            if runs and runs[-1][1] == first:
                runs[-1] = (runs[-1][0], end)
            else:
                runs.append((first, end))
    return runs


def clips_of(media: Media, project: dict, only: tuple[float, float] | None = None) -> list[Clip]:
    """Split what is kept wherever an effect starts or stops. only=(start, end) limits it to a range."""
    webcams = project["webcams"]
    fallback = next(iter(webcams.values()), None)
    runs = kept_frames(media, project)
    spans = []
    for e in project["effects"]:
        first, end = round(e["start"] * media.fps), round(e["end"] * media.fps)
        inside = [(max(a, first), min(b, end)) for a, b in runs if a < end and first < b]
        spans.append((first, end, inside, e))
    if only:
        first, end = (round(t * media.fps) for t in only)
        runs = [(max(a, first), min(b, end)) for a, b in runs if a < end and first < b]
    clips = []
    for a, b in runs:
        marks = sorted({a, b, *(m for first, end, _, _ in spans for m in (first, end) if a < m < b)})
        for x, y in zip(marks, marks[1:]):
            applied = [
                Applied(e["preset"], webcams.get(e["webcam"], fallback),
                        sum(min(q, x) - p for p, q in inside if p < x), sum(q - p for p, q in inside))
                for first, end, inside, e in spans if first <= x < end]
            clips.append(Clip(x, y - x, applied, x == a, y == b))
    return clips


def subtitles_in_output(cues, runs, fps):
    """Move (source time) cues to where they end up in the finished video."""
    result, before, i = [], 0, 0
    for first, end in runs:
        while i < len(cues) and cues[i]["start"] * fps < end - 0.5:
            c = cues[i]
            shift = float((before - first) / fps)
            result.append((max(float(before / fps), c["start"] + shift), min(c["end"], float(end / fps)) + shift, c["text"]))
            i += 1
        before += end - first
    return result


def _chains(media: Media, clip: Clip, presets: dict) -> tuple[list[str], list[str]]:
    w, h = media.width, media.height
    video, audio = [], []
    for a in clip.effects:
        preset = presets.get(a.preset)
        if preset is None:
            raise MediaError(f"There is no working effect called '{a.preset}'.")
        webcam = effects.Rect(a.webcam[0] * w, a.webcam[1] * h, a.webcam[2] * w, a.webcam[3] * h) if a.webcam else None
        if getattr(preset, "NEEDS_WEBCAM", False) and webcam is None:
            raise MediaError(f"The effect '{a.preset}' needs a webcam position. Draw one first.")
        context = effects.Context(w, h, media.fps, a.total, a.elapsed, webcam)
        for kind, chains in (("video", video), ("audio", audio)):
            if hasattr(preset, kind):
                try:
                    chain = getattr(preset, kind)(context)
                except Exception as error:
                    raise MediaError(f"The effect '{a.preset}' crashed: {type(error).__name__}: {error}")
                if chain:
                    chains.append(chain)
    return video, audio


def render_clip(media, clip, presets, encoder, video_file, audio_file, on_frame=None, cancel=None, height=None, cues=()):
    video, audio = _chains(media, clip, presets)
    fps = media.fps
    seconds = float(clip.frames / fps)
    # Aim a quarter frame before the first picture, wherever this file's pictures sit between
    # whole frame times, so rounding can't pick a neighbour.
    offset = media.video_offset * float(fps)
    video_from = max(0.0, (clip.first + offset - round(offset) - 0.25) / float(fps))
    out_w, out_h = media.width // 2 * 2, media.height // 2 * 2
    if height and height < out_h:
        out_w, out_h = round(out_w * height / out_h / 2) * 2, height // 2 * 2

    # Subtitles go on after the effects, so a zoom doesn't enlarge them.
    begin, finish = float(clip.first / fps), float(clip.end / fps)
    lines = [(max(0, c["start"] - begin), c["end"] - begin, c["text"]) for c in cues
             if c["start"] < finish and c["end"] > begin]
    if lines:
        script = video_file.with_suffix(".ass")
        script.write_text(transcript.ass(lines, media.width, media.height), "utf-8")
        video.append(f"ass={script.name}")  # by name, from its folder: full paths need nasty escaping
    # tpad covers a source whose video stops slightly before its audio.
    video = [f"fps={fps}:start_time=0,tpad=stop={clip.frames}:stop_mode=clone", *video,
             f"scale={out_w}:{out_h},setsar=1,format=yuv420p"]
    audio = [f"aresample={AUDIO_RATE}:async=1:first_pts=0", *audio,
             f"aformat=sample_fmts=s16:sample_rates={AUDIO_RATE}:channel_layouts=stereo"]

    def graph(source, links, tag):
        parts = []
        for i, link in enumerate(links):
            parts.append(f"{source}{link}[{tag}{i}]")
            source = f"[{tag}{i}]"
        return ";".join(parts), source

    video_graph, video_out = graph("[0:v:0]", video, "vodcutv")
    audio_graph, audio_out = graph("[1:a:0]", audio, "vodcuta")
    run_ffmpeg([
        "-ss", f"{video_from:.6f}", "-t", f"{seconds + 1:.6f}", "-i", media.file,
        "-ss", f"{float(clip.first / fps):.6f}", "-t", f"{seconds + 1:.6f}", "-i", media.file,
        "-filter_complex", f"{video_graph};{audio_graph}",
        "-map", video_out, "-frames:v", clip.frames, *encoder,
        "-video_track_timescale", fps.numerator, "-f", "mp4", video_file,
        "-map", audio_out, "-t", f"{seconds:.6f}", "-c:a", "pcm_s16le", "-f", "s16le", audio_file,
    ], on_frame, cancel, cwd=video_file.parent)


def _joined_audio(clips, files, fps):
    """The audio of every clip, each exactly as long as its video."""
    frames = 0
    for clip, file in zip(clips, files):
        begin = round(frames / fps * AUDIO_RATE)
        frames += clip.frames
        length = round(frames / fps * AUDIO_RATE) - begin
        raw = np.fromfile(file, np.int16)
        raw = raw[:len(raw) // 2 * 2].reshape(-1, 2)[:length]
        samples = np.zeros((length, 2), np.int16)
        samples[:len(raw)] = raw
        n = min(FADE, length // 2)
        if n:
            ramp = np.linspace(0, 1, n, dtype=np.float32)[:, None]
            if clip.fade_in:
                samples[:n] = samples[:n] * ramp
            if clip.fade_out:
                samples[-n:] = samples[-n:] * ramp[::-1]
        yield samples.tobytes()


def render(media: Media, clips: list[Clip], target: Path, work_folder: Path, encoder="x264",
           on_progress=None, cancel=None, height=None, cues=()):
    """Render clips to target. encoder is a key of ENCODERS, or "quick" for previews.
    cues are subtitles to burn in, in source time."""
    if not clips:
        raise MediaError("Nothing to render: no sections are kept.")
    if cues and not has_subtitles():
        raise MediaError("This ffmpeg can't draw subtitles (it was built without libass). "
                         "Install a full build, or turn off burned-in subtitles.")
    presets, _ = effects.load()
    for clip in clips:  # fail on a broken effect now, not an hour in
        _chains(media, clip, presets)
    encoder_args = QUICK if encoder == "quick" else ENCODERS[encoder]
    cancel = cancel or threading.Event()
    total, done, lock = sum(c.frames for c in clips), {}, threading.Lock()

    def report(i, n):
        with lock:
            done[i] = min(n, clips[i].frames)
            if on_progress:
                on_progress(sum(done.values()) / total)

    with tempfile.TemporaryDirectory(dir=work_folder, prefix="render-") as folder:
        folder = Path(folder)
        videos = [folder / f"{i:05}.mp4" for i in range(len(clips))]
        audios = [folder / f"{i:05}.pcm" for i in range(len(clips))]

        def work(i):
            if cancel.is_set():
                raise Cancelled()
            render_clip(media, clips[i], presets, encoder_args, videos[i], audios[i],
                        lambda n: report(i, n), cancel, height, cues)
            report(i, clips[i].frames)

        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(work, i) for i in range(len(clips))]
            try:
                for job in jobs:
                    job.result()
            except BaseException:
                user_cancelled = cancel.is_set()
                cancel.set()  # stop the other worker too
                pool.shutdown(cancel_futures=True)
                if not user_cancelled:
                    cancel.clear()
                raise

        listing = folder / "list.txt"
        listing.write_text("ffconcat version 1.0\n" + "".join(
            f"file {v.name}\nduration {float(c.frames / media.fps):.6f}\n" for v, c in zip(videos, clips)))
        partial = folder / "joined.mp4"
        run_ffmpeg([
            "-f", "concat", "-i", listing,
            "-f", "s16le", "-ar", AUDIO_RATE, "-ac", 2, "-i", "pipe:0",
            "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
            "-video_track_timescale", media.fps.numerator, "-movflags", "+faststart", partial,
        ], cancel=cancel, feed=_joined_audio(clips, audios, media.fps))
        try:
            partial.replace(target)
        except OSError:  # target is on another drive
            import shutil
            shutil.move(partial, target)


def export(media, project, cues, target: Path, work_folder, encoder, progress=None, cancel=None):
    """The finished video, plus an .srt next to it if there is a transcript."""
    render(media, clips_of(media, project), target, work_folder, encoder, progress, cancel,
           cues=cues if project["subtitles"] else ())
    if cues:
        lines = subtitles_in_output(cues, kept_frames(media, project), media.fps)
        target.with_suffix(".srt").write_text(transcript.srt(lines), "utf-8")
