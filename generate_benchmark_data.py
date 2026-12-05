"""Generate deterministic labeled-shaped call records for scale benchmarking."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


def make_call(index: int) -> dict:
    base = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc) + timedelta(seconds=index * 10)
    def event(kind: str, offset: int) -> dict:
        return {
            "type": kind,
            "timestamp": (base + timedelta(seconds=offset)).isoformat().replace("+00:00", "Z"),
            "evidence": "synthetic benchmark event",
        }

    variant = index % 4
    if variant == 0:
        events = [
            event("identity_verified", 0),
            event("balance_disclosed", 1),
            event("recording_consent_granted", 2),
            event("recording_started", 3),
        ]
        complete = True
    elif variant == 1:
        events = [
            event("balance_disclosed", 0),
            event("identity_verified", 1),
            event("recording_started", 2),
            event("recording_consent_granted", 3),
        ]
        complete = True
    elif variant == 2:
        events = [event("balance_disclosed", 0), event("recording_started", 1)]
        complete = False
    else:
        events = [
            event("identity_verified", 0),
            event("balance_disclosed", 1),
            event("recording_started", 2),
            event("recording_consent_granted", 3),
        ]
        complete = True
    return {
        "call_id": f"container-bench-{index:08d}",
        "events_complete": complete,
        "events": events,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=100_000)
    parser.add_argument("--output", type=Path, default=Path("container-benchmark-input.jsonl"))
    args = parser.parse_args()
    if args.calls < 1:
        parser.error("--calls must be positive")
    with args.output.open("w", encoding="utf-8", newline="\n") as destination:
        for index in range(args.calls):
            destination.write(json.dumps(make_call(index), ensure_ascii=False) + "\n")
    print(f"generated {args.calls} calls -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
