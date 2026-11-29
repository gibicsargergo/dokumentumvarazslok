from __future__ import annotations

import abc
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import EMBEDDING_DEVICE


@dataclass
class Block:
    text: str
    page: int | None = None


class UnsupportedFileType(ValueError):
    pass


class NotSupportedError(RuntimeError):
    pass


class DocumentFile(abc.ABC):
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.filename = self.path.name

    @property
    def suffix(self) -> str:
        return self.path.suffix.lower()

    @abc.abstractmethod
    def read_blocks(self) -> list[Block]:
        """Return the document's readable content split into blocks."""

    def full_text(self) -> str:
        return "\n\n".join(b.text for b in self.read_blocks() if b.text.strip())


class TextDocument(DocumentFile):
    def read_blocks(self) -> list[Block]:
        text = self.path.read_text(encoding="utf-8", errors="replace")
        return [Block(text=text)] if text.strip() else []


_ocr_reader: Any = None  # easyocr.Reader instance (no type stubs shipped)
_ocr_lock = threading.Lock()


def _get_ocr_reader() -> Any:
    """Lazily load the shared EasyOCR engine (hu + en), once even under concurrency."""
    global _ocr_reader
    if _ocr_reader is None:
        with _ocr_lock:
            if _ocr_reader is None:
                import easyocr

                print("[ocr] loading EasyOCR models (hu+en) ...")
                _ocr_reader = easyocr.Reader(["hu", "en"], gpu=(EMBEDDING_DEVICE == "cuda"))
                print("[ocr] ready.")
    return _ocr_reader


def ocr_image(image: str | bytes) -> str:
    """OCR one image (file path or encoded image bytes); low-confidence lines are dropped."""
    results = _get_ocr_reader().readtext(image)
    lines = [str(r[1]) for r in results if float(r[2]) > 0.3]
    return "\n".join(lines).strip()


class PdfDocument(DocumentFile):
    def read_blocks(self) -> list[Block]:
        from pypdf import PdfReader

        reader = PdfReader(str(self.path))
        blocks: list[Block] = []
        # Page numbers are 1-based, as printed in the document.
        for number, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if not text:
                # No text layer (e.g. a scanned page): OCR the embedded images.
                text = self._ocr_page(page, number)
            if text:
                blocks.append(Block(text=text, page=number))
        return blocks

    def _ocr_page(self, page: Any, number: int) -> str:
        texts: list[str] = []
        try:
            images = list(page.images)
        except Exception as err:  # unsupported image encoding, broken stream...
            print(f"[ocr] {self.filename} p.{number}: cannot extract images ({err})")
            return ""
        for image in images:
            try:
                text = ocr_image(image.data)
            except Exception as err:
                print(f"[ocr] {self.filename} p.{number}: OCR failed ({err})")
                continue
            if text:
                texts.append(text)
        return "\n".join(texts).strip()


class ImageDocument(DocumentFile):
    def read_blocks(self) -> list[Block]:
        text = ocr_image(str(self.path))
        return [Block(text=text)] if text else []


_EXT_MAP: dict[str, type[DocumentFile]] = {
    ".txt": TextDocument,
    ".md": TextDocument,
    ".pdf": PdfDocument,
    ".jpg": ImageDocument,
    ".jpeg": ImageDocument,
    ".png": ImageDocument,
    ".webp": ImageDocument,
}

SUPPORTED_EXTS = tuple(_EXT_MAP.keys())


def load(path: Path | str) -> DocumentFile:
    """Factory: pick the right :class:`DocumentFile` subclass by extension."""
    cls = _EXT_MAP.get(Path(path).suffix.lower())
    if cls is None:
        raise UnsupportedFileType(
            f"'{Path(path).name}' has an unsupported extension; "
            f"expected one of {', '.join(SUPPORTED_EXTS)}"
        )
    return cls(Path(path))
