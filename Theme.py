from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QTemporaryDir
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPalette, QTransform
from PySide6.QtWidgets import (QApplication, QCheckBox, QMenu, QMenuBar, QTabBar, QTabWidget,
                               QTreeWidgetItemIterator, QWidget)


COLOR_SCHEMES = {
    "system": Qt.ColorScheme.Unknown,
    "light": Qt.ColorScheme.Light,
    "dark": Qt.ColorScheme.Dark,
}

_ZONE_STATE_ROLE = Qt.ItemDataRole.UserRole + 2
_CORNER_RADIUS = 6
_CONTROL_ICONS = Path(__file__).resolve().parent / "extras" / "controls"
_CHEVRON_ROTATIONS = {"down": 0, "up": 180, "left": 90, "right": 270}


class FlatPopups(QObject):
    def eventFilter(self, widget, event):
        if (event.type() != QEvent.Type.Polish or not isinstance(widget, QWidget)
                or widget.windowType() != Qt.WindowType.Popup):
            return False

        # Set the hints before Qt creates the native popup window.
        widget.setWindowFlags(widget.windowFlags() | Qt.WindowType.FramelessWindowHint
                              | Qt.WindowType.NoDropShadowWindowHint)
        if isinstance(widget, QMenu):
            owner = widget.parentWidget()
            while isinstance(owner, QMenu):
                owner = owner.parentWidget()
            if isinstance(owner, (QMenuBar, QTabBar, QTabWidget)):
                widget.setProperty("squarePopup", True)
        return False


def _is_dark():
    return QApplication.palette().color(QPalette.ColorRole.Base).lightnessF() < 0.5


def apply_theme(app, mode):
    scheme = COLOR_SCHEMES[mode]
    hints = app.styleHints()
    hints.setColorScheme(scheme)
    if scheme == Qt.ColorScheme.Unknown:
        scheme = hints.colorScheme()
    dark = scheme == Qt.ColorScheme.Dark
    if dark:
        window, surface, alternate, button = "#202020", "#272727", "#2d2d2d", "#333333"
        text, muted, border = "#f3f3f3", "#a9a9a9", "#535353"
        accent, on_accent = "#60cdff", "#0c2430"
    else:
        window, surface, alternate, button = "#f3f3f3", "#ffffff", "#f7f7f7", "#fbfbfb"
        text, muted, border = "#1b1b1b", "#616161", "#aaaaaa"
        accent, on_accent = "#005fb8", "#ffffff"

    role = QPalette.ColorRole
    palette = app.style().standardPalette()
    colors = {
        role.Window: window,
        role.WindowText: text,
        role.Base: surface,
        role.AlternateBase: alternate,
        role.Text: text,
        role.Button: button,
        role.ButtonText: text,
        role.PlaceholderText: muted,
        role.Light: button,
        role.Midlight: alternate,
        role.Mid: border,
        role.Dark: border,
        role.Shadow: window,
        role.ToolTipBase: surface,
        role.ToolTipText: text,
        role.Accent: accent,
        role.Highlight: accent,
        role.HighlightedText: on_accent,
        role.Link: accent,
    }
    for color_role, color in colors.items():
        palette.setColor(color_role, QColor(color))
    for color_role in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, color_role, QColor(muted))
    app.setPalette(palette)
    stylesheet = (
        _widget_styles(dark)
        + _panel_style()
        + _navigation_bar_style("QMenuBar", "QMenuBar::item")
        + _navigation_bar_style("QTabBar", "QTabBar::tab:top")
        + _accent_button_style()
    )
    if stylesheet != app.styleSheet():
        app.setStyleSheet(stylesheet)


@lru_cache(maxsize=2)
def _chevron_images(dark):
    # Qt stylesheets accept image paths. Keep one temporary set per palette alive with the cache.
    fallback = {direction: f":/qt-project.org/styles/commonstyle/images/arrow-{direction}-16.png"
                for direction in _CHEVRON_ROTATIONS}
    image = QImage(str(_CONTROL_ICONS / "chevron.png"))
    directory = QTemporaryDir()
    if image.isNull() or not directory.isValid():
        return None, fallback

    image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(image.rect(), QColor("#e5e5e5" if dark else "#414141"))
    painter.end()

    paths = {}
    for direction, angle in _CHEVRON_ROTATIONS.items():
        path = Path(directory.filePath(f"{direction}.png"))
        if not image.transformed(QTransform().rotate(angle)).save(str(path)):
            return None, fallback
        paths[direction] = path.as_posix()
    return directory, paths


