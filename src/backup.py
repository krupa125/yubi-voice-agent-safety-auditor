"""Create and verify a consistent, atomic SQLite backup of the audit state."""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
from pathlib import Path


def verify_database(path: Path) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"database does not exist: {path}")
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        result = connection.execute("PRAGMA integrity_check").fetchone()
        if result is None or result[0] != "ok":
            raise sqlite3.DatabaseError(f"integrity check failed: {result[0] if result else 'no result'}")
    finally:
        connection.close()


def backup_database(source: Path, destination: Path) -> int:
    source = source.resolve()
    destination = destination.resolve()
    if source == destination:
        raise ValueError("backup destination must differ from the source database")
    if not source.is_file():
        raise FileNotFoundError(f"source database does not exist: {source}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: str | None = None
    source_connection = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp", delete=False
        ) as temporary_file:
            temporary = temporary_file.name
        target_connection = sqlite3.connect(temporary, timeout=30)
        try:
            source_connection.backup(target_connection, pages=256, sleep=0.05)
            integrity = target_connection.execute("PRAGMA integrity_check").fetchone()
            if integrity is None or integrity[0] != "ok":
                raise sqlite3.DatabaseError(
                    f"backup integrity check failed: {integrity[0] if integrity else 'no result'}"
                )
        finally:
            target_connection.close()
        with open(temporary, "rb+") as backup_file:
            os.fsync(backup_file.fileno())
        os.replace(temporary, destination)
        temporary = None
        return destination.stat().st_size
    finally:
        source_connection.close()
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state_db", type=Path, nargs="?", help="SQLite audit state database")
    parser.add_argument("backup_file", type=Path, nargs="?", help="destination backup file")
    parser.add_argument("--verify", type=Path, help="verify an existing SQLite backup")
    args = parser.parse_args()
    try:
        if args.verify:
            if args.state_db or args.backup_file:
                parser.error("--verify cannot be combined with positional paths")
            verify_database(args.verify)
            print(f"SQLite backup integrity check passed -> {args.verify}")
            return 0
        if not args.state_db or not args.backup_file:
            parser.error("state_db and backup_file are required unless --verify is used")
        size = backup_database(args.state_db, args.backup_file)
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"backup failed: {exc}", file=sys.stderr)
        return 2
    print(f"verified SQLite backup -> {args.backup_file} ({size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
