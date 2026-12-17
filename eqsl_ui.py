"""eQSL incoming-card retrieval, guarded review and selected replies and local application."""
from datetime import datetime, timedelta
from dataclasses import replace
from pathlib import Path
import math
import time
import uuid
import json

from PySide6.QtCore import QThread, Signal, Slot, Qt, QTimer, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QPixmap
from PySide6.QtWidgets import (QVBoxLayout, QHBoxLayout, QFormLayout, QGridLayout,
    QCheckBox, QComboBox, QLineEdit, QLabel, QWidget, QTableWidget, QTableWidgetItem,
    QAbstractItemView, QHeaderView, QFileDialog, QMessageBox, QTabWidget)

from window_geometry import SafeDialog
from window_tint import apply_window_tint
from search_ui import button
from logbook_sources import amateur_log_files, file_identity
from storage import StorageError, VERSION
from model import validate_station
from eqsl_client import download
import eqsl_credentials as credentials
from eqsl_actions import (archive_label, archive_worklist, describe, guard_path, identity,
                          preview_replies, reply_block, release_unknown, uncertain_report, save_reply_adif)
from eqsl_display import MAX_CARDS
from eqsl_results import ActionWorker, result_window
from eqsl_receipts import valid_rst, fallback_call
from eqsl_receipts import prepare, limits, no_log_report
from qsl_batch import decisions, set_selected, commit, BatchFailure, report_paths
from qsl_marks import change


class DownloadWorker(QThread):
    received = Signal(object)
    failed = Signal(str)

    def __init__(self, values, parent=None, *, inbox_only=False):
        super().__init__(parent)
        self.values = values
        self.inbox_only = inbox_only

    def run(self):
        try:
            data = download(*self.values, cancelled=self.isInterruptionRequested, inbox_only=self.inbox_only)
            if not self.isInterruptionRequested():
                self.received.emit(data)
        except (StorageError, OSError, ValueError) as ex:
            self.failed.emit(str(ex))
        except Exception:
            self.failed.emit('eQSL受信データの取得中に予期しない問題が発生しました。受信ADIFを保存して読み込む方法も使用できます。')
        finally:
            self.values = ()


