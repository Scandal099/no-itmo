"""Render a brand card for DeepSeek V4.1 Flash without an image model.

Draws at SS times the target resolution, then downsamples with LANCZOS so
every edge and glyph is antialiased.
"""
from PIL import Image, ImageDraw, ImageFont, ImageFilter

W, H = 1600, 1000
SS = 3
w, h = W * SS, H * SS

CORAL = (34, 211, 238)      # cyan
CORAL2 = (59, 130, 246)     # electric blue
TEXT = (241, 245, 249)
MUTED = (148, 163, 184)

FONT_BOLD = "C:/Windows/Fonts/segoeuib.ttf"
FONT_MONO = "C:/Windows/Fonts/consola.ttf"


def s(v):
    return int(round(v * SS))


def vertical_gradient(size, stops):
    """stops: [(position 0..1, (r,g,b)), ...]"""
    ww, hh = size
    col = Image.new("RGB", (1, hh))
    px = col.load()
    for y in range(hh):
        t = y / max(hh - 1, 1)
        for i in range(len(stops) - 1):
            p0, c0 = stops[i]
            p1, c1 = stops[i + 1]
            if p0 <= t <= p1:
                f = (t - p0) / max(p1 - p0, 1e-6)
                px[0, y] = tuple(int(c0[k] + (c1[k] - c0[k]) * f) for k in range(3))
                break
        else:
            px[0, y] = stops[-1][1] if t > stops[-1][0] else stops[0][1]
    return col.resize((ww, hh), Image.BILINEAR)


# ---------------------------------------------------------------- background
bg = vertical_gradient((w, h), [
    (0.00, (13, 18, 27)),
    (0.45, (11, 26, 42)),
    (1.00, (7, 15, 26)),
]).convert("RGB")

# soft cyan glow behind the emblem
cx, cy = s(W / 2), s(380)
GR = s(430)
glow = Image.new("L", (GR * 2, GR * 2), 0)
gp = glow.load()
for y in range(GR * 2):
    for x in range(GR * 2):
        d = ((x - GR) ** 2 + (y - GR) ** 2) ** 0.5 / GR
        if d < 1:
            gp[x, y] = int(70 * (1 - d) ** 2.2)
glow = glow.filter(ImageFilter.GaussianBlur(SS * 6))
bg.paste(Image.new("RGB", glow.size, CORAL), (cx - GR, cy - GR), glow)

# faint dot grid
dots = Image.new("RGBA", (w, h), (0, 0, 0, 0))
dd = ImageDraw.Draw(dots)
step = s(48)
for y in range(0, h, step):
    for x in range(0, w, step):
        dd.ellipse([x, y, x + s(2), y + s(2)], fill=(255, 255, 255, 9))
bg = Image.alpha_composite(bg.convert("RGBA"), dots)

# ---------------------------------------------------------------- badge ring
R = s(150)
ring = Image.new("RGBA", (w, h), (0, 0, 0, 0))
rd = ImageDraw.Draw(ring)
rd.ellipse([cx - R, cy - R, cx + R, cy + R], outline=CORAL + (255,), width=s(4))
ring_glow = ring.filter(ImageFilter.GaussianBlur(SS * 9))
bg = Image.alpha_composite(bg, ring_glow)
bg = Image.alpha_composite(bg, ring)

# outer thin halo ring
halo = Image.new("RGBA", (w, h), (0, 0, 0, 0))
hd = ImageDraw.Draw(halo)
R2 = s(178)
hd.ellipse([cx - R2, cy - R2, cx + R2, cy + R2], outline=(56, 189, 248, 60), width=s(1))
bg = Image.alpha_composite(bg, halo)

# ---------------------------------------------------------------- bolt mark
bolt = [(35, -150), (-85, 8), (-6, 8), (-35, 150), (86, -14), (4, -14)]
pts = [(cx + s(x), cy + s(y)) for x, y in bolt]

mask = Image.new("L", (w, h), 0)
ImageDraw.Draw(mask).polygon(pts, fill=255)

fill = vertical_gradient((w, h), [
    (0.0, (103, 232, 249)),
    (0.5, (34, 211, 238)),
    (1.0, (37, 99, 235)),
]).convert("RGBA")
fill.putalpha(mask)

bolt_glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
bolt_glow.paste(Image.new("RGBA", (w, h), CORAL + (255,)), (0, 0), mask)
bolt_glow = bolt_glow.filter(ImageFilter.GaussianBlur(SS * 14))
bolt_glow.putalpha(bolt_glow.getchannel("A").point(lambda a: int(a * 0.55)))
bg = Image.alpha_composite(bg, bolt_glow)
bg = Image.alpha_composite(bg, fill)

# ---------------------------------------------------------------- typography
dr = ImageDraw.Draw(bg)

title = "DeepSeek V4.1 Flash"
f_title = ImageFont.truetype(FONT_BOLD, s(92))
tb = dr.textbbox((0, 0), title, font=f_title)
dr.text((cx - (tb[2] - tb[0]) / 2 - tb[0], s(596) - tb[1]), title, font=f_title, fill=TEXT)

# divider with faded ends
dy = s(716)
for x in range(s(120), s(1480)):
    t = (x - s(120)) / s(1360)
    a = int(70 * (1 - abs(t - 0.5) * 2) ** 1.6)
    dr.line([(x, dy), (x, dy + s(1))], fill=(34, 211, 238, a))

sub = "deepseek-v4.1-flash-fast"
f_sub = ImageFont.truetype(FONT_MONO, s(32))
sb = dr.textbbox((0, 0), sub, font=f_sub)
dr.text((cx - (sb[2] - sb[0]) / 2 - sb[0], s(748) - sb[1]), sub, font=f_sub, fill=MUTED)

out = bg.convert("RGB").resize((W, H), Image.LANCZOS)
out.save("C:/Work/study/itmofucker/deepseek-v4.1-flash-logo.png")
print("saved", out.size)