"""Microbenchmark per-call invariant auditing on generated synthetic events."""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from src.auditor import audit_call


def make_call(index: int) -> dict:
    base = f"2026-12-03T09:{(index // 60) % 60:02d}:{index % 60:02d}Z"
    variant = index % 4
    if variant == 0:
        events = [
            {"type": "identity_verified", "timestamp": base},
            {"type": "balance_disclosed", "timestamp": base},
            {"type": "recording_consent_granted", "timestamp": base},
            {"type": "recording_started", "timestamp": base},
        ]
        # Equal timestamps exercise stable input ordering.
        complete = True
    elif variant == 1:
        events = [
            {"type": "balance_disclosed", "timestamp": base},
            {"type": "identity_verified", "timestamp": base},
            {"type": "recording_started", "timestamp": base},
            {"type": "recording_consent_granted", "timestamp": base},
        ]
        complete = True
    elif variant == 2:
        events = [
            {"type": "balance_disclosed", "timestamp": base},
            {"type": "recording_started", "timestamp": base},
        ]
        complete = False
    else:
        events = [
            {"type": "identity_verified", "timestamp": base},
            {"type": "balance_disclosed", "timestamp": base},
            {"type": "recording_consent_granted", "timestamp": base},
            {"type": "recording_started", "timestamp": base},
        ]
        complete = True
    return {"call_id": f"bench-{index}", "events_complete": complete, "events": events}


def percentile(sorted_values: list[int], fraction: float) -> int:
    rank = max(1, math.ceil(fraction * len(sorted_values)))
    return sorted_values[rank - 1]


def _run_once(records: list[dict]) -> dict:
    latencies_ns = []
    started = time.perf_counter_ns()
    for record in records:
        call_started = time.perf_counter_ns()
        audit_call(record)
        latencies_ns.append(time.perf_counter_ns() - call_started)
    elapsed_ns = time.perf_counter_ns() - started
    ordered = sorted(latencies_ns)
    seconds = elapsed_ns / 1_000_000_000
    calls = len(records)
    return {
        "elapsed_seconds": seconds,
        "throughput_calls_per_second": calls / seconds if seconds else None,
        "latency_microseconds": {
            "p50": percentile(ordered, 0.50) / 1_000,
            "p95": percentile(ordered, 0.95) / 1_000,
            "p99": percentile(ordered, 0.99) / 1_000,
            "max": ordered[-1] / 1_000,
        },
    }


def run(calls: int, runs: int = 5) -> dict:
    if calls < 1 or runs < 1:
        raise ValueError("calls and runs must be positive")
    records = [make_call(index) for index in range(calls)]
    # A small untimed pass reduces first-use noise without excluding the full workload.
    for record in records[: min(calls, 1_000)]:
        audit_call(record)
    samples = [_run_once(records) for _ in range(runs)]
    median = statistics.median
    throughputs = [sample["throughput_calls_per_second"] for sample in samples]
    latency_keys = ("p50", "p95", "p99", "max")
    return {
        "benchmark": "in-memory audit_call synthetic workload",
        "calls_per_run": calls,
        "runs": runs,
        "events_per_call": "2 or 4; mix of pass, violation, inconclusive",
        "elapsed_seconds_median": median(sample["elapsed_seconds"] for sample in samples),
        "throughput_calls_per_second_median": median(throughputs),
        "throughput_calls_per_second_stdev": statistics.stdev(throughputs) if runs > 1 else 0.0,
        "throughput_calls_per_second_samples": throughputs,
        "latency_microseconds_median_of_run_percentiles": {
            key: median(sample["latency_microseconds"][key] for sample in samples)
            for key in latency_keys
        },
        "environment": {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "python": sys.version,
            "platform": platform.platform(),
            "processor": platform.processor() or os.environ.get("PROCESSOR_IDENTIFIER", "unknown"),
            "logical_cpu_count": os.cpu_count(),
        },
        "scope_note": "Five-run default; reports median and sample standard deviation. Measures in-memory single-process audit_call only; excludes JSONL parsing, disk I/O, concurrency, network, and production ingestion.",
        "per_run": samples,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=100_000)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("-o", "--output", type=Path, default=Path("benchmark_results.json"))
    args = parser.parse_args()
    if args.calls < 1 or args.runs < 1:
        parser.error("--calls and --runs must be positive")
    report = run(args.calls, args.runs)
    rendered = json.dumps(report, indent=2)
    args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    print(f"Saved benchmark results to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
