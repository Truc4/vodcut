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
- **See only what is kept:** tick *Hide cuts* (`H`). The timeline then looks like the finished video.
- **Something is missing:** turn off *Hide cuts* and *Skip cuts*, go there, and press `N` for a new section.
- **Add an effect:** select a section, or drag over words in the transcript, and click a preset. The
  effect gets its own bar on the timeline, and its start and end adjust just like a section's.
  `P` renders a quick preview. *Whole video* applies an effect to everything.
- **Layouts:** a layout says what is where in one of your stream's scenes. Draw boxes for the webcam,
  the gameplay, chat, or anything else, and effects aim at them. When the scene changes, go to that
  moment and pick or create another layout: it applies from there on, and effects use its boxes.
- **Subtitles:** click *Transcribe*. Double-click a word to correct it. Tick *Subtitles* to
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

## Effects

| Effect | What it does |
|---|---|
| Zoom | Moves smoothly to a box and stays there |
| Punch-in | Cuts straight to a box |
| Slight push-in | Creeps 6% closer over the whole effect, toward a box or the centre |
| Alternating crop | Shows every second stretch 8% closer, so jump cuts look like a camera change. For the whole video |
| Enlarge | Grows a box in place, over the rest. A corner webcam stays in its corner |
| Soft focus | Gently blurs and dims everything except a box |

The numbers are at the top of each file in `vodcut/effects/`. Moving effects (Zoom, Slight push-in,
Soft focus) export noticeably slower than the rest.

## Writing an effect

An effect is one Python file in `vodcut/effects/`, or in `.vodcut/effects/` in your home folder.
It shows up as a button after you reload the page, and later edits to it apply on the next render.

```python
NAME = "Shake"

def screen(ctx):
    return (f"crop=iw-40:ih-40:20+20*sin({ctx.n()}*2):20+20*cos({ctx.n()}*3),"
            f"scale={ctx.width}:{ctx.height}")
```

Define one or more of these:

- `camera(ctx, view)` returns the part of the picture to show. Start from `view`, so that effects
  combine: `view.toward(rect, amount)` moves to a rectangle, `view.closer(1.1, ctx.pin(rect))` magnifies.
- `video(ctx)` returns an [ffmpeg filter chain](https://ffmpeg.org/ffmpeg-filters.html) for the
  original picture, before the camera. Boxes are in the right place here.
- `screen(ctx)` is the same for the finished picture, after the camera but under the subtitles.
- `audio(ctx)` is the same for sound.

Set `BOX = "required"` if the effect has to aim at a box, or `"optional"` if it can. `ctx` has:

- `width`, `height`, `fps`, and `frames` and `duration` for the length of the whole effect
- `box`: the box it is aimed at, with `x`, `y`, `w`, `h` in pixels. `boxes` has all of them by name
- `ease(seconds_in, seconds_out)`: an expression that goes softly from 0 to 1, and back at the end
- `n()`: the effect's frame number, as an ffmpeg expression. If a cut or scene change falls inside an
  effect, each side is rendered separately, and `n()` and `ease()` carry on where the last one stopped
- `elapsed`: the same as a plain number, at the start of this piece
- `cut`: how many cuts come before this piece
- `framing(rect)`: the video-shaped area to show so that `rect` fills the screen
- `pin(rect)`: the spot to magnify around so that `rect` stays visible
- `label()`: a unique name such as `[tmp0]`, for chains that split and overlay

An effect can't change the length of the video. [zoom.py](vodcut/effects/zoom.py) and
[enlarge.py](vodcut/effects/enlarge.py) are complete examples.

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
