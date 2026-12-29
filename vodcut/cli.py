import argparse
import sys
from pathlib import Path

from . import render, server, transcript
from .media import Cancelled, MediaError, browser_copy, probe, seekable
from .project import Store, check_settings


def _percent(label):
    return lambda done: print(f"\r{label} {done:4.0%}", end="", flush=True)


def _parser():
    p = argparse.ArgumentParser(
        prog="vodcut", description="Cut everything without speech out of a VOD, then fine-tune it in the browser.")
    p.add_argument("video", type=Path)
    p.add_argument("--export", type=Path, metavar="OUT.mp4", help="render straight to a file instead of opening the editor")
    p.add_argument("--force", action="store_true", help="let --export overwrite an existing file")
    p.add_argument("--redetect", action="store_true", help="throw away the saved sections and detect them again")
    p.add_argument("--proxy", action="store_true", help="preview with a small copy, if scrubbing is sluggish")
    p.add_argument("--encoder", choices=list(render.ENCODERS), default="x264",
                   help="x264 (default) works everywhere; the others need matching graphics hardware")
    p.add_argument("--whisper", metavar="MODEL", default="small",
                   help="speech-to-text model for subtitles: tiny, base, small (default), medium, large-v3, turbo")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true", help="don't open the browser")
    return p


def run(args):
    if not args.video.is_file():
        raise MediaError(f"No such file: {args.video}")
    target = args.export
    if target:
        if target.suffix.lower() != ".mp4":
            raise MediaError("--export needs a name ending in .mp4")
        if target.exists() and target.samefile(args.video):
            raise MediaError("--export can't overwrite the video itself")
        for file in (target, target.with_suffix(".srt")):
            if file.exists() and not args.force:
                raise MediaError(f"{file} already exists; add --force to replace it")
        if not target.resolve().parent.is_dir():
            raise MediaError(f"No such folder: {target.resolve().parent}")

    media = probe(args.video.resolve())
    store = Store(media)
    media = store.media = seekable(media, store.folder)
    probabilities, peaks = store.analysis(_percent("Listening for speech"))
    print("\rListening for speech done")
    project = store.load()
    if project is None or args.redetect:
        settings = check_settings({})
        project = store.save({**(project or {}), "settings": settings, "sections": store.detect(probabilities, settings)})
    runs = render.kept_frames(media, project)
    kept = sum(b - a for a, b in runs) / media.fps
    print(f"{sum(s['keep'] for s in project['sections'])} sections, {float(kept) / 60:.1f} of {media.duration / 60:.1f} minutes kept")

    if target:
        words = transcript.load(store.transcript) or []
        cues = transcript.cues(words, project["corrections"], [(float(a / media.fps), float(b / media.fps)) for a, b in runs])
        render.export(media, project, cues, target, store.folder, args.encoder, _percent("Rendering"))
        print(f"\rSaved {target}      ")
        return
    playable = browser_copy(media, store.folder, args.proxy)
    server.serve(store, probabilities, peaks, playable, args.encoder, args.whisper, args.port, not args.no_browser)


def main():
    try:
        run(_parser().parse_args())
    except MediaError as error:
        sys.exit(f"\nvodcut: {error}")
    except (KeyboardInterrupt, Cancelled):
        sys.exit("\nStopped.")
