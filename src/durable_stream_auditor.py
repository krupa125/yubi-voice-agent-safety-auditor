"""Restart-safe, idempotent event-feed auditor backed by SQLite."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, TextIO

from src.auditor import (
    DEFAULT_RULES_PATH, RuleMap, audit_call, load_rules, parse_timestamp,
    rules_fingerprint, strict_json_loads,
)


SCHEMA_VERSION = 3


class RecordConflictError(ValueError):
    """A new feed record conflicts with already committed call state."""


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class DurableStreamAuditor:
    """Persist feed events and completed results; exact replays are safe."""

    def __init__(
        self,
        database: Path,
        max_active_calls: int = 10_000,
        max_events_per_call: int = 2_000,
        busy_timeout_ms: int = 5_000,
        rules: RuleMap | None = None,
    ) -> None:
        if max_active_calls < 1 or max_events_per_call < 1 or busy_timeout_ms < 1:
            raise ValueError("stream limits and busy timeout must be positive")
        self.database = database
        self.max_active_calls = max_active_calls
        self.max_events_per_call = max_events_per_call
        self.rules = rules
        self.policy_fingerprint = rules_fingerprint(rules)
        self._lock = RLock()
        self.connection = sqlite3.connect(
            database, timeout=busy_timeout_ms / 1000, check_same_thread=False
        )
        self.connection.row_factory = sqlite3.Row
        self.connection.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA secure_delete=ON")
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")
        self._initialize_schema()

    def close(self) -> None:
        with self._lock:
            self.connection.close()

    def _initialize_schema(self) -> None:
        version = self.connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2, SCHEMA_VERSION):
            raise RuntimeError(f"unsupported database schema version {version}")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS calls (
                call_id TEXT PRIMARY KEY,
                closed INTEGER NOT NULL DEFAULT 0 CHECK (closed IN (0, 1)),
                events_complete INTEGER CHECK (events_complete IN (0, 1)),
                result_json TEXT,
                policy_fingerprint TEXT,
                closed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS records (
                record_id TEXT PRIMARY KEY,
                call_id TEXT NOT NULL REFERENCES calls(call_id),
                payload_hash TEXT NOT NULL,
                record_kind TEXT NOT NULL CHECK (record_kind IN ('event', 'close'))
            );
            CREATE TABLE IF NOT EXISTS events (
                event_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                record_id TEXT NOT NULL UNIQUE REFERENCES records(record_id),
                call_id TEXT NOT NULL REFERENCES calls(call_id),
                event_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_by_call ON events(call_id, event_seq);
            CREATE TABLE IF NOT EXISTS results (
                close_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                call_id TEXT NOT NULL UNIQUE REFERENCES calls(call_id),
                result_json TEXT NOT NULL
            );
        """)
        columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(calls)")}
        if "policy_fingerprint" not in columns:
            self.connection.execute("ALTER TABLE calls ADD COLUMN policy_fingerprint TEXT")
        if "closed_at" not in columns:
            self.connection.execute("ALTER TABLE calls ADD COLUMN closed_at TEXT")
            migration_time = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            self.connection.execute(
                "UPDATE calls SET closed_at=? WHERE closed=1 AND closed_at IS NULL",
                (migration_time,),
            )
        self.connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self.connection.commit()

    def consume(self, record: Any) -> dict[str, Any] | None:
        with self._lock:
            return self._consume(record)

    def _consume(self, record: Any) -> dict[str, Any] | None:
        call_id, record_id, kind, payload_hash, event, complete = self._validate(record)
        db = self.connection
        db.execute("BEGIN IMMEDIATE")
        try:
            prior = db.execute(
                "SELECT payload_hash FROM records WHERE record_id=?", (record_id,)
            ).fetchone()
            if prior is not None:
                if prior["payload_hash"] != payload_hash:
                    raise RecordConflictError(
                        f"record_id {record_id!r} was reused with different content"
                    )
                db.rollback()
                return None

            call = db.execute(
                "SELECT closed, policy_fingerprint FROM calls WHERE call_id=?", (call_id,)
            ).fetchone()
            if call is not None and call["closed"]:
                raise RecordConflictError(f"{call_id}: received a new record after call closure")
            if call is not None and call["policy_fingerprint"] not in (None, self.policy_fingerprint):
                raise RecordConflictError(
                    f"{call_id}: policy rules changed while the call was open; close it under "
                    "the original policy pack or start a new state database"
                )
            if call is None:
                active = db.execute("SELECT COUNT(*) FROM calls WHERE closed=0").fetchone()[0]
                if active >= self.max_active_calls:
                    raise ValueError(f"active call limit reached ({self.max_active_calls})")
                db.execute(
                    "INSERT INTO calls(call_id, policy_fingerprint) VALUES (?, ?)",
                    (call_id, self.policy_fingerprint),
                )
            elif call["policy_fingerprint"] is None:
                # Upgrade open calls created by schema version 1 without silently mixing policy.
                db.execute(
                    "UPDATE calls SET policy_fingerprint=? WHERE call_id=?",
                    (self.policy_fingerprint, call_id),
                )

            db.execute(
                "INSERT INTO records(record_id, call_id, payload_hash, record_kind) VALUES (?, ?, ?, ?)",
                (record_id, call_id, payload_hash, kind),
            )
            if kind == "event":
                event_count = db.execute(
                    "SELECT COUNT(*) FROM events WHERE call_id=?", (call_id,)
                ).fetchone()[0]
                if event_count >= self.max_events_per_call:
                    raise ValueError(f"{call_id}: event limit reached ({self.max_events_per_call})")
                db.execute(
                    "INSERT INTO events(record_id, call_id, event_json) VALUES (?, ?, ?)",
                    (record_id, call_id, canonical_json(event)),
                )
                db.commit()
                return None

            event_rows = db.execute(
                "SELECT event_json FROM events WHERE call_id=? ORDER BY event_seq", (call_id,)
            ).fetchall()
            result = audit_call({
                "call_id": call_id,
                "events_complete": complete,
                "events": [json.loads(row["event_json"]) for row in event_rows],
            }, self.rules, self.policy_fingerprint)
            result_json = canonical_json(result)
            db.execute(
                "UPDATE calls SET closed=1, events_complete=?, result_json=?, closed_at=? WHERE call_id=?",
                (int(complete), result_json,
                 datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"), call_id),
            )
            db.execute(
                "INSERT INTO results(call_id, result_json) VALUES (?, ?)",
                (call_id, result_json),
            )
            db.commit()
            return result
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def _validate(record: Any) -> tuple[str, str, str, str, dict[str, Any] | None, bool | None]:
        if not isinstance(record, dict):
            raise ValueError("stream record must be an object")
        call_id, record_id = record.get("call_id"), record.get("record_id")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError("call_id must be a non-empty string")
        if not isinstance(record_id, str) or not record_id.strip():
            raise ValueError("record_id must be a non-empty string")
        is_event = "event" in record
        if is_event:
            if "call_closed" in record or "events_complete" in record:
                raise ValueError(f"{call_id}: event records cannot also close a call")
            event = record["event"]
            if not isinstance(event, dict):
                raise ValueError(f"{call_id}: event must be an object")
            if not isinstance(event.get("type"), str) or not event["type"].strip():
                raise ValueError(f"{call_id}: event needs a non-empty type")
            parse_timestamp(event.get("timestamp"))
            kind, complete = "event", None
        else:
            if record.get("call_closed") is not True:
                raise ValueError(f"{call_id}: record must contain event or call_closed: true")
            complete = record.get("events_complete")
            if not isinstance(complete, bool):
                raise ValueError(f"{call_id}: events_complete must be true or false")
            event, kind = None, "close"
        payload_hash = hashlib.sha256(canonical_json(record).encode("utf-8")).hexdigest()
        return call_id, record_id, kind, payload_hash, event, complete

    def export(self, output: Path) -> int:
        with self._lock:
            return self._export(output)

    def _export(self, output: Path) -> int:
        if output.resolve() == self.database.resolve():
            raise ValueError("output and state database paths must be different")
        output.parent.mkdir(parents=True, exist_ok=True)
        rows = self.connection.execute(
            "SELECT result_json FROM results ORDER BY close_seq"
        ).fetchall()
        temporary: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="\n", dir=output.parent,
                prefix=f".{output.name}.", suffix=".tmp", delete=False,
            ) as destination:
                temporary = destination.name
                for row in rows:
                    destination.write(row["result_json"] + "\n")
                destination.flush()
                os.fsync(destination.fileno())
            os.replace(temporary, output)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
        return len(rows)

    def result_for_call(self, call_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.connection.execute(
                "SELECT result_json FROM results WHERE call_id=?", (call_id,)
            ).fetchone()
            return json.loads(row["result_json"]) if row else None

    def health_check(self) -> bool:
        with self._lock:
            row = self.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='calls'"
            ).fetchone()
            return row is not None

    def purge_closed_calls_before(self, cutoff: datetime, dry_run: bool = False) -> int:
        """Delete completed calls and their evidence older than an explicit UTC cutoff."""
        if cutoff.tzinfo is None or cutoff.utcoffset() is None:
            raise ValueError("retention cutoff must include a timezone")
        cutoff_text = cutoff.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        with self._lock:
            db = self.connection
            if dry_run:
                return db.execute(
                    "SELECT COUNT(*) FROM calls WHERE closed=1 AND closed_at IS NOT NULL AND closed_at < ?",
                    (cutoff_text,),
                ).fetchone()[0]
            db.execute("BEGIN IMMEDIATE")
            try:
                call_ids = [row[0] for row in db.execute(
                    "SELECT call_id FROM calls WHERE closed=1 AND closed_at IS NOT NULL AND closed_at < ?",
                    (cutoff_text,),
                )]
                for offset in range(0, len(call_ids), 500):
                    batch = call_ids[offset:offset + 500]
                    placeholders = ",".join("?" for _ in batch)
                    db.execute(f"DELETE FROM events WHERE call_id IN ({placeholders})", batch)
                    db.execute(f"DELETE FROM records WHERE call_id IN ({placeholders})", batch)
                    db.execute(f"DELETE FROM results WHERE call_id IN ({placeholders})", batch)
                    db.execute(f"DELETE FROM calls WHERE call_id IN ({placeholders})", batch)
                db.commit()
                return len(call_ids)
            except Exception:
                db.rollback()
                raise


