"""CLI entrypoint for `python3 -m ai.analytics`."""
from ai.analytics.clickhouse_store import main

if __name__ == "__main__":
    raise SystemExit(main())
