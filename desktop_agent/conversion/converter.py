"""Agent-side file conversion — the file never leaves the machine.

Images convert in-process with Pillow (bundled with the agent). Office
documents and PDFs go through LibreOffice headless when it's installed.

TARGETS is the single source of truth for what can become what; the
dashboard mirrors it to build the format picker, and the agent re-checks
every request against it.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

IMAGE_EXTS = {"png", "jpg", "jpeg", "webp", "bmp", "gif", "tiff", "tif"}

_IMAGE_TARGETS = ["png", "jpg", "webp", "bmp", "gif", "tiff", "pdf"]
_TEXT_DOC = ["pdf", "docx", "odt", "rtf", "txt", "html"]
_SHEET = ["pdf", "xlsx", "ods", "csv", "html"]
_SLIDES = ["pdf", "pptx", "odp"]

TARGETS: dict[str, list[str]] = {
    **{e: _IMAGE_TARGETS for e in IMAGE_EXTS},
    **{e: _TEXT_DOC for e in ("doc", "docx", "odt", "rtf", "txt", "md", "html", "htm")},
    **{e: _SHEET for e in ("xls", "xlsx", "ods", "csv")},
    **{e: _SLIDES for e in ("ppt", "pptx", "odp")},
    "pdf": ["docx", "odt", "pptx", "png", "jpg"],
}

# PIL format names (jpg is "JPEG", tif is "TIFF")
_PIL_FORMAT = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP",
               "bmp": "BMP", "gif": "GIF", "tiff": "TIFF", "tif": "TIFF", "pdf": "PDF"}

# LibreOffice --convert-to filter strings where the bare extension is
# ambiguous or picks the wrong export filter
_SOFFICE_FILTER = {
    "txt": "txt:Text",
    "html": "html",
    "csv": "csv",
}


class ConversionError(Exception):
    pass


def ext_of(path: Path) -> str:
    return path.suffix.lower().lstrip(".")


def _norm(ext: str) -> str:
    return {"jpeg": "jpg", "tif": "tiff", "htm": "html"}.get(ext, ext)


def targets_for(path: Path) -> list[str]:
    """Formats `path` can be converted to — never including its own."""
    src = _norm(ext_of(path))
    return [t for t in TARGETS.get(ext_of(path), []) if _norm(t) != src]


def unique_dest(directory: Path, stem: str, ext: str) -> Path:
    """`stem.ext`, or `stem (1).ext`, … — conversions never overwrite."""
    dest = directory / f"{stem}.{ext}"
    n = 1
    while dest.exists():
        dest = directory / f"{stem} ({n}).{ext}"
        n += 1
    return dest


def convert_image(src: Path, to: str, dest: Path) -> None:
    from PIL import Image

    fmt = _PIL_FORMAT[to]
    with Image.open(src) as im:
        im.load()
        if fmt in ("JPEG", "PDF", "BMP") and im.mode not in ("RGB", "L"):
            # no alpha channel in these formats — flatten onto white so
            # transparent regions don't turn black
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            im = bg
        elif fmt == "GIF" and im.mode not in ("P", "L"):
            im = im.convert("P", palette=Image.Palette.ADAPTIVE)
        opts = {"quality": 92} if fmt in ("JPEG", "WEBP") else {}
        im.save(dest, fmt, **opts)


async def convert_with_soffice(exe: str, src: Path, to: str, dest: Path,
                               timeout: float = 180) -> None:
    """LibreOffice writes `<stem>.<to>` into --outdir and silently
    overwrites — so convert into a private temp dir, then move the result
    to the collision-safe destination."""
    src_ext = ext_of(src)
    args = [exe, "--headless", "--norestore"]
    if src_ext == "pdf":
        # PDFs open in Draw by default; route them to the right import
        # filter so Writer/Impress exports are possible
        if to in ("docx", "odt"):
            args.append("--infilter=writer_pdf_import")
        elif to == "pptx":
            args.append("--infilter=impress_pdf_import")
    with tempfile.TemporaryDirectory(prefix="netsync-convert-") as tmp:
        # a private profile dir: a running LibreOffice window would
        # otherwise swallow the headless request and return nothing
        profile = Path(tmp) / "profile"
        args.append(f"-env:UserInstallation={profile.as_uri()}")
        args += ["--convert-to", _SOFFICE_FILTER.get(to, to),
                 "--outdir", tmp, str(src)]
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except (TimeoutError, asyncio.TimeoutError):
            proc.kill()
            raise ConversionError("conversion timed out")
        produced = Path(tmp) / f"{src.stem}.{to}"
        if proc.returncode != 0 or not produced.exists():
            detail = (err or out).decode(errors="replace").strip()[:200]
            raise ConversionError(f"conversion failed: {detail or 'unknown error'}")
        shutil.move(str(produced), str(dest))


def find_soffice() -> str | None:
    p = shutil.which("soffice") or shutil.which("soffice.exe")
    if p:
        return p
    for cand in (
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    ):
        if os.path.exists(cand):
            return cand
    return None
