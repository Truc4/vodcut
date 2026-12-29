import subprocess
from fractions import Fraction

import numpy as np
import pytest

from vodcut import effects, media as media_module, project, render, speech, transcript

W, H = 160, 96


def ffmpeg(*args, **kw):
    return subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True, **kw)


def make_source(folder, fps, frames, name="source.mp4"):
    """A video whose frames carry their number as black/white blocks, with noise for audio."""
    seconds = float(frames / fps)
    pictures = np.zeros((frames, H, W), np.uint8)
    for bit in range(12):
        x, y = bit % 6 * 24 + 8, bit // 6 * 48
        on = (np.arange(frames) >> bit & 1).astype(bool)
        pictures[on, y:y + 48, x:x + 24] = 255
    (folder / "v.raw").write_bytes(pictures.tobytes())
    noise = np.random.default_rng(1).normal(0, 6000, (int(seconds * 48000), 1))
    np.repeat(noise, 2, 1).clip(-32000, 32000).astype(np.int16).tofile(folder / "a.raw")
    path = folder / name
    ffmpeg("-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{W}x{H}", "-r", str(fps), "-i", folder / "v.raw",
           "-f", "s16le", "-ar", 48000, "-ac", 2, "-i", folder / "a.raw",
           "-pix_fmt", "yuv420p", "-c:v", "libx264", "-g", 120, "-b:a", "256k", path)
    return path


def frame_numbers(path):
    raw = ffmpeg("-i", path, "-map", "0:v", "-fps_mode", "passthrough", "-pix_fmt", "gray", "-f", "rawvideo", "-",
                 capture_output=True).stdout
    pictures = np.frombuffer(raw, np.uint8).reshape(-1, H, W)
    return sum((pictures[:, bit // 6 * 48 + 24, bit % 6 * 24 + 20] > 127).astype(int) << bit for bit in range(12))


def audio(path):
    raw = ffmpeg("-i", path, "-map", "0:a", "-ac", 1, "-ar", 48000, "-f", "s16le", "-", capture_output=True).stdout
    return np.frombuffer(raw, np.int16).astype(float)


def make_project(sections, boxes=None, **more):
    return {"layouts": {"Main": boxes or {}}, "sections": project.new_sections(sections), **more}


def effect(name, start, end, box="webcam"):
    return {"preset": name, "start": start, "end": end, "box": box}


@pytest.mark.parametrize("fps,name", [(Fraction(60), "s.mp4"), (Fraction(30000, 1001), "s.mp4"), (Fraction(60), "s.ts")])
def test_export_is_frame_exact_and_in_sync(tmp_path, fps, name):
    source = media_module.probe(make_source(tmp_path, fps, 900, name))
    source = media_module.seekable(source, tmp_path)
    assert source.fps == fps
    spans = [(0, .5)] + [(1 + i * .31, 1 + i * .31 + .17) for i in range(40)]
    spans.append((source.duration - .4, source.duration))
    p = project.check(make_project(spans), source.duration)
    clips = render.clips_of(source, p)
    out = tmp_path / "out.mp4"
    render.render(source, clips, p["layouts"], out, tmp_path)

    expected = np.concatenate([np.arange(c.first, c.first + c.frames) for c in clips])
    got = frame_numbers(out)
    assert len(got) == len(expected)
    # the last source frame may be missing or repeated: containers disagree on duration
    # .ts starts its audio a little before its video, which shifts every frame equally
    offset = expected[10] - got[10]
    assert offset == 0 or (name.endswith(".ts") and 0 < offset <= 2)
    assert (got[2:-3] == expected[2:-3] - offset).all()

    info = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=pts_time",
                           "-of", "csv=p=0", out], capture_output=True, text=True, check=True).stdout
    times = np.sort([float(x.strip(",")) for x in info.split()])
    assert np.allclose(np.diff(times), float(1 / fps), atol=2e-4)
    assert times[-1] - times[0] == pytest.approx((len(expected) - 1) / float(fps), abs=2e-3)

    before, after, position = audio(source.file), audio(out), 0
    for clip in clips[:-1]:
        length = int(clip.frames / fps * 48000)
        at = int(clip.first / fps * 48000)
        a = after[round(position / fps * 48000):][:length]
        scores = {shift: np.corrcoef(a[600:-600], before[at + shift + 600:][:length - 1200])[0, 1]
                  for shift in range(-480, 481, 8) if at + shift + 600 >= 0}
        fine = max(scores, key=scores.get)
        fine = max(range(fine - 8, fine + 9), key=lambda s: np.corrcoef(
            a[600:-600], before[max(0, at + s + 600):][:length - 1200])[0, 1])
        assert abs(fine) <= 96, f"audio is {fine} samples off at frame {position}"  # 2 ms
        position += clip.frames


def test_effects_render_and_reach_the_webcam(tmp_path):
    path = tmp_path / "cam.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=blue:s=640x360:r=30:d=3,drawbox=x=480:y=240:w=160:h=90:c=red:t=fill",
           "-f", "lavfi", "-i", "sine=d=3", "-pix_fmt", "yuv420p", path)
    source = media_module.probe(path)
    boxes = {"webcam": [.75, 2 / 3, .25, .25]}

    def red(name):
        p = make_project([(0, 2)], boxes, effects=[effect(name, 0, 2)])
        out = tmp_path / f"{name}.mp4"
        p = project.check(p, source.duration)
        render.render(source, render.clips_of(source, p), p["layouts"], out, tmp_path)
        raw = ffmpeg("-i", out, "-pix_fmt", "rgb24", "-f", "rawvideo", "-", capture_output=True).stdout
        pictures = np.frombuffer(raw, np.uint8).reshape(-1, 360, 640, 3)
        assert len(pictures) == 60
        return (pictures[..., 0] > 128).mean((1, 2))

    zoom, punch = red("zoom"), red("punch_in")
    assert zoom[0] == pytest.approx(1 / 16, abs=.01)
    assert zoom[-1] > .97 and (np.diff(zoom[:18]) > -.002).all()
    assert (punch > .97).all()