class EQSLDialog(SafeDialog):
    logs_changed = Signal()
    archive_hint = Signal(str)
    archive_ready = Signal(bool)

    def __init__(self, repo, own='', parent=None):
        super().__init__(parent)
        self.repo = repo
        self.plan = None
        self.worker = None
        self.move_dialog = None
        self.deadline = 0
        self.close_pending = False
        self.row_map = []
        self.blocked = set()
        self.setWindowTitle(f'PSLog Ver{VERSION} — eQSL.cc受領確認')
        self.resize(1210, 740)
        apply_window_tint(self, 'edit')
        box = QVBoxLayout(self)
        note = QLabel('「反映」は送信済みの交信を eQSL.R にします。「返信」は元ログの送信RSTで送信し、成功した交信を eQSL.R にします。\n'
                      '自局（/1等を区別）・相手・バンド・モードで照合します。時刻差6～10分や複数候補は交信を確認して選んでください。')
        note.setWordWrap(True)
        box.addWidget(note)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        box.addLayout(form)
        calls = {file_identity(path)[1] for path in amateur_log_files(repo)}
        if own:
            calls.add(own.upper())
        self.own = QComboBox()
        self.own.setEditable(True)
        self.own.addItems(sorted(calls))
        self.own.setCurrentText(own.upper())
        form.addRow('自局（eQSLアカウント）', self.own)
        self.include_base=QCheckBox('移動表記を除いた自局コールサインのログとも照合する')
        self.include_base.setToolTip('例：JH1HST/1 宛のカードを JH1HST のログとも照合。移動表記の違う候補は手動で選択します。')
        form.addRow('照合対象',self.include_base)
        self.include_base.setEnabled(bool(fallback_call(self.own.currentText())))
        account = QWidget()
        account_layout = QGridLayout(account)
        account_layout.setContentsMargins(0, 0, 0, 0)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText('eQSL.ccのパスワード')
        self.password.setClearButtonEnabled(True)
        self.remember = QCheckBox('保存')
        self.remember.setChecked(credentials.AVAILABLE)
        self.remember.setVisible(credentials.AVAILABLE)
        self.password.textEdited.connect(lambda: self.remember.setText('保存'))
        self.remember.setToolTip('取得成功時にWindows資格情報マネージャーに保存します。チェックを外すと保存済みのパスワードを削除できます。')
        self.saved_key = None
        self.nickname = QLineEdit()
        self.nickname.setPlaceholderText('複数QTHがある場合は指定')
        account_layout.addWidget(QLabel('パスワード'), 0, 0)
        account_layout.addWidget(self.password, 0, 1)
        account_layout.addWidget(self.remember, 0, 2)
        account_layout.addWidget(QLabel('QTH Nickname'), 0, 3)
        account_layout.addWidget(self.nickname, 0, 4)
        account_layout.setColumnStretch(1, 1)
        account_layout.setColumnStretch(4, 1)
        form.addRow('オンライン取得', account)
        dates = QWidget()
        dates_layout = QHBoxLayout(dates)
        dates_layout.setContentsMargins(0, 0, 0, 0)
        self.start = QLineEdit()
        self.end = QLineEdit()
        for field in (self.start, self.end):
            field.setPlaceholderText('YYYYMMDD／空欄は制限なし')
            field.setMaxLength(8)
        dates_layout.addWidget(self.start)
        dates_layout.addWidget(QLabel('～'))
        dates_layout.addWidget(self.end)
        self.inbox_only = QCheckBox('未読のみ（InBox）')
        self.inbox_only.setChecked(True)
        self.inbox_only.setToolTip('オンライン取得時のみ。OFFでArchiveも取得します。返信の有無は問いません。')
        dates_layout.addWidget(self.inbox_only)
        self.fetch_button = button('eQSL.ccから取得', self.fetch)
        dates_layout.addWidget(self.fetch_button)
        form.addRow('QSO期間（UTC・両端含む）', dates)
        source = QWidget()
        source_layout = QHBoxLayout(source)
        source_layout.setContentsMargins(0, 0, 0, 0)
        self.source = QLineEdit()
        self.source.setPlaceholderText('eQSL.cc DownloadInBoxの受信ADIF（.adi / .adif / .txt）')
        self.browse_button = button('ADIFを選択', self.browse)
        self.read_button = button('読み込み・照合', self.preview)
        source_layout.addWidget(self.source, 1)
        source_layout.addWidget(self.browse_button)
        source_layout.addWidget(self.read_button)
        form.addRow('保存済み受信ADIF', source)
        help_text = QLabel('eQSL.R 反映済みの交信は、重複分も「既読」に自動チェックします。対象を確認し「選択をArchiveへ」で移動します。チェックだけでは移動しません。')
        help_text.setWordWrap(True)
        box.addWidget(help_text)
        controls = QHBoxLayout()
        self.summary = QLabel('未照合')
        self.summary.setWordWrap(True)
        controls.addWidget(self.summary, 1)
        self.inbox_button = button('InBoxを開く', self.open_inbox)
        self.outbox_button=button('OutBox照合',self.outbox)
        self.outbox_button.setToolTip('送信結果未確認の行を選ぶと、その交信日の送信履歴を確認できます。再送はしません。')
        controls.addWidget(self.outbox_button)
        controls.addWidget(self.inbox_button)
        self.select_button = button('処理済みを選択', self.select_unique)
        self.clear_button = button('選択解除', self.clear_selection)
        controls.addWidget(self.select_button)
        controls.addWidget(self.clear_button)
        box.addLayout(controls)
        self.table = QTableWidget(0, 13)
        headers = ['反映', '照合・受領状態', '既読', '返信', '相手コール', '送信RST',
                   '交信日時 UTC', 'BAND / MODE', 'ログ日時 JST', 'AG', '元ログ', '元ログのRMKS', '理由']
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setWordWrap(False)
        for col, width in enumerate((46,138,46,46,100,72,142,105,142,38,172,250,430)):
            self.table.setColumnWidth(col, max(width,self.table.fontMetrics().horizontalAdvance(headers[col])+14))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().moveSection(11,8)
        self.table.itemChanged.connect(self.item_changed)
        box.addWidget(self.table, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.addWidget(self.status)
        self.archive_note = QLabel()
        self.archive_note.setWordWrap(True)
        box.addWidget(self.archive_note)
        self.archive_deadlines = {}
        self.archive_timer = QTimer(self)
        self.archive_timer.setInterval(1000)
        self.archive_timer.timeout.connect(self.refresh_archive)
        actions = QHBoxLayout()
        self.report_button = button('ノーログCSV保存', self.save_no_log)
        actions.addWidget(self.report_button)
        self.move_button = button('選択をArchiveへ', self.move_archive)
        self.archive_button = button('カード表示', self.archive)
        self.archive_button.setToolTip('選択した1～5枚を順に表示して、Archiveへの移動を確認します。')
        self.verify_button = button('Archive照合',lambda:self._start('archive'))
        self.verify_button.setToolTip('選択したカードがArchiveにあるかだけを確認します。移動はしません。')
        self.pictures=[]
        self.reply_button = button('チェックした交信に返信', self.reply)
        self.stop_button = button('中止', self.stop_action)
        actions.addWidget(self.move_button)
        actions.addWidget(self.archive_button)
        actions.addWidget(self.verify_button)
        actions.addStretch()
        actions.addWidget(self.stop_button)
        actions.addWidget(self.reply_button)
        self.apply_button = button('選択をログに反映', self.apply_receipts)
        actions.addWidget(self.apply_button)
        actions.addWidget(button('閉じる', self.reject))
        box.addLayout(actions)
        for field in (self.source, self.start, self.end):
            field.textChanged.connect(self.invalidate)
        self.include_base.toggled.connect(self.invalidate)
        self.own.currentTextChanged.connect(self._station_changed)
        self.own.currentTextChanged.connect(self.invalidate)
        self.own.currentTextChanged.connect(self._restore_password)
        self.nickname.textChanged.connect(self.invalidate)
        self.nickname.textChanged.connect(lambda: self._restore_password(keep_typed=True))
        self.remember.clicked.connect(self._remember_clicked)
        self.inbox_only.toggled.connect(self.invalidate)
        self.finished.connect(self._shutdown)
        self.stop_button.hide()
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh_fetch)
        self.render()
        self._restore_password()

    def _password_key(self):
        return credentials.target(self.own.currentText(), self.nickname.text())

    def _restore_password(self, *, keep_typed=False):
        # Allow typing the password before the nickname, but never carry a
        # previously auto-filled password to another QTH or station.
        typed = keep_typed and self.password.isModified()
        if not typed:
            self.password.setText('')
        self.saved_key = None
        self.remember.setText('保存')
        if not credentials.AVAILABLE:
            return
        try:
            name = self._password_key()
        except ValueError:
            return
        try:
            value = credentials.read(name)
        except (OSError, ValueError):
            self.show_status('保存したパスワードを読み込めません。手入力してください。', True)
            return
        if value:
            self.saved_key = name
            self.remember.setChecked(True)
            if not typed:
                self.remember.setText('保存済み')
                self.password.setText(value)

    def _remember_clicked(self, checked):
        if checked or not self.saved_key:
            return
        if QMessageBox.question(self, 'パスワードの削除',
                'この自局・QTHの保存済みパスワードを削除しますか？',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            self.remember.setChecked(True)
            return
        try:
            credentials.delete(self.saved_key)
        except OSError:
            self.remember.setChecked(True)
            self.show_status('保存済みのパスワードを削除できませんでした。', True)
            return
        self.saved_key = None
        self.remember.setText('保存')
        self.password.setText('')
        self.show_status('保存済みのパスワードを削除しました。')

    def _save_password(self):
        if not credentials.AVAILABLE or not self.remember.isChecked() or not self.password.text():
            return
        try:
            name = self._password_key()
            credentials.save(name, self.own.currentText(), self.password.text())
            self.saved_key = name
            self.password.setModified(False)
            self.remember.setText('保存済み')
        except (OSError, ValueError):
            self.show_status(self.status.text()+' パスワードをWindowsに保存できませんでした。', True)

    def _shutdown(self):
        self.timer.stop()
        self.archive_timer.stop()
        self.password.clear()
        self.archive_deadlines.clear()
        self.pictures.clear()
        self.row_map.clear()
        self.plan = None

    def busy(self):
        return self.worker is not None

    def open_inbox(self):
        if not QDesktopServices.openUrl(QUrl('https://www.eqsl.cc/qslcard/InBox.cfm')):
            self.show_status('ブラウザーで https://www.eqsl.cc/qslcard/InBox.cfm を開いてください。', True)

    def show_status(self, text, error=False):
        self.status.setStyleSheet('color:#b00000' if error else 'color:#16713a')
        self.status.setText(text)

    def _station_changed(self, own):
        self.include_base.setChecked(False)
        self.include_base.setEnabled(bool(fallback_call(own)))

    def invalidate(self):
        self.plan = None
        self.status.clear()
        self.render()

    def refresh_fetch(self):
        remaining = max(0, math.ceil(self.deadline-time.monotonic()))
        self.fetch_button.setText('通信中…' if self.busy() else f'再取得まで {remaining}秒' if remaining else 'eQSL.ccから取得')
        self.fetch_button.setEnabled(not self.busy() and not remaining)
        if not remaining and not self.busy():
            self.timer.stop()

    def set_busy(self, value):
        for widget in (self.own, self.password, self.remember, self.nickname, self.inbox_only, self.start, self.end,
                       self.source, self.browse_button, self.read_button):
            widget.setEnabled(not value)
        self.include_base.setEnabled(not value and bool(fallback_call(self.own.currentText())))
        self.inbox_button.setEnabled(not value)
        self.table.setEnabled(not value)
        self.stop_button.setVisible(value)
        self.refresh_fetch()
        self.render()

    def fetch(self):
        if self.busy() or time.monotonic() < self.deadline:
            return
        try:
            own = validate_station(self.own.currentText(), '')
            limits(self.start.text(), self.end.text())
            if not self.password.text():
                raise StorageError('eQSL.ccのパスワードを入力してください。')
        except (StorageError, ValueError) as ex:
            self.show_status(str(ex), True)
            return
        self.invalidate()
        self.source.clear()
        values = (own, self.password.text(), self.nickname.text(), self.start.text(), self.end.text())
        self.worker = DownloadWorker(values, self, inbox_only=self.inbox_only.isChecked())
        self.worker.received.connect(self.downloaded)
        self.worker.failed.connect(self.download_failed)
        self.worker.finished.connect(self.download_finished)
        self.set_busy(True)
        self.show_status(f'eQSL.ccから取得中：{self.scope_text()}…')
        self.worker.start()

    def scope_text(self):
        return 'InBoxのみ' if self.inbox_only.isChecked() else 'InBox＋Archive'

    @Slot(str)
    def download_failed(self, text):
        if not self.close_pending:
            self.show_status(text, True)

    @Slot(object)
    def downloaded(self, data):
        if self.close_pending:
            return
        try:
            folder = self.repo.root/'reports'
            folder.mkdir(parents=True, exist_ok=True)
            name = f'eqsl_inbox_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}.adi'
            path = folder/name
            with path.open('xb') as handle:
                handle.write(data)
            self.source.setText(str(path))
            self.preview()
            if self.plan and not self.blocked:
                self.show_status(f'取得成功（{self.scope_text()}）：{len(self.plan.entries)}件を照合しました。ADIF: {path}')
        except (StorageError, OSError, ValueError) as ex:
            self.show_status(str(ex), True)
        self._save_password()

    @Slot()
    def download_finished(self):
        worker = self.worker
        self.worker = None
        worker.deleteLater()
        if self.close_pending:
            super().reject()
            return
        self.deadline = time.monotonic()+60
        self.timer.start()
        self.set_busy(False)

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(self, 'eQSL.ccの受信ADIFを選択', '',
                                             '受信ADIF (*.adi *.adif *.txt)')
        if path:
            self.source.setText(path)
            self.preview()

    def preview(self):
        self._read_plan()
        self.render()

    def _read_plan(self):
        self.plan = None
        try:
            self.plan = prepare(self.repo, self.source.text(), self.own.currentText(),
                                self.start.text(), self.end.text(), include_base=self.include_base.isChecked())
            self.blocked = {identity(h) for e in self.plan.entries for h in e.candidates
                            if e.needs_reply(h) and guard_path(self.repo.root/'reports',h).exists()}
            if self.blocked:
                self.show_status(f'送信結果未確認 {len(self.blocked)}件。該当行を選び「OutBox照合」で送信済みか確認してください。',True)
            else:
                self.show_status(f'照合完了：{len(self.plan.entries)}件。反映・既読のチェックを確認してください。')
        except (StorageError, OSError, ValueError) as ex:
            self.show_status(str(ex), True)

    def render(self):
        v=self.table.verticalScrollBar().value()
        h=self.table.horizontalScrollBar().value()
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.row_map = []
        entries=self.plan.entries if self.plan else []
        if self.plan and self.plan.base:
            self.table.setColumnWidth(1,max(self.table.columnWidth(1),self.table.fontMetrics().horizontalAdvance('移動表記違い・時刻差・要確認')+20))
        planned = decisions(self.plan) if self.plan else []
        by_entry = {row['entry'].number: row for row in planned}
        pending = sum(row['state'] == '更新予定' for row in planned)
        missing = sum(entry.no_log for entry in entries)
        ambiguous = sum(len(e.candidates)>1 and not e.selected and not e.reply_hit for e in entries)
        ready={identity(hit) for e in entries for hit in e.candidates if e.can_apply(hit)}
        queued={identity(e.reply_hit):e.number for e in entries if e.reply_hit}
        queued_cards={e.card_key:e.number for e in entries if e.reply_hit}
        replies=0

        def checkbox(column,on,tip):
            item=QTableWidgetItem()
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if on else Qt.Unchecked)
            item.setToolTip(tip)
            self.table.setItem(row_index,column,item)

        for entry in entries:
            replies += bool(entry.candidates and not entry.selected and
                            all(not entry.can_apply(hit) for hit in entry.candidates))
            for hit in entry.candidates or [None]:
                row_index = self.table.rowCount()
                self.table.insertRow(row_index)
                self.row_map.append((entry, hit))
                selected = bool(hit and hit in entry.selected)
                sending = bool(hit and entry.reply_hit is hit)
                decision=by_entry[entry.number]
                state=decision['state']
                reason=decision['reason']
                if hit:
                    key=identity(hit)
                    needs=not entry.can_apply(hit)
                    if not selected:
                        reason=entry.reason
                        state='要返信' if needs else '候補・未選択'
                        if abs(entry.minutes(hit))>5:
                            state='時刻差・'+('要返信' if needs else '要確認')
                        if len(entry.candidates)>1:
                            state='複数・'+('要返信' if needs else '未選択')
                    if not selected and entry.outbox_confirmed==(hit.path,hit.line):
                        state='OutBox確認済'
                        reason='送信済みです。「反映」にチェックしてください。'
                    if needs:
                        block=reply_block(entry,hit)
                        if block:
                            state=block
                        elif key in self.blocked or key in ready:
                            state='送信結果未確認' if key in self.blocked else '送信済み候補'
                            reason='OutBoxを確認し、送信済みなら「反映」を選びます。'
                        elif (key in queued and not sending) or queued_cards.get(entry.card_key,entry.number)!=entry.number:
                            state='同一交信・選択済'
                        else:
                            checkbox(3,sending,'この交信に返信し、成功したときだけ eQSL.R を反映します。')
                            if sending:
                                state='返信予定'
                    if not sending and (not needs or valid_rst(hit.qso.sent)) and key not in queued:
                        checkbox(0,selected,'送信済みの交信をログに反映します。送信は行いません。')
                    reason=f'時刻差 {entry.minutes(hit):+d}分。'+reason
                    if hit.own!=self.plan.own:
                        state='移動表記違い・'+state
                        reason=f'受信 {self.plan.own} ／ 元ログ・返信元 {hit.own}。'+reason
                if not self.table.item(row_index,0):
                    item=QTableWidgetItem()
                    item.setFlags(Qt.NoItemFlags)
                    self.table.setItem(row_index,0,item)
                if entry.archive_verified:
                    self.table.setItem(row_index,2,QTableWidgetItem('済'))
                    if entry.no_log:
                        state='Archive確認済'
                elif entry.stamp:
                    checkbox(2,entry.archive_selected,'Archiveへ移す対象。チェックだけでは移動しません。')
                utc=(entry.stamp-timedelta(hours=9)).strftime('%Y-%m-%d %H:%M') if entry.stamp else '—'
                values=[state,entry.call,hit.qso.sent if hit else '',utc,entry.band+' / '+entry.mode,
                        hit.qso.date+' '+hit.qso.time if hit else '',entry.ag or '—',
                        f'{hit.path.name} : {hit.line}行' if hit else '',hit.qso.remarks if hit else '',reason]
                for column,text in zip((1,4,5,6,7,8,9,10,11,12),values):
                    item=QTableWidgetItem(text)
                    item.setToolTip(text+'\n'+reason+('\nRMKS: '+hit.qso.remarks if hit else ''))
                    if column==1:
                        good=state in ('更新予定','既受領スキップ','Archive確認済','返信予定','OutBox確認済') or bool(decision['duplicate_of'] and decision['received'] and selected)
                        item.setForeground(QBrush(QColor('#16713a' if good else '#b00000')))
                    self.table.setItem(row_index,column,item)
        self.table.blockSignals(False)
        self.table.verticalScrollBar().setValue(v)
        self.table.horizontalScrollBar().setValue(h)
        self.summary.setText(f'受信 {len(entries)} ／ 更新予定 {pending} ／ 要返信 {replies}（選択 {len(queued)}）／ 複数 {ambiguous} ／ ノーログ {missing}' if self.plan else '未照合')
        available=bool(self.plan and not self.plan.consumed and not self.busy())
        self.report_button.setEnabled(bool(missing) and available)
        self.apply_button.setEnabled(bool(pending) and available)
        self.reply_button.setEnabled(bool(queued) and available)
        archive_count=len(archive_worklist(self.plan)) if self.plan else 0
        self.move_button.setText(f'選択をArchiveへ（{archive_count}件）' if archive_count else '選択をArchiveへ')
        self.archive_button.setEnabled(available and bool(archive_count))
        self.refresh_archive()
        self.outbox_button.setEnabled(available and any(h and identity(h) in self.blocked and e.needs_reply(h)
                                                       for e,h in self.row_map))
        self.select_button.setEnabled(available)
        self.clear_button.setEnabled(available)

    def save_no_log(self):
        if self.plan and not self.busy():
            try:
                path = no_log_report(self.plan, self.repo.root/'reports')
                self.show_status(f'ノーログCSVを保存しました。ログ変更なし。{path}')
            except (StorageError, OSError) as ex:
                self.show_status(str(ex), True)

    def item_changed(self, item):
        if item.column() not in (0,2,3) or not self.plan or self.busy():
            return
        entry,hit=self.row_map[item.row()]
        on=item.checkState()==Qt.Checked
        if on and item.column() in (0,3) and hit and hit.own!=self.plan.own:
            question=(f'移動表記違い：受信 {self.plan.own} ／ 元ログ {hit.own}\n'
                      f'{describe(entry,hit)}\n時刻差 {entry.minutes(hit):+d}分\n'
                      f'この交信を選びますか？ 返信する場合は {hit.own} から送ります。')
            if QMessageBox.question(self,'元ログの自局を確認',question,
                                    QMessageBox.Yes | QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
                self.render()
                return
        if item.column()==2:
            entry.archive_selected=on and not entry.archive_verified
            entry.archive_manual=True
        elif hit and item.column()==3:
            if on and (entry.can_apply(hit) or reply_block(entry,hit) or identity(hit) in self.blocked):
                self.render()
                return
            entry.reply_hit=hit if on else None
            if on:
                entry.pick=None
                entry.selected=[]
                entry.reply_confirmed=None
        elif hit:
            if on and entry.needs_reply(hit):
                if not valid_rst(hit.qso.sent):
                    self.render()
                    return
                question=(describe(entry,hit)+'\n\nこの交信の返信をeQSL.ccで済ませましたか？\n'
                          '「はい」で反映対象にします。ここからは送信しません。')
                if QMessageBox.question(self,'返信済みの確認',question,
                                        QMessageBox.Yes | QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
                    self.render()
                    return
                entry.reply_confirmed=(hit.path,hit.line)
            else:
                entry.reply_confirmed=None
            entry.pick=None
            if on:
                entry.reply_hit=None
                entry.selected=[]
            set_selected(entry,hit,on)
        entry.suggest_archive()
        self.render()

    def select_unique(self):
        if self.plan:
            for entry in self.plan.entries:
                if entry.auto_selectable():
                    set_selected(entry, entry.candidates[0], True)
                    entry.suggest_archive()
            self.render()

    def clear_selection(self):
        if self.plan:
            for entry in self.plan.entries:
                entry.selected=[]
                entry.pick=None
                entry.reply_confirmed=None
                entry.reply_hit=None
                entry.archive_selected=False
                entry.archive_manual=False
            self.render()

    def stop_action(self):
        if self.worker:
            self.worker.requestInterruption()
            self.show_status('中止中です。通信中の交信は応答を確認してから終了します。')

    def _sender_fields(self,dialog,account):
        form=QFormLayout()
        nick=QLineEdit();nick.setPlaceholderText('複数QTHの場合は指定')
        pw=QLineEdit();pw.setEchoMode(QLineEdit.Password)
        def load():
            pw.clear()
            if credentials.AVAILABLE:
                try:pw.setText(credentials.read(credentials.target(account,nick.text())) or '')
                except (OSError,ValueError):pass
        nick.textChanged.connect(load);load()
        form.addRow(account+' のQTH Nickname',nick)
        form.addRow(account+' のパスワード',pw)
        dialog.layout().insertLayout(1,form)
        return nick,pw

    def _start(self,operation,hit=None,*,sender=None):
        if self.busy() or not self.plan or self.plan.consumed:
            return
        account,nickname,password=sender or (self.plan.own,self.nickname.text(),self.password.text())
        if not password:
            self.show_status(account+' のパスワードを入力してください。',True)
            return
        self.worker=ActionWorker(operation,self.repo,self.plan,password,nickname,self)
        self.worker.account=account
        self.worker.hit=hit
        self.pictures=[]
        self.worker.picture.connect(self._picture)
        self.worker.progress.connect(self._progress)
        self.worker.finished.connect(self._action_finished)
        self.set_busy(True)
        self.show_status({'reply':'返信を準備中…','display':'受信カードを確認中…','outbox':'OutBoxを照合中…','archive':'Archiveを照合中…','move':'移動結果をArchiveで照合中…'}[operation])
        self.worker.start()

    @Slot(int,int,str)
    def _progress(self,index,total,call):
        if self.worker and self.worker.operation=='display':
            self.show_status(f'カード取得中 {index}/{total}　{call}（13秒以上の間隔で取得します）')
        else:
            self.show_status(f'返信中 {index}/{total}　{call}')

    @Slot(str,object)
    def _picture(self,label,image):
        self.pictures.append((label,image))

    def reply(self):
        if self.busy() or not self.plan:
            return
        try:
            jobs=preview_replies(self.plan,'')
        except (StorageError,ValueError) as exc:
            self.show_status(str(exc),True)
            return
        sender=jobs[0][1].own
        cross=sender!=self.plan.own
        heading=(f'受信：{self.plan.own}　返信元：{sender}（元ログ）' if cross else
                 f'自局：{sender}　QTH：{self.nickname.text().strip() or "交信日で判定"}')
        summary=(heading+'\n'
                 f'次の{len(jobs)}交信をeQSL.ccに送信し、成功した行だけ eQSL.R を反映します。')
        dialog,actions=result_window(self,'返信内容の確認',summary,
            text='\n'.join(describe(e,h)+f'　時刻差 {e.minutes(h):+d}分' for e,h,_ in jobs))
        nick,pw=self._sender_fields(dialog,sender) if cross else (self.nickname,self.password)
        def export_only():
            try:
                path=save_reply_adif(self.repo,self.plan,nick.text())
            except (OSError,StorageError,ValueError) as ex:
                QMessageBox.warning(dialog,'返信用ADIF',str(ex))
                return
            dialog.reject()
            self.show_status(f'返信用ADIF保存（未送信・ログ変更なし）：{path}')
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
        submit=button(f'{len(jobs)}件を送信する',dialog.accept)
        submit.setEnabled(bool(pw.text()))
        if cross:pw.textChanged.connect(lambda text:submit.setEnabled(bool(text)))
        submit.setToolTip('直接送信にはパスワードが必要です。')
        actions.insertWidget(0,submit)
        actions.insertWidget(1,button('送信せず返信用ADIFを保存',export_only))
        dialog.accepted.connect(lambda:self._start('reply',sender=(sender,nick.text(),pw.text())))
        dialog.open()

    def _archive_key(self,entry):
        return self.plan.own,self.nickname.text().strip(),entry.card_key

    def _archive_deadline(self):
        if not self.plan:
            return None
        return max((self.archive_deadlines[k] for e in archive_worklist(self.plan)
                    if (k:=self._archive_key(e)) in self.archive_deadlines),default=None)

    def refresh_archive(self):
        available = self.archive_button.isEnabled()
        deadline = self._archive_deadline() if available else None
        left = max(0,math.ceil((deadline or 0)-time.monotonic()))
        hint = ''
        if left:
            hint = f'あと{left}秒で再照合できます。残り時間が0になったら「Archive照合」を押してください。'
            if not self.archive_timer.isActive():
                self.archive_timer.start()
        else:
            self.archive_timer.stop()
            if deadline:
                hint = '移動操作から約2分経過しました。「Archive照合」を押してください。'
            elif deadline == 0:
                hint = '再照合でも未確認です。受領確認画面で「未読のみ（InBox）」にチェックし、「eQSL.ccから取得」で対象が残っているか確認してください。'
        self.archive_note.setText(hint)
        self.archive_note.setVisible(bool(hint))
        self.archive_hint.emit(hint)
        self.verify_button.setEnabled(available and not left)
        self.move_button.setEnabled(available and not deadline)
        self.archive_ready.emit(available and not left)

    def move_archive(self):
        if self.busy() or self.move_dialog is not None or not self.plan or self.plan.consumed or not archive_worklist(self.plan):
            return
        if not self.password.text():
            self.show_status('自動ログインと移動後の照合に使うeQSL.ccのパスワードを入力してください。',True)
            return
        try:
            from eqsl_archive import Selection
            from eqsl_browser import MoveDialog
            self.plan.snapshot.check(self.plan.source)
            selection=Selection(self.plan)
            dialog=MoveDialog(self,selection,self.nickname.text())
        except (ImportError,RuntimeError):
            self.show_status('公式ログイン画面を開けません。ブラウザー部品の読み込みに失敗しました。PSLogの配布ZIPを再展開してください。',True)
            return
        except StorageError as ex:
            self.show_status(str(ex),True)
            return
        self.move_dialog=dialog
        dialog.finished.connect(self._move_finished)
        dialog.open()

    def _move_finished(self,result):
        dialog=self.move_dialog
        self.move_dialog=None
        selection=dialog.selection
        dialog.deleteLater()
        if result:
            # Start from the actual form operation, including time spent waiting for the site.
            for entry in selection.entries:
                if entry.number in selection.attempted:
                    self.archive_deadlines[self._archive_key(entry)] = selection.attempted_at[entry.number]+120
            self._start('move',(selection,dialog.reason))

    def archive(self):
        if not self.plan or self.busy():
            return
        count=len(archive_worklist(self.plan))
        if count>MAX_CARDS:
            self.show_status('カード表示は一度に5枚までです。既に表示した場合は「Archive照合」を押してください。',True)
        elif count:
            self._start('display')

    def outbox(self):
        choices={identity(h):h for e,h in self.row_map if h and identity(h) in self.blocked and e.needs_reply(h)}
        if self.busy() or not choices:
            return
        row=self.table.currentRow()
        current=self.row_map[row][1] if row>=0 else None
        if len(choices)==1:
            current=next(iter(choices.values()))
        elif not current or identity(current) not in choices:
            self.show_status('送信結果未確認の交信を1行選択し、「OutBox照合」を押してください。',True)
            return
        if current.own==self.plan.own:
            self._start('outbox',current)
            return
        dialog,actions=result_window(self,'返信元のOutBox照合',f'返信元 {current.own} の送信履歴を確認します。',text=current.path.name)
        nick,pw=self._sender_fields(dialog,current.own)
        actions.insertWidget(0,button('OutBox照合',dialog.accept))
        dialog.accepted.connect(lambda:self._start('outbox',current,sender=(current.own,nick.text(),pw.text())))
        dialog.open()

    def _outbox_result(self,worker):
        state,summary,path,marker=worker.result
        hit=worker.hit
        if state=='found':
            self.blocked.discard(identity(hit))
            for entry,h in self.row_map:
                if h and (h.path,h.line)==(hit.path,hit.line):
                    entry.outbox_confirmed=(h.path,h.line)
        self.show_status(summary,state!='found')
        if self.close_pending:
            return
        dialog,actions=result_window(self,'OutBox照合結果',summary,path)
        try:
            can_release=state=='missing' and uncertain_report(path.parent,marker)
        except (OSError,UnicodeError):
            can_release=False
        if can_release:
            def release():
                if QMessageBox.question(dialog,'送信保留の解除',
                        summary.splitlines()[0]+'\n公式OutBoxでこの交信が未送信であることを確認しましたか？\n'
                        '「はい」で返信を選べるようになります。ここでは送信しません。',
                        QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
                    return
                try:
                    release_unknown(path.parent,hit,marker)
                except (OSError,StorageError,UnicodeError) as ex:
                    self.show_status(str(ex),True)
                else:
                    self.blocked.discard(identity(hit))
                    self.render()
                    self.show_status('保留を解除しました。送信するには「返信」を選んでください。')
                dialog.accept()
            actions.insertWidget(0,button('未送信を確認・保留解除',release))
        dialog.open()

    def _result(self,title,summary,path,*,pictures=(),unconfirmed=False,allow_move=False):
        self.show_status(summary+'\n結果：'+str(path),unconfirmed)
        if not self.close_pending:
            dialog,actions=result_window(self,title,summary,path)
            if pictures:
                tabs=QTabWidget()
                detail=dialog.layout().takeAt(1).widget()
                tabs.addTab(detail,'照合結果')
                for index,(label,image) in enumerate(pictures,1):
                    view=QLabel()
                    view.setAlignment(Qt.AlignCenter)
                    view.setMinimumSize(0,0)
                    view.setPixmap(QPixmap.fromImage(image).scaled(610,310,Qt.KeepAspectRatio,Qt.SmoothTransformation))
                    view.setToolTip(label)
                    tabs.addTab(view,f'{index} {label.split()[4]}')
                tabs.setCurrentIndex(1)
                dialog.layout().insertWidget(1,tabs,1)
            if unconfirmed:
                def recheck():
                    dialog.reject()
                    self._start('archive')
                recheck_button = button('Archive照合（移動なし）',recheck)
                actions.insertWidget(0,recheck_button)
                if self._archive_deadline() is not None:
                    note = QLabel()
                    note.setWordWrap(True)
                    dialog.layout().insertWidget(1,note)
                    self.archive_hint.connect(note.setText)
                    self.archive_ready.connect(recheck_button.setEnabled)
                elif allow_move:
                    actions.insertWidget(0,button('選択をArchiveへ',dialog.accept))
                    dialog.accepted.connect(self.move_archive)
            dialog.open()

    def _reload_after_update(self):
        previous=self.plan
        self._read_plan()
        if not self.plan or self.plan.snapshot.data!=previous.snapshot.data:
            self.plan=None
            return
        for entry,old in zip(self.plan.entries,previous.entries):
            # A successful reply can also resolve other cards for the same QSO.
            newly_matched = entry.archive_selected and not old.auto_selectable()
            entry.archive_selected=old.archive_selected
            entry.archive_manual=old.archive_manual
            entry.archive_verified=old.archive_verified
            entry.read_confirmed=old.read_confirmed
            if old.reply_hit or old.selected or not newly_matched:
                entry.pick=None
                entry.selected=[]
            # The saved line differs from the original by the eQSL.R change.
            # Keep a manually resolved time difference / multiple candidate choice.
            for prior in ([old.reply_hit] if old.reply_hit else old.selected):
                for h in entry.candidates:
                    if (h.path,h.line)!=(prior.path,prior.line):
                        continue
                    if h.raw==prior.raw:
                        if old.reply_hit:
                            if identity(h) not in self.blocked and not entry.can_apply(h):
                                entry.reply_hit=h
                            continue
                        entry.outbox_confirmed=old.outbox_confirmed
                        entry.reply_confirmed=old.reply_confirmed
                    elif h.qso!=replace(prior.qso,remarks=change(prior.qso.remarks,'eQSL.R')[0]):
                        continue
                    set_selected(entry,h,True)
            entry.suggest_archive()

    @Slot()
    def _action_finished(self):
        worker=self.worker
        self.worker=None
        worker.deleteLater()
        if self.close_pending:
            if worker.operation=='reply':
                self.logs_changed.emit()
            super().reject()
            return
        if worker.operation=='reply':
            self._reload_after_update()
            self.logs_changed.emit()
        if worker.error:
            warning=' 送信を再試行する前にOutBoxを確認してください。' if worker.operation=='reply' else ''
            self.show_status(worker.error+warning,True)
        elif worker.operation=='outbox':
            self._outbox_result(worker)
        elif worker.operation=='reply':
            self._result('eQSL.cc 返信結果',*worker.result)
            if any(t in worker.result[0] for t in ('成否不明 1','要確認','接続できず')):
                self.status.setStyleSheet('color:#b00000')
        else:
            summary,path,verified=worker.result
            for entry in self.plan.entries:
                if entry.number in verified:
                    self.archive_deadlines.pop(self._archive_key(entry),None)
                    entry.archive_verified=entry.read_confirmed=True
                    entry.archive_selected=False
            missing=archive_worklist(self.plan)
            if missing and worker.operation=='archive':
                # Zero means a check after the delay still found no unique match.
                for entry in missing:
                    key=self._archive_key(entry)
                    if key in self.archive_deadlines and self.archive_deadlines[key]<=time.monotonic():
                        self.archive_deadlines[key]=0
                if self._archive_deadline() is None:
                    summary+='\n移動操作をした場合は約2分後に「Archive照合」を押してください。'
                    summary+='\nそれでも未確認なら「未読のみ（InBox）」で再取得し、対象が残っているか確認してください。'
            self._result({'display':'カード表示','move':'Archive移動結果','archive':'Archive照合結果'}[worker.operation],
                         summary,path,pictures=self.pictures,unconfirmed=bool(missing),allow_move=worker.operation=='display')
        self.set_busy(False)

    def apply_receipts(self):
        if not self.plan or self.busy() or self.plan.consumed:
            return
        count = sum(row['state'] == '更新予定' for row in decisions(self.plan))
        if not count:
            return
        if QMessageBox.question(self, 'eQSL受領を反映', f'選択した{count}件に eQSL.R を反映します。よろしいですか？',
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        plan = self.plan
        try:
            missing = any(e.no_log for e in plan.entries)
            if missing:
                no_log_report(plan, self.repo.root/'reports')
            csv, journal, _ = commit(self.repo, plan, self.repo.root/'reports')
            result, pending = report_paths(journal)
            self._reload_after_update()
            counts=json.loads(journal.read_text(encoding='utf-8'))['report_counts']
            summary=(f'反映完了。更新 {counts["updated"]} ／ 既受領 {counts["skipped"]} ／ '
                     f'重複 {counts["duplicate"]} ／ 未処理 {counts["unprocessed"]}')
            self._result('eQSL.cc ログ反映結果',summary,result)
        except BatchFailure as ex:
            self.plan=None
            if ex.result_report:
                self._result('eQSL.cc ログ反映中断',str(ex),ex.result_report)
            self.show_status(str(ex),True)
        except (StorageError, OSError, ValueError) as ex:
            self.show_status(str(ex), True)
            if plan.consumed:
                self.plan = None
        self.render()
        self.logs_changed.emit()

    def reject(self):
        if self.move_dialog is not None:
            self.move_dialog.raise_()
            return
        self.password.clear()
        if self.busy():
            self.close_pending = True
            self.worker.requestInterruption()
            self.show_status('通信を中止しています。応答待ちが終わり次第、閉じます。')
            return
        super().reject()

    def closeEvent(self, event):
        if self.busy() or self.move_dialog is not None:
            event.ignore()
            self.reject()
        else:
            self.password.clear()
            super().closeEvent(event)
