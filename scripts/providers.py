#!/usr/bin/env python3
"""Manage inference accounts in the running Radhouse Compose project."""

import argparse
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime.hermes.providers import CONNECTIONS


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    status = sub.add_parser("status", help="Show selected provider and model without contacting a provider")
    status.add_argument("--json", action="store_true")
    add = sub.add_parser("connect", help="Enroll an account with Hermes and select its model")
    add.add_argument("name", choices=CONNECTIONS)
    add.add_argument("--model", help="Provider model ID if your plan uses a different model")
    args = parser.parse_args(argv)
    cmd = ["docker", "compose", "exec"]
    if args.action == "status":
        cmd.append("-T")
    cmd.extend(["hermes-v1", "python", "-I", "/opt/radhouse/providers.py", args.action])
    if args.action == "status" and args.json:
        cmd.append("--json")
    elif args.action == "connect":
        cmd.append(args.name)
        if args.model:
            cmd.extend(["--model", args.model])
    try:
        result = subprocess.run(cmd, cwd=ROOT)
    except FileNotFoundError:
        print("Docker Compose is required. Run this on the Radhouse host.", file=sys.stderr)
        return 1
    if result.returncode == 0 and args.action == "connect":
        print("After current work finishes, run `docker compose restart hermes-v1` to reload the gateway.")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
