"""Thread-safe SQLite database manager with WAL mode and backup utilities."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
import threading
from typing import Iterator

from .schema import init_schema_and_seed


class DatabaseManager:
    """Manages thread-local SQLite connections against a single WAL database."""

    def __init__(
        self,
        db_path: str | Path,
        project_root: Path | None = None,
        auto_init: bool = True,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.project_root = project_root
        self._local = threading.local()
        self._lock = threading.RLock()
        self._connections: list[sqlite3.Connection] = []
        if auto_init:
            self.initialize()

    def _create_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            isolation_level=None,  # explicit transaction control
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        with self._lock:
            self._connections.append(conn)
        return conn

    def get_connection(self) -> sqlite3.Connection:
        """Return the current thread's SQLite connection."""
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._create_connection()
            self._local.conn = conn
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute a block inside an explicit SQLite IMMEDIATE transaction."""
        conn = self.get_connection()
        if conn.in_transaction:
            yield conn
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def initialize(self) -> None:
        """Create schema tables and seed default configuration rows."""
        with self.transaction() as conn:
            init_schema_and_seed(conn, self.project_root)

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        """Read a metadata value from schema_meta."""
        conn = self.get_connection()
        row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = ?",
            (key,),
        ).fetchone()
        return str(row["value"]) if row is not None else default

    def set_meta(self, key: str, value: str) -> None:
        """Write a metadata value into schema_meta."""
        with self.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, ?)",
                (key, value),
            )

    def backup_to(self, destination: str | Path) -> Path:
        """Create a consistent hot backup of the database using SQLite backup API."""
        dest = Path(destination)
        dest.parent.mkdir(parents=True, exist_ok=True)
        src_conn = self.get_connection()
        dst_conn = sqlite3.connect(str(dest))
        try:
            with dst_conn:
                src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
        return dest

    def vacuum(self) -> None:
        """Compact database pages and checkpoint WAL log."""
        conn = self.get_connection()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("VACUUM")

    def file_size_bytes(self) -> int:
        """Return current database file size in bytes."""
        return self.db_path.stat().st_size if self.db_path.exists() else 0

    def close_all(self) -> None:
        """Close all tracked SQLite connections across threads."""
        with self._lock:
            for conn in self._connections:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._connections.clear()
        if hasattr(self._local, "conn"):
            delattr(self._local, "conn")

    def __enter__(self) -> "DatabaseManager":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close_all()
