"""Fast entry with one blank CALL row. The only durable QSO store is PSLog TXT."""
from dataclasses import replace
from PySide6.QtCore import Qt, QEvent, QSignalBlocker, QTimer
from PySide6.QtWidgets import (QWidget, QTableWidget, QTableWidgetItem, QHeaderView,
    QAbstractItemView, QStyledItemDelegate, QHBoxLayout, QVBoxLayout, QLabel,
    QComboBox, QLineEdit, QPushButton)
from input_normalization import callsign, jccjcg_code
from model import QSO, now_jst, default_rst
from my_qth import incomplete, complete
from logbook_sources import file_identity
from storage import StorageError
from jccjcg_batch import qth_from_code

FIELDS = ('call', 'date', 'time', 'sent', 'received', 'code', 'his_qth', 'remarks')
HEADERS = ('CALL', 'DATE', 'TIME JST', '送RST', '受RST', 'JCC/JCG', 'HIS QTH', 'RMKS')


class EntryDelegate(QStyledItemDelegate):
    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        editor.setFrame(False)
        editor.setProperty('field', index.column())
        page = self.parent()
        if index.column() == 0 and index.row() == len(page.records):
            editor.textEdited.connect(page.mark_time)
        return editor

    def eventFilter(self, editor, event):
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            page = self.parent()
            column = editor.property('field')
            page.failed = False
            self.commitData.emit(editor)
            if page.failed:
                editor.selectAll()
                return True
            self.closeEditor.emit(editor)
            if column == 0:
                page.next_call()
            else:
                table = page.table
                table.setCurrentCell(min(table.currentRow()+1, len(page.records)-1), column)
            return True
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.parent().mark_time('')
        return super().eventFilter(editor, event)