def _widget_styles(dark):
    hover = "#414141" if dark else "#eeeeee"
    pressed = "#292929" if dark else "#e4e4e4"
    progress = "#254d64" if dark else "#cfe8ff"
    divider = panel_border_color()
    mode = "dark" if dark else "light"
    _, chevrons = _chevron_images(dark)
    checkmark = (_CONTROL_ICONS / f"check-{mode}.png").as_posix()
    return f"""
        QPushButton, QToolButton[splitAction="true"], QLineEdit, QComboBox {{
            min-height: 18px;
            padding: 3px 8px;
            border: 1px solid palette(mid);
            border-radius: {_CORNER_RADIUS}px;
        }}
        QPushButton, QToolButton[splitAction="true"], QComboBox {{ background: palette(button); }}
        QLineEdit {{ background: palette(base); }}
        QPushButton:hover:enabled, QToolButton[splitAction="true"]:hover:enabled,
        QComboBox:hover:enabled {{
            background: {hover};
        }}
        QPushButton:pressed:enabled, QToolButton[splitAction="true"]:pressed:enabled {{
            background: {pressed};
        }}
        QPushButton:focus, QToolButton[splitAction="true"]:focus, QComboBox:focus,
        QLineEdit:focus {{ border-color: palette(highlight); }}
        QPushButton:disabled, QToolButton[splitAction="true"]:disabled, QComboBox:disabled,
        QLineEdit:disabled {{
            background: palette(window);
            border-color: {divider};
        }}
        QComboBox {{ padding-right: 24px; combobox-popup: 0; }}
        QComboBox::drop-down, QToolButton[splitAction="true"]::menu-button {{
            subcontrol-origin: border;
            width: 22px;
            border: 0;
        }}
        QComboBox::down-arrow, QToolButton[splitAction="true"]::menu-arrow {{
            image: url("{chevrons['down']}");
            width: 12px;
            height: 12px;
        }}
        QComboBox QAbstractItemView, QComboBox QAbstractItemView:focus {{
            background: palette(base);
            border: 1px solid {divider};
            border-radius: {_CORNER_RADIUS}px;
            padding: 3px;
            selection-background-color: palette(highlight);
            selection-color: palette(highlighted-text);
        }}
        QComboBox QAbstractItemView::item {{ min-height: 20px; padding: 2px 6px; }}
        QComboBox QAbstractItemView::item:hover:!selected {{
            background: {hover};
            color: palette(text);
        }}
        QComboBox QAbstractItemView::item:selected {{
            background: palette(highlight);
            color: palette(highlighted-text);
        }}
        QCheckBox {{ spacing: 6px; }}
        QCheckBox::indicator {{
            width: 14px;
            height: 14px;
            border: 1px solid palette(mid);
            border-radius: {_CORNER_RADIUS}px;
            background: palette(base);
        }}
        QCheckBox::indicator:hover, QCheckBox::indicator:focus {{ border-color: palette(highlight); }}
        QCheckBox::indicator:checked {{
            background: palette(highlight);
            border-color: palette(highlight);
            image: url("{checkmark}");
        }}
        QCheckBox::indicator:disabled {{ border-color: {divider}; }}
        QCheckBox::indicator:checked:disabled {{ background: palette(placeholder-text); }}
        QCheckBox::indicator:unchecked:disabled {{ background: palette(window); }}
        QTreeView, QTableView, QListView, QTextEdit, QPlainTextEdit {{
            border: 1px solid {divider};
            border-radius: {_CORNER_RADIUS}px;
        }}
        QTreeView:focus, QTableView:focus, QListView:focus, QTextEdit:focus, QPlainTextEdit:focus {{
            border-color: palette(highlight);
        }}
        EcuZoneTreeViewWidget {{ border: 0; }}
        EcuZoneTreeViewWidget::item {{ padding: 2px 6px; }}
        EcuZoneTreeViewWidget QLineEdit, EcuZoneTreeViewWidget QComboBox,
        EcuZoneTreeViewWidget QCheckBox {{ margin: 2px 6px; }}
        QHeaderView::section {{
            background: palette(window);
            border: 0;
            border-right: 1px solid {divider};
            border-bottom: 1px solid {divider};
            padding: 4px 8px;
        }}
        QMenu, QToolTip {{
            border: 1px solid {divider};
            border-radius: {_CORNER_RADIUS}px;
            padding: 3px;
        }}
        QMenu {{ background: palette(base); }}
        QMenu::item:selected {{
            background: palette(highlight);
            color: palette(highlighted-text);
            border-radius: {_CORNER_RADIUS}px;
        }}
        QMenu[squarePopup="true"], QMenu[squarePopup="true"]::item:selected {{ border-radius: 0; }}
        QProgressBar {{
            min-height: 18px;
            background: palette(window);
            border: 1px solid {divider};
            border-radius: {_CORNER_RADIUS}px;
            text-align: center;
        }}
        QProgressBar::chunk {{
            background: {progress};
            border-radius: {_CORNER_RADIUS}px;
        }}
        QTabBar QToolButton {{
            background: palette(button);
            border: 1px solid {divider};
            border-radius: 0;
        }}
        QScrollBar {{
            background: palette(window);
            border: 0;
            border-radius: {_CORNER_RADIUS}px;
        }}
        QScrollBar:vertical {{ width: 14px; margin: 16px 0; }}
        QScrollBar:horizontal {{ height: 14px; margin: 0 16px; }}
        QScrollBar::handle {{
            background: palette(mid);
            border-radius: {_CORNER_RADIUS}px;
        }}
        QScrollBar::handle:vertical {{ min-height: 20px; }}
        QScrollBar::handle:horizontal {{ min-width: 20px; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
        QScrollBar::add-line, QScrollBar::sub-line {{
            subcontrol-origin: margin;
            border-radius: {_CORNER_RADIUS}px;
        }}
        QScrollBar::add-line:hover, QScrollBar::sub-line:hover,
        QTabBar QToolButton:hover:enabled {{ background: palette(base); }}
        QScrollBar::sub-line:vertical {{ subcontrol-position: top; height: 16px; }}
        QScrollBar::add-line:vertical {{ subcontrol-position: bottom; height: 16px; }}
        QScrollBar::sub-line:horizontal {{ subcontrol-position: left; width: 16px; }}
        QScrollBar::add-line:horizontal {{ subcontrol-position: right; width: 16px; }}
        QScrollBar::up-arrow, QScrollBar::down-arrow, QScrollBar::left-arrow, QScrollBar::right-arrow,
        QTabBar QToolButton::up-arrow, QTabBar QToolButton::down-arrow,
        QTabBar QToolButton::left-arrow, QTabBar QToolButton::right-arrow {{ width: 10px; height: 10px; }}
        QScrollBar::up-arrow, QTabBar QToolButton::up-arrow {{ image: url("{chevrons['up']}"); }}
        QScrollBar::down-arrow, QTabBar QToolButton::down-arrow {{ image: url("{chevrons['down']}"); }}
        QScrollBar::left-arrow, QTabBar QToolButton::left-arrow {{ image: url("{chevrons['left']}"); }}
        QScrollBar::right-arrow, QTabBar QToolButton::right-arrow {{ image: url("{chevrons['right']}"); }}
        QTabWidget::pane {{ border: 0; }}
        QTabBar::tab:left {{
            background: palette(window);
            border: 1px solid transparent;
            border-radius: 0;
            padding: 6px;
        }}
        QTabBar::tab:left:hover {{ background: palette(button); }}
        QTabBar::tab:left:selected {{
            background: palette(base);
            border-color: palette(highlight);
        }}
    """


