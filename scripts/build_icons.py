"""Generate Apple HIG macOS squircle icon assets (.icns, .appiconset, 1024 PNG, .ico) from raw artwork."""

from __future__ import annotations

import argparse
from io import BytesIO
import json
from pathlib import Path
import struct
import sys

from PIL import Image, ImageChops, ImageDraw, ImageFilter


CANVAS_SIZE = 1024
SQUIRCLE_SIZE = 824
SQUIRCLE_EXPONENT = 4.6  # Continuous Apple HIG superellipse curvature


def _make_squircle_mask(canvas_size: int = CANVAS_SIZE, box_size: int = SQUIRCLE_SIZE, scale: int = 4) -> Image.Image:
    """Create a 4x supersampled anti-aliased Apple superellipse squircle alpha mask."""
    hi = canvas_size * scale
    half = (box_size * scale) / 2.0
    cx = cy = hi / 2.0

    # Compute superellipse mask directly via PIL/bytearray for fast zero-numpy execution
    buf = bytearray(hi * hi)
    inv_half = 1.0 / half
    n = SQUIRCLE_EXPONENT
    # Precompute 1D power table for |dx / half|^n in [0, 1.05]
    max_d = int(half) + 2
    pow_table = [(i * inv_half) ** n for i in range(max_d + 1)]

    y0 = int(max(0, cy - max_d))
    y1 = int(min(hi, cy + max_d))
    x0 = int(max(0, cx - max_d))
    x1 = int(min(hi, cx + max_d))

    for y in range(y0, y1):
        dy = abs(y + 0.5 - cy)
        dy_i = int(dy)
        if dy_i > max_d:
            continue
        py = pow_table[dy_i]
        if py > 1.02:
            continue
        row_off = y * hi
        for x in range(x0, x1):
            dx = abs(x + 0.5 - cx)
            dx_i = int(dx)
            if dx_i > max_d:
                continue
            val = py + pow_table[dx_i]
            if val <= 0.992:
                buf[row_off + x] = 255
            elif val < 1.008:
                # Smooth edge ramp across boundary
                alpha = int(max(0.0, min(1.0, (1.008 - val) / 0.016)) * 255)
                buf[row_off + x] = alpha

    mask_hi = Image.frombytes("L", (hi, hi), bytes(buf))
    return mask_hi.resize((canvas_size, canvas_size), Image.Resampling.LANCZOS)


def build_apple_squircle_icon(raw_image_path: Path) -> Image.Image:
    """Compose Apple HIG 1024x1024 RGBA icon with squircle mask, rim highlight, and Dock shadow."""
    src = Image.open(raw_image_path).convert("RGBA")
    # Fit raw 1024x1024 artwork cleanly inside the 824x824 squircle region with slight zoom-out
    # so the full-bleed gradient fills the squircle and the 3D calendar card has crisp breathing room.
    inner_size = int(SQUIRCLE_SIZE * 1.10)  # 906px centered in 1024px leaves full-bleed background to squircle edge
    src_resized = src.resize((inner_size, inner_size), Image.Resampling.LANCZOS)

    art_canvas = Image.new("RGBA", (CANVAS_SIZE, CANVAS_SIZE), (0, 0, 0, 0))
    offset = (CANVAS_SIZE - inner_size) // 2
    art_canvas.paste(src_resized, (offset, offset))

    squircle_mask = _make_squircle_mask(CANVAS_SIZE, SQUIRCLE_SIZE, scale=4)

    # Subtle top-edge inner glass rim highlight (Apple macOS icon tactile polish)
    shifted_down = ImageChops.offset(squircle_mask, 0, 2)
    rim_mask = ImageChops.subtract(squircle_mask, shifted_down)
    rim_layer = Image.new("RGBA", (CANVAS_SIZE, CANVAS_SIZE), (255, 255, 255, 0))
    rim_white = Image.new("RGBA", (CANVAS_SIZE, CANVAS_SIZE), (255, 255, 255, 58))
    rim_layer.paste(rim_white, (0, 0), rim_mask)

    masked_icon = Image.new("RGBA", (CANVAS_SIZE, CANVAS_SIZE), (0, 0, 0, 0))
    masked_icon.paste(art_canvas, (0, 0), squircle_mask)
    masked_icon = Image.alpha_composite(masked_icon, rim_layer)
    # Re-clamp to exact squircle alpha
    r, g, b, _ = masked_icon.split()
    masked_icon = Image.merge("RGBA", (r, g, b, squircle_mask))

    # Authentic macOS Dock soft drop shadow (dy=+16px, Gaussian blur 22px, ~34% opacity)
    shadow_alpha = squircle_mask.point(lambda a: int(a * 0.34))
    shadow_layer = Image.new("RGBA", (CANVAS_SIZE, CANVAS_SIZE), (6, 18, 36, 0))
    shadow_fill = Image.new("RGBA", (CANVAS_SIZE, CANVAS_SIZE), (6, 18, 36, 255))
    shadow_layer.paste(shadow_fill, (0, 16), shadow_alpha)
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=22))

    final_icon = Image.alpha_composite(shadow_layer, masked_icon)
    return final_icon