class RollCallPage(QWidget):
    def __init__(self, repo):
        super().__init__()
        self.repo = repo
        self.records = []
        self.stamp = None
        self.failed = False
        self.sessions = {}
        self.station = None
        body = QVBoxLayout(self)
        line = QHBoxLayout()
        body.addLayout(line)
        self.owner = QLabel()
        self.owner.setStyleSheet('color:#165a85;font-weight:bold')
        line.addWidget(self.owner)
        self.band, self.mode = QComboBox(), QComboBox()
        self.band.addItems('0.135 0.475 1.8 3.5 7 10 14 18 21 24 28 50 144 430 1200 2400 5600 10000'.split())
        self.mode.addItems('FM SSB AM CW RTTY SSTV FT8 FT4 FT2 FreeDV D-STAR'.split())
        self.band.setEditable(True)
        self.mode.setEditable(True)
        self.my_qth = QLineEdit()
        for label, field in [('BAND (MHz)',self.band),('MODE',self.mode),('MY QTH',self.my_qth)]:
            line.addWidget(QLabel(label))
            line.addWidget(field, 1 if field is self.my_qth else 0)
        self.count = QLabel()
        self.count.setStyleSheet('font-weight:bold;color:#1757a5')
        line.addWidget(self.count)
        self.path = QLabel()
        self.path.setTextFormat(Qt.TextFormat.PlainText)
        self.path.setWordWrap(True)
        body.addWidget(self.path)
        hint = QLabel('ロールコール　CALL → Enter で次の局へ。訂正はダブルクリック。共通設定の変更は次の新規交信から適用。')
        hint.setWordWrap(True)
        body.addWidget(hint)
        self.table = QTableWidget(0,len(FIELDS))
        table = self.table
        table.setHorizontalHeaderLabels(HEADERS)
        table.setAlternatingRowColors(True)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked |
                              QAbstractItemView.EditTrigger.EditKeyPressed |
                              QAbstractItemView.EditTrigger.AnyKeyPressed |
                              QAbstractItemView.EditTrigger.SelectedClicked)
        table.setItemDelegate(EntryDelegate(self))
        for i,width in enumerate((116,101,84,60,60,87,168,135)):
            table.setColumnWidth(i,width)
        table.horizontalHeader().setStretchLastSection(True)
        table.horizontalHeader().setMinimumSectionSize(49)
        self.compact = None
        table.verticalHeader().setDefaultSectionSize(29)
        table.cellChanged.connect(self.commit_cell)
        body.addWidget(table,1)
        bottom = QHBoxLayout()
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        bottom.addWidget(self.status,1)
        for label, action in [('末尾のCALLへ',self.next_call),('再読込',self.reload)]:
            btn = QPushButton(label)
            btn.clicked.connect(action)
            bottom.addWidget(btn)
        body.addLayout(bottom)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < 890
        if self.compact != compact:
            self.compact = compact
            sizes = (97,92,77,54,54,83,145,100) if compact else (116,101,84,60,60,87,182,135)
            for col,size in enumerate(sizes):
                self.table.setColumnWidth(col,size)

    def activate(self, session):
        self.station = (session['call'], session['suffix'])
        self.owner.setText(session['call'])
        self.band.setCurrentText(session['band'])
        self.mode.setCurrentText(session['mode'])
        self.my_qth.setText(session['my_qth'])
        self.reload()

    def mark_time(self, value):
        self.stamp = (self.stamp or now_jst()) if value.strip() else None
        stamp = self.stamp
        rst = (default_rst(self.mode.currentText()) or '') if stamp else ''
        fields = [stamp.strftime('%Y-%m-%d') if stamp else '',stamp.strftime('%H:%M') if stamp else '',rst,rst]
        with QSignalBlocker(self.table):
            for col, text in enumerate(fields,1):
                item = self.table.item(len(self.records),col)
                if item is not None:
                    item.setText(text)

    def message(self, text, error=False):
        self.status.setStyleSheet('color:#ab241d;font-weight:bold' if error else 'color:#24593b')
        self.status.setText(text)

    def next_call(self):
        if self.table.isEnabled():
            self.table.setCurrentCell(len(self.records),0)
            self.table.scrollToBottom()
            self.table.setFocus()

    def reload(self):
        with QSignalBlocker(self.table):
            self.failed = False
            self.table.setRowCount(0)
            self.table.setEnabled(False)
            self.stamp = None
            self.records = []
            self.sessions = {}
            self.count.clear()
            self.path.clear()
            try:
                self.repo.recover()
                own, suffix = self.station
                paths = {p for p in self.repo.files(own) if file_identity(p)[2].casefold() == suffix.casefold()}
                if paths:
                    suffix = file_identity(sorted(paths)[0])[2]
                    self.station = own,suffix
                paths.add(self.repo.path_for(own,suffix,now_jst().date().isoformat()))
                for p in sorted(paths):
                    s = self.repo.open(p)
                    if s.log.issues:
                        raise StorageError(p.name+' に要確認行があります。原本を確認してください。')
                    self.sessions[p] = s
                    self.records.extend((s, n, q) for n,q in s.log.records)
                self.path.setText('保存先　'+' ／ '.join(p.name for p in sorted(paths)))
                self.table.setRowCount(len(self.records)+1)
                for row, (_,_,q) in enumerate(self.records):
                    self.paint_row(row,q)
                self.blank()
                self.table.setEnabled(True)
                self.next_call()
                self.message('JCC/JCGを確定すると所在地を検索します。過去の行のBAND・MODE・MY QTHは行にマウスを合わせて確認できます。')
            except (ValueError, OSError, StorageError) as exc:
                self.message(str(exc)+'　再読込してください。',True)

    def paint_row(self,row,q):
        for col,field in enumerate(FIELDS):
            item = self.table.item(row,col)
            if item is None:
                item = QTableWidgetItem()
                self.table.setItem(row,col,item)
            item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsEditable)
            item.setText(getattr(q,field))
            item.setToolTip(f'{q.band} MHz　{q.mode}　MY QTH　{q.my_qth}')
            if col == 0:
                font=item.font()
                font.setBold(True)
                item.setFont(font)

    def blank(self):
        row = len(self.records)
        self.count.setText(f'記録済み {row:,}件')
        self.table.setRowCount(row+1)
        for col in range(len(FIELDS)):
            item = QTableWidgetItem()
            if col:
                item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.table.setItem(row,col,item)

    def append(self, call):
        stamp = self.stamp or now_jst()
        mode = self.mode.currentText()
        rst = default_rst(mode) or ''
        q = QSO(stamp.date().isoformat(), stamp.strftime('%H:%M'), self.band.currentText(),
                mode, callsign(call), rst, rst, '', self.my_qth.text().strip(), '')
        q.validate()
        path = self.repo.path_for(*self.station,q.date)
        if path not in self.sessions:
            self.sessions[path] = self.repo.open(path)
            self.path.setText('保存先　'+' ／ '.join(p.name for p in sorted(self.sessions)))
        s = self.sessions[path]
        s.append(q)
        self.records.append((s,len(s.log.lines),q))
        self.stamp = None
        self.paint_row(len(self.records)-1,q)
        self.blank()
        self.message(f'{q.time} JST　{q.call} を記録しました。')

    def edit_record(self,row,col,value):
        s, line, old = self.records[row]
        q = replace(old, **{FIELDS[col]: value})
        note = ''
        if col == 5:
            q.code = jccjcg_code(value)
            if q.code != old.code:
                # A correction may replace the previous DB value, never a manual note.
                prior = ''
                if old.code:
                    try:
                        prior = qth_from_code(self.repo.root, old.code)
                    except ValueError:
                        pass
                base = old.his_qth
                if prior and (base == prior or base.endswith(' '+prior)):
                    prefix = base[:-len(prior)].strip()
                    if incomplete(prefix):
                        base = prefix
                if not incomplete(base):
                    note = '入力済みのHIS QTHを保持しました。番号との対応を確認してください。'
                else:
                    q.his_qth = base
                    if q.code:
                        try:
                            q.his_qth = complete(base,qth_from_code(self.repo.root,q.code))
                        except ValueError as exc:
                            note = str(exc)
        q.validate()
        if q == old:
            self.paint_row(row,old)
            return
        s.edit(line,q)
        if q.date[:4] != old.date[:4]:
            QTimer.singleShot(0,self.reload)
            return
        self.records[row] = s,line,q
        self.paint_row(row,q)
        self.message(f'{q.call} の変更を保存しました。'+note, bool(note))

    def commit_cell(self,row,col):
        self.failed = False
        with QSignalBlocker(self.table):
            value = self.table.item(row,col).text().strip()
            try:
                if row == len(self.records):
                    if col == 0 and value:
                        self.append(value)
                    else:
                        self.stamp = None
                        self.table.item(row,col).setText('')
                else:
                    self.edit_record(row,col,value)
            except (ValueError,OSError,StorageError) as exc:
                self.failed = True
                if row < len(self.records):
                    self.paint_row(row,self.records[row][2])
                else:
                    self.table.item(row,0).setText('')
                self.message(f'未保存（{value}）　{exc}',True)
