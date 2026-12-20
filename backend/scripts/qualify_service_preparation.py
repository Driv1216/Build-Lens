"""Run registered template dependency/build preparation in its sealed ARM64 VM."""

import argparse
import json
from pathlib import Path

from buildlens.infrastructure.service_qualification import (
    prepare_services,
    register_qualified_profile,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installation", type=Path)
    parser.add_argument("profile")
    parser.add_argument("--stack-smoke", action="store_true")
    parser.add_argument("--register", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            register_qualified_profile(args.installation, args.profile)
            if args.register
            else prepare_services(args.installation, args.profile, stack_smoke=args.stack_smoke),
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
