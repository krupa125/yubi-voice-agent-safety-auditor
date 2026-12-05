"""Audit interleaved JSONL event feeds, emitting each result when its call closes."""
from __future__ import annotations

import argparse
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from src.auditor import (
    DEFAULT_RULES_PATH, RuleMap, audit_call, load_rules, parse_timestamp,
    rules_fingerprint, strict_json_loads,
)


class EventStreamAuditor:
    """Buffer events by call ID until the producer closes each call."""

    def __init__(self, max_active_calls: int = 10_000, max_events_per_call: int = 2_000,
                 rules: RuleMap | None = None):
        if max_active_calls < 1 or max_events_per_call < 1:
            raise ValueError("stream limits must be positive")
        self.max_active_calls = max_active_calls
        self.max_events_per_call = max_events_per_call
        self.rules = rules
        self.policy_fingerprint = rules_fingerprint(rules)
        self.active: dict[str, list[dict[str, Any]]] = {}
        # Retained until process exit so delayed records cannot reopen a closed call.
        self.closed_call_ids: set[str] = set()

    def consume(self, record: Any) -> dict[str, Any] | None:
        if not isinstance(record, dict):
            raise ValueError("stream record must be an object")
        call_id = record.get("call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError("call_id must be a non-empty string")
        if call_id in self.closed_call_ids:
            raise ValueError(f"{call_id}: received a record after call closure")

        if "event" in record:
            if "call_closed" in record or "events_complete" in record:
                raise ValueError(f"{call_id}: event records cannot also close a call")
            event = record["event"]
            if not isinstance(event, dict):
                raise ValueError(f"{call_id}: event must be an object")
            kind = event.get("type")
            if not isinstance(kind, str) or not kind.strip():
                raise ValueError(f"{call_id}: event needs a non-empty type")
            parse_timestamp(event.get("timestamp"))
            if call_id not in self.active:
                if len(self.active) >= self.max_active_calls:
                    raise ValueError(f"active call limit reached ({self.max_active_calls})")
                self.active[call_id] = []
            events = self.active[call_id]
            if len(events) >= self.max_events_per_call:
                raise ValueError(f"{call_id}: event limit reached ({self.max_events_per_call})")
            events.append(event)
            return None

        if record.get("call_closed") is not True:
            raise ValueError(f"{call_id}: record must contain event or call_closed: true")
        complete = record.get("events_complete")
        if not isinstance(complete, bool):
            raise ValueError(f"{call_id}: events_complete must be true or false")
        events = self.active.pop(call_id, [])
        result = audit_call({
            "call_id": call_id,
            "events_complete": complete,
            "events": events,
        }, self.rules, self.policy_fingerprint)
        self.closed_call_ids.add(call_id)
        return result


def audit_event_stream(
    input_path: Path | None,
    output_path: Path,
    max_active_calls: int = 10_000,
    max_events_per_call: int = 2_000,
    rules: RuleMap | None = None,
) -> int:
    if input_path is not None and input_path.resolve() == output_path.resolve():
        print("input and output paths must be different", file=sys.stderr)
        return 2
    auditor = EventStreamAuditor(max_active_calls, max_events_per_call, rules)
    count = 0
    try:
        source_context = (
            input_path.open("r", encoding="utf-8-sig")
            if input_path is not None
            else nullcontext(sys.stdin)
        )
        source_name = str(input_path) if input_path is not None else "<stdin>"
        with source_context as source, output_path.open("w", encoding="utf-8") as destination:
            for line_number, line in enumerate(source, start=1):
                if not line.strip():
                    continue
                try:
                    record = strict_json_loads(line)
                    result = auditor.consume(record)
                except (json.JSONDecodeError, ValueError) as exc:
                    print(f"{source_name}:{line_number}: {exc}", file=sys.stderr)
                    return 2
                if result is not None:
                    destination.write(json.dumps(result, ensure_ascii=False) + "\n")
                    destination.flush()
                    count += 1
            if auditor.active:
                open_calls = ", ".join(sorted(auditor.active)[:5])
                print(
                    f"{source_name}: end of stream with {len(auditor.active)} unclosed call(s): {open_calls}",
                    file=sys.stderr,
                )
                return 2
    except OSError as exc:
        print(f"stream I/O error: {exc}", file=sys.stderr)
        return 2
    print(f"audited {count} closed calls -> {output_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="event feed JSONL path, or - to read from stdin")
    parser.add_argument("-o", "--output", type=Path, default=Path("stream-report.jsonl"))
    parser.add_argument("--max-active-calls", type=int, default=10_000)
    parser.add_argument("--max-events-per-call", type=int, default=2_000)
    parser.add_argument("--rules-file", type=Path, default=DEFAULT_RULES_PATH)
    args = parser.parse_args()
    if args.max_active_calls < 1 or args.max_events_per_call < 1:
        parser.error("stream limits must be positive")
    try:
        rules = load_rules(args.rules_file)
    except ValueError as exc:
        parser.error(str(exc))
    return audit_event_stream(
        None if args.input == "-" else Path(args.input),
        args.output,
        max_active_calls=args.max_active_calls,
        max_events_per_call=args.max_events_per_call,
        rules=rules,
    )


if __name__ == "__main__":
    raise SystemExit(main())
