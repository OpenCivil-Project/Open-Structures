"""Local workspace for test outputs and temporary folders that must share the project's drive."""
import os
from pathlib import Path


def workspace_scratch():
    base = (Path(__file__).resolve().parents[1] / "scratch").resolve()
    folder = Path(os.environ.get("OPENCIVIL_TEST_SCRATCH") or base / "test-work").resolve()
    if not folder.is_relative_to(base):
        raise ValueError("OPENCIVIL_TEST_SCRATCH must be inside the repository scratch folder")
    folder.mkdir(parents=True, exist_ok=True)
    return folder
