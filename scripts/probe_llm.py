"""Entry point: uv run --env-file .env python scripts/probe_llm.py --help"""

import sys

from oncall.probe import main

if __name__ == "__main__":
    sys.exit(main())
