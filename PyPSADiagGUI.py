"""
   PyPSADiagGUI.py

   Copyright (C) 2024 - 2025 Marc Postema (mpostema09 -at- gmail.com)

   This program is free software; you can redistribute it and/or
   modify it under the terms of the GNU General Public License
   as published by the Free Software Foundation; either version 2
   of the License, or (at your option) any later version.

   This program is distributed in the hope that it will be useful,
   but WITHOUT ANY WARRANTY; without even the implied warranty of
   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
   GNU General Public License for more details.

   You should have received a copy of the GNU General Public License
   along with this program; if not, write to the Free Software
   Foundation, Inc., 59 Temple Place - Suite 330, Boston, MA 02111-1307, USA.
   Or, point your browser to http://www.gnu.org/copyleft/gpl.html
"""

import os, json, sys
from datetime import datetime
from PySide6.QtCore import Qt, QSize, Slot, QRegularExpression, QSettings, QTimer
from PySide6.QtGui import (QAction, QActionGroup, QFontDatabase, QIcon,
    QRegularExpressionValidator, QTextLayout, QTextOption)
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMenu, QMenuBar, QPushButton, QSizePolicy,
    QSplitter, QStatusBar, QStyle, QStyleOptionButton,
    QStyleOptionMenuItem, QStyleOptionToolButton, QTextEdit, QToolButton, QVBoxLayout, QWidget)

from AppPaths import CONFIG_DIR
from EcuZoneTreeView  import EcuZoneTreeView
from HistoryLineEdit import HistoryLineEdit
from SectionPanel import SectionPanel
from Theme import COLOR_SCHEMES, apply_theme, refresh_widget_colors, refresh_zone_row_colors
from i18n import i18n
from version import VERSION


SIDE_PANEL_WIDTH = 224


def wrap_text(text, font, width):
    layout = QTextLayout(text, font)
    textOption = QTextOption()
    textOption.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(textOption)
    # QTextLayout offsets are UTF-16 code units, even for supplementary characters.
    encoded = text.encode("utf-16-le")
    lines = []
    layout.beginLayout()
    while (line := layout.createLine()).isValid():
        line.setLineWidth(max(1, width))
        start = line.textStart() * 2
        end = start + line.textLength() * 2
        lines.append(encoded[start:end].decode("utf-16-le").rstrip())
    layout.endLayout()
    return "\n".join(lines)


def set_wrapped_text(button, text, width):
    style = button.style()
    if isinstance(button, QToolButton):
        option = QStyleOptionToolButton()
        button.initStyleOption(option)
        option.rect.setWidth(width)
        area = style.subControlRect(QStyle.ComplexControl.CC_ToolButton, option,
                                    QStyle.SubControl.SC_ToolButton, button)
        textWidth = area.width() - style.pixelMetric(QStyle.PixelMetric.PM_ButtonMargin, option, button)
    else:
        option = QStyleOptionButton()
        option.initFrom(button)
        option.text = text
        option.rect.setWidth(width)
        area = (QStyle.SubElement.SE_CheckBoxContents if isinstance(button, QCheckBox)
                else QStyle.SubElement.SE_PushButtonContents)
        textWidth = style.subElementRect(area, option, button).width()
    button.setText(wrap_text(text, button.font(), textWidth))
    button.setAccessibleName(text)


class _ZoneFileMenu(QMenu):
    def showEvent(self, event):
        super().showEvent(event)
        button = self.parentWidget()
        right = button.mapToGlobal(button.rect().topRight()).x()
        available = button.screen().availableGeometry()
        x = right - self.width() + 1
        x = max(available.left(), min(x, available.right() - self.width() + 1))
        self.move(x, self.y())


