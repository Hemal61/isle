"""The Icon Composer icon the native app is built with (assets/logo/AppIcon.icon)."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICON = ROOT / "assets" / "logo" / "AppIcon.icon"


def srgb(color: str) -> str:
    r, g, b = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    return f"srgb:{r:.5f},{g:.5f},{b:.5f},1.00000"


def test_icon_package_layers_exist() -> None:
    spec = json.loads((ICON / "icon.json").read_text())
    names = [layer["image-name"] for group in spec["groups"] for layer in group["layers"]]
    assert names, "the icon needs at least one layer"
    for name in names:
        assert (ICON / "Assets" / name).is_file(), name
    assert spec["supported-platforms"]["squares"] == "shared"  # macOS uses the square icon


def test_icon_matches_the_atoll_colors() -> None:
    source = (ROOT / "assets" / "logo" / "source" / "make_icons.py").read_text()
    top, bottom = re.search(r'TOP, BOTTOM, INK = "(#\w{6})", "(#\w{6})"', source).groups()
    spec = json.loads((ICON / "icon.json").read_text())
    assert spec["fill"]["linear-gradient"] == [srgb(top), srgb(bottom)]


def test_native_build_compiles_the_icon_with_a_fallback() -> None:
    script = (ROOT / "macos" / "make_shell_app.sh").read_text()
    assert "assets/logo/AppIcon.icon" in script and "actool" in script
    assert "CFBundleIconName" in script  # what makes macOS 26+ use Assets.car
    assert 'cp "$PROJECT/assets/logo/AppIcon.icns"' in script  # older Xcode still gets an icon
