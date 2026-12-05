"""Command-line entry point for the durable event-feed auditor."""
from src.durable_stream_auditor import main


if __name__ == "__main__":
    raise SystemExit(main())