class PyPSADiagGUI(object):
    currentDir = os.path.dirname(os.path.abspath(__file__))

    def setCurrentCSVFile(self, path: str):
        filename = os.path.basename(path)
        width = self.filePanel.content_width()
        self.currentCSVLabel.setText(wrap_text(filename, self.currentCSVLabel.font(), width))
        self.currentCSVLabel.setAccessibleName(filename)
        self.currentCSVLabel.setToolTip(path)
        self.currentCSVLabel.setVisible(bool(path))

    def setupGUI(self, app: QApplication, MainWindow, scan: bool(), lang_code: str, settings: QSettings):
        self.app = app
        self.settings = settings
        self.themeMode = self.settings.value("appearance/theme", "system", str)
        if self.themeMode not in COLOR_SCHEMES:
            self.themeMode = "system"
        app.setStyle("Fusion")
        apply_theme(app, self.themeMode)
        if not MainWindow.objectName():
            MainWindow.setObjectName(u"MainWindow")
        MainWindow.resize(1200, 750)
        MainWindow.setWindowTitle("PyPSADiag Fluent")
        self.centralwidget = QWidget(MainWindow)

        self.command = HistoryLineEdit()
        self.output = QTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))

        self.syncZoneFiles = QPushButton()

        self.sendCommand = QPushButton()
        self.openCSVFile = QPushButton()
        self.saveCSVFile = QPushButton()

        self.diagtoolTypeComboBox = QComboBox()
        self.canPinsComboBox = QComboBox()
        self.wsIpInput = QLineEdit()
        self.portNameComboBox = QComboBox()
        self.ConnectPort = QPushButton()
        self.ConnectPort.setProperty("primaryAction", True)
        self.SearchConnectPort = QPushButton()

        self.DisconnectPort = QPushButton()
        self.openZoneFile = QToolButton()
        self.openZoneFile.setProperty("splitAction", True)
        self.openZoneFile.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.openZoneFile.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.recentZoneMenu = _ZoneFileMenu(self.openZoneFile)
        self.recentZoneMenu.setToolTipsVisible(True)
        self.recentZoneMenu.aboutToShow.connect(self.populateRecentZoneMenu)
        self.recentZoneFiles = []
        self.ecuComboBox = QComboBox()
        self.ecuKeyComboBox = QComboBox()
        self.readZone = QPushButton()
        self.readZone.setProperty("primaryAction", True)
        self.writeZone = QPushButton()
        self.flashEcu = QPushButton()
        self.rebootEcu = QPushButton()
        self.readEcuFaults = QPushButton()
        self.clearEcuFaults = QPushButton()
        self.disableEcoMode = QPushButton()
        self.disableEcoMode.setVisible(False)
        self.writeSecureTraceability = QCheckBox()
        self.virginWriteZone = QCheckBox()
        self.hideNoResponseZone = QCheckBox()
