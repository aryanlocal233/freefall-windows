"""Generate the Windows widget's app.ico (the Freefall drop on transparency).

Dev tool only: run with a Python that has Pillow, e.g.
    .venv\\Scripts\\python.exe clients\\windows\\widget\\make_icon.py
The generated app.ico is committed next to this file; build-widget.ps1 embeds it.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
SIZE = 1024  # draw big, downsample to each icon size
# The 64-unit SVG path from docs/favicon.svg.
POINTS = [
    (6, 4),
    (44, 15),
    # cubic: (55, 18) (62, 28) (62, 38)
    (55, 18),
    (62, 28),
    (62, 38),
    # cubic: (62, 52) (51, 62) (38, 62)
    (62, 52),
    (51, 62),
    (38, 62),
    # cubic: (27, 62) (18, 55) (15, 45)
    (27, 62),
    (18, 55),
    (15, 45),
]


def flatten() -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = [POINTS[0]]

    def line_to(p):
        pts.append(p)

    def cubic(p0, p1, p2, p3, steps=48):
        for i in range(1, steps + 1):
            t = i / steps
            u = 1 - t
            x = u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0]
            y = u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1]
            pts.append((x, y))

    line_to(POINTS[1])
    cubic(POINTS[1], POINTS[2], POINTS[3], POINTS[4])
    cubic(POINTS[4], POINTS[5], POINTS[6], POINTS[7])
    cubic(POINTS[7], POINTS[8], POINTS[9], POINTS[10])
    return pts


def render() -> Image.Image:
    # 1 unit of the 64-unit viewBox -> SCALE px, with room for outline and glow.
    pad = 70
    scale = (SIZE - 2 * pad) / 64.0

    def P(p):
        return (pad + p[0] * scale, pad + p[1] * scale)

    poly = [P(p) for p in flatten()]
    mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(mask).polygon(poly, fill=255)

    # Linear gradient from #ff9a6a to #e8532b, diagonally.
    grad = Image.new("RGB", (SIZE, SIZE))
    gp = grad.load()
    stops = [(0.0, (255, 154, 106)), (0.55, (255, 106, 53)), (1.0, (232, 83, 43))]
    for y in range(SIZE):
        for x in range(SIZE):
            t = (x + y) / (2.0 * (SIZE - 1))
            for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
                if t <= t1:
                    k = (t - t0) / (t1 - t0)
                    gp[x, y] = tuple(round(a + (b - a) * k) for a, b in zip(c0, c1))
                    break
            else:
                gp[x, y] = stops[-1][1]

    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)

    # White highlight ellipse, rotated -40 degrees (drawn on its own layer).
    hl = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hl)
    cx, cy = P((33, 27))
    rx, ry = 9 * scale, 5.5 * scale
    hd.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=(255, 255, 255, 95))
    hl = hl.rotate(40, resample=Image.BICUBIC, center=(cx, cy))
    clip = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(clip).polygon(poly, fill=255)
    a = Image.composite(hl, Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0)), clip)
    img = Image.alpha_composite(img, a)

    # White outline around the drop (for contrast on dark and light taskbars).
    outline = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    od = ImageDraw.Draw(outline)
    od.line(poly + [poly[0]], fill=(255, 255, 255, 235), width=round(2.6 * scale), joint="curve")
    img = Image.alpha_composite(img, outline)

    # Downsample with premultiplied alpha so edges stay clean.
    out = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    out.alpha_composite(img)
    return out


def main() -> None:
    big = render()
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    frames = []
    for s in sizes:
        # Slight inset for small sizes keeps the outline unclipped.
        layer = big.resize((s, s), Image.LANCZOS)
        frames.append(layer)
    frames[-1].save(HERE / "app.ico", format="ICO", sizes=[(s, s) for s in sizes], append_images=frames[:-1])
    big.resize((256, 256), Image.LANCZOS).save(HERE / "_icon_preview.png")
    print("wrote", HERE / "app.ico")


if __name__ == "__main__":
    main()
