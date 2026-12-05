import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from src.durable_stream_auditor import DurableStreamAuditor
from src.service import AuditHTTPServer, ServiceMetrics, make_handler, read_api_token, run_server


TOKEN = "test-token-with-at-least-32-characters"


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        database = Path(self.temp.name) / "state.sqlite3"
        self.auditor = DurableStreamAuditor(database)
        self.metrics = ServiceMetrics()
        self.server = AuditHTTPServer(
            ("127.0.0.1", 0), make_handler(self.auditor, TOKEN, self.metrics, 1024),
            32, self.metrics,
        )
        self.server.daemon_threads = False
        self.server.block_on_close = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.auditor.close()
        self.temp.cleanup()

    def request(self, path, method="GET", data=None, token=None,
                content_type="application/json", base=None):
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if data is not None:
            headers["Content-Type"] = content_type
        request = Request((base or self.base) + path, data=data, headers=headers, method=method)
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as response:
            status = response.code
            body = response.read()
            content_type = response.headers.get("Content-Type", "")
        else:
            status = response.status
            body = response.read()
            content_type = response.headers.get("Content-Type", "")
        if "json" in content_type:
            body = json.loads(body.decode("utf-8"))
        return status, body

    @staticmethod
    def row(record_id, call_id, kind=None, second=0, close=False):
        if close:
            return {"record_id": record_id, "call_id": call_id,
                    "call_closed": True, "events_complete": True}
        return {"record_id": record_id, "call_id": call_id,
                "event": {"type": kind, "timestamp": f"2026-12-04T09:00:{second:02d}Z"}}

    def post(self, record, token=TOKEN, **kwargs):
        return self.request("/v1/events", method="POST",
                            data=json.dumps(record).encode("utf-8"), token=token, **kwargs)

    def test_health_and_readiness_are_available(self):
        self.assertEqual(self.request("/healthz"), (200, {"status": "alive"}))
        self.assertEqual(self.request("/readyz"), (200, {"status": "ready"}))

    def test_service_refuses_public_plaintext_bind(self):
        with self.assertRaisesRegex(ValueError, "requires TLS"):
            run_server("0.0.0.0", 8080, Path(self.temp.name) / "unused.sqlite3",
                       Path(__file__).parents[1] / "policy_rules.json", TOKEN)

    def test_service_rejects_weak_token_and_excessive_body_limit(self):
        with self.assertRaisesRegex(ValueError, "at least 32"):
            make_handler(self.auditor, "weak", self.metrics)
        with self.assertRaisesRegex(ValueError, "1 MiB"):
            make_handler(self.auditor, TOKEN, self.metrics, 2_000_000)
        with self.assertRaisesRegex(ValueError, "max workers"):
            AuditHTTPServer(("127.0.0.1", 0), make_handler(self.auditor, TOKEN, self.metrics),
                            0, self.metrics)

    def test_token_can_be_read_from_file_and_must_have_minimum_length(self):
        token_path = Path(self.temp.name) / "api-token.txt"
        token_path.write_text(TOKEN + "\n", encoding="utf-8")
        self.assertEqual(read_api_token(token_file=token_path), TOKEN)
        token_path.write_text("short", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "at least 32"):
            read_api_token(token_file=token_path)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            read_api_token(token_env="TOKEN", token_file=token_path)

    def test_event_ingestion_closure_and_authenticated_result_lookup(self):
        call_id = "http-call-1"
        status, _ = self.post(self.row("r1", call_id, "identity_verified"))
        self.assertEqual(status, 202)
        status, _ = self.post(self.row("r2", call_id, "balance_disclosed", 1))
        self.assertEqual(status, 202)
        status, body = self.post(self.row("r3", call_id, close=True))
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["status"], "pass")
        self.assertEqual(len(body["result"]["policy_fingerprint"]), 64)
        status, result = self.request(f"/v1/results/{call_id}", token=TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "pass")

    def test_unauthorized_access_is_rejected_and_counted(self):
        status, body = self.post(self.row("r1", "unauth", "identity_verified"), token="wrong")
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "unauthorized")
        self.assertEqual(self.metrics.auth_failures, 1)

    def test_conflicting_and_late_records_return_conflict(self):
        self.post(self.row("r1", "conflict", "identity_verified"))
        self.post(self.row("r2", "conflict", close=True))
        status, _ = self.post(self.row("r1", "conflict", "recording_started"))
        self.assertEqual(status, 409)
        status, _ = self.post(self.row("r3", "conflict", "balance_disclosed"))
        self.assertEqual(status, 409)

    def test_malformed_content_and_oversized_body_are_rejected(self):
        status, _ = self.request("/v1/events", method="POST", data=b"{bad",
                                 token=TOKEN, content_type="application/json")
        self.assertEqual(status, 400)
        status, _ = self.request("/v1/events", method="POST", data=b"x" * 1100,
                                 token=TOKEN, content_type="application/json")
        self.assertEqual(status, 413)
        status, _ = self.request("/v1/events", method="POST", data=b"{}",
                                 token=TOKEN, content_type="text/plain")
        self.assertEqual(status, 415)
        status, body = self.request(
            "/v1/events", method="POST",
            data=b'{"record_id":"one","record_id":"two","call_id":"dup","event":{"type":"x","timestamp":"2026-12-04T09:00:00Z"}}',
            token=TOKEN, content_type="application/json",
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid event record")

    def test_metrics_require_authentication_and_report_counters(self):
        self.post(self.row("r1", "metrics-call", "identity_verified"))
        status, _ = self.request("/metrics")
        self.assertEqual(status, 401)
        status, body = self.request("/metrics", token=TOKEN)
        self.assertEqual(status, 200)
        self.assertIn(b"yubi_audit_feed_records_total 1", body)

    def test_concurrent_calls_are_serialized_and_persisted(self):
        def submit(index):
            call_id = f"concurrent-{index}"
            records = [
                self.row(f"{index}-1", call_id, "identity_verified"),
                self.row(f"{index}-2", call_id, "balance_disclosed", 1),
                self.row(f"{index}-3", call_id, close=True),
            ]
            responses = [self.post(record)[0] for record in records]
            return responses

        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(pool.map(submit, range(20)))
        self.assertTrue(all(result == [202, 202, 200] for result in responses))
        self.assertEqual(self.metrics.records_accepted, 60)

    def test_worker_saturation_returns_retryable_503(self):
        server = AuditHTTPServer(
            ("127.0.0.1", 0), make_handler(self.auditor, TOKEN, self.metrics, 1024),
            1, self.metrics,
        )
        class FakeSocket:
            response = b""

            def sendall(self, value):
                self.response += value

        request = FakeSocket()
        server.shutdown_request = lambda _request: None
        self.assertTrue(server._worker_slots.acquire(blocking=False))
        try:
            server.process_request(request, ("127.0.0.1", 12345))
            self.assertTrue(request.response.startswith(b"HTTP/1.1 503 Service Unavailable"))
            self.assertIn(b"Retry-After: 1", request.response)
            self.assertEqual(self.metrics.overloaded_requests, 1)
        finally:
            server._worker_slots.release()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
