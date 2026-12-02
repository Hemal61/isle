"""Attachments: files and pictures you add to a chat. Everything stays on this Mac.

- Limit 25 MB per file. Programs and installers are refused.
- Text is pulled out on this Mac: PDFs with macOS PDFKit, Word/RTF/HTML/ODT with macOS
  ``textutil``, text/code/CSV/JSON as they are, and pictures with macOS Vision (on-device OCR).
- Small extracts go straight into the message. Big ones stay as a text file the agent reads in
  chunks with read_file, so they don't flood the context.
- A model that can see images gets the picture itself; otherwise it gets the extracted text and
  you're told so.
"""

from __future__ import annotations

import base64
import importlib.util
import mimetypes
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

MAX_BYTES = 25 * 1024 * 1024
INLINE_CHARS = 20_000  # about 6K tokens: bigger extracts are read in chunks
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp"}
TEXTUTIL_EXT = {".doc", ".docx", ".rtf", ".rtfd", ".html", ".htm", ".odt", ".webarchive", ".wordml"}
BLOCKED_EXT = {
    ".app",
    ".exe",
    ".msi",
    ".dmg",
    ".pkg",
    ".mpkg",
    ".bat",
    ".cmd",
    ".com",
    ".scr",
    ".dylib",
    ".so",
    ".bin",
    ".command",
    ".appimage",
    ".deb",
    ".rpm",
    ".jar",
    ".apk",
    ".ipa",
    ".kext",
    ".prefpane",
}
MAGIC_EXEC = (
    b"\xcf\xfa\xed\xfe",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xfe\xed\xfa\xce",
    b"\xca\xfe\xba\xbe",
    b"\x7fELF",
    b"MZ",
)


class AttachmentError(ValueError):
    pass


@dataclass
class Attachment:
    path: str  # relative to the working folder
    name: str
    kind: str  # image / pdf / document / text / binary
    size: int
    tokens: int  # estimated tokens if the extract goes into the context
    extract: str = ""  # relative path of the extracted text, if any
    inline: bool = True  # small enough to put in the message
    note: str = ""

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def check_upload(name: str, data: bytes) -> None:
    if len(data) > MAX_BYTES:
        raise AttachmentError(f"{name} is {len(data) / 2**20:.0f} MB. The limit is 25 MB.")
    ext = Path(name).suffix.lower()
    if ext in BLOCKED_EXT or any(part.endswith(".app") for part in Path(name).parts):
        raise AttachmentError(f"{name} looks like a program or installer, so it was refused.")
    if data[:4] in MAGIC_EXEC or (data[:2] == b"MZ") or data[:4] == b"\x7fELF":
        raise AttachmentError(f"{name} is an executable file, so it was refused.")