def _accent_button_style():
    if _is_dark():
        background, hover, pressed, text = "#60cdff", "#7bd6ff", "#4eb8e6", "#0c2430"
        focus = "#f3f3f3"
    else:
        background, hover, pressed, text = "#005fb8", "#0d6bc0", "#004e98", "#ffffff"
        focus = "#1b1b1b"
    return f"""
        QPushButton[primaryAction="true"]:enabled {{
            background-color: {background};
            color: {text};
            border: 2px solid transparent;
            border-radius: {_CORNER_RADIUS}px;
            padding: 3px 12px;
            font-weight: 600;
        }}
        QPushButton[primaryAction="true"]:hover:enabled {{ background-color: {hover}; }}
        QPushButton[primaryAction="true"]:pressed:enabled {{ background-color: {pressed}; }}
        QPushButton[primaryAction="true"]:focus:enabled {{ border-color: {focus}; }}
    """


def panel_border_color():
    return "#3d3d3d" if _is_dark() else "#d7d7d7"


def _navigation_bar_style(bar, item):
    divider = panel_border_color()
    return f"""
        {bar} {{
            background-color: palette(window);
            border-bottom: 1px solid {divider};
            padding-bottom: 1px;
        }}
        {item} {{
            background-color: transparent;
            border: 1px solid transparent;
            border-radius: 0;
            padding: 4px 12px;
        }}
        {item}:enabled:selected, {item}:enabled:pressed {{
            background-color: palette(base);
            border-color: palette(highlight);
        }}
        {item}:enabled:!selected:!pressed:hover {{
            background-color: palette(button);
        }}
    """


