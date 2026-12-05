"""Score auditor outputs against a small, labeled JSONL evaluation set."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from src.auditor import (
    DEFAULT_RULES_PATH, RuleMap, audit_call, load_rules, rules_fingerprint,
    strict_json_loads,
)

LABELS = ("pass", "violation", "inconclusive")


def score(path: Path, rules: RuleMap | None = None) -> dict:
    confusion = {expected: {actual: 0 for actual in LABELS} for expected in LABELS}
    total = 0
    correct = 0
    cases = []
    fingerprint = rules_fingerprint(rules)
    with path.open("r", encoding="utf-8-sig") as source:
        for line_number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            record = strict_json_loads(line)
            expected = record.pop("expected_status", None)
            case_id = record.pop("case_id", f"line-{line_number}")
            if expected not in LABELS:
                raise ValueError(f"{path}:{line_number}: invalid expected_status {expected!r}")
            result = audit_call(record, rules, fingerprint)
            actual = result["status"]
            total += 1
            correct += expected == actual
            confusion[expected][actual] += 1
            cases.append({"case_id": case_id, "expected": expected, "actual": actual})

    per_class = {}
    for label in LABELS:
        tp = confusion[label][label]
        fp = sum(confusion[other][label] for other in LABELS if other != label)
        fn = sum(confusion[label][other] for other in LABELS if other != label)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_class[label] = {"precision": precision, "recall": recall, "f1": f1}

    return {
        "dataset": str(path),
        "cases": total,
        "accuracy": correct / total if total else 0.0,
        "confusion_matrix": confusion,
        "per_class": per_class,
        "case_results": cases,
        "caveat": "Small hand-labeled prototype set; results do not estimate production accuracy.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", type=Path, default=Path("evaluation_cases.jsonl"))
    parser.add_argument("-o", "--output", type=Path)
    parser.add_argument("--rules-file", type=Path, default=DEFAULT_RULES_PATH)
    parser.add_argument("--summary", action="store_true",
                        help="print a compact score while still writing the full report")
    args = parser.parse_args()
    try:
        rules = load_rules(args.rules_file)
    except ValueError as exc:
        parser.error(str(exc))
    report = score(args.input, rules)
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    if args.summary:
        print(f"Evaluated {report['cases']} cases: {report['accuracy']:.1%} accuracy")
        if args.output:
            print(f"Full report: {args.output}")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

