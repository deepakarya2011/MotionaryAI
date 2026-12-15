"""Dark premium theme (After Effects / DaVinci Resolve inspired)."""

COLORS = {
    "bg": "#14161a",
    "panel": "#1b1e24",
    "panel_alt": "#22262e",
    "panel_hi": "#2a2f39",
    "border": "#2f3540",
    "text": "#e6e9ef",
    "text_dim": "#9aa3b2",
    "text_faint": "#6b7383",
    "accent": "#4f8cff",
    "accent_hi": "#6aa1ff",
    "accent_dim": "#2c4f94",
    "success": "#38c98a",
    "warning": "#f0b34a",
    "danger": "#ef5b5b",
    "purple": "#a06bff",
}

STYLESHEET = """
* {
    font-family: "Segoe UI", "Inter", Arial, sans-serif;
    font-size: 12px;
    color: #e6e9ef;
}
QMainWindow, QDialog {
    background: #14161a;
}
QToolTip {
    background: #2a2f39;
    color: #e6e9ef;
    border: 1px solid #3a4150;
    padding: 6px 8px;
    border-radius: 4px;
}
#TopBar {
    background: #16181d;
    border-bottom: 1px solid #2f3540;
}
#LogoBadge {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #4f8cff, stop:1 #a06bff);
    border-radius: 8px;
    color: #ffffff;
    font-weight: 800;
    font-size: 15px;
    min-width: 30px;
    max-width: 30px;
    min-height: 30px;
    max-height: 30px;
}
#AppName {
    font-size: 15px;
    font-weight: 700;
    letter-spacing: 0.4px;
}
#AppTag {
    color: #6b7383;
    font-size: 11px;
}
#Chip {
    background: #1f232b;
    border: 1px solid #2f3540;
    border-radius: 10px;
    padding: 2px 9px;
    color: #9aa3b2;
    font-size: 11px;
}
#ChipOk {
    background: #16352a;
    border: 1px solid #1f5a43;
    border-radius: 10px;
    padding: 2px 9px;
    color: #6fe0ac;
    font-size: 11px;
}
#ChipWarn {
    background: #3a2e16;
    border: 1px solid #5c4a22;
    border-radius: 10px;
    padding: 2px 9px;
    color: #f0b34a;
    font-size: 11px;
}
QPushButton {
    background: #23272f;
    border: 1px solid #313846;
    border-radius: 5px;
    padding: 5px 12px;
    min-height: 22px;
    color: #dfe3ea;
}
QPushButton:hover {
    background: #2b303a;
    border-color: #3f4757;
}
QPushButton:pressed {
    background: #1d2128;
}
QPushButton:disabled {
    color: #5a6270;
    background: #1d2026;
    border-color: #272c34;
}
QPushButton#PrimaryButton {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #4f8cff, stop:1 #3d74e0);
    border: 1px solid #5b95ff;
    color: #ffffff;
    font-weight: 600;
    padding: 7px 18px;
}
QPushButton#PrimaryButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #6aa1ff, stop:1 #4f8cff);
}
QPushButton#DangerButton {
    background: #3a1f22;
    border: 1px solid #6a2f34;
    color: #ff9b9b;
}
QPushButton#DangerButton:hover {
    background: #4a262a;
}
QPushButton#GhostButton {
    background: transparent;
    border: 1px solid #2f3540;
    color: #b8c0cc;
}
QPushButton#GhostButton:hover {
    background: #23272f;
}
QPushButton#IconButton {
    background: transparent;
    border: none;
    border-radius: 4px;
    padding: 3px;
}
QPushButton#IconButton:hover {
    background: #2a2f39;
}
QPushButton#IconButton:checked {
    background: #2c4f94;
}
QPushButton#PlayButton {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #4f8cff, stop:1 #3d74e0);
    border: 1px solid #5b95ff;
    border-radius: 16px;
    min-width: 32px;
    max-width: 32px;
    min-height: 32px;
    max-height: 32px;
    font-size: 13px;
    font-weight: 700;
    color: white;
}
QPushButton#PlayButton:hover {
    background: #5b95ff;
}
QPushButton#RecordButton {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #ef5b5b, stop:1 #c93d3d);
    border: 1px solid #ff7373;
    border-radius: 5px;
    color: #ffffff;
    font-weight: 700;
    padding: 7px 16px;
}
QPushButton#RecordButton:hover {
    background: #ff6a6a;
}
QPushButton#RecordButton:disabled {
    background: #43302f;
    border-color: #5a3a39;
    color: #8a6666;
}
QFrame#Panel {
    background: #1b1e24;
    border: 1px solid #2f3540;
    border-radius: 6px;
}
QFrame#Panel QWidget {
    background: #1b1e24;
    color: #e6e9ef;
}
QScrollArea {
    background: #1b1e24;
    border: none;
}
QScrollArea > QWidget > QWidget {
    background: #1b1e24;
}
QFrame#PanelHeader {
    background: #1f232b;
    border-bottom: 1px solid #2f3540;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
}
QLabel#PanelTitle {
    font-size: 11px;
    font-weight: 700;
    color: #9aa3b2;
    letter-spacing: 1.2px;
}
QLabel#SectionTitle {
    font-size: 11px;
    font-weight: 700;
    color: #7f8899;
    letter-spacing: 1px;
    padding-top: 4px;
}
QLabel#Muted {
    color: #808a99;
    font-size: 11px;
}
QLabel#DialogTitle {
    font-size: 19px;
    font-weight: 700;
}
QLabel#DialogSubtitle {
    color: #9aa3b2;
    font-size: 12px;
}
QScrollArea#DialogScroll {
    background: transparent;
    border: none;
}
QScrollArea#DialogScroll > QWidget > QWidget {
    background: transparent;
}
QWidget#DialogFooter {
    background: #14161a;
    border-top: 1px solid #24282f;
}
QLabel#Mono {
    font-family: "Cascadia Mono", "Consolas", monospace;
    color: #cfd5df;
}
QLabel#TimeLabel {
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 13px;
    color: #ffffff;
    background: #0f1115;
    border: 1px solid #2f3540;
    border-radius: 4px;
    padding: 3px 8px;
    min-width: 120px;
}
QLabel#TimeSub {
    font-family: "Cascadia Mono", "Consolas", monospace;
    color: #808a99;
    font-size: 11px;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {
    background: #121418;
    border: 1px solid #313846;
    border-radius: 4px;
    padding: 4px 8px;
    min-height: 20px;
    selection-background-color: #2c4f94;
}
QComboBox {
    padding: 4px 24px 4px 8px;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border-color: #4f8cff;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
    background: #2c4f94;
}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {
    color: #5f6775;
    background: #171a1f;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QComboBox QAbstractItemView {
    background: #1f232b;
    color: #e6e9ef;
    border: 1px solid #3a4150;
    selection-background-color: #2c4f94;
    selection-color: #ffffff;
    outline: none;
    padding: 2px;
}
QComboBox QAbstractItemView::item {
    padding: 4px 10px;
    min-height: 22px;
}
QComboBox QAbstractItemView::item:hover {
    background: #2a2f39;
    color: #ffffff;
}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {
    width: 14px;
    background: #23272f;
    border: none;
}
QCheckBox::indicator {
    width: 14px;
    height: 14px;
    border-radius: 3px;
    border: 1px solid #4a5262;
    background: #121418;
}
QCheckBox::indicator:checked {
    background: #4f8cff;
    border-color: #6aa1ff;
    image: none;
}
QCheckBox:disabled {
    color: #5f6775;
}
QTreeWidget, QListWidget, QTableWidget {
    background: #16181d;
    border: none;
    outline: none;
    alternate-background-color: #191c22;
}
QTreeWidget::item, QListWidget::item {
    padding: 4px 4px;
    border-radius: 3px;
}
QTreeWidget::item:hover, QListWidget::item:hover {
    background: #23272f;
}
QTreeWidget::item:selected, QListWidget::item:selected {
    background: #2c4f94;
    color: #ffffff;
}
QHeaderView::section {
    background: #1f232b;
    color: #8b94a3;
    border: none;
    border-right: 1px solid #2a2f39;
    border-bottom: 1px solid #2f3540;
    padding: 5px 6px;
    font-size: 11px;
    font-weight: 600;
}
QTableWidget {
    gridline-color: #23272f;
}
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: #353b47;
    border-radius: 5px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: #46505f;
}
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
}
QScrollBar::handle:horizontal {
    background: #353b47;
    border-radius: 5px;
    min-width: 24px;
}
QScrollBar::add-line, QScrollBar::sub-line {
    width: 0; height: 0;
}
QScrollBar::add-page, QScrollBar::sub-page {
    background: transparent;
}
QSplitter::handle {
    background: #14161a;
}
QSplitter::handle:hover {
    background: #2c4f94;
}
QSlider::groove:horizontal {
    height: 4px;
    background: #2a2f39;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: #4f8cff;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    width: 12px;
    margin: -5px 0;
    border-radius: 6px;
    background: #dfe6f2;
    border: 1px solid #8fa8d8;
}
QSlider::handle:horizontal:hover {
    background: #ffffff;
}
QTabWidget::pane {
    border: 1px solid #2f3540;
    border-radius: 5px;
    background: #1b1e24;
    top: -1px;
}
QTabBar::tab {
    background: #191c22;
    border: 1px solid #2f3540;
    border-bottom: none;
    padding: 6px 12px;
    min-height: 22px;
    color: #9aa3b2;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background: #1b1e24;
    color: #ffffff;
}
QTabBar::tab:hover {
    color: #dfe3ea;
}
QGroupBox {
    border: 1px solid #2f3540;
    border-radius: 5px;
    margin-top: 14px;
    padding-top: 10px;
    font-weight: 600;
    color: #b9c1ce;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 4px;
    color: #9aa3b2;
    font-size: 11px;
    letter-spacing: 0.6px;
}
QProgressBar {
    background: #121418;
    border: 1px solid #2f3540;
    border-radius: 4px;
    height: 8px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #4f8cff, stop:1 #a06bff);
    border-radius: 3px;
}
QMenuBar {
    background: #16181d;
    border-bottom: 1px solid #2f3540;
}
QLabel#MenuCredit {
    color: #9aa8ba;
    font-size: 11px;
    padding-left: 10px;
    padding-right: 14px;
}
QMenuBar::item {
    padding: 5px 10px;
    background: transparent;
}
QMenuBar::item:selected {
    background: #2a2f39;
    border-radius: 3px;
}
QMenu {
    background: #1f232b;
    border: 1px solid #3a4150;
    padding: 4px;
}
QMenu::item {
    padding: 6px 24px 6px 20px;
    border-radius: 3px;
}
QMenu::item:selected {
    background: #2c4f94;
}
QMenu::separator {
    height: 1px;
    background: #2f3540;
    margin: 4px 8px;
}
QStatusBar {
    background: #16181d;
    border-top: 1px solid #2f3540;
    color: #808a99;
}
QStatusBar QLabel {
    color: #808a99;
}
QStatusBar::item { border: none; }
QWebEngineView {
    background: #000000;
    border: none;
}
QToolBar {
    background: #1b1e24;
    border: none;
    spacing: 4px;
}
QTreeWidget#ExplorerTree::item {
    padding: 3px 2px;
}
QFrame#HSep {
    background: #2f3540;
    max-height: 1px;
    min-height: 1px;
    border: none;
}
QFrame#VSep {
    background: #2f3540;
    max-width: 1px;
    min-width: 1px;
    border: none;
}
"""