def test_missing_box_is_a_readable_error(tmp_path):
    source = media_module.probe(make_source(tmp_path, Fraction(30), 60))
    p = make_project([(0, 1)], effects=[effect("zoom", 0, 1)])
    p = project.check(p, 2)
    with pytest.raises(media_module.MediaError, match="Zoom at 0:00:00 aims at the 'webcam' box, but the layout 'Main'"):
        render.render(source, render.clips_of(source, p), p["layouts"], tmp_path / "o.mp4", tmp_path)


def test_personal_effects_and_broken_files(tmp_path, monkeypatch):
    monkeypatch.setattr(effects, "PERSONAL", tmp_path)
    (tmp_path / "mine.py").write_text("NAME='Mine'\ndef video(ctx): return 'hflip'")
    (tmp_path / "broken.py").write_text("def video(ctx) return")
    found = effects.describe()
    assert {"id": "mine", "name": "Mine", "box": None} in found["effects"]
    assert len(found["problems"]) == 1 and "broken.py" in found["problems"][0]


def test_sections_from_probabilities():
    p = np.zeros(1000, np.uint8)
    p[100:200] = 250   # 3.2 - 6.4
    p[205:300] = 250   # a short pause: joined
    p[500] = 250       # a blip: dropped
    p[700:1000] = 250  # until the very end
    found = speech.find_sections(p, 32.0, {"pad_before": .1, "pad_after": .2})
    assert found == [(3.1, 9.8), (22.3, 32.0)]
    assert speech.find_sections(np.zeros(100, np.uint8), 3.2, {}) == []


def test_speech_is_found_under_music(tmp_path):
    path = tmp_path / "talk.mp4"
    try:
        ffmpeg("-f", "lavfi", "-i", "flite=text='Hello everyone and welcome back to the stream today'",
               "-ar", 48000, tmp_path / "say.wav")
    except subprocess.CalledProcessError:
        pytest.skip("this ffmpeg has no flite voice")
    ffmpeg("-f", "lavfi", "-i", "color=s=64x64:r=30:d=12", "-i", tmp_path / "say.wav",
           "-f", "lavfi", "-i", "sine=220:d=12", "-f", "lavfi", "-i", "anoisesrc=a=0.03:d=12:c=pink",
           "-filter_complex", "[1:a]adelay=5000:all=1,volume=2[a];[2:a]volume=.7,tremolo=2[m];"
           "[a][m][3:a]amix=3:normalize=0:duration=longest[o]", "-map", "0:v", "-map", "[o]", "-t", 12, path)
    source = media_module.probe(path)
    probabilities, peaks = speech.analyse(source)
    assert len(probabilities) == len(peaks) == pytest.approx(12 / speech.STEP, abs=3)
    found = speech.find_sections(probabilities, source.duration, {})
    assert found and 4.5 < found[0][0] < 5.4 and 6.5 < found[-1][1] < 9.5


