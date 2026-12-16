"""motionaryAI developer support and links panel."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from config.settings import APP_NAME, asset_path
from ui.settings_layout import fit_buttons, fit_dialog_to_screen


class _QRLabel(QLabel):
    def __init__(self, source: QPixmap, parent=None):
        super().__init__(parent)
        self.source = source
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(220, 220)
        self.setMaximumSize(340, 340)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setStyleSheet(
            "QLabel { background:#fff; border:1px solid #45546b; border-radius:12px; padding:10px; }"
        )
        self._rescale()

    def resizeEvent(self, event):  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._rescale()

    def _rescale(self):
        if not self.source.isNull():
            self.setPixmap(self.source.scaled(self.contentsRect().size(), Qt.KeepAspectRatio,
                                               Qt.FastTransformation))


class SupportDialog(QDialog):
    GITHUB = "https://github.com/deepakarya2011"
    LINKEDIN = "https://www.linkedin.com/in/deepak-arya-860881276/"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Support {APP_NAME}")
        self.setMinimumSize(620, 560)
        self.resize(820, 680)
        self.setStyleSheet("""
            QDialog { background:#111821; }
            QWidget#SupportCard { background:#192330; border:1px solid #2b394b; border-radius:16px; }
            QLabel#SupportTitle { color:#f3f6fb; font-size:24px; font-weight:700; }
            QLabel#SupportHeading { color:#f3f6fb; font-size:17px; font-weight:650; }
            QLabel#SupportBody { color:#b8c4d4; font-size:13px; }
            QLabel#SupportMuted { color:#91a0b3; font-size:12px; }
            QPushButton#SupportLink { color:#f5f8fc; background:#253447; border:1px solid #43566d;
                border-radius:9px; padding:11px 15px; font-weight:600; }
            QPushButton#SupportLink:hover { background:#30445c; border-color:#6e8caf; }
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 22)
        root.setSpacing(16)
        title = QLabel("Support motionaryAI")
        title.setObjectName("SupportTitle")
        root.addWidget(title)

        card = QWidget()
        card.setObjectName("SupportCard")
        card_row = QHBoxLayout(card)
        card_row.setContentsMargins(20, 20, 20, 20)
        card_row.setSpacing(24)
        qr_col = QVBoxLayout()
        qr_col.setSpacing(10)
        heading = QLabel("Support motionaryAI")
        heading.setObjectName("SupportHeading")
        qr_col.addWidget(heading, alignment=Qt.AlignHCenter)
        image_path = self._find_qr()
        pixmap = QPixmap(str(image_path)) if image_path else QPixmap()
        self.qr_image = _QRLabel(pixmap)
        if pixmap.isNull():
            self.qr_image.setText("UPI QR code unavailable")
            self.qr_image.setStyleSheet("QLabel { color:#303846; background:#fff; border:1px solid #45546b; border-radius:12px; }")
        else:
            self.qr_image.setToolTip(f"UPI QR code: {image_path.name}")
        qr_col.addWidget(self.qr_image, alignment=Qt.AlignHCenter)
        caption = QLabel("Scan using any UPI app to contribute.")
        caption.setObjectName("SupportBody")
        caption.setWordWrap(True)
        caption.setMaximumWidth(340)
        qr_col.addWidget(caption)
        card_row.addLayout(qr_col, 1)

        message_col = QVBoxLayout()
        message_col.setSpacing(12)
        enjoy = QLabel("Enjoying motionaryAI?")
        enjoy.setObjectName("SupportHeading")
        message_col.addWidget(enjoy)
        body = QLabel("Enjoying motionaryAI? Your support helps me continue building, improving and maintaining this project.")
        body.setObjectName("SupportBody")
        body.setWordWrap(True)
        message_col.addWidget(body)
        passion = QLabel("Built with passion. Improved with your support.")
        passion.setObjectName("SupportBody")
        passion.setWordWrap(True)
        message_col.addWidget(passion)
        optional = QLabel("Contributions are completely optional. Thank you for using motionaryAI.")
        optional.setObjectName("SupportMuted")
        optional.setWordWrap(True)
        message_col.addWidget(optional)
        message_col.addStretch(1)
        card_row.addLayout(message_col, 1)
        root.addWidget(card, 1)

        socials = QHBoxLayout()
        socials.setSpacing(12)
        github = QPushButton("Explore on GitHub")
        github.setObjectName("SupportLink")
        github.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.GITHUB)))
        linkedin = QPushButton("Connect on LinkedIn")
        linkedin.setObjectName("SupportLink")
        linkedin.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.LINKEDIN)))
        socials.addWidget(github)
        socials.addWidget(linkedin)
        socials.addStretch(1)
        root.addLayout(socials)
        fit_buttons(self)
        fit_dialog_to_screen(self, margin=40, minimum_width=620)

    @staticmethod
    def _find_qr() -> Path | None:
        assets = asset_path("QR.png").parent
        if not assets.is_dir():
            return None
        supported = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
        try:
            return next((path for path in assets.iterdir()
                         if path.is_file() and path.stem.casefold() == "qr"
                         and path.suffix.casefold() in supported), None)
        except OSError:
            return None
