"""Preflight only. The separate updater still verifies its input from scratch."""
from PySide6.QtCore import QThread, Signal, Slot
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QPushButton, QVBoxLayout

from storage import StorageError
from update_package import inspect_update, classify_update, version_number


class _Check(QThread):
    progress = Signal(int)
    comparing = Signal()

    def __init__(self, source, current, root, parent):
        super().__init__(parent)
        self.source, self.current, self.root = source, current, root
        self.result = self.error = None
        self.percent = -1

    def advance(self, done, total):
        if self.isInterruptionRequested():
            raise InterruptedError()
        percent = 100 * done // max(1, total)
        if self.percent != percent:
            self.percent = percent
            self.progress.emit(percent)

    def run(self):
        try:
            info = inspect_update(self.source, progress=self.advance)
            if self.isInterruptionRequested():
                return
            if version_number(info.version) == version_number(self.current):
                self.comparing.emit()
            self.result = info, classify_update(info, self.current, self.root,
                                                cancelled=self.isInterruptionRequested)
        except (StorageError, OSError, ValueError) as exc:
            self.error = str(exc)
        except Exception:
            self.error = '更新ZIPの確認に失敗しました。正式なWindows版ZIPを選択してください。'


class UpdateCheckDialog(QDialog):
    def __init__(self, source, current, root, parent=None):
        super().__init__(parent)
        self.setWindowTitle('PSLogのバージョンアップ')
        self.setMinimumWidth(370)
        layout = QVBoxLayout(self)
        self.label = QLabel('更新ZIPの内容を確認しています…')
        self.bar = QProgressBar()
        self.bar.setValue(0)
        self.cancel = QPushButton('キャンセル')
        self.cancel.clicked.connect(self.reject)
        for widget in (self.label, self.bar, self.cancel):
            layout.addWidget(widget)
        self.cancelled = False
        self.worker = _Check(source, current, root, self)
        self.worker.progress.connect(self.bar.setValue)
        self.worker.comparing.connect(self._comparing)
        self.worker.finished.connect(self.accept)

    @Slot()
    def _comparing(self):
        if not self.cancelled:
            self.label.setText('同じバージョンのため、現在のファイルと比較しています…')
            self.bar.setRange(0, 0)

    def reject(self):
        # Keep the dialog alive until the worker exits, including on Esc/X.
        self.cancelled = True
        self.cancel.setEnabled(False)
        self.label.setText('確認を中止しています…')
        self.worker.requestInterruption()

    def check(self):
        self.worker.start()
        try:
            self.exec()
            if self.cancelled or self.result() != QDialog.Accepted:
                return None
            if self.worker.error is not None:
                raise StorageError(self.worker.error)
            return self.worker.result
        finally:
            self.worker.requestInterruption()
            self.worker.wait()
            self.deleteLater()