def kind_of(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext == ".pdf":
        return "pdf"
    if ext in TEXTUTIL_EXT:
        return "document"
    try:
        with path.open("rb") as f:
            head = f.read(8192)
        head.decode("utf-8")
        return "text" if b"\x00" not in head else "binary"
    except (UnicodeDecodeError, OSError):
        return "binary"


# ------------------------------------------------------------------ extraction
def pdf_text(path: Path) -> str:
    try:
        from Foundation import NSURL  # type: ignore[import-not-found]
        from Quartz import PDFDocument  # type: ignore[import-not-found]
    except ImportError:
        return _mdls_text(path)
    doc = PDFDocument.alloc().initWithURL_(NSURL.fileURLWithPath_(str(path)))
    if doc is None:
        return ""
    pages = []
    for i in range(doc.pageCount()):
        t = doc.pageAtIndex_(i).string() or ""
        pages.append(f"--- page {i + 1} ---\n{t}")
    return "\n".join(pages)


def _mdls_text(path: Path) -> str:
    """Fallback: Spotlight's extracted text, if the file was indexed."""
    try:
        out = subprocess.run(
            ["mdls", "-raw", "-name", "kMDItemTextContent", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return "" if out.strip() in ("(null)", "") else out


def textutil_text(path: Path) -> str:
    try:
        p = subprocess.run(
            ["textutil", "-convert", "txt", "-stdout", str(path)], capture_output=True, text=True, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return p.stdout if p.returncode == 0 else ""


def image_info(path: Path) -> str:
    try:
        out = subprocess.run(
            ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    w = re.search(r"pixelWidth: (\d+)", out)
    h = re.search(r"pixelHeight: (\d+)", out)
    return f"{w.group(1)}×{h.group(1)} pixels" if w and h else ""


def ocr_text(path: Path) -> str | None:
    """On-device text recognition with macOS Vision. None if it isn't available."""
    try:
        import objc  # type: ignore[import-not-found]
        from Foundation import NSURL, NSDictionary  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        objc.loadBundle(
            "Vision", {}, bundle_path="/System/Library/Frameworks/Vision.framework", scan_classes=False
        )
        handler_cls = objc.lookUpClass("VNImageRequestHandler")
        request = objc.lookUpClass("VNRecognizeTextRequest").alloc().init()
        request.setRecognitionLevel_(0)  # accurate
        request.setUsesLanguageCorrection_(True)
        handler = handler_cls.alloc().initWithURL_options_(
            NSURL.fileURLWithPath_(str(path)), NSDictionary.dictionary()
        )
        res = handler.performRequests_error_([request], None)
        ok = res[0] if isinstance(res, tuple) else res
        if not ok:
            return None
        lines = []
        for obs in request.results() or []:
            cands = obs.topCandidates_(1)
            if cands:
                lines.append(str(cands[0].string()))
        return "\n".join(lines)
    except Exception:
        return None


def estimate_tokens(text: str) -> int:
    return int(len(text) / 3.5)


def process(workdir: Path, rel: str) -> Attachment:
    """Work out what a saved upload is and pull out its text."""
    path = (workdir / rel).resolve()
    kind = kind_of(path)
    size = path.stat().st_size
    text, note = "", ""
    if kind == "text":
        text = path.read_text(errors="replace")
    elif kind == "pdf":
        text = pdf_text(path)
        if not text.strip():
            note = "No text found in this PDF (it may be scanned images)."
    elif kind == "document":
        text = textutil_text(path)
    elif kind == "image":
        info = image_info(path)
        ocr = ocr_text(path)
        if ocr is None:
            note = f"Picture {info}. On-device text recognition isn't available."
        else:
            text = f"[Picture {info}. Text found in it (on-device OCR):]\n{ocr}" if ocr.strip() else ""
            note = f"Picture {info}." + ("" if ocr.strip() else " No text found in it.")
    else:
        note = "Binary file: the agent can only inspect it with tools."
    extract = ""
    if text and kind != "text":
        out = workdir / "attachments" / ".extracted" / (path.name + ".txt")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
        extract = str(out.relative_to(workdir))
    return Attachment(
        path=rel,
        name=path.name,
        kind=kind,
        size=size,
        tokens=estimate_tokens(text),
        extract=extract or (rel if kind == "text" else ""),
        inline=bool(text) and len(text) <= INLINE_CHARS,
        note=note,
    )


def vision_available() -> bool:
    """Is mlx-vlm installed in this project's environment (needed for models that see images)?"""
    return importlib.util.find_spec("mlx_vlm") is not None


def image_part(path: Path) -> dict[str, Any]:
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    data = base64.b64encode(path.read_bytes()).decode()
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}


def attachment_note(workdir: Path, items: list[Attachment], sees_images: bool, mark: str) -> str:
    parts = [mark]
    for a in items:
        line = f"- {a.path} ({a.kind}, {a.size / 1024:.0f} KB)"
        if a.note:
            line += f" {a.note}"
        if a.kind == "image" and not sees_images:
            line += " This model can't see images; using extracted text."
        if a.extract and a.inline:
            body = (workdir / a.extract).read_text(errors="replace")
            lang = Path(a.path).suffix.lstrip(".") if a.kind == "text" else ""
            line += f"\n```{lang}\n{body}\n```"
        elif a.extract:
            line += (
                f"\n  It's long (about {a.tokens:,} tokens), so it isn't pasted here. Read it in parts with "
                f"read_file path='{a.extract}' and offset/limit."
            )
        parts.append(line)
    return "\n".join(parts)
