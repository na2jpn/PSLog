"""Qt WebEngine backend for non-Windows development and optional full builds."""
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineHttpRequest
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication
from eqsl_archive import allowed

class ArchiveProfile(QWebEngineProfile):
    """Keep the private profile alive until all of its pages have gone."""
    def __init__(self, owner):
        super().__init__(QApplication.instance())
        self.pages = 0
        self.closing = False
        owner.finished.connect(self.retire)
        owner.destroyed.connect(self.retire)

    def new_page(self, view):
        page = OfficialPage(self, view)
        self.pages += 1
        page.destroyed.connect(self.page_gone)
        return page

    def page_gone(self):
        self.pages -= 1
        if self.closing and not self.pages:
            self.deleteLater()

    def retire(self):
        self.closing = True
        if not self.pages:
            self.deleteLater()


class OfficialPage(QWebEnginePage):
    def acceptNavigationRequest(self, url, kind, main):
        return not main or allowed(url.toString())

    def javaScriptConsoleMessage(self, *args):
        pass  # Do not include site messages or URLs in application logs.
