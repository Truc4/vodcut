"""Grow a box in place, over the rest of the picture. A corner webcam stays in its corner."""

NAME = "Enlarge"
BOX = "required"

SIZE = 1.5
SECONDS = 0.35  # to grow, and to shrink back


def video(ctx):
    even = lambda v: int(v // 2 * 2)
    x, y, w, h = even(ctx.box.x), even(ctx.box.y), even(ctx.box.w), even(ctx.box.h)
    size = min(SIZE, ctx.width / w, ctx.height / h)
    across, down = ctx.pin(ctx.box)
    base, part, big = ctx.label(), ctx.label(), ctx.label()
    grow = f"(1+{size - 1:.4f}*{ctx.ease(SECONDS, SECONDS)})"
    return (f"split{base}{part};"
            f"{part}crop={w}:{h}:{x}:{y},scale=w='2*round({w / 2}*{grow})':h='2*round({h / 2}*{grow})':eval=frame{big};"
            f"{base}{big}overlay=x='{x}-(overlay_w-{w})*{across:.5f}':y='{y}-(overlay_h-{h})*{down:.5f}'")
