"""Snapshot adapter recognizing the existing pinned rectangular batch owner."""
import sys
sys.dont_write_bytecode = True
import capture_peer_active_runs_v2 as previous

describe_previous = previous.describe


def describe(pid, expected=None):
    if pid == 13244 and expected:
        expected = set(expected) | {"run_rect_batch_a_v2.py"}
    return describe_previous(pid, expected)


previous.describe = describe

if __name__ == "__main__":
    previous.main()