@pytest.mark.parametrize("sections", [[(1, 3), (2, 4)], [(2, 1)], [(0, 99)], [(float("nan"), 1)]])
def test_bad_projects_are_rejected(sections):
    with pytest.raises(ValueError):
        project.check(make_project(sections), 10)


def fake_media(tmp_path, duration=100.0, fps=30):
    path = tmp_path / "x.mp4"
    return media_module.Media(path, path, duration, 640, 360, Fraction(fps), "mp4", "h264", "aac", "yuv420p", 0.0)


def test_effects_split_clips_and_count_on_across_cuts(tmp_path):
    p = project.check(make_project([(0, 2), (4, 6), (6, 7)], effects=[effect("a", 1, 5)]), 100)
    clips = render.clips_of(fake_media(tmp_path), p)
    seen = [(c.first, c.frames, c.fade_in, c.fade_out, [(e.elapsed, e.total) for e in c.effects]) for c in clips]
    assert seen == [
        (0, 30, True, False, []), (30, 30, False, True, [(0, 60)]),
        (120, 30, True, False, [(30, 60)]), (150, 60, False, True, [])]
    # a preview of the middle still knows how far along the effect is
    part = render.clips_of(fake_media(tmp_path), p, (1.5, 4.5))
    assert [(c.first, c.frames, c.effects[0].elapsed) for c in part] == [(45, 15, 15), (120, 15, 30)]


def test_effect_boundary_is_inaudible(tmp_path):
    path = tmp_path / "tone.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc=s=320x180:r=30:d=3", "-f", "lavfi", "-i", "sine=300:d=3,volume=4",
           "-pix_fmt", "yuv420p", "-ar", 44100, path)
    source = media_module.probe(path)
    p = make_project([(.5, 2.5)], {"webcam": [0, 0, .5, .5]}, effects=[effect("punch_in", 1.2, 1.7)])
    p = project.check(p, 3)
    render.render(source, render.clips_of(source, p), p["layouts"], tmp_path / "o.mp4", tmp_path)
    sound = audio(tmp_path / "o.mp4")[2000:-3000]
    jumps = np.abs(np.diff(sound, 2))
    assert jumps.max() < 2 * np.percentile(jumps, 99)


WORDS = [{"start": s, "end": e, "text": t} for s, e, t in
         [(1, 1.4, "Hello"), (1.4, 1.8, "chat."), (1.9, 2.3, "Wat"), (2.3, 2.6, "um"), (5, 5.5, "gone"), (8, 8.5, "Bye")]]


def test_subtitles_follow_cuts_and_corrections(tmp_path):
    cues = transcript.cues(WORDS, {"2": "What", "3": ""}, [(0.9, 3), (7, 9)])
    assert [c["text"] for c in cues] == ["Hello chat.", "What", "Bye"]
    assert cues[0]["end"] == 1.9 and cues[1]["end"] == pytest.approx(2.6)
    lines = render.subtitles_in_output(cues, [(27, 90), (210, 270)], Fraction(30))
    assert lines[2][:2] == pytest.approx((3.1, 3.9))
    assert "00:00:03,100 --> 00:00:03,900\nBye" in transcript.srt(lines)


def test_subtitles_are_burned_in_and_not_zoomed(tmp_path):
    path = tmp_path / "plain.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=navy:s=640x360:r=30:d=4", "-f", "lavfi", "-i", "sine=d=4", "-pix_fmt", "yuv420p", path)
    source = media_module.probe(path)
    p = project.check(make_project([(0, 4)], {"webcam": [0, 0, .3, .3]}, subtitles=True, effects=[effect("punch_in", 1.5, 3)]), 4)
    out = tmp_path / "o.mp4"
    render.export(source, p, transcript.cues(WORDS, {}, [(0, 4)]), out, tmp_path, "x264")
    raw = ffmpeg("-i", out, "-pix_fmt", "gray", "-f", "rawvideo", "-", capture_output=True).stdout
    white = (np.frombuffer(raw, np.uint8).reshape(-1, 360, 640) > 200).sum((1, 2))
    assert white[:29].max() == 0 and white[90:].max() == 0
    assert white[35] > 200 and white[50] == pytest.approx(white[35], rel=.05)
    assert "Hello chat." in out.with_suffix(".srt").read_text()


def test_speech_is_chunked_at_pauses():
    assert transcript.chunks([(0, 50), (60, 110), (115, 130), (200, 500)]) == [[0, 110], [115, 130], [200, 500]]


