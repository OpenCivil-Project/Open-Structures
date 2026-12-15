"""Product details and project links, loaded only when About is opened."""

from html import escape

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)

from app.ui.theme import COLORS, apply_dialog_style


WEBSITE_URL = "https://opencivil-project.github.io/"
REPOSITORY_URL = "https://github.com/OpenCivil-Project/Open-Structures"
OPENSEES_COPYRIGHT_URL = "https://opensees.berkeley.edu/OpenSees/copyright.php"


class AboutDialog(QDialog):
    def __init__(self, app_version, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("About Open//Structures")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(500)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(12)

        heading = QLabel(
            f'<h2>Open<font color="{COLORS["accent"]}">//Structures</font></h2>'
        )
        heading.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(heading)

        description = QLabel("Structural Analysis Program")
        description.setObjectName("hint")
        layout.addWidget(description)

        self.version_label = QLabel(f"Version {app_version}")
        self.version_label.setTextFormat(Qt.TextFormat.PlainText)
        self.version_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.version_label)

        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(separator)

        self.creator_label = QLabel("Created by Shaikh Ahmed Azad")
        self.creator_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.creator_label)

        links = QFormLayout()
        links.setHorizontalSpacing(20)
        links.setVerticalSpacing(12)
        self.website_link = self._link("opencivil-project.github.io", WEBSITE_URL)
        self.website_link.setObjectName("website_link")
        self.repository_link = self._link("OpenCivil-Project / Open-Structures", REPOSITORY_URL)
        self.repository_link.setObjectName("repository_link")
        self.opensees_copyright_link = self._link(
            "opensees.berkeley.edu/OpenSees/copyright.php", OPENSEES_COPYRIGHT_URL
        )
        self.opensees_copyright_link.setObjectName("opensees_copyright_link")
        links.addRow("Website", self.website_link)
        links.addRow("Source repository", self.repository_link)
        links.addRow("OpenSees license", self.opensees_copyright_link)
        layout.addLayout(links)

        self.opensees_notice_label = QLabel(
            "Uses OpenSees (Copyright © 1999–2020 The Regents of the University of California) "
            "via OpenSeesPy for noncommercial educational and research use."
        )
        self.opensees_notice_label.setObjectName("hint")
        self.opensees_notice_label.setWordWrap(True)
        self.opensees_notice_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.opensees_notice_label)

        layout.addSpacing(8)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.close_button = QPushButton("Close")
        self.close_button.setObjectName("secondary")
        self.close_button.setDefault(True)
        self.close_button.clicked.connect(self.accept)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        self.close_button.setFocus()

    def _link(self, text, url):
        label = QLabel(f'<a href="{escape(url, quote=True)}">{escape(text)}</a>')
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        label.setOpenExternalLinks(False)
        label.setToolTip(url)
        label.setAccessibleName(f"{text}, opens in your browser")
        label.linkActivated.connect(self._open_link)
        return label

    @staticmethod
    def _open_link(url):
        QDesktopServices.openUrl(QUrl(url))
