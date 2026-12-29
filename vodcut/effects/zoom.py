"""Zoom smoothly from the full picture to a box, then stay there until the effect ends."""

NAME = "Zoom"
BOX = "required"

SECONDS = 0.6   # how long the zoom takes
MARGIN = 0.0    # 0.1 would leave 10% of extra room around the box


def camera(ctx, view):
    return view.toward(ctx.framing(ctx.box, MARGIN), ctx.ease(SECONDS))
