"""Compatibility entry point for the voice-agent safety auditor."""
from src.auditor import audit_call, audit_jsonl, main, parse_timestamp, validate_call

__all__ = ["audit_call", "audit_jsonl", "main", "parse_timestamp", "validate_call"]


if __name__ == "__main__":
    raise SystemExit(main())
