"""Attachments: limits, refusing programs, extraction for every type, and how they reach the model."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import TEST_HOSTS, make_test_client

from isle.agent.loop import ATTACH_MARK
from isle.attachments import (
    MAX_BYTES,
    AttachmentError,
    attachment_note,
    check_upload,
    kind_of,
    ocr_text,
    process,
)
from isle.config import Paths, Settings
from isle.providers import FakeProvider
from isle.providers.fake import say
from isle.runtime import Runtime
from isle.server import create_app


def test_limits_and_programs_are_refused() -> None:
    with pytest.raises(AttachmentError, match="25 MB"):
        check_upload("big.txt", b"x" * (MAX_BYTES + 1))
    for name in ("setup.exe", "Thing.app/Contents/x", "installer.pkg", "run.command"):
        with pytest.raises(AttachmentError):
            check_upload(name, b"hello")
    with pytest.raises(AttachmentError, match="executable"):
        check_upload("innocent.txt", b"\xcf\xfa\xed\xfe" + b"\x00" * 20)  # a Mach-O binary
    check_upload("script.py", b"print('hi')\n")  # code is fine


def make(tmp: Path, name: str, body: bytes) -> str:
    (tmp / "attachments").mkdir(exist_ok=True)
    (tmp / "attachments" / name).write_bytes(body)
    return f"attachments/{name}"


def test_text_code_csv_and_big_files(tmp_path: Path) -> None:
    a = process(tmp_path, make(tmp_path, "data.csv", b"a,b\n1,2\n"))
    assert (a.kind, a.inline, a.extract) == ("text", True, "attachments/data.csv") and a.tokens > 0
    big = process(tmp_path, make(tmp_path, "log.txt", b"line of log text\n" * 5000))
    assert big.kind == "text" and not big.inline
    note = attachment_note(tmp_path, [a, big], sees_images=False, mark=ATTACH_MARK)
    assert "```csv\na,b\n1,2" in note and "read_file path='attachments/log.txt'" in note
    assert kind_of(tmp_path / make(tmp_path, "blob.bin", b"\x00\x01\x02")) == "binary"


@pytest.mark.macos
@pytest.mark.skipif(not shutil.which("textutil"), reason="macOS only")
def test_documents_with_textutil_and_pdfkit(tmp_path: Path) -> None:
    src = tmp_path / "r.txt"
    src.write_text("Quarterly report\nRevenue grew 12 percent.\n")
    (tmp_path / "attachments").mkdir()
    subprocess.run(
        ["textutil", "-convert", "docx", str(src), "-output", str(tmp_path / "attachments" / "r.docx")],
        check=True,
    )
    d = process(tmp_path, "attachments/r.docx")
    assert d.kind == "document" and "Revenue grew 12 percent" in (tmp_path / d.extract).read_text()
    if shutil.which("cupsfilter"):
        pdf = subprocess.run(["cupsfilter", str(src)], capture_output=True).stdout
        (tmp_path / "attachments" / "r.pdf").write_bytes(pdf)
        p = process(tmp_path, "attachments/r.pdf")
        assert p.kind == "pdf" and "Revenue grew 12 percent" in (tmp_path / p.extract).read_text()


def _text_png(path: Path) -> bool:
    try:
        from AppKit import (  # type: ignore[import-not-found]
            NSBitmapImageRep,
            NSColor,
            NSFont,
            NSFontAttributeName,
            NSForegroundColorAttributeName,
            NSImage,
            NSMakeRect,
            NSPNGFileType,
            NSRectFill,
            NSString,
        )
        from Foundation import NSMakePoint, NSMakeSize  # type: ignore[import-not-found]
    except ImportError:
        return False
    img = NSImage.alloc().initWithSize_(NSMakeSize(600, 160))
    img.lockFocus()
    NSColor.whiteColor().set()
    NSRectFill(NSMakeRect(0, 0, 600, 160))
    NSString.stringWithString_("Invoice total: 42.50 EUR").drawAtPoint_withAttributes_(
        NSMakePoint(20, 60),
        {
            NSFontAttributeName: NSFont.systemFontOfSize_(36),
            NSForegroundColorAttributeName: NSColor.blackColor(),
        },
    )
    img.unlockFocus()
    rep = NSBitmapImageRep.imageRepWithData_(img.TIFFRepresentation())
    rep.representationUsingType_properties_(NSPNGFileType, {}).writeToFile_atomically_(str(path), True)
    return True


@pytest.mark.macos
def test_pictures_are_read_on_device_when_the_model_cannot_see(tmp_path: Path) -> None:
    (tmp_path / "attachments").mkdir()
    if (
        not _text_png(tmp_path / "attachments" / "shot.png")
        or ocr_text(tmp_path / "attachments" / "shot.png") is None
    ):
        pytest.skip("macOS Vision through pyobjc not available")
    a = process(tmp_path, "attachments/shot.png")
    assert a.kind == "image" and "Invoice total: 42.50 EUR" in (tmp_path / a.extract).read_text()
    note = attachment_note(tmp_path, [a], sees_images=False, mark=ATTACH_MARK)
    assert "This model can't see images; using extracted text." in note and "42.50" in note
    assert "can't see" not in attachment_note(tmp_path, [a], sees_images=True, mark=ATTACH_MARK)


def test_upload_and_send(paths: Paths, monkeypatch) -> None:
    settings = Settings()
    settings.agent.sandbox = False
    prov = FakeProvider([say("Got it."), say("Seen.")])
    rt = Runtime(paths, settings, provider=prov, manage_model=False)
    with make_test_client(create_app(rt, allowed_hosts=TEST_HOSTS)) as c:
        cid = c.post("/api/chats", json={}).json()["id"]
        r = c.post(f"/api/chats/{cid}/upload", files={"file": ("notes.md", b"# Plan\n- ship it\n")})
        assert r.json()["kind"] == "text" and r.json()["path"] == "attachments/notes.md"
        assert c.post(f"/api/chats/{cid}/upload", files={"file": ("x.exe", b"MZ....")}).status_code == 400
        with c.stream(
            "POST",
            f"/api/chats/{cid}/send",
            json={"text": "Read this", "attachments": ["attachments/notes.md"]},
        ) as s:
            for _ in s.iter_lines():
                pass
        user = rt.store.messages(cid)[0]
        assert "- ship it" in user["content"] and user["attachments"][0]["name"] == "notes.md"
        assert "attachments" not in prov.requests[0][-1]  # UI-only info never goes to the model
        bad = c.post(f"/api/chats/{cid}/send", json={"text": "x", "attachments": ["../../etc/passwd"]})
        assert bad.status_code == 400

        # a model that can see gets the picture itself, as an image_url part
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        c.post(f"/api/chats/{cid}/upload", files={"file": ("pic.png", png)})
        from isle.router import Route

        monkeypatch.setattr(
            rt, "plan_route", lambda *a, **k: Route("m-vision", "pictures attached", "images", True)
        )
        with c.stream(
            "POST", f"/api/chats/{cid}/send", json={"text": "Look", "attachments": ["attachments/pic.png"]}
        ) as s:
            for _ in s.iter_lines():
                pass
        content = prov.requests[-1][-1]["content"]
        assert isinstance(content, list) and content[1]["type"] == "image_url"
        assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
