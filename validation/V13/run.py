"""PEER V13 preparation, verification, controller, and live status entry point."""

import argparse
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("prepare", "verify", "status", "run", "report", "stop", "smoke", "worker",
                                      "reconcile-initial", "repair-unstarted"))
    p.add_argument("request", type=Path, nargs="?")
    args = p.parse_args()
    action = args.action
    if action == "worker":
        if args.request is None:
            p.error("worker requires a request")
        from validation.V13.worker import worker
        return worker(args.request.resolve())
    if action in ("prepare", "verify", "reconcile-initial", "repair-unstarted"):
        from validation.V13 import archive
        if action == "reconcile-initial":
            return archive.prepare(reconcile_initial=True)
        if action == "repair-unstarted":
            return archive.repair_unstarted()
        return getattr(archive, action)()
    if action == "status":
        from validation.V13.reporting import status
        return status()
    if action == "smoke":
        from validation.V13.smoke import run
        return run()
    from validation.V13 import controller
    return getattr(controller, action)()


if __name__ == "__main__":
    main()
