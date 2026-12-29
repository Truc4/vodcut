"""Everything that asks ffmpeg/ffprobe about a file, or runs them."""

import json
import subprocess
import tempfile
import threading
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path

STANDARD_RATES = [Fraction(n) for n in (24, 25, 30, 48, 50, 60, 120)] + [
    Fraction(n * 1000, 1001) for n in (24, 30, 60, 120)
]


class MediaError(Exception):
    """Something the user should read, without a traceback."""


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class Media:
    path: Path      # the user's video
    file: Path      # what we read: the same, or a rewrapped copy (see seekable)
    duration: float
    width: int
    height: int
    fps: Fraction
    container: str
    video_codec: str
    audio_codec: str
    pix_fmt: str
    video_offset: float  # how much later than the file the picture starts, in seconds


def _pick_fps(stream) -> Fraction:
    def rate(key):
        try:
            return Fraction(stream.get(key, "0/1"))
        except (ValueError, ZeroDivisionError):
            return Fraction(0)

    average, nominal = rate("avg_frame_rate"), rate("r_frame_rate")
    fps = nominal if 0 < nominal <= 120 else average
    if not 0 < fps <= 240:
        fps = Fraction(30)
    # VODs often report things like 59.998; 59.94 and 60 must stay distinct.
    nearest = min(STANDARD_RATES, key=lambda r: abs(r - fps))
    return nearest if abs(nearest - fps) / fps < Fraction(4, 10000) else fps


def probe(path: Path) -> Media:
    try:
        done = subprocess.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
    except FileNotFoundError:
        raise MediaError("ffmpeg/ffprobe not found. Install ffmpeg and make sure it is on your PATH.")
    if done.returncode:
        raise MediaError(f"ffprobe can't read {path}:\n{done.stderr.strip()}")
    info = json.loads(done.stdout)
    streams = info.get("streams", [])
    video = next(
        (s for s in streams if s["codec_type"] == "video"
         and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    if not video or not audio:
        raise MediaError(f"{path} needs both a video and an audio stream.")
    duration = float(info["format"].get("duration") or video.get("duration") or 0)
    if duration <= 0:
        raise MediaError(f"{path} has no known duration. Try remuxing it: ffmpeg -i IN -c copy OUT.mp4")
    return Media(
        path=path, file=path, duration=duration,
        width=video["width"], height=video["height"], fps=_pick_fps(video),
        container=info["format"]["format_name"],
        video_codec=video.get("codec_name", ""), audio_codec=audio.get("codec_name", ""),
        pix_fmt=video.get("pix_fmt", ""),
        video_offset=float(video.get("start_time", 0)) - float(info["format"].get("start_time", 0)),
    )


def run_ffmpeg(args, on_frame=None, cancel: threading.Event | None = None, feed=None, cwd=None):
    """Run ffmpeg. on_frame(n) reports encoded frames; feed is an iterable of bytes for stdin."""
    cmd = ["ffmpeg", "-hide_banner", "-v", "error", "-nostats", "-progress", "pipe:1", "-y", *map(str, args)]
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=errors, cwd=cwd,
            stdin=subprocess.PIPE if feed is not None else subprocess.DEVNULL,
        )
        feed_error = []

        def pump():
            try:
                for chunk in feed:
                    process.stdin.write(chunk)
            except BrokenPipeError:
                pass  # ffmpeg died; its exit code tells the story
            except Exception as error:
                feed_error.append(error)
                process.kill()
            finally:
                try:
                    process.stdin.close()
                except OSError:
                    pass

        feeder = threading.Thread(target=pump, daemon=True) if feed is not None else None
        if feeder:
            feeder.start()

        done = threading.Event()
        if cancel is not None:
            def watch():
                while not done.is_set():
                    if cancel.wait(0.2):
                        process.kill()
                        return
            threading.Thread(target=watch, daemon=True).start()
        try:
            for line in process.stdout:
                if on_frame and line.startswith(b"frame="):
                    on_frame(int(line[6:].strip() or 0))
            code = process.wait()
        except BaseException:
            process.kill()
            process.wait()
            raise
        finally:
            done.set()
            process.stdout.close()
        if feeder:
            feeder.join()
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if feed_error:
            raise feed_error[0]
        if code:
            errors.seek(0)
            raise MediaError("ffmpeg failed:\n" + errors.read().decode("utf-8", "replace").strip()[-3000:])


def has_subtitles() -> bool:
    filters = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True, errors="replace").stdout
    return " ass " in filters


def _cached(media: Media, folder: Path, kind: str) -> Path:
    stat = media.path.stat()
    return folder / f"{kind}-{stat.st_size}-{stat.st_mtime_ns}.mp4"


def seekable(media: Media, folder: Path, log=print) -> Media:
    """Rewrap .ts and .flv recordings as mp4: ffmpeg can't jump to an exact frame in those."""
    if media.container not in ("mpegts", "flv"):
        return media
    target = _cached(media, folder, "rewrapped")
    if not target.exists():
        log("Rewrapping as mp4 for exact cuts (no re-encoding, needs as much disk space as the video)...")
        partial = target.with_suffix(".partial.mp4")
        run_ffmpeg(["-i", media.path, "-map", "0:v:0", "-map", "0:a:0", "-c", "copy",
                    "-movflags", "+faststart", partial])
        partial.replace(target)
    return replace(probe(target), path=media.path)


def browser_copy(media: Media, folder: Path, force_proxy: bool, log=print) -> Path:
    """A version of the video that a browser can play: the original whenever possible."""
    playable = media.pix_fmt == "yuv420p" and media.video_codec in ("h264", "vp8", "vp9", "av1") \
        and media.audio_codec in ("aac", "mp3", "opus", "vorbis") \
        and ("mp4" in media.container or media.file.suffix.lower() == ".webm")
    if playable and not force_proxy:
        return media.file
    target = _cached(media, folder, "proxy")
    if target.exists():
        return target
    log("Making a small preview copy (the export still uses the original)...")
    partial = target.with_suffix(".partial.mp4")
    total = max(1, int(media.duration * media.fps))
    run_ffmpeg(["-i", media.file, "-map", "0:v:0", "-map", "0:a:0",
                "-vf", "scale=-2:540", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
                "-crf", "26", "-g", "30", "-c:a", "aac", "-b:a", "128k", "-ac", "2",
                "-movflags", "+faststart", partial],
               lambda n: print(f"\r  {min(100, 100 * n // total)}%", end="", flush=True))
    print()
    partial.replace(target)
    return target