def test_scenes_choose_the_boxes(tmp_path):
    raw = make_project([(0, 2), (3, 6)], effects=[effect("punch_in", 1, 5)])
    raw["layouts"] = {"Game": {"webcam": [0, 0, .2, .2]}, "Chat": {"webcam": [.5, .5, .5, .5]}}
    raw["scenes"] = [{"start": 4, "layout": "Chat"}]
    p = project.check(raw, 100)
    assert p["scenes"] == [{"start": 0, "layout": "Game"}, {"start": 4, "layout": "Chat"}]
    media = fake_media(tmp_path)
    clips = render.clips_of(media, p)
    assert [(c.first, c.frames, c.layout, c.cut, len(c.effects)) for c in clips] == [
        (0, 30, "Game", 0, 0), (30, 30, "Game", 0, 1), (90, 30, "Game", 1, 1), (120, 30, "Chat", 1, 1), (150, 30, "Chat", 1, 0)]
    presets, _ = effects.load()
    crop = [render._chains(media, c, presets, p["layouts"])[0] for c in clips]
    assert crop[0] == [] and crop[2][0].startswith("crop=128:72:0:0") and crop[3][0].startswith("crop=320:180:320:180")


def test_projects_from_before_layouts_still_open():
    old = {"webcams": {"Webcam 1": [0, 0, .2, .2], "Webcam 2": [.5, .5, .5, .5]}, "sections": project.new_sections([(0, 9)]),
           "effects": [{"preset": "webcam_zoom", "start": 1, "end": 2, "webcam": None},
                       {"preset": "webcam_punch", "start": 4, "end": 5, "webcam": "Webcam 2"}]}
    p = project.check(old, 10)
    assert [(s["start"], s["layout"]) for s in p["scenes"]] == [(0, "Webcam 1"), (4, "Webcam 2"), (5, "Webcam 1")]
    assert [(e["preset"], e["box"]) for e in p["effects"]] == [("zoom", "webcam"), ("punch_in", "webcam")]
    assert project.check(p, 10) == p


def test_camera_moves_combine(tmp_path):
    """A punch-in during an alternating crop still lands exactly on its box."""
    media, presets = fake_media(tmp_path), effects.load()[0]
    boxes = {"webcam": [.75, .75, .25, .25]}
    p = project.check(make_project([(0, 1), (2, 3), (4, 5)], boxes, effects=[
        effect("alternating_crop", 0, 100, None), effect("punch_in", 2.5, 3)]), 100)
    crop = [render._chains(media, c, presets, p["layouts"])[0] for c in render.clips_of(media, p)]
    # the webcam is in the bottom right corner, so that is the corner which stays put
    assert crop == [[], ["crop=593:333:47:27:exact=1,scale=640:360:flags=lanczos"],
                    ["crop=160:90:480:270:exact=1,scale=640:360:flags=lanczos"], []]


@pytest.mark.parametrize("name", ["push_in", "enlarge", "soft_focus"])
def test_subtle_effects(tmp_path, name):
    path = tmp_path / "s.mp4"
    ffmpeg("-f", "lavfi", "-i", "mandelbrot=s=640x360:r=30:end_scale=3:end_pts=1", "-f", "lavfi", "-i", "sine=d=3",
           "-t", 3, "-pix_fmt", "yuv420p", "-crf", 12, path)
    source = media_module.probe(path)
    pictures = {}
    for used in ([], [effect(name, 0, 3)]):
        # the cut in the middle checks that the animation carries on across it
        p = project.check(make_project([(0, 1), (1.5, 3)], {"webcam": [.7, .7, .3, .3]}, effects=used), 3)
        render.render(source, render.clips_of(source, p), p["layouts"], tmp_path / "o.mp4", tmp_path)
        raw = ffmpeg("-i", tmp_path / "o.mp4", "-pix_fmt", "gray", "-f", "rawvideo", "-", capture_output=True).stdout
        pictures[bool(used)] = np.frombuffer(raw, np.uint8).reshape(-1, 360, 640).astype(float)
    plain, changed = pictures[False], pictures[True]
    assert len(plain) == len(changed) == 75
    difference = np.abs(plain - changed).mean((1, 2))
    assert difference[0] < 1.5 and difference[40] > 2 * difference[0]
    if name == "soft_focus":
        inside = np.s_[:, 262:350, 458:630]
        assert np.abs(plain[inside] - changed[inside]).mean() < 2
    if name != "push_in":  # these ease back out
        assert difference[-1] < 1.5
