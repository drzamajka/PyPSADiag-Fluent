from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QLayout, QVBoxLayout


class SectionPanel(QFrame):
    def __init__(self, content: QLayout, title: str = ""):
        super().__init__()
        self.setProperty("sectionPanel", True)

        self._heading = QLabel()
        self._heading.setProperty("sectionHeading", True)
        self._heading.setTextFormat(Qt.TextFormat.PlainText)
        self._heading.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(self._heading)
        layout.addLayout(content, 1)
        self.set_title(title)

    def set_title(self, title: str):
        self._heading.setText(title)
        self._heading.setVisible(bool(title))
        self.setAccessibleName(title)

    def content_width(self):
        margins = self.layout().contentsMargins()
        return self.contentsRect().width() - margins.left() - margins.right()
