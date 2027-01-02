"""Queue schema adapter; preserve the previous unattended specimen runner."""
from __future__ import annotations
import sys
sys.dont_write_bytecode = True
import run_peer_specimen_unattended as original

write_original = original.new_json


def queue_json(path, value):
    if isinstance(value, dict) and "id" in value and "result" in value:
        value = dict(value)
        value.setdefault("owner", "queue_controller")
        value.setdefault("next_id", value["id"] + 1)
    write_original(path, value)


original.new_json = queue_json


if __name__ == "__main__":
    original.main()
