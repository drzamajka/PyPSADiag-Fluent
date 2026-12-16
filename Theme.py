import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory, QTreeWidgetItemIterator


COLOR_SCHEMES = {
    "system": Qt.ColorScheme.Unknown,
    "light": Qt.ColorScheme.Light,
    "dark": Qt.ColorScheme.Dark,
}

_ZONE_STATE_ROLE = Qt.ItemDataRole.UserRole + 2


def _is_dark():
    return QApplication.palette().color(QPalette.ColorRole.Base).lightnessF() < 0.5


def apply_theme(app, mode):
    scheme = COLOR_SCHEMES[mode]
    hints = app.styleHints()
    if sys.platform == "win32" and sys.getwindowsversion().build >= 22000:
        if app.style().objectName() != "windows11":
            native_style = QStyleFactory.create("windows11")
            if native_style is not None:
                app.setStyle(native_style)
        if app.style().objectName() == "windows11":
            hints.setColorScheme(scheme)
            return

    if app.style().objectName() != "fusion":
        app.setStyle(QStyleFactory.create("Fusion"))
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
        role.Mid: border,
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


def accent_button_style():
    if _is_dark():
        background, hover, pressed, text = "#60cdff", "#7bd6ff", "#4eb8e6", "#0c2430"
        focus = "#f3f3f3"
    else:
        background, hover, pressed, text = "#005fb8", "#0d6bc0", "#004e98", "#ffffff"
        focus = "#1b1b1b"
    return f"""
        QPushButton:enabled {{
            background-color: {background};
            color: {text};
            border: 2px solid transparent;
            border-radius: 5px;
            padding: 3px 12px;
            font-weight: 600;
        }}
        QPushButton:hover:enabled {{ background-color: {hover}; }}
        QPushButton:pressed:enabled {{ background-color: {pressed}; }}
        QPushButton:focus:enabled {{ border-color: {focus}; }}
    """


def panel_border_color():
    return "#3d3d3d" if _is_dark() else "#d7d7d7"


def navigation_bar_style(bar, item, *, item_divider=True):
    divider = panel_border_color()
    item_border = divider if item_divider else "transparent"
    return f"""
        {bar} {{
            background-color: palette(window);
            border-bottom: 1px solid {divider};
        }}
        {item} {{
            background-color: palette(window);
            border: 0;
            border-bottom: 1px solid {item_border};
            border-radius: 0;
            padding: 4px 12px;
        }}
        {item}:enabled:selected, {item}:enabled:pressed {{
            background-color: palette(base);
            border-bottom: 2px solid palette(highlight);
            padding-bottom: 3px;
        }}
        {item}:enabled:!selected:!pressed:hover {{
            background-color: palette(button);
        }}
    """


def panel_style():
    return f"""
        QGroupBox {{
            background-color: palette(base);
            border: 1px solid {panel_border_color()};
            border-radius: 8px;
            margin-top: 0.6em;
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            subcontrol-position: top left;
            left: 8px;
            padding: 0 4px;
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
        style += f"color: {text}; background-color: {background};"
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
