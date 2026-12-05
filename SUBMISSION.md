# Problem 4 - AI Voice Agent Safety & Invariant Verification

Candidate Name: [Fill in full name]
Institution & Roll Identifier: [Fill in college and roll number]
GitHub Repository Link: [Add repository URL]
Target Commit Hash: [Add frozen submission commit SHA]

## 1. Problem Definition

Autonomous voice agents can disclose protected information or begin recording before required authorization. The system must audit call events, identify policy-order violations, preserve evidence, and distinguish proven violations from incomplete records.

## 2. Solution Approach with use case

The implementation supports batch JSONL calls, in-memory stream replay, durable SQLite-backed event ingestion, and an authenticated HTTP service. Its versioned policy pack checks five prerequisite-order invariants. A separate local ledger simulator demonstrates an at-most-once idempotency boundary for duplicate transaction requests. The assignment brief does not supply an authoritative Yubi policy catalog; the five rules are the project's stated draft scope, not claims about Yubi's official policy. It does not connect to a live agent or provide an operator dashboard.

## 3. User Interface Design wherever applicable

A graphical frontend is not applicable to this command-line prototype. Operators supply JSONL input and inspect JSONL findings. A future dashboard could support review queues and evidence inspection.

## 4. System Architecture & Technical Approach

The Python standard-library implementation rejects duplicate JSON object keys, validates records, parses timezone-aware ISO-8601 timestamps, stably orders events, and loads event-order rules from a versioned JSON policy pack. Durable stream mode stores event rows, idempotency keys, call state, and results in SQLite transactions. Replaying records with the same stable `record_id` is safe; changed content under an existing ID and new records after closure are rejected. Open calls survive restarts, and reports can be rebuilt from the database. The service requires a strong bearer token, uses TLS for non-loopback binds, bounds request size and worker concurrency, exposes health/readiness and authenticated metrics, and avoids logging event bodies and call IDs. SQLite state can be backed up consistently and integrity-checked; a separate retention job deletes completed calls older than an operator-selected cutoff. The code is separated into src/ and tests/. The Dockerfile pins an official Python image digest; no third-party Python package is required.

## 5. Invariants, Concurrency & Edge Conditions

A protected action must have its required authorization earlier in the event-time order. A missing prerequisite in a complete record is a violation. In an incomplete record, absent authorization with no later evidence is inconclusive; later authorization proves the ordering violation. The automated suite covers timestamp/order edge cases, malformed and duplicate-key JSON, interleaving, stream limits, duplicate and conflicting IDs, restart recovery, records after closure, retention, backup integrity, report export, API authentication, request limits, overload handling, and concurrent ingestion. Three hundred seeded randomized event sequences are checked against a simple reference oracle. A separate SQLite-backed ledger simulator verifies identical transaction-key retries produce one local fill row, including concurrent retries across connections. This does not control or guarantee a real external payment processor. SQLite serializes writers; this is not a distributed queue or horizontally scaled service.

## 6. Empirical Benchmarks & Performance Metrics

The 42 curated cases across the five configured rules scored 42/42 (100%), not a production accuracy estimate; 13 are pass, 23 violation, and 6 inconclusive. The five rules are project assumptions and are not represented as externally approved policy. The latest five-run synthetic 100,000-call in-memory benchmark measured median throughput of 43,308.08 calls/second (sample standard deviation 11,339.72), with median-of-run p50/p95/p99 latency of 21.9/26.0/41.9 microseconds. Run-to-run variance was high; repeat on an idle host before capacity planning. The latest available five-run Docker batch benchmark processed 100,000 calls per run and wrote 100,000 result rows; median end-to-end throughput was 3,066.17 calls/second, with run-time sample standard deviation 2.165 seconds. That Docker batch run predates the final one-command evaluation and transaction-gate additions; rebuild and rerun against the final image. The container run includes startup, JSONL parsing, auditing, and mounted-folder report writing; it is not an HTTP ingestion load test or sustained daily capacity proof. Full metrics are in `benchmark_results.json` and `container-benchmark-results-20261205-123135-c78fc4d3.json`.

## 7. Trade-Off Analysis & Scalability Limits

The design favors deterministic, inspectable rules and a dependency-free runtime. Event sorting costs O(n log n) time and O(n) working memory per call. SQLite gives single-node persistence and restart-safe replay, but writes are serialized; the service is not horizontally scalable. The retention and backup mechanisms are implemented, but must be scheduled and operated with an approved duration, encrypted storage, off-volume backup, and restore drills. Encryption-at-rest key management is an infrastructure responsibility and is not implemented in the application. The batch benchmark does not establish concurrent API capacity; load/fault testing and monitoring integration remain before a live deployment. At substantially higher ingestion volume, benchmark SQLite under the intended event-per-call and concurrency profile and consider a durable queue with partitioned workers if the measured bottleneck warrants it.

## 8. AI Assistance Audit Log

Codex assisted with implementation and review. An early version treated a missing prior event in an incomplete log as inconclusive even when that event appeared later. Review identified that later evidence proves the ordering violation. The rule was corrected and a regression test was added for late verification in an incomplete log.

---

Complete the bracketed candidate, institution, repository, and commit fields before submission. Create and freeze the repository commit before replacing the commit placeholder.
