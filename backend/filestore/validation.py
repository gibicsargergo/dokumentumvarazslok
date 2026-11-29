"""Content checks for uploaded files.

The extension alone is attacker-controlled, so the first bytes of the file
("magic bytes") must match the format the extension claims.
"""

from __future__ import annotations

HEADER_SIZE = 8192  # bytes inspected at the start of a file


def _is_text(header: bytes) -> bool:
    # Plain text has no NUL bytes; binaries (exe, zip, images...) almost always do.
    return b"\x00" not in header


def _is_pdf(header: bytes) -> bool:
    # The spec allows junk before the marker, readers accept it within 1 KiB.
    return b"%PDF-" in header[:1024]


def _is_png(header: bytes) -> bool:
    return header.startswith(b"\x89PNG\r\n\x1a\n")


def _is_jpeg(header: bytes) -> bool:
    return header.startswith(b"\xff\xd8\xff")


def _is_webp(header: bytes) -> bool:
    return header[:4] == b"RIFF" and header[8:12] == b"WEBP"


_CHECKS = {
    ".txt": _is_text,
    ".md": _is_text,
    ".pdf": _is_pdf,
    ".png": _is_png,
    ".jpg": _is_jpeg,
    ".jpeg": _is_jpeg,
    ".webp": _is_webp,
}


def content_matches_extension(extension: str, header: bytes) -> bool:
    """Whether *header* (the file's first bytes) fits *extension* (e.g. ``".pdf"``)."""
    check = _CHECKS.get(extension.lower())
    return check is not None and len(header) > 0 and check(header)
