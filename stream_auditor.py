"""Compatibility entry point for event-stream audit replay."""
from src.stream_auditor import EventStreamAuditor, audit_event_stream, main

__all__ = ["EventStreamAuditor", "audit_event_stream", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
