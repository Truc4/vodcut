"""Gently blur and dim everything except a box."""

NAME = "Soft focus"
BOX = "required"

DIM = 0.75      # brightness of the rest; 1 leaves it alone
BLUR = 5        # in pixels of a 1080-pixel-high picture
SECONDS = 0.4   # to fade in, and out again
SHRINK = 8      # the mask is made this much smaller, which is quick and softens its edge


def video(ctx):
    w, h, b = ctx.width, ctx.height, ctx.box
    small_w, small_h = max(2, w // SHRINK), max(2, h // SHRINK)
    sx, sy = small_w / w, small_h / h
    sharp, rest, soft, mask, cutout = (ctx.label() for _ in range(5))
    seconds = float((ctx.frames - ctx.elapsed + 2) / ctx.fps)
    return (f"split{sharp}{rest};"
            # Blurring a quarter-size picture looks the same and is much faster.
            f"{rest}scale={w // 8 * 2}:{h // 8 * 2}:flags=area,gblur=sigma={BLUR / 4 * h / 1080:.2f},"
            f"lutyuv=y='16+(val-16)*{DIM}',scale={w}:{h}:flags=bicubic{soft};"
            # White is kept sharp. While fading, the whole mask is brighter.
            f"color=black:s={small_w}x{small_h}:r={ctx.fps}:d={seconds:.3f},format=gray,"
            f"geq=lum='255*between(X,{b.x * sx:.2f},{(b.x + b.w) * sx - 1:.2f})*between(Y,{b.y * sy:.2f},{(b.y + b.h) * sy - 1:.2f})',"
            f"gblur=sigma=0.8,eq=brightness='1-{ctx.ease(SECONDS, SECONDS)}':eval=frame,"
            f"scale={w}:{h}:flags=bilinear,format=gray{mask};"
            f"{sharp}{mask}alphamerge{cutout};{soft}{cutout}overlay=shortest=1")
