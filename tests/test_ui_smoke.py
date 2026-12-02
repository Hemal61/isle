"""UI smoke tests: the page loads, keeps every control the app script needs, and stays accessible.

These read the shipped HTML/CSS/JS as text, so they run anywhere (no browser needed).
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

from iclaude import native_mac

WEB = Path(__file__).resolve().parents[1] / "web"


class _Buttons(HTMLParser):
    """Collects each <button>'s attributes and the text inside it."""

    def __init__(self) -> None:
        super().__init__()
        self.buttons: list[tuple[dict[str, str | None], str]] = []
        self._stack: list[tuple[dict[str, str | None], list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "button":
            self._stack.append((dict(attrs), []))

    def handle_data(self, data: str) -> None:
        for _, text in self._stack:
            text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "button" and self._stack:
            attrs, text = self._stack.pop()
            self.buttons.append((attrs, "".join(text).strip()))


def _html() -> str:
    return (WEB / "index.html").read_text()


def test_every_id_the_script_looks_up_exists() -> None:
    html, js = _html(), (WEB / "app.js").read_text()
    ids = set(re.findall(r'id="([^"]+)"', html))
    wanted = set(re.findall(r'\$\("#([A-Za-z0-9_-]+)"\)', js))
    missing = sorted(wanted - ids)
    assert not missing, f"app.js looks up ids that index.html no longer has: {missing}"


def test_icon_only_buttons_have_accessible_names() -> None:
    p = _Buttons()
    p.feed(_html())
    assert p.buttons, "no buttons parsed"
    unnamed = [
        a.get("id") or a.get("class")
        for a, text in p.buttons
        if not text and not a.get("aria-label") and not a.get("aria-labelledby")
    ]
    assert not unnamed, f"buttons VoiceOver can't name: {unnamed}"


def test_segmented_effort_is_a_radiogroup() -> None:
    html = _html()
    assert 'id="effort-seg"' in html and 'role="radiogroup"' in html
    assert len(re.findall(r'role="radio"', html)) >= 4


def test_css_respects_system_accessibility_settings() -> None:
    css = (WEB / "native.css").read_text() + (WEB / "app.css").read_text()
    for query in (
        "prefers-color-scheme: dark",
        "prefers-contrast: more",
        "prefers-reduced-motion: reduce",
        "prefers-reduced-transparency: reduce",
    ):
        assert query in css, query


def test_lit_i_logo_is_still_shipped() -> None:
    html = _html()
    assert "logo" in html.lower()


def test_menu_shortcuts_are_unique_and_commands_are_handled() -> None:
    js = (WEB / "app.js").read_text()
    seen: dict[tuple[str, str], str] = {}
    for _menu, items in native_mac.MENUS:
        for title, cmd, key, mods, _symbol in items:
            if cmd is None or not key:
                continue
            combo = (key, "".join(sorted(mods)))
            assert combo not in seen, f"{title} and {seen[combo]} share a shortcut"
            seen[combo] = title
            if not cmd.startswith("@") and cmd != "help":
                assert f'"{cmd}"' in js, f"the page doesn't handle menu command {cmd!r}"


def test_menu_commands_are_quoted_safely() -> None:
    js = native_mac.js_command('x");alert(1);("')
    assert js.startswith("window.iclaudeCommand && window.iclaudeCommand(")
    assert '\\"' in js  # the quote is escaped, so the page sees one string
