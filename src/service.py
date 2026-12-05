"""Authenticated HTTP ingestion API for the durable voice-call auditor."""
from __future__ import annotations

import argparse
import hmac
import json
import logging
import os
import sqlite3
import ssl
import sys
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from src.auditor import DEFAULT_RULES_PATH, load_rules, strict_json_loads
from src.durable_stream_auditor import DurableStreamAuditor, RecordConflictError


LOGGER = logging.getLogger("voice_audit_service")
DEFAULT_MAX_REQUEST_BYTES = 64 * 1024


class ServiceMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.responses: Counter[int] = Counter()
        self.records_accepted = 0
        self.auth_failures = 0
        self.overloaded_requests = 0
        self.closed_calls: Counter[str] = Counter()

    def record_response(self, status: int) -> None:
        with self._lock:
            self.responses[status] += 1

    def record_auth_failure(self) -> None:
        with self._lock:
            self.auth_failures += 1

    def record_overload(self) -> None:
        with self._lock:
            self.overloaded_requests += 1

    def record_accepted(self, result: dict | None) -> None:
        with self._lock:
            self.records_accepted += 1
            if result:
                self.closed_calls[result["status"]] += 1

    def render_prometheus(self) -> bytes:
        with self._lock:
            lines = [
                "# TYPE yubi_audit_http_responses_total counter",
                *[
                    f'yubi_audit_http_responses_total{{status="{status}"}} {count}'
                    for status, count in sorted(self.responses.items())
                ],
                "# TYPE yubi_audit_feed_records_total counter",
                f"yubi_audit_feed_records_total {self.records_accepted}",
                "# TYPE yubi_audit_calls_closed_total counter",
                *[
                    f'yubi_audit_calls_closed_total{{status="{status}"}} {count}'
                    for status, count in sorted(self.closed_calls.items())
                ],
                "# TYPE yubi_audit_auth_failures_total counter",
                f"yubi_audit_auth_failures_total {self.auth_failures}",
                "# TYPE yubi_audit_overloaded_requests_total counter",
                f"yubi_audit_overloaded_requests_total {self.overloaded_requests}",
            ]
        return ("\n".join(lines) + "\n").encode("utf-8")


class AuditHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = False
    block_on_close = True
    request_queue_size = 128

    def __init__(self, address, handler, max_workers: int = 32,
                 metrics: ServiceMetrics | None = None):
        if max_workers < 1:
            raise ValueError("max workers must be positive")
        self._worker_slots = threading.BoundedSemaphore(max_workers)
        self.metrics = metrics
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self._worker_slots.acquire(blocking=False):
            if self.metrics:
                self.metrics.record_overload()
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Connection: close\r\nContent-Length: 0\r\nRetry-After: 1\r\n\r\n"
                )
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._worker_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._worker_slots.release()

    def handle_error(self, request, client_address):
        _, exc, _ = sys.exc_info()
        if isinstance(exc, (BrokenPipeError, ConnectionAbortedError, ConnectionResetError)):
            LOGGER.debug("client_disconnected_during_response")
            return
        LOGGER.error("request_handler_failed exception_type=%s",
                     type(exc).__name__ if exc is not None else "unknown")