def _png_bytes(img: Image.Image, size: int) -> bytes:
    resized = img if img.size == (size, size) else img.resize((size, size), Image.Resampling.LANCZOS)
    bio = BytesIO()
    resized.save(bio, format="PNG", optimize=True)
    return bio.getvalue()


def write_icns(master_1024: Image.Image, out_icns: Path) -> None:
    """Write a standard Apple ICNS container with all modern PNG OSType icon chunks."""
    # Standard Apple ICNS PNG chunk types (1x and @2x Retina)
    chunks_spec = [
        (b"icp4", 16),
        (b"icp5", 32),
        (b"ic11", 32),    # 16x16@2x
        (b"icp6", 64),
        (b"ic12", 64),    # 32x32@2x
        (b"ic07", 128),
        (b"ic08", 256),
        (b"ic13", 256),   # 128x128@2x
        (b"ic09", 512),
        (b"ic14", 512),   # 256x256@2x
        (b"ic10", 1024),  # 512x512@2x
    ]
    png_cache: dict[int, bytes] = {}
    body = bytearray()
    for ostype, px in chunks_spec:
        if px not in png_cache:
            png_cache[px] = _png_bytes(master_1024, px)
        payload = png_cache[px]
        body.extend(ostype)
        body.extend(struct.pack(">I", 8 + len(payload)))
        body.extend(payload)

    total_len = 8 + len(body)
    out_icns.parent.mkdir(parents=True, exist_ok=True)
    with open(out_icns, "wb") as fp:
        fp.write(b"icns")
        fp.write(struct.pack(">I", total_len))
        fp.write(body)


def write_xcode_appiconset(master_1024: Image.Image, appiconset_dir: Path) -> None:
    """Export an Xcode-compliant AppIcon.appiconset directory with Contents.json and 10 PNGs."""
    appiconset_dir.mkdir(parents=True, exist_ok=True)
    specs = [
        ("16x16", "1x", 16, "icon_16x16.png"),
        ("16x16", "2x", 32, "icon_16x16@2x.png"),
        ("32x32", "1x", 32, "icon_32x32.png"),
        ("32x32", "2x", 64, "icon_32x32@2x.png"),
        ("128x128", "1x", 128, "icon_128x128.png"),
        ("128x128", "2x", 256, "icon_128x128@2x.png"),
        ("256x256", "1x", 256, "icon_256x256.png"),
        ("256x256", "2x", 512, "icon_256x256@2x.png"),
        ("512x512", "1x", 512, "icon_512x512.png"),
        ("512x512", "2x", 1024, "icon_512x512@2x.png"),
    ]
    images_json = []
    for pt_size, scale, px, filename in specs:
        (appiconset_dir / filename).write_bytes(_png_bytes(master_1024, px))
        images_json.append(
            {
                "filename": filename,
                "idiom": "mac",
                "scale": scale,
                "size": pt_size,
            }
        )
    contents = {
        "images": images_json,
        "info": {"author": "xcode", "version": 1},
    }
    (appiconset_dir / "Contents.json").write_text(json.dumps(contents, indent=2) + "\n", encoding="utf-8")