#        self.useSketchSeedGenerator = QCheckBox()
        self.ecuTxRxLabel = QLabel()
        self.statusbar = QStatusBar()
        self.statusbar.messageChanged.connect(self.statusbarMessageChanged)
        appIconLabel = QLabel()
        iconSize = self.statusbar.style().pixelMetric(QStyle.PixelMetric.PM_SmallIconSize)
        appIconLabel.setPixmap(
            app.windowIcon().pixmap(QSize(iconSize, iconSize), MainWindow.devicePixelRatio())
        )
        self.statusbar.addPermanentWidget(appIconLabel)
        self.statusbar.addPermanentWidget(self.ecuTxRxLabel)

        self.searchZoneLineEdit = QLineEdit()
        self.searchZoneLineEdit.setClearButtonEnabled(True)

        self.treeView = EcuZoneTreeView(None)
        if scan:
            self.scanTreeView = EcuZoneTreeView(None)

        ###################################################
        # Fill Diagnostic-Tool Combobox
        self.diagtoolTypeComboBox.addItem("Arduino", "serial")
        self.diagtoolTypeComboBox.addItem("ELM327", "bluetooth")
        if sys.platform == "win32":
            self.diagtoolTypeComboBox.addItem("VCI", "vci")
        self.diagtoolTypeComboBox.addItem("Websocket", "websocket")

        ip_regex = QRegularExpression(r"^(\d{1,3}\.){3}\d{1,3}$")
        self.wsIpInput.setValidator(QRegularExpressionValidator(ip_regex))
        self.wsIpInput.setMaxLength(15)
        fm = self.wsIpInput.fontMetrics()
        self.wsIpInput.setMinimumWidth(fm.horizontalAdvance("0" * 15) + 24)
        self.wsIpInput.setText("192.168.100.1")
        self.wsIpInput.setVisible(False)

        # Fill CAN Pins Combobox (VCI only)
        self.canPinsComboBox.addItem("Pins 3/8 (AEE)", "DIAG")
        self.canPinsComboBox.addItem("Pins 6/14 (NEA)", "IS")
        self.canPinsComboBox.setVisible(False)
        ###################################################

        ###################################################
        # Setup Menu bar
        self.mainMenu = QMenuBar()
        self.mainMenu.setNativeMenuBar(False)
        self.commandsMenu = self.mainMenu.addMenu("")
        self.languageMenu = self.mainMenu.addMenu("")
        self.themeMenu = self.mainMenu.addMenu("")
        self.themeActionGroup = QActionGroup(self.themeMenu)
        self.themeActions = {}
        for mode in COLOR_SCHEMES:
            action = self.themeMenu.addAction("")
            action.setActionGroup(self.themeActionGroup)
            action.setCheckable(True)
            action.setChecked(mode == self.themeMode)
            action.setData(mode)
            self.themeActions[mode] = action
        self.themeActionGroup.triggered.connect(self.changeTheme)

        self.languageActionGroup = QActionGroup(self.languageMenu)

        self.disableEcoModeAction = QAction(self.commandsMenu)
        self.commandsMenu.addAction(self.disableEcoModeAction)

        from DiagnosticCommunication import ENGINE_ROUTINES
        self.engineRoutinesMenu = self.commandsMenu.addMenu("Engine routines")
        self.engineRoutineActions = {}
        for key, (title, _, _, _) in ENGINE_ROUTINES.items():
            action = self.engineRoutinesMenu.addAction(title)
            self.engineRoutineActions[key] = action

        self.visioparkCalibrationAction = QAction(self.commandsMenu)
        self.commandsMenu.addAction(self.visioparkCalibrationAction)

        self.bruteforceKeyAction = QAction(self.commandsMenu)
        self.commandsMenu.addAction(self.bruteforceKeyAction)

        self.canFrameSnifferAction = QAction(self.commandsMenu)
        self.commandsMenu.addAction(self.canFrameSnifferAction)
        ###################################################

        ###################################################
        # Setup languages
        self.setupLanguages(lang_code)
        ###################################################

        connectionLayout = QVBoxLayout()
        self.connectionPanel = SectionPanel(connectionLayout)
        adapterLayout = QHBoxLayout()
        adapterLayout.addWidget(self.diagtoolTypeComboBox)
        adapterLayout.addWidget(self.canPinsComboBox)
        adapterLayout.addWidget(self.portNameComboBox, 1)
        adapterLayout.addWidget(self.wsIpInput, 1)
        connectionLayout.addLayout(adapterLayout)

        connectionActions = QHBoxLayout()
        connectionActions.addWidget(self.SearchConnectPort)
        connectionActions.addWidget(self.ConnectPort)
        connectionActions.addWidget(self.DisconnectPort)
        connectionActions.addWidget(self.disableEcoMode)
        connectionActions.addStretch()
        connectionLayout.addLayout(connectionActions)

        self.fileLayout = QGridLayout()
        self.fileLayout.setAlignment(Qt.AlignTop)
        self.filePanel = SectionPanel(self.fileLayout)
        self.filePanel.setFixedWidth(SIDE_PANEL_WIDTH)
        self.fileLayout.addWidget(self.openCSVFile, 0, 0)
        self.fileLayout.addWidget(self.saveCSVFile, 0, 1)
        self.fileLayout.addWidget(self.syncZoneFiles, 1, 0, 1, 2)
        self.currentCSVLabel = QLabel()
        self.currentCSVLabel.setTextFormat(Qt.TextFormat.PlainText)
        self.currentCSVLabel.setWordWrap(True)
        self.currentCSVLabel.hide()
        self.fileLayout.addWidget(self.currentCSVLabel, 2, 0, 1, 2)
        self.fileLayout.setColumnStretch(0, 1)
        self.fileLayout.setColumnStretch(1, 1)

        headerLayout = QHBoxLayout()
        headerLayout.setSpacing(12)
        headerLayout.addWidget(self.connectionPanel, 1)
        headerLayout.addWidget(self.filePanel)

        searchLayout = QHBoxLayout()
        searchLayout.addWidget(self.searchZoneLineEdit, 1)
        searchLayout.addWidget(self.hideNoResponseZone)
        treeLayout = QVBoxLayout()
        treeLayout.addLayout(searchLayout)
        treeLayout.addWidget(self.treeView, 1)

        self.zoneButtons = QHBoxLayout()
        self.zoneButtons.addWidget(self.readZone, 1)
        self.zoneButtons.addWidget(self.writeZone, 1)
        zonePanel = QWidget()
        zonePanel.setFixedWidth(SIDE_PANEL_WIDTH)
        zoneActions = QVBoxLayout(zonePanel)
        zoneActions.setContentsMargins(0, 0, 0, 0)
        for comboBox in (self.ecuComboBox, self.ecuKeyComboBox):
            comboBox.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            comboBox.currentTextChanged.connect(comboBox.setToolTip)
        zoneActions.addWidget(self.openZoneFile)
        zoneActions.addWidget(self.ecuComboBox)
        zoneActions.addWidget(self.ecuKeyComboBox)
        zoneActions.addLayout(self.zoneButtons)
        zoneActions.addWidget(self.flashEcu)
        zoneActions.addWidget(self.readEcuFaults)
        zoneActions.addWidget(self.clearEcuFaults)
        zoneActions.addWidget(self.rebootEcu)
        zoneActions.addWidget(self.virginWriteZone)
        zoneActions.addWidget(self.writeSecureTraceability)
        zoneActions.addStretch()

        zones = QWidget()
        zonesLayout = QHBoxLayout(zones)
        zonesLayout.setContentsMargins(0, 0, 0, 0)
        zonesLayout.setSpacing(12)
        zonesLayout.addLayout(treeLayout, 1)
        zonesLayout.addWidget(zonePanel)

        logLayout = QVBoxLayout()
        self.logPanel = SectionPanel(logLayout)
        logLayout.addWidget(self.output, 1)
        commandLayout = QHBoxLayout()
        commandLayout.addWidget(self.command, 1)
        commandLayout.addWidget(self.sendCommand)
        logLayout.addLayout(commandLayout)

        workspace = QSplitter(Qt.Orientation.Vertical)
        workspace.setChildrenCollapsible(False)
        workspace.addWidget(zones)
        workspace.addWidget(self.logPanel)
        workspace.setSizes([420, 190])

        if scan:
            scanWorkspace = QSplitter(Qt.Orientation.Horizontal)
            scanWorkspace.addWidget(self.scanTreeView)
            scanWorkspace.addWidget(workspace)
            scanWorkspace.setSizes([300, 900])
            workspace = scanWorkspace

        mainLayout = QVBoxLayout(self.centralwidget)
        mainLayout.setSpacing(12)
        mainLayout.setContentsMargins(16, 8, 16, 12)
        mainLayout.addLayout(headerLayout)
        mainLayout.addWidget(workspace, 1)

        # Set Menu- and Status-Bar
        self.statusbarText = f"PyPSADiag Fluent {VERSION} - Copyright \u00A9 {datetime.now().year} by Barracuda09"
        self.statusbar.showMessage(self.statusbarText)
        MainWindow.setMenuBar(self.mainMenu)
        MainWindow.setStatusBar(self.statusbar)

        self.themeRefresh = QTimer(MainWindow)
        self.themeRefresh.setSingleShot(True)
        self.themeRefresh.timeout.connect(self.refreshTheme)
        app.styleHints().colorSchemeChanged.connect(self.themeRefresh.start)
        self.translateGUI()

        MainWindow.setCentralWidget(self.centralwidget)

    def changeTheme(self, action):
        self.themeMode = action.data()
        self.settings.setValue("appearance/theme", self.themeMode)
        self.refreshTheme()

    def refreshTheme(self):
        apply_theme(self.app, self.themeMode)
        self.themeRefresh.stop()
        self.translateSidePanel()
        for treeView in self.centralwidget.findChildren(EcuZoneTreeView):
            for index in range(treeView.count()):
                refresh_zone_row_colors(treeView.widget(index))
        refresh_widget_colors(self.app)

    @Slot()
    def statusbarMessageChanged(self, message):
        if not message:
            self.statusbar.showMessage(self.statusbarText)

    def setupLanguages(self, lang_code: str):
        languagesPath = CONFIG_DIR / "i18n/Languages.json"
        flagsPath = os.path.join(self.currentDir, "i18n", "flags")

        # Read the languages from json file
        file = open(languagesPath, 'r', encoding='utf-8')
        jsonFile = file.read()
        languagesList = json.loads(jsonFile.encode("utf-8"))
        # build list
        languages = []
        for language in languagesList:
            languages.append((language ,languagesList[language]["name"]))

        for code, name in languages:
            iconPath = os.path.join(flagsPath, f"{code}.png")

            action = self.languageMenu.addAction(QIcon(iconPath), name)
            action.setActionGroup(self.languageActionGroup)
            action.setCheckable(True)
            action.setData([code, name, iconPath])
            if lang_code == code:
                action.setChecked(True)

    def translateGUI(self):
        self.filePanel.set_title(i18n().tr("File"))
        self.connectionPanel.set_title(i18n().tr("Connection"))
        self.logPanel.set_title(i18n().tr("Diagnostic Log"))
        self.sendCommand.setText(i18n().tr("Send Command"))
        self.ConnectPort.setText(i18n().tr("Connect"))
        self.SearchConnectPort.setText(i18n().tr("Search"))
        self.DisconnectPort.setText(i18n().tr("Disconnect"))
        self.translateSidePanel()
        self.disableEcoMode.setText(i18n().tr("Disable Eco Mode"))
        self.hideNoResponseZone.setText(i18n().tr("Hide 'No Response' Zones"))
