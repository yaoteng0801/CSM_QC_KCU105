from collections import deque

from PyQt5.QtCore import QObject, pyqtSignal, QTimer

class TaskWorker(QObject):
    finished = pyqtSignal(object, bool)   # (result, success=True/False)

    def __init__(self, func):
        super().__init__()
        self.func = func

    def run(self):
        try:
            result = self.func()
            
            # If task returns False → treat as failure
            if result is False:
                self.finished.emit(result, False)
            else:
                self.finished.emit(result, True)
        except Exception as e:
            print("Task aborted due to exception:", e)
            self.finished.emit(e, False)   # ⬅ signal failure

class SequentialManager(QObject):
    """Run widget-aware hardware tasks in order, with fail-fast cancellation."""

    finished = pyqtSignal()
    failed = pyqtSignal(str, object)
    task_started = pyqtSignal(str)
    task_finished = pyqtSignal(str, object)

    def __init__(self, work_queue, delay_ms=25):
        super().__init__()
        self.work_queue = deque(work_queue)
        self.results = {}
        self.delay_ms = max(0, int(delay_ms))
        self.current_task = None
        self.running = False
        self.cancelled = False
        self.succeeded = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._run_next)

    def main_run(self):
        """Start once; repeated calls while active are harmless."""
        if self.running or self.succeeded is not None:
            return False
        self.running = True
        self.cancelled = False
        self._schedule_next(0)
        return True

    start = main_run

    def cancel(self):
        """Cancel pending work; a synchronous task already running may finish."""
        if not self.running:
            return False
        self.cancelled = True
        self.work_queue.clear()
        self._timer.stop()
        if self.current_task is None:
            self._finish(False)
        return True

    def _schedule_next(self, delay_ms=None):
        if self.cancelled:
            self._finish(False)
        elif not self.work_queue:
            self._finish(True)
        else:
            self._timer.start(self.delay_ms if delay_ms is None else delay_ms)

    def _run_next(self):
        if self.cancelled:
            self._finish(False)
            return
        if not self.work_queue:
            self._finish(True)
            return

        name, func = self.work_queue.popleft()
        self.current_task = name
        self.task_started.emit(name)
        print(f"SequentialManager::'{name}' start")
        try:
            result = func()
            success = result is not False
        except Exception as error:
            print("Task aborted due to exception:", error)
            result, success = error, False

        self.results[name] = result
        self.current_task = None
        if not success:
            print(f"[FATAL] Task '{name}' failed. Stopping sequence.")
            self.work_queue.clear()
            self.failed.emit(name, result)
            self._finish(False)
            return

        self.task_finished.emit(name, result)
        print(f"Task '{name}' completed OK.")
        self._schedule_next()

    def _start_task(self, name, func):
        """Compatibility entry point used by older callers and tests."""
        self.work_queue.appendleft((name, func))
        if not self.running:
            self.main_run()

    def _handle_task_done(self, name, result, success):
        if not success:
            self.results[name] = result
            self.work_queue.clear()
            self.failed.emit(name, result)
            self._finish(False)
            return
        self.results[name] = result
        self.task_finished.emit(name, result)
        self._schedule_next()

    def _finish(self, succeeded):
        if not self.running:
            return
        self._timer.stop()
        self.running = False
        self.succeeded = bool(succeeded)
        print("=== Sequence completed successfully ===" if succeeded else "=== Sequence stopped ===")
        self.finished.emit()
