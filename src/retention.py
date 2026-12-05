"""Apply an operator-selected retention period to completed audit calls."""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.durable_stream_auditor import DurableStreamAuditor


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-db", type=Path, required=True)
    parser.add_argument("--retention-days", type=int, required=True,
                        help="retain completed calls for this many days (must be positive)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report how many completed calls would be deleted")
    args = parser.parse_args()
    if args.retention_days < 1:
        parser.error("--retention-days must be at least 1")
    cutoff = datetime.now(timezone.utc) - timedelta(days=args.retention_days)
    auditor: DurableStreamAuditor | None = None
    try:
        auditor = DurableStreamAuditor(args.state_db)
        count = auditor.purge_closed_calls_before(cutoff, dry_run=args.dry_run)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        print(f"retention job failed: {exc}", file=sys.stderr)
        return 2
    finally:
        if auditor is not None:
            auditor.close()
    action = "would delete" if args.dry_run else "deleted"
    print(f"retention job {action} {count} completed calls older than {args.retention_days} days")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
