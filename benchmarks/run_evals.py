from __future__ import annotations

import json

from veripr.benchmark import run_benchmark

if __name__ == "__main__":
    print(json.dumps(run_benchmark(), indent=2))
