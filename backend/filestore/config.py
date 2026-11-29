from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent  # -> backend/
STORAGE_DIR = BACKEND_ROOT / "storage"                 # uploaded originals + metadata.db
DB_NAME = "metadata.db"

# Largest accepted upload; bigger files are rejected before they are stored.
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB

# Text, PDF and rasterized images (see AGENTS.md).
ALLOWED_EXTENSIONS: tuple[str, ...] = (
    ".txt",
    ".md",
    ".pdf",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
)
