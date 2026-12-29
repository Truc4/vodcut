"""Cut straight to the webcam, full screen, for as long as the effect lasts."""

NAME = "Webcam punch-in"
NEEDS_WEBCAM = True


def video(ctx):
    r = ctx.framing(ctx.webcam)
    return (f"crop={r.w:.0f}:{r.h:.0f}:{r.x:.0f}:{r.y:.0f}:exact=1,"
            f"scale={ctx.width}:{ctx.height}:flags=lanczos")
