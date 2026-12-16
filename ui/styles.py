"""Dark modern creative-studio theme (After Effects / DaVinci Resolve inspired)."""

COLORS = {
    "bg": "#0E1117",
    "panel": "#151922",
    "panel_alt": "#1B202C",
    "panel_hi": "#232A38",
    "border": "#262D3D",
    "text": "#E8EDF5",
    "text_dim": "#94A3B8",
    "text_faint": "#64748B",
    "accent": "#3B82F6",
    "accent_hi": "#60A5FA",
    "accent_dim": "#1E3A8A",
    "success": "#22C55E",
    "warning": "#F59E0B",
    "danger": "#EF4444",
    "purple": "#8B5CF6",
}

STYLESHEET = """
* {
    font-family: "Segoe UI", "Inter", Arial, sans-serif;
    font-size: 12px;
    color: #E8EDF5;
}
QMainWindow, QDialog {
    background: #0E1117;
}
QToolTip {
    background: #1F2633;
    color: #E8EDF5;
    border: 1px solid #334155;
    padding: 6px 9px;
    border-radius: 4px;
}

/* ---- Top Navigation & Menu Chrome ---- */
QMenuBar {
    background: #11151D;
    border-bottom: 1px solid #222938;
    padding: 1px 4px;
}
QMenuBar::item {
    padding: 5px 11px;
    background: transparent;
    border-radius: 4px;
    color: #CBD5E1;
}
QMenuBar::item:selected {
    background: #1E2534;
    color: #FFFFFF;
}
QLabel#MenuCredit {
    color: #8896AA;
    font-size: 11px;
    padding-left: 10px;
    padding-right: 14px;
}
QMenu {
    background: #191E2A;
    border: 1px solid #2D3648;
    border-radius: 6px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 24px 6px 18px;
    border-radius: 4px;
    color: #E2E8F0;
}
QMenu::item:selected {
    background: #2563EB;
    color: #FFFFFF;
}
QMenu::separator {
    height: 1px;
    background: #262D3D;
    margin: 4px 8px;
}

#TopBar {
    background: #131720;
    border-bottom: 1px solid #242B3A;
}
#LogoBadge {
    background: #1A202C;
    border: 1px solid #2B3447;
    border-radius: 7px;
    color: #E8EDF5;
    font-weight: 700;
    font-size: 14px;
    min-width: 34px;
    max-width: 34px;
    min-height: 34px;
    max-height: 34px;
}
#AppName {
    font-size: 14px;
    font-weight: 700;
    color: #F8FAFC;
    letter-spacing: 0.3px;
}
#AppTag {
    color: #64748B;
    font-size: 10.5px;
}

/* ---- Status Chips ---- */
#Chip {
    background: #1A202B;
    border: 1px solid #293142;
    border-radius: 10px;
    padding: 3px 10px;
    color: #94A3B8;
    font-size: 11px;
}
#ChipOk {
    background: #112A22;
    border: 1px solid #1E5A43;
    border-radius: 10px;
    padding: 3px 10px;
    color: #4ADE80;
    font-size: 11px;
}
#ChipWarn {
    background: #2D2212;
    border: 1px solid #5B421B;
    border-radius: 10px;
    padding: 3px 10px;
    color: #FBBF24;
    font-size: 11px;
}

/* ---- Buttons ---- */
QPushButton {
    background: #1E2432;
    border: 1px solid #2E374B;
    border-radius: 5px;
    padding: 5px 13px;
    min-height: 24px;
    color: #E2E8F0;
    font-weight: 500;
}
QPushButton:hover {
    background: #272F40;
    border-color: #3E4A63;
    color: #FFFFFF;
}
QPushButton:pressed {
    background: #191E2A;
}
QPushButton:disabled {
    color: #556072;
    background: #161A23;
    border-color: #212735;
}
QPushButton#PrimaryButton {
    background: #2563EB;
    border: 1px solid #3B82F6;
    color: #FFFFFF;
    font-weight: 600;
    padding: 6px 16px;
    min-height: 26px;
}
QPushButton#PrimaryButton:hover {
    background: #3B82F6;
    border-color: #60A5FA;
}
QPushButton#PrimaryButton:pressed {
    background: #1D4ED8;
}
QPushButton#PrimaryButton:disabled {
    background: #1A253D;
    border-color: #243354;
    color: #607294;
}
QPushButton#DangerButton {
    background: #351A1E;
    border: 1px solid #632A32;
    color: #FCA5A5;
}
QPushButton#DangerButton:hover {
    background: #472227;
    border-color: #843640;
}
QPushButton#GhostButton {
    background: #181D27;
    border: 1px solid #2A3244;
    color: #CBD5E1;
}
QPushButton#GhostButton:hover {
    background: #222938;
    border-color: #3B465E;
    color: #FFFFFF;
}
QPushButton#GhostButton:disabled {
    background: #141821;
    border-color: #202634;
    color: #525D70;
}
QPushButton#IconButton {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 4px 8px;
    min-height: 24px;
    color: #CBD5E1;
}
QPushButton#IconButton:hover {
    background: #232A38;
    border-color: #313B4E;
    color: #FFFFFF;
}
QPushButton#IconButton:checked {
    background: #1E3A6E;
    border-color: #3B82F6;
    color: #FFFFFF;
}
QPushButton#PlayButton {
    background: #2563EB;
    border: 1px solid #3B82F6;
    border-radius: 16px;
    min-width: 32px;
    max-width: 32px;
    min-height: 32px;
    max-height: 32px;
    padding: 0px;
    font-size: 13px;
    font-weight: 700;
    color: #FFFFFF;
}
QPushButton#PlayButton:hover {
    background: #3B82F6;
}
QPushButton#RecordButton {
    background: #DC2626;
    border: 1px solid #EF4444;
    border-radius: 5px;
    color: #FFFFFF;
    font-weight: 600;
    padding: 6px 16px;
    min-height: 26px;
}
QPushButton#RecordButton:hover {
    background: #EF4444;
    border-color: #F87171;
}
QPushButton#RecordButton:disabled {
    background: #261B1E;
    border-color: #3A2529;
    color: #7A585D;
}

/* ---- Panels, Cards & Welcome States ---- */
QFrame#Panel {
    background: #151922;
    border: 1px solid #242B3A;
    border-radius: 6px;
}
QFrame#Panel QWidget {
    background: #151922;
    color: #E8EDF5;
}
QScrollArea {
    background: #151922;
    border: none;
}
QScrollArea > QWidget > QWidget {
    background: #151922;
}
QFrame#PanelHeader {
    background: #181D28;
    border-bottom: 1px solid #242B3A;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
}
QLabel#PanelTitle {
    font-size: 11px;
    font-weight: 700;
    color: #94A3B8;
    letter-spacing: 1px;
}
QLabel#SectionTitle {
    font-size: 11px;
    font-weight: 700;
    color: #7C8B9E;
    letter-spacing: 0.9px;
    padding-top: 4px;
}
QLabel#Muted {
    color: #8896AA;
    font-size: 11.5px;
}
QLabel#DialogTitle {
    font-size: 18px;
    font-weight: 700;
    color: #F8FAFC;
}
QLabel#DialogSubtitle {
    color: #94A3B8;
    font-size: 12px;
}

QFrame#WelcomeStage {
    background: #0F131B;
    border: 1px solid #202736;
    border-radius: 6px;
}
QFrame#WelcomeCard {
    background: #151A24;
    border: 1px solid #273042;
    border-radius: 8px;
}
QFrame#WelcomeCard QWidget {
    background: transparent;
}
QLabel#WelcomeTitle {
    font-size: 20px;
    font-weight: 700;
    color: #F8FAFC;
    letter-spacing: 0.2px;
}
QLabel#WelcomeSubtitle {
    font-size: 12.5px;
    color: #94A3B8;
}
QFrame#DropZoneCard, QFrame#MediaDropZone {
    background: #131822;
    border: 1px dashed #334155;
    border-radius: 6px;
}
QFrame#MediaDropZone QWidget {
    background: transparent;
}

/* ---- Bottom Collapsible Workspace ---- */
QFrame#BottomWorkspace {
    background: #151922;
    border-top: 1px solid #262D3D;
}
QFrame#BottomHeaderStrip {
    background: #171C26;
    border-bottom: 1px solid #242B3A;
}
QPushButton#BottomTabBtn {
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    border-radius: 0px;
    padding: 5px 12px;
    min-height: 26px;
    color: #8E9CB0;
    font-weight: 600;
}
QPushButton#BottomTabBtn:hover {
    color: #E2E8F0;
    background: #1E2432;
}
QPushButton#BottomTabBtn:checked {
    color: #FFFFFF;
    background: #1B2230;
    border-bottom: 2px solid #3B82F6;
}
QPushButton#BottomCollapseBtn {
    background: #1C222E;
    border: 1px solid #2C3548;
    border-radius: 4px;
    padding: 3px 10px;
    min-height: 22px;
    color: #CBD5E1;
    font-size: 11px;
}
QPushButton#BottomCollapseBtn:hover {
    background: #252D3D;
    border-color: #3B82F6;
    color: #FFFFFF;
}

/* ---- Dock Tabs & Separators ---- */
QDockWidget {
    titlebar-close-icon: none;
    titlebar-normal-icon: none;
}
QDockWidget::title {
    background: #161B25;
    padding: 6px 10px;
    border-bottom: 1px solid #242B3A;
    color: #94A3B8;
    font-size: 11px;
    font-weight: 700;
}
QScrollArea#DialogScroll {
    background: transparent;
    border: none;
}
QScrollArea#DialogScroll > QWidget > QWidget {
    background: transparent;
}
QWidget#DialogFooter {
    background: #11151D;
    border-top: 1px solid #222938;
}
QLabel#Mono {
    font-family: "Cascadia Mono", "Consolas", monospace;
    color: #CBD5E1;
}
QLabel#TimeLabel {
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12.5px;
    font-weight: 600;
    color: #F8FAFC;
    background: #0D1016;
    border: 1px solid #262E3F;
    border-radius: 4px;
    padding: 3px 9px;
    min-width: 112px;
}
QLabel#TimeSub {
    font-family: "Cascadia Mono", "Consolas", monospace;
    color: #8896AA;
    font-size: 11px;
}

/* ---- Inputs & Dropdowns ---- */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {
    background: #0F131A;
    border: 1px solid #2B3345;
    border-radius: 4px;
    padding: 5px 8px;
    min-height: 22px;
    selection-background-color: #2563EB;
}
QComboBox {
    padding: 4px 26px 4px 9px;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus {
    border-color: #3B82F6;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
    background: #2563EB;
}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {
    color: #5B6678;
    background: #141820;
    border-color: #212735;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QComboBox QAbstractItemView {
    background: #1B202C;
    color: #E8EDF5;
    border: 1px solid #334155;
    selection-background-color: #2563EB;
    selection-color: #FFFFFF;
    outline: none;
    padding: 3px;
}
QComboBox QAbstractItemView::item {
    padding: 5px 10px;
    min-height: 22px;
}
QComboBox QAbstractItemView::item:hover {
    background: #262E3E;
    color: #FFFFFF;
}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {
    width: 15px;
    background: #1E2432;
    border: none;
}
QCheckBox::indicator {
    width: 14px;
    height: 14px;
    border-radius: 3px;
    border: 1px solid #475569;
    background: #0F131A;
}
QCheckBox::indicator:checked {
    background: #3B82F6;
    border-color: #60A5FA;
    image: none;
}
QCheckBox:disabled {
    color: #5B6678;
}

/* ---- Trees, Lists & Tables ---- */
QTreeWidget, QListWidget, QTableWidget {
    background: #12161F;
    border: none;
    outline: none;
    alternate-background-color: #161B25;
}
QTreeWidget::item, QListWidget::item {
    padding: 4px 6px;
    border-radius: 3px;
}
QTreeWidget::item:hover, QListWidget::item:hover {
    background: #1F2533;
}
QTreeWidget::item:selected, QListWidget::item:selected {
    background: #1E3A6E;
    color: #FFFFFF;
}
QHeaderView::section {
    background: #181D28;
    color: #94A3B8;
    border: none;
    border-right: 1px solid #242B3A;
    border-bottom: 1px solid #262D3D;
    padding: 5px 8px;
    font-size: 11px;
    font-weight: 600;
}
QTableWidget {
    gridline-color: #202634;
}

/* ---- Scrollbars & Splitters ---- */
QScrollBar:vertical {
    background: transparent;
    width: 9px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: #2E3647;
    border-radius: 4px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: #424E66;
}
QScrollBar:horizontal {
    background: transparent;
    height: 9px;
}
QScrollBar::handle:horizontal {
    background: #2E3647;
    border-radius: 4px;
    min-width: 24px;
}
QScrollBar::add-line, QScrollBar::sub-line {
    width: 0; height: 0;
}
QScrollBar::add-page, QScrollBar::sub-page {
    background: transparent;
}
QSplitter::handle {
    background: #1E2432;
}
QSplitter::handle:hover {
    background: #3B82F6;
}

/* ---- Scrubber Slider ---- */
QSlider::groove:horizontal {
    height: 4px;
    background: #262D3D;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: #3B82F6;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    width: 12px;
    margin: -5px 0;
    border-radius: 6px;
    background: #E2E8F0;
    border: 1px solid #60A5FA;
}
QSlider::handle:horizontal:hover {
    background: #FFFFFF;
}

/* ---- Tabs ---- */
QTabWidget::pane {
    border: 1px solid #242B3A;
    border-radius: 5px;
    background: #151922;
    top: -1px;
}
QTabBar::tab {
    background: #12161F;
    border: 1px solid #242B3A;
    border-top: 2px solid transparent;
    border-bottom: none;
    padding: 6px 14px;
    min-height: 24px;
    color: #8E9CB0;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background: #1A202D;
    border-top: 2px solid #3B82F6;
    color: #F8FAFC;
    font-weight: 600;
}
QTabBar::tab:hover {
    color: #E2E8F0;
    background: #181D28;
}

/* ---- Group Boxes & Progress ---- */
QGroupBox {
    border: 1px solid #252C3B;
    border-radius: 6px;
    margin-top: 14px;
    padding-top: 10px;
    font-weight: 600;
    color: #CBD5E1;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 5px;
    color: #94A3B8;
    font-size: 11px;
    letter-spacing: 0.5px;
}
QProgressBar {
    background: #0F131A;
    border: 1px solid #252C3B;
    border-radius: 4px;
    height: 7px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk {
    background: #3B82F6;
    border-radius: 3px;
}

QStatusBar {
    background: #11151D;
    border-top: 1px solid #222938;
    color: #8896AA;
}
QStatusBar QLabel {
    color: #8896AA;
}
QStatusBar::item { border: none; }
QWebEngineView {
    background: #090B0F;
    border: none;
}
QToolBar {
    background: #151922;
    border: none;
    spacing: 4px;
}
QToolBar#MainTopToolbar {
    background: #131720;
    border: none;
    padding: 0px;
    margin: 0px;
}
QTreeWidget#ExplorerTree::item {
    padding: 3px 4px;
}
QFrame#HSep {
    background: #242B3A;
    max-height: 1px;
    min-height: 1px;
    border: none;
}
QFrame#VSep {
    background: #242B3A;
    max-width: 1px;
    min-width: 1px;
    border: none;
}
"""
