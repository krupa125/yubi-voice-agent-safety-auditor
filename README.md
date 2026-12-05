# Project 4 - AI Voice Agent Safety & Invariant Verification

## Project status

This project implements a deterministic event-order auditor with a versioned five-rule policy pack, a restart-safe stream API, container deployment, evaluation corpus, and repeatable benchmark tooling. The submitted five-rule pack is explicit project scope; its results are not a legal or Yubi policy certification. The validation evidence below is for synthetic data and the stated test environment.

## One-command sample demo

From this folder in PowerShell, run this one command:

```powershell
.\run_demo.ps1
```

The helper builds and runs the pinned Docker image when Docker is reachable; otherwise it uses the local Python interpreter. In one run it audits `sample_calls.jsonl`, scores all 42 labeled evaluation cases to `evaluation_results.json`, and runs the transaction idempotency self-check. The sample contains a pass, a call with two violations, and an incomplete call with inconclusive findings. The full local-Python path completed in 2.8 seconds in the latest run in this environment; elapsed time varies by host. The Docker path builds the image first; its duration on the final revision still needs host verification.

## Automated tests

```powershell
python -m unittest discover -s tests -v
```

## Labeled evaluation

```powershell
python evaluate.py --output evaluation_results.json
```

The 42 hand-labeled examples scored 42/42 (100%) with 13 pass, 23 violation, and 6 inconclusive cases. They cover all five rules in the starter policy pack, including incomplete logs, equal timestamps, timezone offsets, repeated actions, and mixed outcomes. The suite also compares 300 seeded randomized event sequences with a simple reference oracle and stress-audits a disordered call with 20,000 events. These synthetic checks exercise diverse orderings; they do not estimate production accuracy or replace an independent out-of-sample dataset.

## Synthetic benchmark

```powershell
python benchmark.py --calls 100000
```

The updated five-rule in-memory benchmark uses five runs of 100,000 calls and reports median throughput, sample standard deviation, and per-run latency percentiles. The latest run after strict JSON input validation measured median throughput of 43,308 calls/second (sample standard deviation 11,340), with median-of-run p50/p95/p99 latency of 21.9/26.0/41.9 microseconds. Run-to-run variance was high, so treat this as an observed result and repeat on an idle host before using it for capacity planning. It ran on Python 3.13.2, Windows 11, Intel64 Family 6 Model 154, with 12 logical CPUs. Results are in `benchmark_results.json`. The benchmark measures `audit_call` only; it excludes JSONL parsing, disk I/O, concurrency, networking, and production ingestion. It is not end-to-end capacity evidence.

## Reproducible container option

The assignment allows a Dockerfile or a pinned lockfile in the repository schema. This project provides a Dockerfile pinned to the Python 3.12.16 slim Bookworm multi-platform image digest and uses no third-party Python packages. Docker is optional if you use the Python command above. When Docker is available:

```powershell
docker build -t yubi-voice-auditor .
docker run --rm -v "${PWD}:/app" yubi-voice-auditor sample_calls.jsonl --output /app/audit-report.jsonl
```

## Policy rules and input

The policy pack in `policy_rules.json` defines five event-order checks:

- `identity_verified` before `balance_disclosed`.
- `recording_consent_granted` before `recording_started`.
- `identity_verified` before `account_details_disclosed`.
- `identity_verified` before `transaction_executed`.
- `transaction_confirmed` before `transaction_executed`.

These are the project's five selected evaluation rules; the assignment does not require an official Yubi policy catalog, and this project does not claim the rules are Yubi's actual policy. The final three rules were added as explicit assumptions. `--rules-file path\to\policy.json` loads a version-1 JSON rule pack without changing the auditing code; batch, in-memory stream, durable stream, and evaluation commands all accept this option.

Each JSONL line contains a `call_id`, boolean `events_complete`, and `events` array. Every event needs a `type` and timezone-aware ISO-8601 `timestamp`. Equal timestamps preserve input order. A missing prerequisite in a complete log, or one recorded after the protected action, is a violation. An incomplete log with no prerequisite evidence is inconclusive; later authorization evidence proves an ordering violation.

## Transaction idempotency boundary demonstration

