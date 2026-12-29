"""Zoom smoothly from the full picture to the webcam, then stay there until the effect ends."""

NAME = "Webcam zoom"
NEEDS_WEBCAM = True

SECONDS = 0.6   # how long the zoom takes
MARGIN = 0.0    # 0.1 would leave 10% of extra room around the webcam


def video(ctx):
    r = ctx.framing(ctx.webcam, MARGIN)
    steps = max(1, round(min(SECONDS, ctx.duration) * ctx.fps))
    # p runs 0 -> 1 over the zoom; e is p with a soft start and stop.
    p = f"min({ctx.n('on')}/{steps},1)"
    e = f"({p}*{p}*(3-2*{p}))"
    left, top = f"{r.x:.3f}*{e}", f"{r.y:.3f}*{e}"
    right = f"(W-{ctx.width - r.x - r.w:.3f}*{e})"
    bottom = f"(H-{ctx.height - r.y - r.h:.3f}*{e})"
    # perspective moves by fractions of a pixel, so the zoom doesn't jitter like zoompan does.
    return (f"perspective=x0='{left}':y0='{top}':x1='{right}':y1='{top}'"
            f":x2='{left}':y2='{bottom}':x3='{right}':y3='{bottom}'"
            f":interpolation=cubic:sense=source:eval=frame")
