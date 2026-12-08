"""Additive financial-history migration. Never manufactures legacy trades."""
from __future__ import annotations

from datetime import datetime, timezone
from contextlib import closing
from pathlib import Path
import sqlite3
import uuid

from src.investment_events import canonical

SCHEMA_VERSION = 1


def backup_before_investments(path: Path) -> Path | None:
    path = Path(path)
    if not path.exists() or not path.stat().st_size:
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        present = source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='investment_schema'").fetchone()
        if present:
            version = source.execute("SELECT version FROM investment_schema WHERE id=1").fetchone()
            if version and version[0] > SCHEMA_VERSION:
                raise ValueError("Baza ma nowszą wersję historii finansowej niż aplikacja.")
            if version and version[0] == SCHEMA_VERSION:
                return None
        directory = path.parent / "backups"
        directory.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        target = directory / f"{path.stem}.before-events-{stamp}-{uuid.uuid4().hex[:8]}.sqlite3"
        with closing(sqlite3.connect(target)) as destination:
            source.backup(destination)
    return target


def migrate_investments(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    statements = [
        """CREATE TABLE IF NOT EXISTS instruments (
            id INTEGER PRIMARY KEY, isin TEXT NOT NULL UNIQUE COLLATE NOCASE,
            ticker TEXT NOT NULL DEFAULT '', name TEXT, currency TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS investment_reports (
            id INTEGER PRIMARY KEY, account_key TEXT NOT NULL, report_type TEXT NOT NULL,
            content_sha256 TEXT NOT NULL, identity_hash TEXT NOT NULL UNIQUE,
            file_name TEXT NOT NULL, period_start TEXT, period_end TEXT,
            metadata_json TEXT NOT NULL, imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE IF NOT EXISTS investment_events (
            id INTEGER PRIMARY KEY, account_key TEXT NOT NULL,
            instrument_id INTEGER REFERENCES instruments(id) ON DELETE RESTRICT,
            event_key TEXT NOT NULL, group_key TEXT NOT NULL, kind TEXT NOT NULL,
            occurred_at TEXT NOT NULL, fingerprint TEXT NOT NULL, payload_json TEXT NOT NULL,
            supersedes_id INTEGER REFERENCES investment_events(id) ON DELETE RESTRICT,
            version INTEGER NOT NULL DEFAULT 1,
            reason TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(account_key,event_key,version))""",
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_event_single_successor
            ON investment_events(supersedes_id) WHERE supersedes_id IS NOT NULL""",
        "CREATE INDEX IF NOT EXISTS idx_event_group ON investment_events(account_key,group_key)",
        "CREATE INDEX IF NOT EXISTS idx_event_instrument ON investment_events(instrument_id,account_key,occurred_at)",
        """CREATE TABLE IF NOT EXISTS investment_sources (
            id INTEGER PRIMARY KEY, report_id INTEGER NOT NULL REFERENCES investment_reports(id),
            row_number INTEGER NOT NULL, role TEXT NOT NULL, group_key TEXT,
            payload_json TEXT NOT NULL, event_id INTEGER REFERENCES investment_events(id),
            supersedes_id INTEGER REFERENCES investment_sources(id), reason TEXT,
            version INTEGER NOT NULL DEFAULT 1,
            UNIQUE(report_id,row_number,role,version))""",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_source_single_successor ON investment_sources(supersedes_id) WHERE supersedes_id IS NOT NULL",
        """CREATE TABLE IF NOT EXISTS investment_position_links (
            id INTEGER PRIMARY KEY,
            position_id INTEGER UNIQUE REFERENCES positions(id) ON DELETE SET NULL,
            instrument_id INTEGER REFERENCES instruments(id), account_key TEXT,
            status TEXT NOT NULL DEFAULT 'unreconciled',
            legacy_snapshot_json TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE IF NOT EXISTS investment_event_links (
            id INTEGER PRIMARY KEY, first_event_id INTEGER NOT NULL REFERENCES investment_events(id),
            second_event_id INTEGER NOT NULL REFERENCES investment_events(id),
            reason TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(first_event_id,second_event_id))""",
        "CREATE TABLE IF NOT EXISTS investment_schema (id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL)",
    ]
    for statement in statements:
        conn.execute(statement)
    version = conn.execute("SELECT version FROM investment_schema WHERE id=1").fetchone()
    if version and version[0] > SCHEMA_VERSION:
        raise ValueError("Nie można obniżyć wersji historii finansowej.")
    register_legacy_positions(conn)
    conn.execute("INSERT OR IGNORE INTO investment_schema(id,version) VALUES(1,?)", (SCHEMA_VERSION,))


def register_legacy_positions(conn: sqlite3.Connection) -> None:
    for row in conn.execute("SELECT * FROM positions").fetchall():
        if conn.execute("SELECT 1 FROM investment_position_links WHERE position_id=?", (row["id"],)).fetchone():
            continue
        isin = str(row["isin"] or "").strip().upper()
        instrument_id = None
        if isin:
            conn.execute("INSERT OR IGNORE INTO instruments(isin,ticker,name,currency) VALUES(?,?,?,?)",
                         (isin, row["ticker"], row["name"], row["currency"]))
            instrument_id = conn.execute("SELECT id FROM instruments WHERE isin=?", (isin,)).fetchone()[0]
        conn.execute("""INSERT INTO investment_position_links
            (position_id,instrument_id,legacy_snapshot_json) VALUES(?,?,?)""",
            (row["id"], instrument_id, canonical(dict(row))))
