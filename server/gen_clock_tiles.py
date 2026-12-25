#!/usr/bin/env python3
"""Pre-render the local clock tiles for the Kindle (Option A power saving).

The daemon on the Kindle redraws HH and MM locally every minute from these
1-bit tiles (no network); the colon is left untouched from the last full
dashboard image. Geometry matches server/weather.py (1448x1072 landscape,
clock drawn at right edge anchor "rt" x=1384 y=34, Noto Sans CJK Bold 140px,
then rotated cw90 into the 1072x1448 framebuffer viewport).

Outputs (default ../clocks):
  h_00.png .. h_23.png   hour tile (portrait)   at (HX,HY)
  m_00.png .. m_59.png   minute tile (portrait) at (MX,MY)
  tiles.pos              "HX HY MX MY" for the Kindle daemon
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
import weather as w  # noqa: E402

R = w.W - 64
FONT_SIZE = 140
CLOCK_TOP = 34
# Rectangles chosen in the gaps between glyph pixels (measured on the 140px font):
#   HH digits dark x 1014..1166, colon 1183..1208, MM digits 1223..1375, dark y 34..141
HOUR_X0, HOUR_X1 = 1004, 1178
MIN_X0, MIN_X1 = 1213, 1382
Y0, Y1 = 28, 148


def render_clock_bit(cfg, text: str) -> Image.Image:
    img = Image.new("L", (w.W, w.H), 255)
    d = ImageDraw.Draw(img)
    d.text((R, CLOCK_TOP), text, font=w.font(cfg, FONT_SIZE), fill=0, anchor="rt")
    return img.convert("1", dither=Image.Dither.NONE if hasattr(Image, "Dither") else 0)


def portrait_tile(bit_landscape: Image.Image, x0: int, x1: int) -> Image.Image:
    """Rotate cw90 (same as kindle_variant) and crop the landscape rect x0..x1, Y0..Y1."""
    rot = bit_landscape.transpose(Image.ROTATE_270)  # 1072 x 1448, landscape top -> right
    # landscape (x,y) -> portrait (H-1-y, x)
    box = (w.H - Y1, x0, w.H - Y0, x1)
    return rot.crop(box)


def main(out_dir: Path):
    cfg = w.load_cfg()
    out_dir.mkdir(parents=True, exist_ok=True)
    for f in out_dir.glob("*.png"):
        f.unlink()
    for hh in range(24):
        # positions depend only on the tabular layout; MM=35 is arbitrary
        tile = portrait_tile(render_clock_bit(cfg, f"{hh:02d}:35"), HOUR_X0, HOUR_X1)
        tile.save(out_dir / f"h_{hh:02d}.png", format="PNG", optimize=True)
    for mm in range(60):
        tile = portrait_tile(render_clock_bit(cfg, f"08:{mm:02d}"), MIN_X0, MIN_X1)
        tile.save(out_dir / f"m_{mm:02d}.png", format="PNG", optimize=True)
    pos_line = f"924 1004 924 {MIN_X0 + (w.H - Y1 - (w.H - Y1))}\n"
    # HX=924 (H-Y1), HY=HOUR_X0, MX=924, MY=MIN_X0
    hx, hy = w.H - Y1, HOUR_X0
    mx, my = w.H - Y1, MIN_X0
    (out_dir / "tiles.pos").write_text(f"{hx} {hy} {mx} {my}\n")

    # self-check: pasting HH/MM tiles over another time's direct render reproduces it exactly
    cases = [("00:00", 0, 0), ("08:35", 8, 35), ("12:34", 12, 34), ("23:59", 23, 59)]
    for text, hh, mm in cases:
        direct = render_clock_bit(cfg, text).transpose(Image.ROTATE_270)
        base = render_clock_bit(cfg, "12:34").transpose(Image.ROTATE_270).copy()
        hour = Image.open(out_dir / f"h_{hh:02d}.png")
        minute = Image.open(out_dir / f"m_{mm:02d}.png")
        base.paste(hour, (hx, hy))
        base.paste(minute, (mx, my))
        diff = Image.eval(Image.merge("L", [Image.eval(c, lambda p: p) for c in [base.convert("L")]]), lambda p: p)
        import numpy as np
        a = np.array(base.convert("L"))
        b = np.array(direct.convert("L"))
        n = int((a != b).sum())
        print(f"selfcheck {text}: mismatched pixels = {n} / {a.size}")
        if n:
            ys, xs = (a != b).nonzero()
            print("   bbox", xs.min(), xs.max(), ys.min(), ys.max())
            raise SystemExit(1)
    print(f"wrote {len(list(out_dir.glob('*.png')))} tiles + tiles.pos to {out_dir}; boxes: h=({hx},{hy}) m=({mx},{my})")


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "clocks"
    main(out)
