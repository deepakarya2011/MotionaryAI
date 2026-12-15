'''Compact AI generation progress controls.'''
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QWidget
class GenerationProgress(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel("Ready")
        self.label.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setVisible(False)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setVisible(False)
        self.retry_button = QPushButton("Retry")
        self.retry_button.setVisible(False)
        row.addWidget(self.label, 1)
        row.addWidget(self.bar)
        row.addWidget(self.cancel_button)
        row.addWidget(self.retry_button)
    def set_running(self, message="Preparing AI request…"):
        self.label.setText(message)
        self.bar.setVisible(True)
        self.cancel_button.setVisible(True)
        self.retry_button.setVisible(False)
    def set_status(self, message):
        self.label.setText(message)
    def set_finished(self, message="Generation complete"):
        self.label.setText(message)
        self.bar.setVisible(False)
        self.cancel_button.setVisible(False)
        self.retry_button.setVisible(False)
    def set_error(self, message):
        self.label.setText(message)
        self.bar.setVisible(False)
        self.cancel_button.setVisible(False)
        self.retry_button.setVisible(True)
