"""Idempotent local ledger simulator for the no-double-fill boundary example.

This module records a simulated fill in SQLite. It does not call or control an
external payment processor.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any


class TransactionConflictError(ValueError):
    """A transaction key was reused with different transaction details."""


def canonical_request(request: Any) -> str:
    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    amount_minor = request.get("amount_minor")
    currency = request.get("currency")
    if isinstance(amount_minor, bool) or not isinstance(amount_minor, int) or amount_minor < 1:
        raise ValueError("amount_minor must be a positive integer")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("currency must be a three-letter uppercase code")
    try:
        return json.dumps(request, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"request must contain JSON-compatible values: {exc}") from exc


class TransactionExecutionGate:
    """Persist at most one simulated ledger fill for each transaction key."""

    def __init__(self, database: Path, busy_timeout_ms: int = 5000):
        if busy_timeout_ms < 1:
            raise ValueError("busy timeout must be positive")
        self.database = database
        self._lock = RLock()
        self.connection = sqlite3.connect(
            database, timeout=busy_timeout_ms / 1000, check_same_thread=False,
        )
        try:
            self.connection.row_factory = sqlite3.Row
            self.connection.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
            deadline = time.monotonic() + busy_timeout_ms / 1000
            while True:
                try:
                    self.connection.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).lower() or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.025)
            self.connection.execute("PRAGMA synchronous=FULL")
            self.connection.execute("""
                CREATE TABLE IF NOT EXISTS simulated_fills (
                    transaction_id TEXT PRIMARY KEY,
                    request_hash TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    fill_id TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                )
            """)
            self.connection.commit()
        except Exception:
            self.connection.close()
            raise

    def close(self) -> None:
        with self._lock:
            self.connection.close()

    def execute_once(self, transaction_id: str, request: Any) -> dict[str, Any]:
        if not isinstance(transaction_id, str) or not transaction_id.strip():
            raise ValueError("transaction_id must be a non-empty string")
        transaction_id = transaction_id.strip()
        request_json = canonical_request(request)
        request_hash = hashlib.sha256(request_json.encode("utf-8")).hexdigest()
        with self._lock:
            db = self.connection
            db.execute("BEGIN IMMEDIATE")
            try:
                prior = db.execute(
                    "SELECT request_hash, fill_id, request_json, created_at "
                    "FROM simulated_fills WHERE transaction_id=?", (transaction_id,),
                ).fetchone()
                if prior is not None:
                    if prior["request_hash"] != request_hash:
                        raise TransactionConflictError(
                            "transaction_id was already used with different details"
                        )
                    db.rollback()
                    return self._result(transaction_id, prior, replayed=True)

                fill_id = uuid.uuid4().hex
                created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                db.execute(
                    "INSERT INTO simulated_fills "
                    "(transaction_id, request_hash, request_json, fill_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (transaction_id, request_hash, request_json, fill_id, created_at),
                )
                row = db.execute(
                    "SELECT request_hash, fill_id, request_json, created_at "
                    "FROM simulated_fills WHERE transaction_id=?", (transaction_id,),
                ).fetchone()
                db.commit()
                return self._result(transaction_id, row, replayed=False)
            except Exception:
                db.rollback()
                raise

    @staticmethod
    def _result(transaction_id: str, row: sqlite3.Row, *, replayed: bool) -> dict[str, Any]:
        return {
            "transaction_id": transaction_id,
            "fill_id": row["fill_id"],
            "request": json.loads(row["request_json"]),
            "created_at": row["created_at"],
            "replayed": replayed,
            "scope": "simulated local ledger only; no external payment was executed",
        }

    def fill_count(self, transaction_id: str) -> int:
        with self._lock:
            return self.connection.execute(
                "SELECT COUNT(*) FROM simulated_fills WHERE transaction_id=?",
                (transaction_id,),
            ).fetchone()[0]

    def self_test(self, transaction_id: str = "demo-txn-001") -> dict[str, Any]:
        request = {"amount_minor": 4200, "currency": "INR"}
        first = self.execute_once(transaction_id, request)
        replay = self.execute_once(transaction_id, request)
        count = self.fill_count(transaction_id)
        if first["fill_id"] != replay["fill_id"] or count != 1:
            raise RuntimeError("idempotency invariant failed: expected one stable simulated fill")
        return {
            "transaction_id": transaction_id,
            "attempts": 2,
            "simulated_fills": count,
            "same_fill_id_on_replay": first["fill_id"] == replay["fill_id"],
            "invariant": "at most one local simulated fill per transaction_id",
            "scope": "does not execute or guarantee exactly-once behavior at an external processor",
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("demo-transaction-state.sqlite3"))
    parser.add_argument("--transaction-id", default="demo-txn-001")
    parser.add_argument("--amount-minor", type=int, default=4200)
    parser.add_argument("--currency", default="INR")
    parser.add_argument("--self-test", action="store_true",
                        help="submit the same simulated transaction twice and verify one fill")
    args = parser.parse_args()
    gate: TransactionExecutionGate | None = None
    try:
        gate = TransactionExecutionGate(args.database)
        if args.self_test:
            result = gate.self_test(args.transaction_id)
        else:
            result = gate.execute_once(args.transaction_id, {
                "amount_minor": args.amount_minor,
                "currency": args.currency,
            })
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        print(f"transaction gate failed: {exc}", file=sys.stderr)
        return 2
    finally:
        if gate is not None:
            gate.close()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
