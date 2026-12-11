"""Build every Isle icon file from one definition (the "Atoll" mark).

Run from the repo root:

    uv run --no-project --with resvg-py --with icnsutil --with pillow \
        python assets/logo/source/make_icons.py

Writes, under assets/logo/:
  isle.svg                 full icon (Apple macOS grid, with drop shadow) - also the web favicon
  isle-small.svg           heavier-weight art (no shadow) tuned for 16 and 32 px
  isle-1024.png, isle-256.png
  AppIcon.icns             used by launcher/make_app.sh and macos/make_shell_app.sh
  AppIcon.appiconset/      Xcode asset catalog icon set (all macOS sizes)
  AppIcon.icon/            Icon Composer icon (macOS 26+). macos/make_shell_app.sh compiles it with
                           actool into Assets.car, so the Dock shows it full-bleed instead of
                           putting the old-style icon inside a gray rounded frame.
"""

from __future__ import annotations

import io
import json
import math
import pathlib

import icnsutil
import resvg_py
from PIL import Image

LOGO = pathlib.Path(__file__).resolve().parent.parent

TOP, BOTTOM, INK = "#38BDF8", "#4F46E5", "#FFFFFF"


def squircle(half: float, cx: float = 512, cy: float = 512, n: float = 5.0, steps: int = 360) -> str:
    """Continuous-corner (superellipse) outline, close to Apple's app icon shape."""
    pts = []
    for i in range(steps):
        t = 2 * math.pi * i / steps
        c, s = math.cos(t), math.sin(t)
        x = cx + half * math.copysign(abs(c) ** (2 / n), c)
        y = cy + half * math.copysign(abs(s) ** (2 / n), s)
        pts.append(f"{x:.1f} {y:.1f}")
    return "M" + " L".join(pts) + " Z"


def atoll(ring_r: float, ring_w: float, core_r: float) -> str:
    """A ring with a gap at the top right (the atoll) around a solid core (the model)."""

    def at(deg: float) -> tuple[float, float]:
        return 512 + ring_r * math.cos(math.radians(deg)), 512 + ring_r * math.sin(math.radians(deg))

    (x0, y0), (x1, y1) = at(-40), at(250)
    return (
        f'<path d="M{x0:.1f} {y0:.1f} A{ring_r} {ring_r} 0 1 1 {x1:.1f} {y1:.1f}" fill="none" '
        f'stroke="{INK}" stroke-width="{ring_w}" stroke-linecap="round"/>\n'
        f'    <circle cx="512" cy="512" r="{core_r}" fill="{INK}"/>'
    )


def svg(small: bool = False) -> str:
    half = 412  # Apple macOS grid: 824 px body on a 1024 canvas, at every size
    shape = squircle(half)
    glyph = atoll(ring_r=215, ring_w=140, core_r=84) if small else atoll(ring_r=220, ring_w=110, core_r=70)
    shadow = "" if small else ' filter="url(#drop)"'
    title = "Isle (small sizes)" if small else "Isle"
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" role="img" aria-label="Isle">
<title>{title}</title>
<defs>
  <linearGradient id="bg" gradientUnits="userSpaceOnUse" x1="0" y1="{512 - half}" x2="0" y2="{512 + half}">
    <stop offset="0" stop-color="{TOP}"/><stop offset="1" stop-color="{BOTTOM}"/>
  </linearGradient>
  <filter id="drop" color-interpolation-filters="sRGB" x="-20%" y="-20%" width="140%" height="140%">
    <feGaussianBlur in="SourceAlpha" stdDeviation="10"/><feOffset dy="10"/>
    <feComponentTransfer><feFuncA type="linear" slope=".28"/></feComponentTransfer>
    <feMerge><feMergeNode/><feMergeNode in="SourceGraphic"/></feMerge>
  </filter>
</defs>
<g{shadow}>
  <path d="{shape}" fill="url(#bg)"/>
  <g>
    {glyph}
  </g>
