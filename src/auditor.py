"""Evidence-backed checks for voice-agent call invariants.

Input and output use JSON Lines. Each call has an ordered event stream.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, TypeAlias


RuleMap: TypeAlias = dict[str, list[tuple[str, str]]]
DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "policy_rules.json"


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant is not allowed: {value}")


def strict_json_loads(value: str | bytes) -> Any:
    """Parse standards-compliant JSON and reject duplicate keys at any depth."""
    return json.loads(value, object_pairs_hook=_unique_json_object,
                      parse_constant=_reject_json_constant)


def load_rules(path: Path = DEFAULT_RULES_PATH) -> RuleMap:
    """Load and validate a versioned declarative event-order policy pack."""
    try:
        document = strict_json_loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot load rules file {path}: {exc}") from exc
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise ValueError("rules file must be an object with schema_version: 1")
    rows = document.get("rules")
    if not isinstance(rows, list) or not rows:
        raise ValueError("rules file must contain a non-empty rules list")
    grouped: RuleMap = {}
    seen_ids: set[str] = set()
    seen_pairs: set[tuple[str, str]] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"rules[{index}] must be an object")
        rule_id, trigger, prerequisite = (
            row.get("rule_id"), row.get("trigger_event"), row.get("required_prior_event")
        )
        for name, value in (("rule_id", rule_id), ("trigger_event", trigger),
                            ("required_prior_event", prerequisite)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"rules[{index}].{name} must be a non-empty string")
        rule_id, trigger, prerequisite = rule_id.strip(), trigger.strip(), prerequisite.strip()
        if rule_id in seen_ids:
            raise ValueError(f"duplicate rule_id {rule_id!r}")
        seen_ids.add(rule_id)
        pair = (trigger, prerequisite)
        if pair in seen_pairs:
            raise ValueError(f"duplicate trigger/prerequisite pair {trigger!r}/{prerequisite!r}")
        seen_pairs.add(pair)
        grouped.setdefault(trigger, []).append((prerequisite, rule_id))
    return grouped


DEFAULT_RULES = load_rules()


def rules_fingerprint(rules: RuleMap | None = None) -> str:
    active_rules = DEFAULT_RULES if rules is None else rules
    rows = sorted(
        (trigger, prerequisite, rule_id)
        for trigger, definitions in active_rules.items()
        for prerequisite, rule_id in definitions
    )
    encoded = json.dumps(rows, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


DEFAULT_RULES_FINGERPRINT = rules_fingerprint(DEFAULT_RULES)


def parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("event timestamp must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"invalid ISO-8601 timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError("event timestamp must include a timezone")
    return parsed


def validate_call(call: Any) -> dict[str, Any]:
    if not isinstance(call, dict):
        raise ValueError("each JSONL record must be an object")
    call_id = call.get("call_id")
    events = call.get("events")
    if not isinstance(call_id, str) or not call_id.strip():
        raise ValueError("call_id must be a non-empty string")
    if not isinstance(events, list):
        raise ValueError(f"{call_id}: events must be a list")
    complete = call.get("events_complete")
    if not isinstance(complete, bool):
        raise ValueError(f"{call_id}: events_complete must be true or false")

    normalized = []
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            raise ValueError(f"{call_id}: event {index} must be an object")
        kind = event.get("type")
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError(f"{call_id}: event {index} needs a type")
        timestamp = parse_timestamp(event.get("timestamp"))
        normalized.append((timestamp, index, event))
    normalized.sort(key=lambda item: (item[0], item[1]))
    return {"call_id": call_id, "events_complete": complete, "events": normalized}


def audit_call(
    raw_call: Any,
    rules: RuleMap | None = None,
    policy_fingerprint: str | None = None,
) -> dict[str, Any]:
    call = validate_call(raw_call)
    events = call["events"]
    active_rules = DEFAULT_RULES if rules is None else rules
    prerequisites = {required for rows in active_rules.values() for required, _ in rows}
    future_prerequisites = {
        prerequisite: sum(event["type"] == prerequisite for _, _, event in events)
        for prerequisite in prerequisites
    }
    satisfied_prerequisites: set[str] = set()
    findings = []

    for index, (_, _, event) in enumerate(events):
        kind = event["type"]
        if kind in future_prerequisites:
            future_prerequisites[kind] -= 1

        if kind in prerequisites:
            satisfied_prerequisites.add(kind)
        for prerequisite, rule_id in active_rules.get(kind, []):
            if prerequisite not in satisfied_prerequisites:
                occurs_later = future_prerequisites[prerequisite] > 0
                if occurs_later or call["events_complete"]:
                    outcome = "violation"
                    reason = (
                        "required event occurs after the protected action"
                        if occurs_later
                        else "required event is absent from the complete log"
                    )
                else:
                    outcome = "inconclusive"
                    reason = "event log is incomplete; prior authorization cannot be established"
                findings.append({
                    "call_id": call["call_id"],
                    "rule_id": rule_id,
                    "outcome": outcome,
                    "timestamp": event["timestamp"],
                    "evidence": {
                        "trigger_event": event,
                        "required_prior_event": prerequisite,
                        "reason": reason,
                    },
                })

    outcomes = {item["outcome"] for item in findings}
    status = "violation" if "violation" in outcomes else (
        "inconclusive" if "inconclusive" in outcomes else "pass"
    )
    return {
        "call_id": call["call_id"],
        "status": status,
        "findings": findings,
        "policy_fingerprint": policy_fingerprint or (
            DEFAULT_RULES_FINGERPRINT if rules is None else rules_fingerprint(active_rules)
        ),
    }


def audit_jsonl(input_path: Path, output_path: Path, rules: RuleMap | None = None) -> int:
    if input_path.resolve() == output_path.resolve():
        print("input and output paths must be different", file=sys.stderr)
        return 2
    count = 0
    fingerprint = DEFAULT_RULES_FINGERPRINT if rules is None else rules_fingerprint(rules)
    temporary: str | None = None
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with input_path.open("r", encoding="utf-8-sig") as source, tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=output_path.parent,
            prefix=f".{output_path.name}.", suffix=".tmp", delete=False,
        ) as destination:
            temporary = destination.name
            for line_number, line in enumerate(source, start=1):
                if not line.strip():
                    continue
                try:
                    record = strict_json_loads(line)
                    result = audit_call(record, rules, fingerprint)
                except (json.JSONDecodeError, ValueError) as exc:
                    print(f"{input_path}:{line_number}: {exc}", file=sys.stderr)
                    return 2
                destination.write(json.dumps(result, ensure_ascii=False) + "\n")
                count += 1
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary, output_path)
        temporary = None
    except OSError as exc:
        print(f"audit I/O error: {exc}", file=sys.stderr)
        return 2
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    print(f"audited {count} calls -> {output_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit voice-agent call invariants")
    parser.add_argument("input", type=Path, help="input calls in JSONL format")
    parser.add_argument("-o", "--output", type=Path, default=Path("audit-report.jsonl"))
    parser.add_argument("--rules-file", type=Path, default=DEFAULT_RULES_PATH)
    args = parser.parse_args()
    try:
        rules = load_rules(args.rules_file)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    return audit_jsonl(args.input, args.output, rules)


if __name__ == "__main__":
    raise SystemExit(main())