def write_ico(master_1024: Image.Image, out_ico: Path) -> None:
    """Export multi-resolution Windows ICO matching the macOS icon."""
    out_ico.parent.mkdir(parents=True, exist_ok=True)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    master_1024.save(out_ico, format="ICO", sizes=sizes)


def render_preview_sheet(master_1024: Image.Image, out_preview: Path) -> None:
    """Render a visual verification sheet (light canvas, macOS dark Dock, and multi-size grid)."""
    w, h = 1280, 620
    sheet = Image.new("RGBA", (w, h), (241, 245, 249, 255))
    draw = ImageDraw.Draw(sheet)

    # Left light card
    draw.rounded_rectangle([32, 32, 580, 588], radius=28, fill=(255, 255, 255, 255), outline=(203, 213, 225, 255), width=2)
    icon_420 = master_1024.resize((420, 420), Image.Resampling.LANCZOS)
    sheet.alpha_composite(icon_420, (96, 86))

    # Top-right dark macOS Dock strip
    draw.rounded_rectangle([612, 32, 1248, 320], radius=28, fill=(15, 23, 42, 255))
    draw.rounded_rectangle([660, 118, 1200, 268], radius=34, fill=(30, 41, 59, 210), outline=(148, 163, 184, 90), width=2)

    # Neighbor dock icons (muted placeholders) + hero icon in center
    dock_slots = [696, 796, 896, 996, 1096]
    placeholder_colors = [(59, 130, 246), (100, 116, 139), None, (16, 185, 129), (244, 63, 94)]
    for x, col in zip(dock_slots, placeholder_colors):
        if col is None:
            icon_88 = master_1024.resize((88, 88), Image.Resampling.LANCZOS)
            sheet.alpha_composite(icon_88, (x - 6, 146))
        else:
            draw.rounded_rectangle([x, 152, x + 76, 228], radius=18, fill=col + (210,))

    # Bottom-right multi-size crispness row (128, 64, 32, 16)
    draw.rounded_rectangle([612, 344, 1248, 588], radius=28, fill=(255, 255, 255, 255), outline=(203, 213, 225, 255), width=2)
    cur_x = 670
    for sz in (144, 96, 64, 32, 16):
        resized = master_1024.resize((sz, sz), Image.Resampling.LANCZOS)
        y = 466 - sz // 2
        sheet.alpha_composite(resized, (cur_x, y))
        cur_x += sz + 44

    out_preview.parent.mkdir(parents=True, exist_ok=True)
    sheet.convert("RGB").save(out_preview, format="PNG")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build macOS .icns, Xcode AppIcon.appiconset, 1024 PNG, and Windows .ico.")
    parser.add_argument("raw_image", type=Path, help="Path to 1:1 raw icon artwork (PNG/JPG).")
    parser.add_argument("--assets-dir", type=Path, default=Path(__file__).resolve().parents[1] / "assets")
    parser.add_argument("--preview", type=Path, default=None)
    args = parser.parse_args()

    if not args.raw_image.exists():
        print(f"Input image not found: {args.raw_image}", file=sys.stderr)
        return 1

    master_1024 = build_apple_squircle_icon(args.raw_image)
    out_png = args.assets_dir / "AppIcon_1024.png"
    out_icns = args.assets_dir / "AppIcon.icns"
    out_appiconset = args.assets_dir / "AppIcon.appiconset"
    out_ico = args.assets_dir / "app_icon.ico"

    out_png.parent.mkdir(parents=True, exist_ok=True)
    master_1024.save(out_png, format="PNG", optimize=True)
    write_icns(master_1024, out_icns)
    write_xcode_appiconset(master_1024, out_appiconset)
    write_ico(master_1024, out_ico)

    if args.preview is not None:
        render_preview_sheet(master_1024, args.preview)

    print(f"Generated:\n  PNG:  {out_png}\n  ICNS: {out_icns}\n  XCODE:{out_appiconset}\n  ICO:  {out_ico}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
