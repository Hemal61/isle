"""The in-app logo and colours follow the Atoll app icon, in dark and light, with readable contrast."""

from __future__ import annotations

import time
from typing import Any

from playwright.sync_api import Page, expect

from isle.providers.fake import say

from .isle_ui_server import IsleServer

SKY, INDIGO = "rgb(56, 189, 248)", "rgb(79, 70, 229)"  # #38BDF8 and #4F46E5, the icon's gradient

# WCAG contrast of two computed CSS colours ("rgb(r, g, b)" or "rgba(...)" on an opaque base)
CONTRAST_JS = """([a, b]) => {
  const rgb = (s) => s.match(/[\\d.]+/g).slice(0, 3).map(Number);
  const lum = (c) => {
    const lin = (v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
    const [r, g, b] = rgb(c).map(lin);
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}"""


def css(page: Page, selector: str, prop: str) -> str:
    return str(
        page.eval_on_selector(selector, f"(e) => getComputedStyle(e).getPropertyValue('{prop}').trim()")
    )


def accent(page: Page) -> str:
    """The accent colour as the browser resolves it (via the send button's background)."""
    return css(page, "#send", "background-color")


def contrast(page: Page, a: str, b: str) -> float:
    return float(page.evaluate(CONTRAST_JS, [a, b]))


def test_logos_are_the_atoll_mark_in_the_icon_colours(isle: Page) -> None:
    for logo in (isle.locator(".brand .logo"), isle.locator("#empty .logo")):
        expect(logo).to_have_attribute("data-mark", "atoll")
        expect(logo.locator(".logo-ring")).to_have_count(1)
        expect(logo.locator(".logo-core")).to_have_count(1)
        assert logo.locator(".logo-stem, .logo-dot, .logo-smile").count() == 0, (
            "the old Lit i art is still there"
        )
        fill = logo.locator(".logo-tile").get_attribute("fill")
        assert fill == "url(#isle-grad)"
    assert css(isle, "#isle-grad .logo-top", "stop-color") == SKY
    assert css(isle, "#isle-grad .logo-bottom", "stop-color") == INDIGO
    assert css(isle, "#empty .logo-ring", "stroke") == "rgb(255, 255, 255)"
    expect(isle.get_by_role("img", name="Isle")).to_be_visible()


def test_accent_follows_the_icon_with_readable_contrast(isle: Page) -> None:
    for scheme, want in (("dark", SKY), ("light", INDIGO)):
        isle.emulate_media(color_scheme=scheme)  # type: ignore[arg-type]
        assert accent(isle) == want, f"{scheme} accent"
        bg = css(isle, "#chat-scroll", "background-color")
        if bg in ("", "rgba(0, 0, 0, 0)"):
            bg = css(isle, "body", "background-color")
        ink = css(isle, "#send", "color")
        # links and accent text on the page (WCAG AA body text), and the send button's arrow
        assert contrast(isle, want, bg) >= 4.5, f"{scheme}: accent on background"
        assert contrast(isle, ink, want) >= 4.5, f"{scheme}: send button ink on accent"


def test_increase_contrast_strengthens_the_accent(isle: Page) -> None:
    for scheme, want in (("light", "rgb(55, 48, 163)"), ("dark", "rgb(125, 211, 252)")):  # #3730A3, #7DD3FC
        isle.emulate_media(color_scheme=scheme, contrast="more")  # type: ignore[arg-type]
        assert accent(isle) == want, f"{scheme} accent with Increase Contrast"
        isle.evaluate(f"document.documentElement.dataset.theme = '{scheme}'")  # chosen in Settings, too
        assert accent(isle) == want, f"{scheme} (set in Settings) accent with Increase Contrast"
        isle.evaluate("delete document.documentElement.dataset.theme")
    isle.emulate_media(contrast="no-preference")


def test_model_state_shows_on_the_logo_core(isle: Page) -> None:
    core = "#empty .logo-core"
    isle.evaluate("document.body.className = 'model-ready'")
    expect(isle.locator(core)).to_have_css("opacity", "1")
    isle.evaluate("document.body.className = 'model-off'")
    expect(isle.locator(core)).to_have_css("opacity", "0.45")
    isle.evaluate("document.body.className = 'model-loading'")
    assert css(isle, core, "animation-name") == "pulse"


def test_thinking_shows_the_turning_atoll(isle: Page, isle_server: IsleServer) -> None:
    def slow(_messages: Any) -> Any:
        time.sleep(1.5)
        return say("All done.")

    isle_server.script([slow])
    isle.locator("#input").fill("think a little")
    isle.locator("#input").press("Enter")
    mark = isle.locator(".thinker .mark").first
    expect(mark).to_be_visible()
    assert mark.locator(".logo-tile").get_attribute("fill") == "url(#isle-grad)"
    assert css(isle, ".thinker .mark .logo-ring", "animation-name") == "atoll-turn"
    expect(isle.locator(".msg.assistant").last).to_contain_text("All done.")
