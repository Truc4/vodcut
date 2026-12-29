# vodcut

Speeds up editing stream VODs. It cuts out everything where nobody is talking, lets you fix the
cuts by ear, and adds preset effects and subtitles. Everything runs on your own computer, and your
original video is never changed.

## Install

You need [Python](https://www.python.org/downloads/) 3.10 or newer and [ffmpeg](https://ffmpeg.org/download.html)
(on Windows: `winget install ffmpeg`; on a Mac: `brew install ffmpeg`).

```
git clone https://github.com/Truc4/vodcut
cd vodcut
pip install -e ".[subtitles]"
```

Leave out `[subtitles]` for a smaller install without transcription.

## Use

```
vodcut stream.mp4
```

This listens for speech once, then opens the editor in your browser. Playback skips the cuts, so
you see the result without rendering anything.

- **Fix a cut:** pick a section, then nudge its start or end with `1` `2` and `3` `4`, set it to the
  playhead with `I` and `O`, or drag its edge on the timeline. It replays the spot after each change.
- **Something is missing:** turn off *Skip cuts*, go there, and press `N` for a new section.
- **Add an effect:** select a section, or drag over words in the transcript, and click a preset. The
  effect gets its own bar on the timeline, and its start and end adjust just like a section's.
  `P` renders a quick preview. The first webcam effect asks you to draw a box around your webcam.
- **Subtitles:** click *Transcribe*. Double-click a word to correct it. Tick *Burn in subtitles* to
  put them in the picture. The export also gets an `.srt` file either way.
- **Cut by words:** select words and press `X`.

All keys are listed under *Keys* in the editor. *Export* saves `stream_cut.mp4` next to the video.
Edits are saved as you go in `stream.mp4.vodcut/`; delete that folder to start over.

Handy options (`vodcut --help` lists them all):

| Option | What it does |
|---|---|
| `--export out.mp4` | Skip the editor and render straight away |
| `--encoder nvenc` | Export on the graphics card. Also `videotoolbox` (Mac), `qsv` (Intel), `amf` (AMD) |
| `--proxy` | Preview with a small copy, if scrubbing is sluggish |
| `--whisper turbo` | A better, slower speech-to-text model. `base` is faster than the default `small` |

## Writing an effect

An effect is one Python file in `vodcut/effects/`, or in `.vodcut/effects/` in your home folder.
It shows up as a button after you reload the page, and later edits to it apply on the next render.

```python
NAME = "Shake"

def video(ctx):
    return (f"crop=iw-40:ih-40:20+20*sin({ctx.n()}*2):20+20*cos({ctx.n()}*3),"
            f"scale={ctx.width}:{ctx.height}")
```

`video(ctx)` returns any [ffmpeg filter chain](https://ffmpeg.org/ffmpeg-filters.html), and
`audio(ctx)` does the same for sound. Define either or both. `ctx` has:

- `width`, `height`, `fps`
- `frames`, `duration`: length of the whole effect
- `n()`: the effect's frame number, as an ffmpeg expression. Use this to animate: if a cut falls
  inside an effect, each side is rendered separately, and `n()` carries on where the last one stopped.
- `elapsed`: the same as a plain number, at the start of this piece
- `webcam`: the webcam's `x`, `y`, `w`, `h` in pixels, if the file sets `NEEDS_WEBCAM = True`
- `framing(rect)`: the area to zoom to so that `rect` fills the screen
- `label()`: a unique name such as `[tmp0]`, for chains that split and overlay

An effect can't change the length of the video. [webcam_zoom.py](vodcut/effects/webcam_zoom.py) is a
complete example.

## Good to know

- Speech is speech: teammates, game characters and singing count too. Raise *Speech certainty* under
  *Detection settings* if too much is kept.
- Only the first audio track is used.

## Tests

```
pip install -e ".[test]"
pytest
```

Speech detection is [Silero VAD](https://github.com/snakers4/silero-vad) (MIT, bundled). Transcription is
[faster-whisper](https://github.com/SYSTRAN/faster-whisper), which downloads its model on first use.