def make_handler(
    auditor: DurableStreamAuditor,
    api_token: str,
    metrics: ServiceMetrics,
    max_request_bytes: int = DEFAULT_MAX_REQUEST_BYTES,
) -> type[BaseHTTPRequestHandler]:
    if len(api_token) < 32:
        raise ValueError("API token must contain at least 32 characters")
    if max_request_bytes < 1:
        raise ValueError("max request size must be positive")
    if max_request_bytes > 1_048_576:
        raise ValueError("max request size cannot exceed 1 MiB")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "YubiVoiceAudit/1.0"
        sys_version = ""

        def log_message(self, format: str, *args: object) -> None:
            # Avoid writing request paths, call IDs, headers, or event content to default logs.
            return

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(15)

        def _respond(self, status: int, body: bytes, content_type: str) -> None:
            metrics.record_response(status)
            self.close_connection = True
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            if status == 401:
                self.send_header("WWW-Authenticate", "Bearer")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, value: object) -> None:
            body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._respond(status, body, "application/json; charset=utf-8")

        def _discard_bounded_body(self) -> None:
            """Consume a small rejected body so closing the socket stays graceful."""
            raw_length = self.headers.get("Content-Length")
            try:
                length = int(raw_length) if raw_length is not None else 0
            except ValueError:
                return
            if 0 < length <= 1_048_576:
                try:
                    self._read_body(length, timeout_seconds=2)
                except (OSError, TimeoutError):
                    pass

        def _read_body(self, length: int, timeout_seconds: int = 10) -> bytes:
            deadline = time.monotonic() + timeout_seconds
            remaining = length
            chunks = []
            while remaining:
                time_left = deadline - time.monotonic()
                if time_left <= 0:
                    raise TimeoutError("request body deadline exceeded")
                self.connection.settimeout(time_left)
                chunk = self.rfile.read1(min(8192, remaining))
                if not chunk:
                    raise ConnectionError("request body ended early")
                chunks.append(chunk)
                remaining -= len(chunk)
            self.connection.settimeout(15)
            return b"".join(chunks)

        def _authorized(self) -> bool:
            expected = f"Bearer {api_token}"
            supplied = self.headers.get("Authorization", "")
            if hmac.compare_digest(supplied, expected):
                return True
            metrics.record_auth_failure()
            self._json(401, {"error": "unauthorized"})
            return False

        def do_GET(self) -> None:
            route = urlsplit(self.path).path
            if route == "/healthz":
                self._json(200, {"status": "alive"})
                return
            if route == "/readyz":
                try:
                    ready = auditor.health_check()
                except sqlite3.Error:
                    ready = False
                self._json(200 if ready else 503, {"status": "ready" if ready else "not_ready"})
                return
            if route == "/metrics":
                if not self._authorized():
                    return
                self._respond(200, metrics.render_prometheus(), "text/plain; version=0.0.4; charset=utf-8")
                return
            prefix = "/v1/results/"
            if route.startswith(prefix):
                if not self._authorized():
                    return
                call_id = unquote(route[len(prefix):])
                if not call_id:
                    self._json(400, {"error": "call_id is required"})
                    return
                try:
                    result = auditor.result_for_call(call_id)
                except sqlite3.Error:
                    self._json(503, {"error": "state store unavailable"})
                    return
                if result is None:
                    self._json(404, {"error": "result not found"})
                else:
                    self._json(200, result)
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if urlsplit(self.path).path != "/v1/events":
                self._discard_bounded_body()
                self.close_connection = True
                self._json(404, {"error": "not found"})
                return
            if not self._authorized():
                self._discard_bounded_body()
                self.close_connection = True
                return
            if self.headers.get_content_type() != "application/json":
                self._discard_bounded_body()
                self.close_connection = True
                self._json(415, {"error": "content type must be application/json"})
                return
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                self.close_connection = True
                self._json(411, {"error": "content length is required"})
                return
            try:
                content_length = int(raw_length)
            except ValueError:
                self.close_connection = True
                self._json(400, {"error": "invalid content length"})
                return
            if content_length < 1:
                self.close_connection = True
                self._json(400, {"error": "request body must not be empty"})
                return
            if content_length > max_request_bytes:
                self._discard_bounded_body()
                self.close_connection = True
                self._json(413, {"error": "request body exceeds configured limit"})
                return
            try:
                body = self._read_body(content_length)
            except TimeoutError:
                self.close_connection = True
                self._json(408, {"error": "request body timed out"})
                return
            except ConnectionError:
                self.close_connection = True
                self._json(400, {"error": "request body ended early"})
                return
            try:
                payload = strict_json_loads(body.decode("utf-8"))
                result = auditor.consume(payload)
            except UnicodeDecodeError:
                self._json(400, {"error": "request body must be UTF-8 JSON"})
                return
            except (json.JSONDecodeError, RecursionError):
                self._json(400, {"error": "malformed JSON"})
                return
            except RecordConflictError as exc:
                self._json(409, {"error": "conflicting or late feed record"})
                return
            except ValueError as exc:
                self._json(400, {"error": "invalid event record"})
                return
            except sqlite3.Error:
                LOGGER.exception("event_persistence_failed")
                self._json(503, {"error": "state store unavailable"})
                return
            metrics.record_accepted(result)
            self._json(200 if result is not None else 202,
                       {"accepted": True, "result": result} if result else {"accepted": True})

    return Handler


