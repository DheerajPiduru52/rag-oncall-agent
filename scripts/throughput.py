"""Entry point: uv run --env-file .env python scripts/throughput.py --help"""

import sys

from oncall.throughput import main

if __name__ == "__main__":
    sys.exit(main())
