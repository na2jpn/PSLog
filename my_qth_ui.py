from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QInputDialog, QLabel,
                               QMessageBox, QTableView, QVBoxLayout)
from logbook_sources import amateur_log_files, file_identity
from search_ui import ResultModel, button
from storage import StorageError, VERSION
from window_geometry import SafeDialog
from my_qth import apply_selected, collect


class MyQthDialog(SafeDialog):
    def __init__(self, repo, own, default, parent=None):
        super().__init__(parent)
        self.repo, self.default, self.preferred = repo, default, own
        self.saved = False
        self.setWindowTitle(f'PSLog Ver{VERSION} — MY QTH 補完')
        self.resize(1100, 620)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('同じ運用地の交信をチェックし、「次へ」でMY QTHを指定してください。GLは先頭に残します。'))
        bar = QHBoxLayout()
        layout.addLayout(bar)
        bar.addWidget(QLabel('対象自局（移動を区別）'))
        self.station = QComboBox()
        self.station.addItems(sorted({file_identity(p)[1] for p in amateur_log_files(repo)}))
        self.station.setCurrentText(own)
        bar.addWidget(self.station)
        bar.addWidget(button('再抽出', self.refresh))
        bar.addStretch()
        self.model = ResultModel(self)
        for label, on in [('全選択', True), ('全解除', False)]:
            bar.addWidget(button(label, lambda checked=False, flag=on: self.model.set_all(flag)))
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.setColumnHidden(7, True)
        self.table.horizontalHeader().moveSection(8, 3)
        for i, width in enumerate([50,105,85,110,65,70,180,140,145,255]):
            self.table.setColumnWidth(i, width)
        layout.addWidget(self.table)
        foot = QHBoxLayout()
        layout.addLayout(foot)
        self.count = QLabel()
        self.count.setStyleSheet('font-weight:bold;color:#1757a5')
        foot.addWidget(self.count, 1)
        self.next_button = button('次へ…', self.proceed)
        foot.addWidget(self.next_button)
        foot.addWidget(button('閉じる', self.reject))
        self.model.dataChanged.connect(self.update_count)
        self.station.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def update_count(self):
        n = len(self.model.checked)
        self.count.setText(f'補完対象 {len(self.model.hits):,}件　選択 {n:,}件')
        self.next_button.setEnabled(n > 0)

    def refresh(self):
        self.model.reset([])
        self.update_count()
        try:
            self.model.reset(collect(self.repo, self.station.currentText()))
            self.model.set_all(False)
        except (ValueError, OSError, StorageError) as exc:
            self.count.setText('抽出できません。' + str(exc))

    def proceed(self):
        rows = self.model.checked_hits()
        if not rows:
            return
        own = self.station.currentText()
        place, ok = QInputDialog.getText(self, 'MY QTH 補完', f'{own}　選択した{len(rows):,}件に適用するMY QTH',
                                         text=self.default if own == self.preferred else '')
        if not ok:
            return
        try:
            n, files = apply_selected(self.repo, rows, place)
        except (ValueError, OSError, StorageError) as exc:
            QMessageBox.warning(self, 'MY QTH 補完', str(exc))
            return
        self.saved = True
        self.refresh()
        self.count.setText(f'{files}ファイル・{n:,}件を補完しました。　' + self.count.text())
