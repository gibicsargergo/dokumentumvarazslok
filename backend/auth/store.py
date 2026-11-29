import sqlite3
import uuid
from collections.abc import Generator
from contextlib import closing, contextmanager
from datetime import datetime

from filestore.config import STORAGE_DIR, DB_NAME
from .models import User, Session, Role

DB_PATH = STORAGE_DIR / DB_NAME

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user'
        CHECK (role IN ('user', 'admin'))
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id)
        ON DELETE CASCADE
);
"""


@contextmanager
def _connect() -> Generator[sqlite3.Connection, None, None]:
    """Short-lived connection: commits on success, rolls back on error, always closes.

    ``with sqlite3.connect(...)`` alone only manages the transaction and leaves
    the connection open, so it is wrapped in :func:`contextlib.closing`.
    """
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            yield conn


def initialize_auth_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    with _connect() as conn:
        conn.executescript(_SCHEMA)


class AuthStore:
    def __init__(self):
        initialize_auth_db()

    def create_user(self, email: str, password_hash: str) -> User:
        user_id = uuid.uuid4().hex
        email = email.strip().lower()

        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO users (id, email, password_hash, role)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, email, password_hash, "user"),
            )

        return User(
            id=user_id,
            email=email,
            password_hash=password_hash,
            role="user",
        )

    def get_user_by_email(self, email: str) -> User | None:
        email = email.strip().lower()

        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE email = ?",
                (email,),
            ).fetchone()

        if row is None:
            return None

        return User(**row)

    def get_user_by_id(self, user_id: str) -> User | None:
        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()

        if row is None:
            return None

        return User(**row)
    
    def create_session(
        self,
        token_hash: str,
        user_id: str,
        expires_at: datetime,
    ) -> Session:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    token_hash, user_id, expires_at
                )
                VALUES (?, ?, ?)
                """,
                (token_hash, user_id, expires_at.isoformat()),
            )

        return Session(
            token_hash=token_hash,
            user_id=user_id,
            expires_at=expires_at,
        )

    def get_session(self, token_hash: str) -> Session | None:
        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE token_hash = ?",
                (token_hash,),
            ).fetchone()

        if row is None:
            return None

        return Session(
            token_hash=row["token_hash"],
            user_id=row["user_id"],
            expires_at=datetime.fromisoformat(row["expires_at"]),
        )

    def delete_session(self, token_hash: str) -> None:
        with _connect() as conn:
            conn.execute(
                "DELETE FROM sessions WHERE token_hash = ?",
                (token_hash,),
            )

    def delete_expired_sessions(self, now: datetime) -> int:
        """Remove every session that expired before *now*; returns how many."""
        with sqlite3.connect(DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            expired = [
                (row["token_hash"],)
                for row in conn.execute(
                    "SELECT token_hash, expires_at FROM sessions"
                ).fetchall()
                if datetime.fromisoformat(row["expires_at"]) <= now
            ]
            conn.executemany(
                "DELETE FROM sessions WHERE token_hash = ?", expired
            )
        return len(expired)

    def set_user_role(self, user_id: str, role: Role) -> bool:
        if role not in ("user", "admin"):
            raise ValueError("Invalid role")

        with _connect() as conn:
            cursor = conn.execute(
                "UPDATE users SET role = ? WHERE id = ?",
                (role, user_id),
            )

        return cursor.rowcount > 0


