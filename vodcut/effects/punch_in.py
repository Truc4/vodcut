"""Cut straight to a box, full screen, for as long as the effect lasts."""

NAME = "Punch-in"
BOX = "required"


def camera(ctx, view):
    return view.toward(ctx.framing(ctx.box))