#        self.useSketchSeedGenerator.setText(i18n().tr("Use Sketch Seed Generator"))
        self.searchZoneLineEdit.setPlaceholderText(i18n().tr("Search Zones..."))
        self.setEcuTxRxText("-", "-", "-")

        # -- Translate Menu --
        self.commandsMenu.setTitle(i18n().tr("ECU Commands"))
        self.disableEcoModeAction.setText(i18n().tr("Disable Eco Mode"))
        self.visioparkCalibrationAction.setText(i18n().tr("Visiopark Calibration"))
        self.bruteforceKeyAction.setText(i18n().tr("Bruteforce ECU Key..."))
        self.canFrameSnifferAction.setText(i18n().tr("PIN Extractor"))
        self.languageMenu.setTitle(i18n().tr("Language"))
        self.themeMenu.setTitle(i18n().tr("Theme"))
        self.themeActions["system"].setText(i18n().tr("System"))
        self.themeActions["light"].setText(i18n().tr("Light"))
        self.themeActions["dark"].setText(i18n().tr("Dark"))

    def translateSidePanel(self):
        fileWidth = self.filePanel.content_width()
        fileButtonWidth = (fileWidth - self.fileLayout.horizontalSpacing()) // 2
        zoneButtonWidth = (SIDE_PANEL_WIDTH - self.zoneButtons.spacing()) // 2
        set_wrapped_text(self.openCSVFile, i18n().tr("Open CSV File"), fileButtonWidth)
        set_wrapped_text(self.saveCSVFile, i18n().tr("Write CSV File"), fileButtonWidth)
        set_wrapped_text(self.syncZoneFiles, i18n().tr("Sync Zone Files"), fileWidth)
        self.setCurrentCSVFile(self.currentCSVLabel.toolTip())
        set_wrapped_text(self.readZone, i18n().tr("Read"), zoneButtonWidth)
        set_wrapped_text(self.writeZone, i18n().tr("Write"), zoneButtonWidth)
        self.updateZoneFileButton()
        for button, text in (
            (self.flashEcu, i18n().tr("Flash CAL/ULP")),
            (self.rebootEcu, i18n().tr("Reboot ECU")),
            (self.readEcuFaults, i18n().tr("Read ECU Faults") + " " + i18n().tr("(DTC)")),
            (self.clearEcuFaults, i18n().tr("Clear ECU Faults") + " " + i18n().tr(" (DTC)").strip()),
            (self.writeSecureTraceability, i18n().tr("Write Secure Traceability")),
            (self.virginWriteZone, i18n().tr("Virgin Write")),
        ):
            set_wrapped_text(button, text, SIDE_PANEL_WIDTH)

    def updateZoneFileButton(self):
        button = self.openZoneFile
        set_wrapped_text(button, i18n().tr("Open Zone File"), SIDE_PANEL_WIDTH)
        extra_lines = button.text().count("\n")
        control_height = self.ecuComboBox.sizeHint().height()
        button.setFixedHeight(control_height + extra_lines * button.fontMetrics().lineSpacing())

    def setRecentZoneFiles(self, paths):
        self.recentZoneFiles = paths
        self.openZoneFile.setMenu(self.recentZoneMenu if paths else None)
        popup = (QToolButton.ToolButtonPopupMode.MenuButtonPopup if paths
                 else QToolButton.ToolButtonPopupMode.DelayedPopup)
        self.openZoneFile.setPopupMode(popup)
        self.updateZoneFileButton()

    def populateRecentZoneMenu(self):
        menu = self.recentZoneMenu
        menu.setFixedWidth(self.openZoneFile.width())
        menu.clear()
        style = menu.style()
        metrics = menu.fontMetrics()
        option = QStyleOptionMenuItem()
        option.initFrom(menu)
        option.font = menu.font()
        option.menuItemType = QStyleOptionMenuItem.MenuItemType.Normal
        itemPadding = style.sizeFromContents(
            QStyle.ContentsType.CT_MenuItem, option, QSize(0, metrics.height()), menu,
        ).width()
        frame = style.pixelMetric(QStyle.PixelMetric.PM_MenuPanelWidth, option, menu)
        margin = style.pixelMetric(QStyle.PixelMetric.PM_MenuHMargin, option, menu)
        textWidth = max(0, menu.width() - itemPadding - 2 * (frame + margin))

        for path in self.recentZoneFiles:
            name = metrics.elidedText(os.path.basename(path), Qt.TextElideMode.ElideMiddle, textWidth)
            action = menu.addAction(name.replace("&", "&&"))
            action.setData(path)
            action.setToolTip(path)

    def setEcuTxRxText(self, txId: str, rxId: str, protocol: str):
        self.ecuTxRxLabel.setText("TX: " + str(txId) + " | RX: " + str(rxId) + " | protocol: " + str(protocol)) 