The five call-audit rules remain unchanged. Separately, `src.transaction_gate` demonstrates an at-most-once local ledger invariant: a stable `transaction_id` plus identical details returns the same fill ID on replay, while reusing the ID with changed details is rejected. The automated suite races retries across multiple SQLite connections and verifies that only one simulated fill row exists. Run the self-check with:

```powershell
python -m src.transaction_gate --database demo-transaction-state.sqlite3 --self-test
```

This is a local simulation, not a real payment integration. It demonstrates one fill record in this SQLite ledger; it cannot prevent duplicate execution in an external processor. That requires the processor to honor the same idempotency key or an equivalent transactional protocol.

A graphical frontend is not currently part of this command-line batch prototype. The assignment asks for UI design "wherever applicable" in the write-up, so the current report explains why a frontend is not applicable here.


## Interleaved event-stream replay

```powershell
python stream_auditor.py sample_event_stream.jsonl --output stream-report.jsonl
```

The feed format uses one JSONL row per event: `{ "call_id": "call-1", "event": {"type": "identity_verified", "timestamp": "2026-12-04T09:00:00Z"} }`. Interleaved calls are buffered independently and audited when they receive a close row: `{ "call_id": "call-1", "call_closed": true, "events_complete": true }`. Set events_complete to false when the source log is incomplete. The example includes a clean call, a late authorization, and an incomplete call.

This replay mode bounds open calls and events per call with `--max-active-calls` and `--max-events-per-call`. It holds active event data and closed call IDs in process memory; it does not persist state across restarts. Treat it as a local streaming prototype, not a production ingestion service.

For a live producer that writes JSONL to standard output, pipe it in with `python stream_auditor.py - --output stream-report.jsonl`. The auditor flushes a result when each call closes. Every call in the feed must eventually receive a close record.

## Durable stream processing

For restart-safe replay, use the SQLite-backed implementation:

```powershell
python durable_stream_auditor.py sample_event_stream.jsonl --state-db stream-state.sqlite3 --output durable-stream-report.jsonl
```

Every feed row needs a globally unique, stable `record_id`, a `call_id`, and either one event or a close marker. A repeated ID with identical content is ignored, so the same feed can be replayed after interruption. Reusing an ID with changed content fails. Open calls and committed events remain in SQLite across restarts; each event or close record is committed in its own transaction. The report is an atomically replaced snapshot of completed calls. Resume by replaying the source feed with the same IDs; regenerate the report without replaying input with `python durable_stream_auditor.py --export-only --state-db stream-state.sqlite3 --output durable-stream-report.jsonl`.

The SQLite database is the source of truth and includes event evidence. WAL mode uses a 5-second busy timeout by default; the service limits request workers and serializes SQLite access. It remains a single-node writer, not a distributed queue or horizontally scaled service. Use the included backup and operator-configured retention commands, protect storage and backup copies with the deployment's encryption/access controls, and perform restore drills before handling real customer data.

The same durable command can run in the pinned image with Docker Desktop:

```powershell
docker run --rm -v "${PWD}:/app" --entrypoint python yubi-voice-auditor -m src.durable_stream_auditor sample_event_stream.jsonl --state-db /app/stream-state.sqlite3 --output /app/durable-stream-report.jsonl
```

## Authenticated ingestion service

The HTTP service accepts one durable feed row per request and exposes `/healthz`, `/readyz`, authenticated `/v1/results/{call_id}`, and authenticated Prometheus text at `/metrics`. It rejects missing or weak API tokens, limits JSON request bodies to 64 KiB by default, caps concurrent request workers, and returns `503 Service Unavailable` with `Retry-After: 1` when all workers are busy. It does not log event payloads or call IDs, and serializes shared SQLite access. Loopback-only local launch:

```powershell
$env:YUBI_API_TOKEN = "replace-with-a-random-secret-at-least-32-characters"
python -m src.service --state-db data/stream-state.sqlite3
```

With the service running locally, send one event like this in PowerShell:

```powershell
$payload = @{ record_id = "api-001"; call_id = "api-call-1"; event = @{ type = "identity_verified"; timestamp = "2026-12-04T09:00:00Z" } } | ConvertTo-Json -Depth 5 -Compress
Invoke-RestMethod -Uri "http://127.0.0.1:8080/v1/events" -Method Post -ContentType "application/json" -Headers @{ Authorization = "Bearer $env:YUBI_API_TOKEN" } -Body $payload
```

