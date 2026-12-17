"""Background eQSL operations and copyable, non-wrapping result views."""
from pathlib import Path
from PySide6.QtCore import QThread, Signal, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QLabel, QPlainTextEdit
from window_geometry import SafeDialog
from search_ui import button
from storage import StorageError
from eqsl_display import display_cards
from eqsl_actions import send_replies, verify_archive, check_outbox


class ActionWorker(QThread):
    progress = Signal(int,int,str)
    picture = Signal(str,object)

    def __init__(self, operation, repo, plan, password, nickname, parent):
        super().__init__(parent)
        self.operation=operation
        self.repo=repo
        self.plan=plan
        self.account=plan.own
        self.password=password
        self.nickname=nickname
        self.result=None
        self.error=''

    def run(self):
        try:
            args=(self.repo,self.plan,self.password,self.nickname,self.isInterruptionRequested)
            if self.operation=='reply':
                self.result=send_replies(*args,self.progress.emit,account=self.account)
            elif self.operation=='display':
                self.result=display_cards(*args,self.progress.emit,self.picture.emit)
            elif self.operation=='move':
                from eqsl_archive import finish_move
                self.result=finish_move(*args,*self.hit)
            elif self.operation=='outbox':
                self.result=check_outbox(*args,self.hit,account=self.account)
            else:
                self.result=verify_archive(*args)
        except StorageError as exc:
            self.error=str(exc)
        except Exception:
            self.error='処理または結果の保存に失敗しました。'
        finally:
            self.password=''


def result_window(parent,title,summary,path=None,text=None):
    dialog=SafeDialog(parent)
    dialog.setAttribute(Qt.WA_DeleteOnClose)
    dialog.setWindowTitle(title)
    dialog.resize(950,540)
    layout=QVBoxLayout(dialog)
    note=QLabel()
    note.setTextFormat(Qt.PlainText)
    note.setText(summary)
    note.setWordWrap(True)
    layout.addWidget(note)
    contents=QPlainTextEdit()
    contents.setReadOnly(True)
    contents.setLineWrapMode(QPlainTextEdit.NoWrap)
    if text is None:
        try:
            text=Path(path).read_text(encoding='utf-8-sig')
        except (OSError,UnicodeError):
            text=f'結果TXTを開けませんでした：{path}'
        marker='===== QSL対象となったPSLog原本行 ====='
        intro,sep,rows=text.partition(marker)
        if sep:
            text=marker+'\n'+rows.strip('\r\n')+'\n\n'+intro
    contents.setPlainText(text)
    layout.addWidget(contents,1)
    actions=QHBoxLayout()
    layout.addLayout(actions)
    if path:
        def open_path(target):
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
                note.setText('開けませんでした：'+str(target))
        actions.addWidget(button('結果TXTを開く',lambda:open_path(path)))
        actions.addWidget(button('保存先を開く',lambda:open_path(Path(path).parent)))
    actions.addStretch()
    actions.addWidget(button('閉じる',dialog.reject))
    return dialog,actions

