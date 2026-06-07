#!/usr/bin/env python3
"""Generate Nostromo-themed macOS icons (phosphor-CRT) for the term app.

Worker / default = green phosphor; controller = amber. A dark CRT tile with a
stylised commercial-towing-vessel silhouette (the Nostromo is a refinery
hauler), phosphor bloom, scanlines, a Weyland-Yutani 'WY' corner mark, and a
glowing inner border. Output is a 1024 master downscaled to the AppIcon sizes.
"""
import os
from PIL import Image, ImageDraw, ImageFilter

S = 1024
MARGIN = 44
RADIUS = 200

BG = (2, 22, 10, 255)         # #02160A CRT dark green-black
BG_EDGE = (6, 40, 20, 255)    # subtle vignette top

PALETTES = {
    "green": {
        "bright": (120, 255, 150, 255),
        "base":   (0, 255, 102, 255),     # #00FF66
        "dim":    (30, 122, 56, 255),     # #1E7A38
    },
    "amber": {
        "bright": (255, 214, 130, 255),
        "base":   (255, 176, 0, 255),     # #FFB000
        "dim":    (138, 90, 0, 255),      # #8A5A00
    },
}


def tile_mask():
    m = Image.new("L", (S, S), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle([MARGIN, MARGIN, S - MARGIN, S - MARGIN], RADIUS, fill=255)
    return m


def ship_polys():
    """Return (hull_points, extras) for a side-view industrial hauler at 1024."""
    cx_off = 6
    hull = [
        (196 + cx_off, 540),  # nose tip
        (300 + cx_off, 474),
        (690 + cx_off, 474),
        (806 + cx_off, 500),
        (862 + cx_off, 512),
        (862 + cx_off, 604),
        (768 + cx_off, 624),
        (320 + cx_off, 624),
        (262 + cx_off, 602),
    ]
    bridge = [(338, 408), (440, 408), (452, 474), (326, 474)]   # command tower
    fin = [(560, 408), (640, 408), (628, 474), (548, 474)]      # dorsal block
    # rear engine nozzles
    nozzles = [
        [(862, 520), (908, 512), (908, 548), (862, 552)],
        [(862, 556), (912, 552), (912, 588), (862, 588)],
    ]
    # antenna mast
    mast = [(388, 408), (388, 348)]
    mast2 = [(360, 360), (416, 360)]
    return hull, bridge, fin, nozzles, mast, mast2


def draw_phosphor(layer, pal):
    d = ImageDraw.Draw(layer)
    hull, bridge, fin, nozzles, mast, mast2 = ship_polys()
    # hull body
    d.polygon(hull, fill=pal["base"])
    d.polygon(bridge, fill=pal["base"])
    d.polygon(fin, fill=pal["base"])
    for nz in nozzles:
        d.polygon(nz, fill=pal["bright"])
    d.line(mast, fill=pal["base"], width=8)
    d.line(mast2, fill=pal["base"], width=8)
    # window strip on the hull (dark cutouts) — read as a ship
    for i in range(9):
        x = 360 + i * 46
        d.rectangle([x, 520, x + 22, 556], fill=BG)
    # bright keel underline
    d.line([(266, 612), (760, 612)], fill=pal["bright"], width=6)


def draw_wy(layer, pal):
    """Small Weyland-Yutani 'WY' monogram, bottom-right."""
    d = ImageDraw.Draw(layer)
    # 'W' + 'Y' as thick strokes
    w = pal["dim"]
    bx, by = 690, 720
    d.line([(bx, by), (bx + 22, by + 70), (bx + 44, by + 24),
            (bx + 66, by + 70), (bx + 88, by)], fill=w, width=12, joint="curve")
    yx = bx + 120
    d.line([(yx, by), (yx + 34, by + 38)], fill=w, width=12)
    d.line([(yx + 68, by), (yx + 34, by + 38)], fill=w, width=12)
    d.line([(yx + 34, by + 38), (yx + 34, by + 70)], fill=w, width=12)


def scanlines(mask):
    sl = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(sl)
    for y in range(MARGIN, S - MARGIN, 8):
        d.rectangle([MARGIN, y, S - MARGIN, y + 3], fill=(0, 0, 0, 60))
    sl.putalpha(Image.composite(sl.getchannel("A"), Image.new("L", (S, S), 0), mask))
    return sl


def make(variant):
    pal = PALETTES[variant]
    m = tile_mask()

    # background tile with a soft top vignette
    bg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bgd = ImageDraw.Draw(bg)
    bgd.rounded_rectangle([MARGIN, MARGIN, S - MARGIN, S - MARGIN], RADIUS, fill=BG)
    # top bloom band
    band = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bd = ImageDraw.Draw(band)
    for i in range(140):
        a = int(26 * (1 - i / 140))
        bd.line([(MARGIN, MARGIN + i), (S - MARGIN, MARGIN + i)],
                fill=(pal["base"][0], pal["base"][1], pal["base"][2], a))
    band.putalpha(Image.composite(band.getchannel("A"), Image.new("L", (S, S), 0), m))
    bg = Image.alpha_composite(bg, band)

    # phosphor content + glow
    content = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw_phosphor(content, pal)
    draw_wy(content, pal)
    glow = content.filter(ImageFilter.GaussianBlur(14))
    glow2 = content.filter(ImageFilter.GaussianBlur(36))

    out = bg
    out = Image.alpha_composite(out, glow2)
    out = Image.alpha_composite(out, glow)
    out = Image.alpha_composite(out, content)

    # scanlines
    out = Image.alpha_composite(out, scanlines(m))

    # glowing inner border
    bord = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(bord).rounded_rectangle(
        [MARGIN + 14, MARGIN + 14, S - MARGIN - 14, S - MARGIN - 14],
        RADIUS - 14, outline=pal["base"], width=8)
    out = Image.alpha_composite(out, bord.filter(ImageFilter.GaussianBlur(3)))
    out = Image.alpha_composite(out, bord)

    # clip everything to the rounded tile
    out.putalpha(Image.composite(out.getchannel("A"), Image.new("L", (S, S), 0), m))
    return out


OUT = "/tmp/nostromo-icons"
green = make("green")
amber = make("amber")
green.save(f"{OUT}/master_green.png")
amber.save(f"{OUT}/master_amber.png")

# AppIcon sizes (the static bundle icon = worker/green).
for n in (16, 32, 64, 128, 256, 512, 1024):
    green.resize((n, n), Image.LANCZOS).save(f"{OUT}/app_icon_{n}.png")

# Runtime dock variants.
green.save(f"{OUT}/WorkerIcon.png")
amber.save(f"{OUT}/ControllerIcon.png")
print("generated icons in", OUT)