def process_feed(
    source: TextIO,
    source_name: str,
    auditor: DurableStreamAuditor,
) -> int:
    accepted = 0
    for line_number, line in enumerate(source, start=1):
        if not line.strip():
            continue
        try:
            record = strict_json_loads(line)
            auditor.consume(record)
            accepted += 1
        except (json.JSONDecodeError, ValueError, sqlite3.Error) as exc:
            raise ValueError(f"{source_name}:{line_number}: {exc}") from exc
    return accepted


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", help="event feed JSONL path, or - for stdin")
    parser.add_argument("--state-db", type=Path, default=Path("stream-state.sqlite3"))
    parser.add_argument("-o", "--output", type=Path, default=Path("durable-stream-report.jsonl"))
    parser.add_argument("--max-active-calls", type=int, default=10_000)
    parser.add_argument("--max-events-per-call", type=int, default=2_000)
    parser.add_argument("--busy-timeout-ms", type=int, default=5_000)
    parser.add_argument("--rules-file", type=Path, default=DEFAULT_RULES_PATH)
    parser.add_argument("--export-only", action="store_true", help="regenerate report from existing state")
    args = parser.parse_args()
    if args.export_only and args.input is not None:
        parser.error("--export-only cannot be combined with input")
    if not args.export_only and args.input is None:
        parser.error("input is required unless --export-only is used")
    if args.max_active_calls < 1 or args.max_events_per_call < 1 or args.busy_timeout_ms < 1:
        parser.error("stream limits and busy timeout must be positive")
    if args.input and args.input != "-" and Path(args.input).resolve() in {
        args.output.resolve(), args.state_db.resolve()
    }:
        parser.error("input, output, and state database paths must be different")
    if args.output.resolve() == args.state_db.resolve():
        parser.error("output and state database paths must be different")

    try:
        rules = load_rules(args.rules_file)
        auditor = DurableStreamAuditor(
            args.state_db, args.max_active_calls, args.max_events_per_call,
            args.busy_timeout_ms, rules,
        )
        try:
            if not args.export_only:
                if args.input == "-":
                    processed = process_feed(sys.stdin, "<stdin>", auditor)
                else:
                    input_path = Path(args.input)
                    with input_path.open("r", encoding="utf-8-sig") as source:
                        processed = process_feed(source, str(input_path), auditor)
            else:
                processed = 0
            result_count = auditor.export(args.output)
        finally:
            auditor.close()
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        print(f"durable stream error: {exc}", file=sys.stderr)
        return 2
    print(f"processed {processed} feed records; exported {result_count} completed calls -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
