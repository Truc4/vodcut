"""Creep slightly closer over the whole effect. Meant to be felt, not noticed."""

NAME = "Slight push-in"
BOX = "optional"

ZOOM = 1.06


def camera(ctx, view):
    # A steady pace: an eased one would be noticed when it speeds up.
    return view.closer(ZOOM, ctx.pin(ctx.box), f"min({ctx.n()}/{max(1, ctx.frames - 1)},1)")
