"""V14 preparation, verification, status, controller, and worker entry point."""

import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "verify", "status", "run", "stop", "worker"))
    parser.add_argument("request", type=Path, nargs="?")
    args = parser.parse_args()
    if args.action == "worker":
        if not args.request:
            parser.error("worker requires a request path")
        from validation.V14.worker import worker
        return worker(args.request.resolve())
    if args.action in ("verify", "prepare"):
        from validation.V14 import archive
        return getattr(archive, args.action)()
    if args.action == "status":
        from validation.V14.reporting import status
        return status()
    from validation.V14 import controller
    return getattr(controller, args.action)()


if __name__ == "__main__":
    main()
