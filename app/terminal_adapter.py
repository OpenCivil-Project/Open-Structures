"""Connect adapter transactions to the desktop's existing Undo stack.

Only the terminal uses this controller; manual modeling commands and dialogs
keep their current execution paths.
"""

from PyQt6.QtGui import QUndoCommand

from core.api.transactions import ModelState, clone_model, invalidate_results


READ_COMMANDS = frozenset(("inspect", "get", "view", "help", "list", "clear", "exit"))


class TerminalAdapterController:
    def __init__(self, window):
        self.window = window

    def _busy(self):
        window = self.window
        for name in ("worker", "_buckling_thread"):
            job = getattr(window, name, None)
            if job is not None and job.isRunning():
                return True
        # Match the existing project-switch guard for every active analysis.
        # This adds no solid modeling/solver capability to the adapter.
        analysis_dialog = getattr(window, "_solid_analysis_dialog", None)
        job = getattr(analysis_dialog, "worker", None)
        if job is not None and job.isRunning():
            return True
        if getattr(window, "_pending_analysis_args", None) is not None:
            return True
        generator = getattr(window, "_tributary_generator", None)
        return generator is not None and generator.is_busy()

    def preflight(self, action):
        """Reject edits before either adapter or legacy short commands run."""
        if action in READ_COMMANDS:
            return
        if self._busy():
            raise RuntimeError("Finish or stop the analysis/load calculation before using this command")
        if action not in ("open", "project", "save", "solve", "unlock"):
            if self.window.model is None:
                raise RuntimeError("No active model")
            if getattr(self.window, "is_locked", False):
                raise RuntimeError("Model is locked. Unlock it before editing")

    def run(self, edit, label="Terminal edit"):
        self.preflight("edit")
        model = self.window.model
        before = ModelState.capture(model)
        candidate, origins = clone_model(model)
        result = edit(candidate)
        after = ModelState.capture(candidate, origins)
        self.preflight("edit")
        if self.window.model is not model:
            raise RuntimeError("The active model changed before the edit was applied")
        command = _TerminalEdit(self, model, before, after, label)
        self.window.undo_stack.push(command)
        if command.error:
            raise RuntimeError(command.error)
        return result

    def undo(self):
        self.preflight("undo")
        self.window._perform_undo()

    def redo(self):
        self.preflight("redo")
        self.window._perform_redo()


class _TerminalEdit(QUndoCommand):
    def __init__(self, controller, model, before, after, label):
        super().__init__(label)
        self.controller = controller
        self.model = model
        self.before = before
        self.after = after
        self.error = None

    def _apply(self, state, rollback):
        # Qt calls these methods from C++; do not let a Python exception escape.
        if self.controller.window.model is not self.model:
            self.error = "This terminal edit belongs to a previous model session"
            self.setObsolete(True)
            return
        try:
            state.apply(self.model)
        except Exception as error:
            rollback.apply(self.model)
            self.error = f"Terminal edit could not be applied: {error}"
            self.setObsolete(True)
            return
        invalidate_results(self.model)
        window = self.controller.window
        window._loads_only_refresh = False
        window._supports_only_refresh = False
        callback = getattr(window, "_on_cli_inputs_changed", None)
        if callback is not None:
            try:
                callback()
            except Exception as error:
                # Input replay succeeded; report an independent display problem.
                print(f"Terminal edit applied; display refresh failed: {error}")

    def redo(self):
        self._apply(self.after, self.before)

    def undo(self):
        self._apply(self.before, self.after)