def read_api_token(*, token_env: str | None = None, token_file: Path | None = None) -> str:
    """Read the API bearer token from one explicitly selected secret source."""
    if (token_env is None) == (token_file is None):
        raise ValueError("configure exactly one API token source")
    if token_file is not None:
        token = token_file.read_text(encoding="utf-8").strip()
    else:
        token = os.environ.get(token_env or "", "")
    if len(token) < 32:
        raise ValueError("API token must contain at least 32 characters")
    return token


def run_server(
    host: str,
    port: int,
    database: Path,
    rules_path: Path,
    api_token: str,
    max_active_calls: int = 10_000,
    max_events_per_call: int = 2_000,
    max_request_bytes: int = DEFAULT_MAX_REQUEST_BYTES,
    max_workers: int = 32,
    tls_cert: Path | None = None,
    tls_key: Path | None = None,
) -> int:
    if (tls_cert is None) != (tls_key is None):
        raise ValueError("TLS certificate and key must be configured together")
    if tls_cert is None and host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("a non-loopback bind address requires TLS certificate and key")
    database.parent.mkdir(parents=True, exist_ok=True)
    rules = load_rules(rules_path)
    auditor = DurableStreamAuditor(
        database, max_active_calls=max_active_calls,
        max_events_per_call=max_events_per_call, rules=rules,
    )
    metrics = ServiceMetrics()
    server = AuditHTTPServer(
        (host, port), make_handler(auditor, api_token, metrics, max_request_bytes),
        max_workers, metrics,
    )
    if tls_cert is not None and tls_key is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certfile=tls_cert, keyfile=tls_key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    LOGGER.info("audit_service_started host=%s port=%d tls=%s", host, port, tls_cert is not None)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        LOGGER.info("audit_service_stopping")
    finally:
        server.server_close()
        auditor.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--state-db", type=Path, default=Path("data/stream-state.sqlite3"))
    parser.add_argument("--rules-file", type=Path, default=DEFAULT_RULES_PATH)
    token_source = parser.add_mutually_exclusive_group()
    token_source.add_argument("--api-token-env", default="YUBI_API_TOKEN")
    token_source.add_argument("--api-token-file", type=Path)
    parser.add_argument("--max-active-calls", type=int, default=10_000)
    parser.add_argument("--max-events-per-call", type=int, default=2_000)
    parser.add_argument("--max-request-bytes", type=int, default=DEFAULT_MAX_REQUEST_BYTES)
    parser.add_argument("--max-workers", type=int, default=32)
    parser.add_argument("--tls-cert", type=Path)
    parser.add_argument("--tls-key", type=Path)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    if min(args.max_active_calls, args.max_events_per_call,
           args.max_request_bytes, args.max_workers) < 1:
        parser.error("configured limits must be positive")
    if not args.api_token_file and not args.api_token_env.isidentifier():
        parser.error("API token environment variable name is invalid")
    try:
        api_token = read_api_token(
            token_file=args.api_token_file,
            token_env=None if args.api_token_file else args.api_token_env,
        )
        return run_server(
            args.host, args.port, args.state_db, args.rules_file, api_token,
            args.max_active_calls, args.max_events_per_call, args.max_request_bytes,
            args.max_workers,
            args.tls_cert, args.tls_key,
        )
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper())
    raise SystemExit(main())