def _panel_style():
    outline = "#373737" if _is_dark() else "#e4e4e4"
    return f"""
        QFrame[sectionPanel="true"], EcuZoneTreeView::pane {{
            background-color: palette(base);
            border: 1px solid {outline};
            border-radius: {_CORNER_RADIUS}px;
        }}
        QLabel[sectionHeading="true"] {{
            color: palette(window-text);
            font-weight: 600;
        }}
    """


_STATE_COLORS = {
    # Each entry contains foreground and background pairs for light and dark.
    "group": (("#27465f", "#e7f0f8"), ("#c7e1fb", "#293c4b")),
    "changed": (("#004a83", "#dceeff"), ("#c6e8ff", "#173e58")),
    "warning": (("#634700", "#fff1cd"), ("#ffdf95", "#473815")),
    "error": (("#950e20", "#fce4e7"), ("#ffc9cf", "#512b32")),
    "success": (("#14632c", "#e2f2e7"), ("#a9ebbb", "#254431")),
}


def _state_colors(state):
    light, dark = _STATE_COLORS[state]
    return dark if _is_dark() else light


def set_zone_row_state(item, state=None):
    item.setData(0, _ZONE_STATE_ROLE, state)
    if state is None:
        text, background = QBrush(), QBrush()
    else:
        foreground, fill = _state_colors(state)
        text, background = QBrush(QColor(foreground)), QBrush(QColor(fill))
    for column in range(item.treeWidget().columnCount()):
        item.setForeground(column, text)
        item.setBackground(column, background)


def set_zone_editor_state(widget, state=None, base_style=""):
    widget.setProperty("zoneThemeState", state)
    if base_style:
        widget.setProperty("zoneThemeBaseStyle", base_style)
    style = base_style
    if state is not None:
        text, background = _state_colors(state)
        border = "palette(highlight)" if state == "changed" else text
        if isinstance(widget, QCheckBox):
            check_mode = "light" if _is_dark() else "dark"
            checkmark = (_CONTROL_ICONS / f"check-{check_mode}.png").as_posix()
            style += f"""
                QCheckBox::indicator {{ background-color: {background}; border-color: {border}; }}
                QCheckBox::indicator:checked {{ image: url("{checkmark}"); }}
            """
        else:
            style += f"""
                QWidget[zoneThemeState="{state}"] {{
                    color: {text}; background-color: {background}; border-color: {border};
                }}
            """
    if widget.styleSheet() != style:
        widget.setStyleSheet(style)


def refresh_zone_row_colors(tree):
    iterator = QTreeWidgetItemIterator(tree)
    while (item := iterator.value()) is not None:
        state = item.data(0, _ZONE_STATE_ROLE)
        if state is not None:
            set_zone_row_state(item, state)
        iterator += 1


def set_status_style(widget, state=None, base_style=""):
    widget.setProperty("statusThemeState", state)
    widget.setProperty("statusThemeBaseStyle", base_style)
    style = base_style
    if state is not None:
        color, _ = _state_colors(state)
        style += f"color: {color};"
    if widget.styleSheet() != style:
        widget.setStyleSheet(style)


def refresh_widget_colors(app):
    for widget in app.allWidgets():
        if state := widget.property("zoneThemeState"):
            set_zone_editor_state(widget, state, widget.property("zoneThemeBaseStyle") or "")
        if state := widget.property("statusThemeState"):
            set_status_style(widget, state, widget.property("statusThemeBaseStyle") or "")
