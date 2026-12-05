FROM python:3.12.16-slim-bookworm@sha256:6dd8b6dab6b3adc7812bab69eca5dbdc1a5cc690ad28306d234ffb4ef8ac9753 AS runtime
WORKDIR /app
COPY src ./src
COPY policy_rules.json sample_calls.jsonl sample_event_stream.jsonl evaluate.py evaluation_cases.jsonl ./
ENTRYPOINT ["python", "-m", "src.auditor"]
CMD ["sample_calls.jsonl", "--output", "/app/audit-report.jsonl"]

FROM runtime AS service
RUN groupadd --system --gid 10001 auditor \
    && useradd --system --uid 10001 --gid auditor --home-dir /nonexistent --no-create-home auditor \
    && mkdir -p /data \
    && chown auditor:auditor /data
USER 10001:10001
VOLUME ["/data"]
EXPOSE 8443
ENTRYPOINT ["python", "-m", "src.service"]
CMD ["--host", "0.0.0.0", "--port", "8443", "--state-db", "/data/stream-state.sqlite3", "--tls-cert", "/run/certs/tls.crt", "--tls-key", "/run/certs/tls.key"]

FROM runtime AS default

