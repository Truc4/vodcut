"""Show every second stretch between cuts slightly closer, so jump cuts look like a camera change.

Best on the whole video. The webcam, if this scene has one, is never cropped.
"""

NAME = "Alternating crop"

ZOOM = 1.08


def camera(ctx, view):
    if ctx.cut % 2:
        return view.closer(ZOOM, ctx.pin(ctx.boxes.get("webcam")))
    return view
