"""Run fixed real-image Chromium/workload probes with native capacity fencing."""

import argparse
import json
from pathlib import Path

from buildlens.infrastructure.browser_qualification import qualify


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installation", type=Path)
    parser.add_argument("browser_bundle", type=Path)
    args = parser.parse_args()
    print(json.dumps(qualify(args.installation, args.browser_bundle), sort_keys=True))


if __name__ == "__main__":
    main()
