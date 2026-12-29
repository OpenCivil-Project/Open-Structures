"""Periodic atomic autosave and crash recovery across all open project tabs.

Autosaves are written into ``%LOCALAPPDATA%/OpenStructures/autosave`` (or
``~/.OpenStructures_autosave`` if ``LOCALAPPDATA`` is unset), never modifying
or polluting the user's project file or HistoryStore.

Each live window maintains ``session_<pid>.json``. On clean exit, all autosave
files and the session manifest for this PID are removed. On next launch, any
manifest belonging to a dead PID with valid ``.mf.autosave`` files triggers the
recovery dialog.
"""
from __future__ import annotations

import ctypes
import datetime
import json
import os
from pathlib import Path
import tempfile
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from app.ui.theme import apply_dialog_style
from core.model import StructuralModel
from core.model_history import atomic_save_model


DEFAULT_AUTOSAVE_INTERVAL_MS = 5 * 60 * 1000  # 5 minutes


def default_autosave_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "OpenStructures" / "autosave"
    return Path.home() / ".OpenStructures_autosave"


def is_pid_alive(pid: int) -> bool:
    """Return True if a process with ``pid`` is currently alive."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _atomic_write_json(target: Path, payload: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".session-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, target)
    finally:
        Path(tmp_path).unlink(missing_ok=True)


class AutosaveRecoveryDialog(QDialog):
    """Modal dialog shown on startup when crashed autosave files are detected."""

    ACTION_LATER = 0
    ACTION_RECOVER = 1
    ACTION_DISCARD = 2

    def __init__(self, entries: list[dict], parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Recover Unsaved Projects")
        self.setMinimumWidth(520)
        self.setMinimumHeight(300)
        self.choice = self.ACTION_LATER
        self._entries = list(entries)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        header = QLabel(
            "Open//Structures found autosaved work from a previous session that did not close cleanly.\n"
            "Select the projects you want to recover:",
            self,
        )
        header.setWordWrap(True)
        root.addWidget(header)

        self.list_widget = QListWidget(self)
        for entry in self._entries:
            name = entry.get("project_name") or "Untitled"
            orig = entry.get("original_path") or "(Untitled)"
            ts = entry.get("saved_at", 0)
            when = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "Unknown time"
            item = QListWidgetItem(f"{name}  —  {orig}  (autosaved {when})")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self.list_widget.addItem(item)
        root.addWidget(self.list_widget, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_discard = QPushButton("Discard All", self)
        self.btn_discard.setObjectName("danger")
        self.btn_discard.clicked.connect(self._on_discard)
        btn_row.addWidget(self.btn_discard)

        btn_row.addStretch(1)

        self.btn_later = QPushButton("Later", self)
        self.btn_later.setObjectName("secondary")
        self.btn_later.clicked.connect(self._on_later)
        btn_row.addWidget(self.btn_later)

        self.btn_recover = QPushButton("Recover Selected", self)
        self.btn_recover.setObjectName("primary")
        self.btn_recover.clicked.connect(self._on_recover)
        btn_row.addWidget(self.btn_recover)

        root.addLayout(btn_row)

    def _on_recover(self):
        self.choice = self.ACTION_RECOVER
        self.accept()

    def _on_discard(self):
        self.choice = self.ACTION_DISCARD
        self.accept()

    def _on_later(self):
        self.choice = self.ACTION_LATER
        self.reject()

    def selected_entries(self) -> list[dict]:
        selected = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                selected.append(item.data(Qt.ItemDataRole.UserRole))
        return selected


class AutosaveManager:
    """Periodically autosaves dirty open tabs (active and parked) and handles crash recovery."""

    def __init__(
        self,
        window,
        autosave_dir: Path | str | None = None,
        interval_ms: int = DEFAULT_AUTOSAVE_INTERVAL_MS,
        pid: int | None = None,
    ):
        self.window = window
        self.autosave_dir = Path(autosave_dir) if autosave_dir is not None else default_autosave_dir()
        self.pid = int(pid if pid is not None else os.getpid())
        self._entries: dict[str, dict] = {}
        self._active = True

        self.timer = QTimer(window)
        self.timer.setInterval(max(1000, int(interval_ms)))
        self.timer.timeout.connect(self.autosave_dirty_documents)
        self.timer.start()

    @property
    def manifest_path(self) -> Path:
        return self.autosave_dir / f"session_{self.pid}.json"

    def _autosave_file_for(self, doc_id: str) -> Path:
        return self.autosave_dir / f"{doc_id}_{self.pid}.mf.autosave"

    def _is_window_busy(self) -> bool:
        window = self.window
        for name in ("worker", "_buckling_thread"):
            job = getattr(window, name, None)
            if job is not None and job.isRunning():
                return True
        solid_dlg = getattr(window, "_solid_analysis_dialog", None)
        if solid_dlg is not None:
            sworker = getattr(solid_dlg, "worker", None)
            if sworker is not None and sworker.isRunning():
                return True
        generator = getattr(window, "_tributary_generator", None)
        if generator is not None and getattr(generator, "is_busy", lambda: False)():
            return True
        if getattr(window, "_switching_document", False):
            return True
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return True
        if getattr(window, "draw_start_node", None) is not None:
            return True
        if getattr(window, "_current_area_nodes", None):
            return True
        return False

    def _write_manifest(self) -> None:
        if not self._entries:
            self.manifest_path.unlink(missing_ok=True)
            return
        payload = {
            "pid": self.pid,
            "updated_at": time.time(),
            "entries": self._entries,
        }
        _atomic_write_json(self.manifest_path, payload)

    def autosave_dirty_documents(self) -> list[str]:
        """Autosave every dirty open tab whose state changed since last autosave.

        Returns the list of doc_ids written in this pass.
        """
        if not self._active or self._is_window_busy():
            return []
        tab_mgr = getattr(self.window, "_tab_manager", None)
        if tab_mgr is None:
            return []

        saved_ids: list[str] = []
        manifest_dirty = False
        open_doc_ids = {doc.doc_id for doc in tab_mgr.documents}

        # Drop stale entries for documents that no longer exist.
        for stale_id in list(self._entries):
            if stale_id not in open_doc_ids:
                self._remove_entry(stale_id)
                manifest_dirty = True

        for doc in list(tab_mgr.documents):
            if not doc.is_dirty():
                if doc.doc_id in self._entries:
                    self._remove_entry(doc.doc_id)
                    manifest_dirty = True
                doc.last_autosaved_undo_index = None
                continue

            token = (doc.undo_stack.index(), bool(doc.force_dirty))
            if doc.last_autosaved_undo_index == token and doc.doc_id in self._entries:
                continue

            target = self._autosave_file_for(doc.doc_id)
            try:
                self.autosave_dir.mkdir(parents=True, exist_ok=True)
                atomic_save_model(doc.model, target)
            except Exception as exc:
                print(f"[Autosave] Skipped '{doc.base_title()}': {exc}")
                continue

            doc.last_autosaved_undo_index = token
            self._entries[doc.doc_id] = {
                "doc_id": doc.doc_id,
                "autosave_file": str(target),
                "project_name": doc.base_title(),
                "original_path": doc.file_path,
                "saved_at": time.time(),
            }
            saved_ids.append(doc.doc_id)
            manifest_dirty = True

        if manifest_dirty:
            try:
                self._write_manifest()
            except Exception as exc:
                print(f"[Autosave] Could not update session manifest: {exc}")
        return saved_ids

    def _remove_entry(self, doc_id: str) -> None:
        entry = self._entries.pop(doc_id, None)
        path = Path(entry["autosave_file"]) if entry and entry.get("autosave_file") else self._autosave_file_for(doc_id)
        path.unlink(missing_ok=True)

    def clear_document_autosave(self, doc_id: str) -> None:
        had = doc_id in self._entries
        self._remove_entry(doc_id)
        if had:
            try:
                self._write_manifest()
            except Exception:
                pass

    def shutdown_clean(self) -> None:
        """Stop timer and remove all autosave files & manifest for this session."""
        self._active = False
        try:
            self.timer.stop()
        except RuntimeError:
            pass
        for doc_id in list(self._entries):
            self._remove_entry(doc_id)
        self.manifest_path.unlink(missing_ok=True)

    # --------------------------------------------------------- crash recovery
    def find_recoverable_sessions(self) -> list[dict]:
        """Inspect autosave_dir for orphaned manifests belonging to dead PIDs."""
        if not self.autosave_dir.is_dir():
            return []
        recoverable: list[dict] = []
        for manifest in sorted(self.autosave_dir.glob("session_*.json")):
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except Exception:
                continue
            pid = data.get("pid")
            if pid == self.pid or is_pid_alive(pid):
                continue

            entries = data.get("entries") or {}
            valid_for_manifest: list[dict] = []
            for entry in entries.values():
                auto_path = Path(entry.get("autosave_file", ""))
                if not auto_path.is_file():
                    continue
                orig_path = entry.get("original_path")
                saved_at = float(entry.get("saved_at", 0.0))
                if orig_path and os.path.isfile(orig_path):
                    try:
                        if os.path.getmtime(orig_path) > saved_at + 1.0:
                            auto_path.unlink(missing_ok=True)
                            continue
                    except OSError:
                        pass
                item = dict(entry)
                item["_manifest"] = str(manifest)
                valid_for_manifest.append(item)

            if valid_for_manifest:
                recoverable.extend(valid_for_manifest)
            else:
                manifest.unlink(missing_ok=True)
        return recoverable

    def recover_entries(self, entries: list[dict]) -> list:
        """Load each selected autosave entry into a dirty tab and delete its autosave."""
        tab_mgr = getattr(self.window, "_tab_manager", None)
        if tab_mgr is None:
            return []
        recovered_docs = []
        touched_manifests: set[Path] = set()
        for entry in entries:
            auto_path = Path(entry["autosave_file"])
            if not auto_path.is_file():
                continue
            try:
                candidate = StructuralModel(entry.get("project_name") or "Recovered Project")
                candidate.load_from_file(str(auto_path))
                orig_path = entry.get("original_path")
                candidate.file_path = orig_path
                doc = tab_mgr.open_loaded_model(
                    candidate,
                    orig_path,
                    force_dirty=True,
                    allow_duplicate=True,
                )
                recovered_docs.append(doc)
                auto_path.unlink(missing_ok=True)
                if entry.get("_manifest"):
                    touched_manifests.add(Path(entry["_manifest"]))
            except Exception as exc:
                QMessageBox.warning(
                    self.window,
                    "Recovery Error",
                    f"Could not recover '{entry.get('project_name', 'Project')}':\n{exc}",
                )
        self._prune_empty_manifests(touched_manifests)
        return recovered_docs

    def discard_entries(self, entries: list[dict]) -> None:
        touched_manifests: set[Path] = set()
        for entry in entries:
            auto_path = Path(entry.get("autosave_file", ""))
            auto_path.unlink(missing_ok=True)
            if entry.get("_manifest"):
                touched_manifests.add(Path(entry["_manifest"]))
        self._prune_empty_manifests(touched_manifests)

    @staticmethod
    def _prune_empty_manifests(manifests: set[Path]) -> None:
        for manifest in manifests:
            if not manifest.is_file():
                continue
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                remaining = {
                    k: v
                    for k, v in (data.get("entries") or {}).items()
                    if Path(v.get("autosave_file", "")).is_file()
                }
                if remaining:
                    data["entries"] = remaining
                    _atomic_write_json(manifest, data)
                else:
                    manifest.unlink(missing_ok=True)
            except Exception:
                manifest.unlink(missing_ok=True)

    def prompt_and_recover(self) -> list:
        """Show recovery dialog if orphaned autosaves from dead sessions exist."""
        entries = self.find_recoverable_sessions()
        if not entries:
            return []
        dlg = AutosaveRecoveryDialog(entries, parent=self.window)
        dlg.exec()
        if dlg.choice == AutosaveRecoveryDialog.ACTION_RECOVER:
            selected = dlg.selected_entries()
            unselected = [e for e in entries if e not in selected]
            docs = self.recover_entries(selected)
            if unselected:
                self.discard_entries(unselected)
            if docs:
                self.window.status.showMessage(f"Recovered {len(docs)} unsaved project(s).")
            return docs
        if dlg.choice == AutosaveRecoveryDialog.ACTION_DISCARD:
            self.discard_entries(entries)
            self.window.status.showMessage("Discarded previous autosave files.")
        return []