</g>
</svg>
"""


def hex_to_srgb(color: str) -> str:
    r, g, b = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    return f"srgb:{r:.5f},{g:.5f},{b:.5f},1.00000"


def icon_composer() -> tuple[str, str]:
    """The Icon Composer package: the gradient is the icon's fill, the Atoll is its one layer.

    macOS draws the squircle, glass and shadow itself, so the layer is the bare glyph on a
    1024 canvas. Returns (icon.json, Assets/atoll.svg).
    """
    glyph = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">
  {atoll(ring_r=220, ring_w=110, core_r=70)}
</svg>
"""
    spec = {
        "fill": {"linear-gradient": [hex_to_srgb(TOP), hex_to_srgb(BOTTOM)]},
        "groups": [
            {
                "layers": [{"image-name": "atoll.svg", "name": "atoll"}],
                "shadow": {"kind": "neutral", "opacity": 0.5},
                "translucency": {"enabled": True, "value": 0.5},
            }
        ],
        "supported-platforms": {"squares": "shared"},
    }
    return json.dumps(spec, indent=2) + "\n", glyph


def png(markup: str, size: int) -> bytes:
    raw = bytes(resvg_py.svg_to_bytes(svg_string=markup, width=size, height=size))
    buf = io.BytesIO()
    Image.open(io.BytesIO(raw)).convert("RGBA").save(buf, "PNG", optimize=True)
    return buf.getvalue()


# (point size, scale) pairs macOS asks for; pixels below 64 use the small-size art.
MAC_SIZES = [(16, 1), (16, 2), (32, 1), (32, 2), (128, 1), (128, 2), (256, 1), (256, 2), (512, 1), (512, 2)]
ICNS_KEYS = {16: "icp4", 32: "icp5", 64: "icp6", 128: "ic07", 256: "ic08", 512: "ic09", 1024: "ic10"}
RETINA_KEYS = {32: "ic11", 64: "ic12", 256: "ic13", 512: "ic14"}  # @2x of 16, 32, 128, 256


def main() -> None:
    full, small = svg(), svg(small=True)
    (LOGO / "isle.svg").write_text(full)
    (LOGO / "isle-small.svg").write_text(small)
    art = lambda px: png(small if px < 64 else full, px)  # noqa: E731
    (LOGO / "isle-1024.png").write_bytes(art(1024))
    (LOGO / "isle-256.png").write_bytes(art(256))

    iconset = LOGO / "AppIcon.appiconset"
    iconset.mkdir(exist_ok=True)
    for old in iconset.glob("*.png"):
        old.unlink()
    images = []
    for pt, scale in MAC_SIZES:
        name = f"icon_{pt}x{pt}{'@2x' if scale == 2 else ''}.png"
        (iconset / name).write_bytes(art(pt * scale))
        images.append({"idiom": "mac", "size": f"{pt}x{pt}", "scale": f"{scale}x", "filename": name})
    (iconset / "Contents.json").write_text(
        json.dumps({"images": images, "info": {"author": "xcode", "version": 1}}, indent=2) + "\n"
    )

    spec, glyph = icon_composer()
    (LOGO / "AppIcon.icon" / "Assets").mkdir(parents=True, exist_ok=True)
    (LOGO / "AppIcon.icon" / "icon.json").write_text(spec)
    (LOGO / "AppIcon.icon" / "Assets" / "atoll.svg").write_text(glyph)

    icns = icnsutil.IcnsFile()
    for px, key in ICNS_KEYS.items():
        icns.add_media(key, data=art(px))
    for px, key in RETINA_KEYS.items():
        icns.add_media(key, data=art(px))
    icns.write(str(LOGO / "AppIcon.icns"))
    print("wrote", ", ".join(sorted(p.name for p in LOGO.iterdir() if p.is_file())))


if __name__ == "__main__":
    main()