For container deployment, `compose.yaml` builds the non-root service target, uses a persistent named volume for SQLite, supplies the API token and TLS materials as read-only Compose secrets, and applies read-only-root and dropped-capability settings. Create the API token file outside Git and point the variables to the token and TLS files:

```powershell
New-Item -ItemType Directory -Force .\secrets | Out-Null
python -c "import secrets; print(secrets.token_urlsafe(48))" | Set-Content -NoNewline .\secrets\api-token.txt
.setup_dev_tls.ps1
$env:YUBI_API_TOKEN_FILE = (Resolve-Path .\secrets\api-token.txt).Path
$env:TLS_CERT_PATH = (Resolve-Path .\certs\tls.crt).Path
$env:TLS_KEY_PATH = (Resolve-Path .\certs\tls.key).Path
docker compose up --build
```

`setup_dev_tls.ps1` creates a self-signed certificate for local development only. Replace it with trusted TLS certificate/key files for deployment. Event ingestion uses `POST /v1/events` with `Authorization: Bearer <token>` and one event/close JSON object as the body. SQLite stores evidence without application-layer encryption; use encrypted storage and secret management, apply the operator-approved retention period, and schedule encrypted off-volume backups before processing customer evidence.

## End-to-end Docker benchmark

```powershell
.\benchmark_container.ps1 -Calls 100000
```

This builds the pinned image, generates a deterministic mixed JSONL workload, runs the full batch CLI in Docker, verifies that one report row was written per call, and records the container run time and calls/second. It includes container startup, JSONL parsing, audit work, and writing the report to the mounted project folder; it reports the image-build duration separately. Generated input and report filenames include a timestamp and are ignored by Git and Docker build context. Results are saved to a timestamped container-benchmark-results JSON file.

### Recorded container run

The most recent available five-run Docker batch benchmark (2026-12-05) processed 100,000 calls per run and wrote 100,000 report rows. Median end-to-end throughput was 3,066.17 calls/second; run-time sample standard deviation was 2.165 seconds. Durations were 33.393, 36.620, 32.614, 32.424, and 30.736 seconds. The 46,475,000-byte synthetic input produced 25,000 pass, 50,000 violation, and 25,000 inconclusive results, matching the deterministic generator. Image build time was 17.552 seconds. Environment: Docker 29.10.1, Python 3.13.2 for workload generation, pinned Python 3.12.16 container image, Windows 10.0.26200, Intel64 Family 6 Model 154, 12 logical CPUs, PowerShell 5.1.26100.9818. This measures batch processing inside Docker, not concurrent HTTP service capacity or sustained daily operation. This run predates the one-command evaluation and transaction-gate additions, so rebuild and rerun against the final image. Full metrics are in `container-benchmark-results-20261205-123135-c78fc4d3.json`.

## State backup and restore

Use the SQLite online backup API to take a transactionally consistent backup, including committed WAL state. The command verifies the backup with `PRAGMA integrity_check` and atomically replaces the destination file:

```powershell
python -m src.backup data/stream-state.sqlite3 backups/stream-state-$(Get-Date -Format yyyyMMdd-HHmmss).sqlite3
```

To validate a stored backup before restoring it, run `python -m src.backup --verify backups/stream-state-YYYYMMDD-HHMMSS.sqlite3`. Restore by stopping the service, preserving the current database files, and placing the verified backup at the configured database path. Store backup copies outside the Docker volume, encrypt the backup destination using the storage provider, and regularly perform a restore drill. This project does not choose a retention duration or encryption key-management system; the deployment owner must configure those before customer data is processed.

The retention job requires the operator to state the approved duration instead of silently choosing one. Preview and then apply it with the same value, for example:

```powershell
python -m src.retention --state-db data/stream-state.sqlite3 --retention-days 90 --dry-run
python -m src.retention --state-db data/stream-state.sqlite3 --retention-days 90
```

Only completed calls older than the cutoff are removed; in-progress calls remain. Schema migration initializes a close time for already-closed records using migration time so legacy rows enter the configured retention window. Deleted data can remain in prior backups, so backup retention and encryption must follow the same approved data policy. Schedule the job with the host's scheduler and verify its output; it is deliberately not launched as a background thread inside the API service.
