"""
   main.py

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

import sys
import random
import json
import csv
import time
import os
from contextlib import suppress
from datetime import datetime
from io import StringIO
from pathlib import Path
from PySide6.QtCore import Qt, Slot, QIODevice, QTranslator, QEventLoop, QSaveFile, QSettings
from PySide6.QtWidgets import (QApplication, QMainWindow, QFileDialog, QMessageBox,
                               QDialog, QVBoxLayout, QLabel, QPushButton, QHBoxLayout,
                               QPlainTextEdit, QGridLayout)
from PySide6.QtGui import QFont, QGuiApplication, QIcon
from PySide6.QtCore import QTimer

from AppPaths import CONFIG_DIR, prepare_config
from PyPSADiagGUI import PyPSADiagGUI
import FileLoader
from ParseDTC import ParseDTC
from DiagnosticCommunication import DiagnosticCommunication, ZoneWriteWorker, EngineRoutineWorker, ENGINE_ROUTINES
from SeedKeyAlgorithm import SeedKeyAlgorithm
from SerialPort import SerialPort
from FileConverter import FileConverter
from EcuZoneTreeView  import EcuZoneTreeView
from MessageDialog  import MessageDialog
from i18n import i18n
from DecodeCalUlpFile import DecodeCalUlpFile
from DiagnosticAdapter import DiagnosticAdapter
from BluetoothAdapter import BluetoothAdapter
from EcuKeyBruteforce import BruteforceWorker
from SectionPanel import SectionPanel
from Theme import FlatPopups, set_status_style

SERIAL_PORT_INTERFACES = ("serial", "bluetooth")
RECENT_ZONE_FILES_LIMIT = 6
RECENT_ZONE_FILES_KEY = "files/recentZoneFiles"


def _csvRowHasData(row):
    return any(value is not None and str(value).strip() for value in row)


"""
  - Change GUI in: PyPSADiagGUI.py
  - Run with: python main.py
"""

# Transports that switch ECU with the ">tx:rx" line; the rest (ELM327, VCI)
# ignore it and are addressed by configure(). Negative test, so an unknown
# transport gets configure() - the safe side.
ADDRESSED_BY_SELECT_LINE = ("SerialPort", "WebSocketClientTransport")


def addressedBySelectLine(serialController) -> bool:
    transport = getattr(serialController, "transport", serialController)
    names = {cls.__name__ for cls in type(transport).__mro__}
    return bool(names.intersection(ADDRESSED_BY_SELECT_LINE))


class VisioparkCalibrationDialog(QDialog):
    """Dialog for Visiopark dynamic camera calibration with status polling."""

    STATUS_MESSAGES = {
        "0101": "Waiting for white lines to be visible...",
        "0102": "Get out of parking spot (max 5km/h)...",
        "0103": "Get back in parking spot (max 5km/h)...",
    }

    def __init__(self, udsCommunication, writeToOutputView, parent=None):
        super().__init__(parent)
        self.udsCommunication = udsCommunication
        self.writeToOutputView = writeToOutputView
        self.setWindowTitle("Visiopark Calibration")
        self.setMinimumWidth(400)
        self.setModal(True)

        # Layout
        layout = QVBoxLayout(self)

        self.statusLabel = QLabel("Calibration started. Polling ECU...")
        self.statusLabel.setWordWrap(True)
        set_status_style(self.statusLabel, base_style="font-size: 14px; padding: 10px;")
        layout.addWidget(self.statusLabel)

        self.stepLabel = QLabel("")
        self.stepLabel.setStyleSheet("font-size: 11px; padding: 0 10px;")
        layout.addWidget(self.stepLabel)

        # Buttons
        btnLayout = QHBoxLayout()
        btnLayout.addStretch()
        self.cancelBtn = QPushButton("Cancel")
        self.cancelBtn.clicked.connect(self.onCancel)
        btnLayout.addWidget(self.cancelBtn)
        layout.addLayout(btnLayout)

        # Polling timer — every 1 second
        self.pollTimer = QTimer(self)
        self.pollTimer.timeout.connect(self.pollStatus)
        self.pollTimer.start(1000)

    def pollStatus(self):
        """Send 3103DF0C and interpret response."""
        receiveData = self.udsCommunication.writeECUCommand("3103DF0C")

        if receiveData == "Timeout" or len(receiveData) < 12:
            self.stepLabel.setText("Response: " + receiveData)
            return

        # Expected: 7103DF0C + status (2 bytes = 4 hex chars)
        if receiveData[:8] != "7103DF0C":
            self.stepLabel.setText("Unexpected: " + receiveData)
            return

        status = receiveData[8:12]
        statusByte1 = receiveData[8:10]
        statusCode = receiveData[8:12]

        self.stepLabel.setText("Status: " + receiveData)

        # Check known status codes
        if statusCode in self.STATUS_MESSAGES:
            self.statusLabel.setText(self.STATUS_MESSAGES[statusCode])
            self.writeToOutputView("[Visiopark] " + self.STATUS_MESSAGES[statusCode])

        elif statusByte1 == "02":
            # Procedure completed (7103DF0C02XX)
            self.pollTimer.stop()
            msg = "Visiopark calibration completed successfully!"
            self.statusLabel.setText(msg)
            set_status_style(self.statusLabel, "success", "font-size: 14px; padding: 10px;")
            self.writeToOutputView("[Visiopark] " + msg)
            self.cancelBtn.setText("Close")

        elif statusByte1 == "03":
            # Procedure failed (7103DF0C03XX)
            self.pollTimer.stop()
            msg = "Visiopark calibration failed."
            self.statusLabel.setText(msg)
            set_status_style(self.statusLabel, "error", "font-size: 14px; padding: 10px;")
            self.writeToOutputView("[Visiopark] " + msg)
            self.cancelBtn.setText("Close")

    def onCancel(self):
        self.pollTimer.stop()
        if self.cancelBtn.text() == "Cancel":
            self.writeToOutputView("[Visiopark] Calibration cancelled by user.")
        self.accept()


class EcuKeyBruteforceDialog(QDialog):
    """Dialog: equivalence-class brute-force search for the 16-bit ECU key."""

    def __init__(self, serialController, tx_id, rx_id, protocol, writeToOutputView, parent=None):
        super().__init__(parent)
        self.serialController = serialController
        self.tx_id = tx_id
        self.rx_id = rx_id
        self.protocol = protocol
        self.writeToOutputView = writeToOutputView
        self.worker = None
        self.confirmed_keys = []

        self.setWindowTitle("Bruteforce ECU Key")
        self.setMinimumSize(640, 520)

        layout = QVBoxLayout(self)

        # Target line
        sa_level_text = "SA Level 2" if not protocol.startswith("kwp") else "SA Level (KWP)"
        targetLabel = QLabel(f"<b>Target:</b> {tx_id}:{rx_id}  ({protocol}, {sa_level_text})")
        targetLabel.setStyleSheet("padding: 6px;")
        layout.addWidget(targetLabel)

        # Status block
        statusGrid = QGridLayout()
        self.candidatesLabel = QLabel("65536")
        self.roundLabel = QLabel("0")
        self.rateLabel = QLabel("--")
        self.elapsedLabel = QLabel("0s")
        self.confirmedLabel = QLabel("0")
        self.resultLabel = QLabel("")
        self.resultLabel.setWordWrap(True)
        set_status_style(self.resultLabel, base_style="font-size: 13px; padding: 4px;")
        statusGrid.addWidget(QLabel("Candidates:"), 0, 0); statusGrid.addWidget(self.candidatesLabel, 0, 1)
        statusGrid.addWidget(QLabel("Round:"),       0, 2); statusGrid.addWidget(self.roundLabel,      0, 3)
        statusGrid.addWidget(QLabel("Rate:"),        0, 4); statusGrid.addWidget(self.rateLabel,       0, 5)
        statusGrid.addWidget(QLabel("Elapsed:"),     1, 0); statusGrid.addWidget(self.elapsedLabel,    1, 1)
        statusGrid.addWidget(QLabel("Confirmed:"),   1, 2); statusGrid.addWidget(self.confirmedLabel,  1, 3)
        statusGrid.addWidget(self.resultLabel,       2, 0, 1, 6)
        layout.addWidget(SectionPanel(statusGrid, "Status"))

        # Log block
        self.logEdit = QPlainTextEdit()
        self.logEdit.setReadOnly(True)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.Monospace)
        mono.setPointSize(9)
        self.logEdit.setFont(mono)
        layout.addWidget(self.logEdit, 1)

        # Buttons
        btnLayout = QHBoxLayout()
        btnLayout.addStretch()
        self.startBtn = QPushButton("Start")
        self.startBtn.clicked.connect(self.onStart)
        self.stopBtn = QPushButton("Stop")
        self.stopBtn.setEnabled(False)
        self.stopBtn.clicked.connect(self.onStop)
        self.closeBtn = QPushButton("Close")
        self.closeBtn.clicked.connect(self.onClose)
        btnLayout.addWidget(self.startBtn)
        btnLayout.addWidget(self.stopBtn)
        btnLayout.addWidget(self.closeBtn)
        layout.addLayout(btnLayout)

    @Slot()
    def onStart(self):
        self.logEdit.clear()
        self.resultLabel.setText("")
        set_status_style(self.resultLabel, base_style="font-size: 13px; padding: 4px;")
        self.confirmed_keys = []
        self.worker = BruteforceWorker(
            self.serialController, self.tx_id, self.rx_id, self.protocol, self
        )
        self.worker.logSignal.connect(self.onLog)
        self.worker.progressSignal.connect(self.onProgress)
        self.worker.doneSignal.connect(self.onDone)
        self.startBtn.setEnabled(False)
        self.stopBtn.setEnabled(True)
        self.closeBtn.setEnabled(False)
        self.worker.start()

    @Slot()
    def onStop(self):
        if self.worker is not None:
            self.worker.stop()
            self.stopBtn.setEnabled(False)
            self.appendLog("\n!! Stopping... waiting for graceful exit ...")

    @Slot()
    def onClose(self):
        if self.worker is not None and self.worker.isRunning():
            ret = QMessageBox.question(
                self, "Bruteforce running",
                "A bruteforce is in progress. Stop and close?",
                QMessageBox.Yes | QMessageBox.No
            )
            if ret != QMessageBox.Yes:
                return
            self.worker.stop()
            self.worker.wait(5000)
        self.accept()

    @Slot(str)
    def onLog(self, msg: str):
        self.appendLog(msg)
        # Mirror everything to PyPSADiag main output too — useful when dialog is closed
        self.writeToOutputView("[Bruteforce] " + msg)

    def appendLog(self, msg: str):
        self.logEdit.appendPlainText(msg)
        sb = self.logEdit.verticalScrollBar()
        sb.setValue(sb.maximum())

    @Slot(int, int, float, float, int, int)
    def onProgress(self, rounds, candidates, rate, elapsed, hits, confirmed):
        self.candidatesLabel.setText(str(candidates))
        self.roundLabel.setText(str(rounds))
        self.rateLabel.setText(f"{rate:.1f} rnd/s")
        self.elapsedLabel.setText(self._fmt_secs(elapsed))
        self.confirmedLabel.setText(str(confirmed))

    @Slot(list)
    def onDone(self, confirmed: list):
        self.confirmed_keys = confirmed
        self.startBtn.setEnabled(True)
        self.stopBtn.setEnabled(False)
        self.closeBtn.setEnabled(True)
        if confirmed:
            keys_text = ", ".join(f"{k:04X}" for k in confirmed)
            self.resultLabel.setText(f"FOUND KEY: {keys_text}")
            set_status_style(self.resultLabel, "success", "font-size: 14px; padding: 4px; font-weight: bold;")
            # Copy to clipboard for convenience
            try:
                QGuiApplication.clipboard().setText(keys_text)
                self.appendLog(f"\n   (copied to clipboard: {keys_text})")
            except Exception:
                pass
            self.writeToOutputView(f"[Bruteforce] FOUND KEY: {keys_text}")
        else:
            self.resultLabel.setText("No KEY found")
            set_status_style(self.resultLabel, base_style="font-size: 14px; padding: 4px;")

    @staticmethod
    def _fmt_secs(s: float) -> str:
        s = int(s)
        if s < 60:
            return f"{s}s"
        m, s = divmod(s, 60)
        if m < 60:
            return f"{m}m {s}s"
        h, m = divmod(m, 60)
        return f"{h}h {m}m {s}s"


class MainWindow(QMainWindow):
    ui = PyPSADiagGUI()
    ecuObjectList = {}
    diagtool_type = "serial"
    simulation = False
    scan = False
    flashEnable = False
    stream = None
    csvWriter = None
    app: QApplication

    def __init__(self, app: QApplication):
        super(MainWindow, self).__init__()
        self.app = app
        self._csvDirectory = CONFIG_DIR / "csv"
        self._zoneFileStem = "zones"
        self._lastReadBackupName = None
        self._readingZones = False
        self._pendingReadBackupName = None
        self.settings = QSettings("PyPSADiag", "PyPSADiag Fluent")
        self._recentZoneFiles = self.settings.value(RECENT_ZONE_FILES_KEY, [], list)[:RECENT_ZONE_FILES_LIMIT]
        self.lang_code = self.settings.value("appearance/language", "en", str)
        self.lang = False
        if len(sys.argv) >= 2:
            for arg in sys.argv:
                if arg == "--lang":
                    self.lang = True
                elif self.lang:
                    self.lang = False
                    self.lang_code = str(arg)
                elif arg == "--simu":
                    self.simulation = True
                elif arg == "--scan":
                    self.scan = True
                elif arg == "--flash":
                    self.flashEnable = True
                elif arg == "--checkcalc":
                    calc = SeedKeyAlgorithm()
                    calc.testCalculations()
                    sys.exit(1)
                elif arg == "--help":
                    print("Use --simu      For simulation")
                    print("Use --lang nl   For NL translation")
                    print("Use --flash     Enable flash option (Work In Progress: use at your own risk!!)")
                    sys.exit(1)

        self.addTranslators()

        self.ui.setupGUI(app, self, self.scan, self.lang_code, self.settings)

        # Disable Sync Zone files with github (Still Work In Progress)
        self.ui.syncZoneFiles.setVisible(False)

        # Disable flash when not explicit enabled at startup (Still Work In Progress use at your own risk)
        if self.flashEnable == False:
            self.ui.flashEcu.setVisible(False)

        # Connect button signals to slots
        self.ui.sendCommand.clicked.connect(self.sendCommand)
        self.ui.openCSVFile.clicked.connect(self.openCSVFile)
        self.ui.saveCSVFile.clicked.connect(self.saveCSVFile)
        self.ui.openZoneFile.clicked.connect(self.openZoneFile)
        self.ui.recentZoneMenu.triggered.connect(self.openRecentZoneFile)
        self.ui.setRecentZoneFiles(self._recentZoneFiles)
        self.ui.readZone.clicked.connect(self.readZone)
        self.ui.writeZone.clicked.connect(self.writeZone)
        self.ui.flashEcu.clicked.connect(self.flashEcu)
        self.ui.rebootEcu.clicked.connect(self.rebootEcu)
        self.ui.readEcuFaults.clicked.connect(self.readEcuFaults)
        self.ui.clearEcuFaults.clicked.connect(self.clearEcuFaults)
        self.ui.SearchConnectPort.clicked.connect(self.searchConnectPort)
        self.ui.ConnectPort.clicked.connect(self.connectPort)
        self.ui.DisconnectPort.clicked.connect(self.disconnectPort)
        self.ui.disableEcoMode.clicked.connect(self.disableEcoMode)
        self.ui.disableEcoModeAction.triggered.connect(self.disableEcoMode)
        for key, action in self.ui.engineRoutineActions.items():
            action.triggered.connect(lambda checked=False, routine=key: self.startEngineRoutine(routine))
        self.ui.visioparkCalibrationAction.triggered.connect(self.visioparkCalibration)
        self.ui.bruteforceKeyAction.triggered.connect(self.bruteforceKey)
        self.ui.canFrameSnifferAction.triggered.connect(self.openCanFrameSniffer)
        self.ui.hideNoResponseZone.stateChanged.connect(self.hideNoResponseZones)

        # Connect Other/General signals to slots
        self.ui.command.returnPressed.connect(self.sendCommand)
        self.ui.searchZoneLineEdit.textChanged.connect(self.searchZones)
        self.ui.portNameComboBox.activated.connect(self.rememberPortSelection)
        self.ui.languageActionGroup.triggered.connect(self.changeLanguage)

        # Restore the selected adapter before connecting its change handler.
        self.serialController = DiagnosticAdapter(logger=self.writeToOutputView, mode="serial", simulation=self.simulation)
        adapter = self.ui.diagtoolTypeComboBox
        saved_adapter = self.settings.value("connection/interface", "serial", str)
        adapter_index = adapter.findData(saved_adapter)
        if adapter_index >= 0:
            adapter.setCurrentIndex(adapter_index)
        self.changeDiagtoolType(adapter.currentIndex())
        adapter.currentIndexChanged.connect(self.changeDiagtoolType)

        # Set initial button states
        self.ui.DisconnectPort.setEnabled(False)
        self.ui.readZone.setEnabled(False)
        self.ui.writeZone.setEnabled(False)
        self.ui.flashEcu.setEnabled(False)
        self.ui.rebootEcu.setEnabled(False)
        self.ui.clearEcuFaults.setEnabled(False)
        self.ui.readEcuFaults.setEnabled(False)
        self.ui.commandsMenu.setEnabled(False)
        self.ui.disableEcoMode.setEnabled(False)
        self.ui.disableEcoModeAction.setEnabled(False)
        self.ui.visioparkCalibrationAction.setEnabled(False)
        self.ui.bruteforceKeyAction.setEnabled(False)
        self.ui.canFrameSnifferAction.setEnabled(False)
        self.ui.virginWriteZone.setCheckState(Qt.Unchecked)
        self.ui.writeSecureTraceability.setCheckState(Qt.Checked)
#        self.ui.useSketchSeedGenerator.setCheckState(Qt.Unchecked)

        self.setupCommunication()

        # Open CSV reader, load file with method "enable(path)"
        self.fileLoaderThread = FileLoader.FileLoaderThread()
        self.fileLoaderThread.newRowSignal.connect(self.csvReadCallback)

    def setupCommunication(self):
        # UDS
        self.udsCommunication = DiagnosticCommunication(self.serialController, "uds")
        self.udsCommunication.receivedPacketSignal.connect(self.serialPacketReceiverCallback)
        self.udsCommunication.outputToTextEditSignal.connect(self.outputToTextEditCallback)
        self.udsCommunication.updateZoneDataSignal.connect(self.updateZoneDataback)
        self.udsCommunication.readZoneListDoneSignal.connect(self.readZoneListDoneCallback)

        # KWP_IS
        self.kwpisCommunication = DiagnosticCommunication(self.serialController, "kwp_is")
        self.kwpisCommunication.receivedPacketSignal.connect(self.serialPacketReceiverCallback)
        self.kwpisCommunication.outputToTextEditSignal.connect(self.outputToTextEditCallback)
        self.kwpisCommunication.updateZoneDataSignal.connect(self.updateZoneDataback)
        self.kwpisCommunication.readZoneListDoneSignal.connect(self.readZoneListDoneCallback)

        # KWP_HAB
        self.kwphabCommunication = DiagnosticCommunication(self.serialController, "kwp_hab")
        self.kwphabCommunication.receivedPacketSignal.connect(self.serialPacketReceiverCallback)
        self.kwphabCommunication.outputToTextEditSignal.connect(self.outputToTextEditCallback)
        self.kwphabCommunication.updateZoneDataSignal.connect(self.updateZoneDataback)
        self.kwphabCommunication.readZoneListDoneSignal.connect(self.readZoneListDoneCallback)

    def addTranslators(self):
        self.translator = QTranslator()
        self.loadTranslator()
        QApplication.instance().installTranslator(self.translator)

    def changeLanguage(self, action):
        # Action data returns variant [code, language, iconPath]
        lang_code = action.data()[0]
        if lang_code:
            self.lang_code = lang_code

        self.loadTranslator()
        self.settings.setValue("appearance/language", self.lang_code)
        self.ui.translateGUI()
        if self.ecuObjectList is not None and not (isinstance(self.ecuObjectList, dict) and len(self.ecuObjectList) == 0):
            self.updateEcuZonesAndKeys(self.ecuObjectList)
        self.updateEcuTxRxLabel()

    def changeDiagtoolType(self, index):
        adapter = self.ui.diagtoolTypeComboBox.itemData(index)
        if adapter is None:
            return

        self.diagtool_type = adapter
        self.settings.setValue("connection/interface", adapter)
        if adapter in SERIAL_PORT_INTERFACES:
            self.refreshPorts(SerialPort.fillPortNameCombobox)
        self.updateConnectionControls()

    def updateConnectionControls(self):
        uses_port = self.diagtool_type in SERIAL_PORT_INTERFACES
        self.ui.portNameComboBox.setEnabled(uses_port)
        self.ui.portNameComboBox.setVisible(uses_port)
        self.ui.SearchConnectPort.setEnabled(uses_port)
        self.ui.canPinsComboBox.setVisible(self.diagtool_type == "vci")
        self.ui.wsIpInput.setVisible(self.diagtool_type == "websocket")
        self.ui.ConnectPort.setEnabled(not uses_port or self.ui.portNameComboBox.currentIndex() >= 0)

    def portDeviceName(self, index):
        ports = self.ui.portNameComboBox
        data = ports.itemData(index)
        # Bluetooth discovery adds a detected baud rate to the device name.
        return data.rsplit(":", 1)[0] if data else ports.itemText(index)

    def refreshPorts(self, fill_ports):
        ports = self.ui.portNameComboBox
        saved_port = self.settings.value(f"connection/ports/{self.diagtool_type}", "", str)
        fill_ports(ports)
        if saved_port:
            index = next(
                (i for i in range(ports.count()) if self.portDeviceName(i) == saved_port),
                -1,
            )
            ports.setCurrentIndex(index)

    @Slot(int)
    def rememberPortSelection(self, index):
        if self.diagtool_type not in SERIAL_PORT_INTERFACES:
            return
        port = self.portDeviceName(index)
        if port:
            self.settings.setValue(f"connection/ports/{self.diagtool_type}", port)
        self.ui.ConnectPort.setEnabled(bool(port))

    def loadTranslator(self):
        qm_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "i18n", "translations", f"PyPSADiag_{self.lang_code}.qm")
        if not self.translator.load(qm_path):
            self.lang_code = "en"

    # Update ECU Combobox and Zone Tree view with "new" Zone file
    def updateEcuZonesAndKeys(self, ecuObjectList: dict):
        self._resetCSVSnapshot()
        # Update ECU Zone ComboBox
        self.ui.ecuComboBox.clear()
        name = ecuObjectList["name"]
        self.ui.ecuComboBox.addItem(name)
        if "zones" in ecuObjectList:
            zoneObjectList = ecuObjectList["zones"]
            # Update ECU Key ComboBox
            self.ui.ecuKeyComboBox.clear()
            keyType = ecuObjectList["key_type"]
            if keyType == "single":
                key = str(ecuObjectList["keys"])
                item = name + " - " + key
                self.ui.ecuKeyComboBox.addItem(item, key)
            elif keyType == "multi":
                for keyItem in ecuObjectList["keys"]:
                    key = str(ecuObjectList["keys"][keyItem])
                    item = str(keyItem) + " - " + key
                    self.ui.ecuKeyComboBox.addItem(item, key)
        elif "ecu" in ecuObjectList:
            zoneObjectList = ecuObjectList["ecu"]
        else:
            self.writeToOutputView(i18n().tr("Not correct JSON file"))
            return;

        for zoneObject in zoneObjectList:
            self.ui.ecuComboBox.addItem(str(zoneObject))

        self.ui.treeView.updateView(ecuObjectList)

    def updateEcuTxRxLabel(self):
        txId = "-"
        rxId = "-"
        protocol = "-"
        if isinstance(self.ecuObjectList, dict) and len(self.ecuObjectList) > 0:
            txId = self.ecuObjectList.get("tx_id", "-")
            rxId = self.ecuObjectList.get("rx_id", "-")
            protocol = self.ecuObjectList.get("protocol", "-")

        self.ui.setEcuTxRxText(txId, rxId, protocol)

    def writeToOutputView(self, text: str):
        self.ui.output.append(str(datetime.now()) + " --|  " + text)
        self.ui.output.viewport().repaint()

    def configureCommunication(self):
        if self.serialController.isOpen():
            bus = self.ui.canPinsComboBox.currentData() or "DIAG"
            success = self.serialController.configure(
                self.ecuObjectList.get("tx_id", ""),
                self.ecuObjectList.get("rx_id", ""),
                self.ecuObjectList.get("protocol", ""),
                bus=bus
            )
            ecuName = self.ecuObjectList.get("name", "")

            if not success:
                if ecuName != "":
                    self.writeToOutputView("Diag tool configuration failed for ECU: " + ecuName)
                else:
                    self.writeToOutputView("Diag tool configuration failed")
            else:
                if ecuName != "":
                    self.writeToOutputView("Diag tool configuration successful for ECU: " + ecuName)
                else:
                    self.writeToOutputView("Diag tool configuration successful")
                return True
        else:
            self.writeToOutputView(i18n().tr("Port not open!"))

        return False

    @Slot()
    def searchConnectPort(self):
        if self.diagtool_type not in SERIAL_PORT_INTERFACES:
            return
        fill_ports = SerialPort.fillPortNameCombobox
        if self.diagtool_type == "bluetooth" and isinstance(self.serialController.transport, BluetoothAdapter):
            fill_ports = self.serialController.fillPortNameCombobox
        self.refreshPorts(fill_ports)
        self.updateConnectionControls()

    @Slot()
    def connectPort(self):
        ports = self.ui.portNameComboBox
        portName = ports.currentData() or ports.currentText()
        if self.diagtool_type in SERIAL_PORT_INTERFACES:
            if not portName:
                return
            self.rememberPortSelection(ports.currentIndex())
        self.serialController = DiagnosticAdapter(logger=self.writeToOutputView, mode=self.diagtool_type, simulation=self.simulation, ipAddress=self.ui.wsIpInput.text())
        self.setupCommunication()

        # Set begin connecting button states
        self.ui.ConnectPort.setEnabled(False)
        self.ui.DisconnectPort.setEnabled(False)

        # TODO: Make this more elegant
        # Give time to Close Dialog and Repaint
        QApplication.processEvents(QEventLoop.AllEvents, 1000)

        error = self.serialController.open(portName, 115200)
        if error == "":
            success = self.configureCommunication()

            if not success:
                self.serialController.close()
                self.ui.ConnectPort.setEnabled(True)
                return

            # Set button states
            self.ui.diagtoolTypeComboBox.setEnabled(False)
            self.ui.canPinsComboBox.setEnabled(False)
            self.ui.portNameComboBox.setEnabled(False)
            self.ui.SearchConnectPort.setEnabled(False)
            self.ui.ConnectPort.setEnabled(False)
            self.ui.wsIpInput.setEnabled(False)
            self.ui.DisconnectPort.setEnabled(True)
            self.ui.commandsMenu.setEnabled(True)
            self.ui.disableEcoMode.setEnabled(True)
            self.ui.disableEcoModeAction.setEnabled(True)
            self.ui.visioparkCalibrationAction.setEnabled(True)
            self.ui.bruteforceKeyAction.setEnabled(True)
            self.ui.canFrameSnifferAction.setEnabled(True)

            if isinstance(self.ecuObjectList, dict) and len(self.ecuObjectList) > 0:
                self.setEcuCommandsState(True)

        else:
            self.ui.ConnectPort.setEnabled(True)
            self.writeToOutputView(error)

    @Slot()
    def disconnectPort(self):
        self._closeReadCSV()
        self.serialController.close()
        self.ui.diagtoolTypeComboBox.setEnabled(True)
        self.ui.canPinsComboBox.setEnabled(True)
        self.ui.wsIpInput.setEnabled(True)
        self.ui.DisconnectPort.setEnabled(False)
        self.updateConnectionControls()
        self.ui.disableEcoMode.setEnabled(False)
        self.ui.disableEcoModeAction.setEnabled(False)

        self.setEcuCommandsState(False)
#        self.ui.useSketchSeedGenerator.setCheckState(Qt.Unchecked)
#        self.ui.useSketchSeedGenerator.setEnabled(True)

    def setEcuCommandsState(self, enabled):
        self.ui.readZone.setEnabled(enabled)
        self.ui.writeZone.setEnabled(enabled)
        self.ui.flashEcu.setEnabled(enabled)
        self.ui.clearEcuFaults.setEnabled(enabled)
        self.ui.readEcuFaults.setEnabled(enabled)
        self.ui.rebootEcu.setEnabled(enabled)
        self.ui.commandsMenu.setEnabled(enabled)
        # disableEcoMode is deliberately not here: it needs an open port, not a
        # loaded zone file. connectPort()/disconnectPort() drive it.
        self.ui.visioparkCalibrationAction.setEnabled(enabled)
        self.ui.bruteforceKeyAction.setEnabled(enabled)
        self.ui.canFrameSnifferAction.setEnabled(enabled)

    @Slot()
    def hideNoResponseZones(self, state):
        self.ui.treeView.hideNoResponseZones(state == 2)

    @Slot(str)
    def searchZones(self, text):
        self.ui.treeView.filterZones(text)

    @Slot()
    def sendCommand(self):
        if self.serialController.isOpen():
            cmd = self.ui.command.text()
            self.ui.command.clear()
            self.writeToOutputView(cmd)
            self.receiveData = self.serialController.sendReceive(cmd)
            self.writeToOutputView(self.receiveData)
        else:
            self.writeToOutputView(i18n().tr("Port not open!"))

    def _csvFilename(self):
        return f"{datetime.now():%Y-%m-%d_%H-%M-%S}_{self._zoneFileStem}.csv"

    def _createReadBackup(self, filename, firstRow):
        directory = self._csvDirectory / "backups"
        directory.mkdir(parents=True, exist_ok=True)
        name = Path(filename)
        path = directory / name
        sequence = 2
        while True:
            try:
                stream = path.open("x", newline="", encoding="utf-8")
            except FileExistsError:
                path = directory / f"{name.stem}_{sequence}{name.suffix}"
                sequence += 1
            else:
                break
        writer = csv.writer(stream)
        try:
            writer.writerow(firstRow)
            stream.flush()
        except OSError:
            with suppress(OSError):
                stream.close()
            with suppress(OSError):
                if path.stat().st_size == 0:
                    path.unlink()
            raise
        return path, stream, writer

    def _closeReadCSV(self):
        self._readingZones = False
        self._pendingReadBackupName = None
        stream = self.stream
        self.stream = None
        self.csvWriter = None
        if stream is not None:
            try:
                stream.close()
            except OSError as exc:
                self.writeToOutputView(f"{i18n().tr('Could not close the CSV backup')}: {exc}")

    def _resetCSVSnapshot(self):
        self._closeReadCSV()
        self._csvRows = None
        self._csvBaseline = {}
        self._csvPendingBaseline = set()

    def _csvViewValues(self):
        return {row[0].upper(): row[1]
                for tab in self.ui.treeView.getValuesAsCSV() for row in tab}

    def _rememberCSVRow(self, row):
        if getattr(self, "_csvRows", None) is None:
            self._csvRows = []
            self._csvBaseline = {}
        self._csvRows.append(list(row))
        if len(row) >= 2:
            zone = row[0].upper()
            self._csvBaseline[zone] = self._csvViewValues().get(zone)

    def _rowsForCSVExport(self):
        # The read packets are the authoritative order, descriptions and errors.
        # Widgets are only an overlay for values actually changed in the editor.
        current = self._csvViewValues()
        source = getattr(self, "_csvRows", None)
        if source is None:
            view_rows = {r[0].upper(): r for tab in self.ui.treeView.getValuesAsCSV() for r in tab}
            return [view_rows[z.upper()] for z in self.ecuObjectList.get("zones", {})
                    if z.upper() in view_rows]
        rows = [list(row) for row in source]
        last_row = {row[0].upper(): i for i, row in enumerate(rows) if len(row) >= 2}
        for zone, index in last_row.items():
            if zone not in current or current[zone] == self._csvBaseline.get(zone):
                continue
            value = current[zone]
            if not value or value in ("None", "Disabled"):
                raise ValueError(f"Zone {zone}: invalid edited value; CSV was not saved")
            rows[index][1] = value
        return rows

    @Slot()
    def openCSVFile(self):
        path = str(self._csvDirectory)
        fileName = QFileDialog.getOpenFileName(self, i18n().tr("Open CSV Zone File"), path, i18n().tr("CSV Files") + "(*.csv)")
        if fileName[0] == "":
            return

        self._resetCSVSnapshot()
        self._csvRows = []
        self.ui.treeView.clearZoneListValues()
        self.ui.setCurrentCSVFile(fileName[0])
        self.fileLoaderThread.enable(fileName[0], 0)

    @Slot()
    def saveCSVFile(self):
        try:
            rows = self._rowsForCSVExport()
        except ValueError as exc:
            self.writeToOutputView(str(exc))
            return
        if not any(_csvRowHasData(row) for row in rows):
            self.writeToOutputView(i18n().tr("No data to save as CSV"))
            return

        directory = self._csvDirectory
        if not directory.is_dir():
            directory = Path.home()
        path = str(directory / (self._lastReadBackupName or self._csvFilename()))
        fileName = QFileDialog.getSaveFileName(self, i18n().tr("Save CSV Zone File"), path, i18n().tr("CSV Files") + "(*.csv)")
        if fileName[0] == "":
            return

        buffer = StringIO(newline="")
        csv.writer(buffer).writerows(rows)
        data = buffer.getvalue().encode("utf-8")
        export = QSaveFile(fileName[0])
        if not export.open(QIODevice.OpenModeFlag.WriteOnly):
            self.writeToOutputView(f"{i18n().tr('Could not save the CSV file')}: {export.errorString()}")
            return
        if export.write(data) != len(data):
            export.cancelWriting()
        if not export.commit():
            self.writeToOutputView(f"{i18n().tr('Could not save the CSV file')}: {export.errorString()}")
            return
        self.ui.setCurrentCSVFile(fileName[0])

    def __expandEnumRefs(self, ecuObjectList: dict):
        # Expand shared enum references: a field may use "params_ref": "<name>"
        # instead of an inline "params" list, and the list is defined once under
        # the top-level "enums" object. This keeps large repeated option lists
        # (e.g. FMUX source selectors) defined a single time. After expansion the
        # in-memory structure is identical to inline "params", so no other code
        # needs to know about references.
        enums = ecuObjectList.get("enums")
        if not isinstance(enums, dict):
            return
        def resolve(obj):
            if isinstance(obj, dict):
                ref = obj.get("params_ref")
                if ref is not None and "params" not in obj:
                    src = enums.get(ref)
                    if isinstance(src, list):
                        obj["params"] = [dict(entry) for entry in src]
                    else:
                        self.writeToOutputView(i18n().tr("Unknown enum reference: ") + str(ref))
                        obj["params"] = []
                for value in obj.values():
                    resolve(value)
            elif isinstance(obj, list):
                for value in obj:
                    resolve(value)
        resolve(ecuObjectList.get("zones", {}))

    @Slot()
    def openZoneFile(self):
        path = str(CONFIG_DIR / "json")
        filename, _ = QFileDialog.getOpenFileName(self, i18n().tr("Open JSON Zone File"), path, i18n().tr("JSON Files") + "(*.json)")
        if filename:
            self.loadZoneFile(filename)

    def openRecentZoneFile(self, action):
        self.loadZoneFile(action.data())

    def loadZoneFile(self, filename: str):
        filename = os.path.abspath(filename)
        try:
            with open(filename, encoding="utf-8") as file:
                ecuObjectList = json.load(file)
            if not isinstance(ecuObjectList, dict) or not isinstance(ecuObjectList.get("name"), str):
                raise ValueError(i18n().tr("Not correct JSON file"))
            if not isinstance(ecuObjectList.get("zones", ecuObjectList.get("ecu")), dict):
                raise ValueError(i18n().tr("Not correct JSON file"))

            if "include_zone_object" in ecuObjectList:
                includeZonePath = os.path.join(CONFIG_DIR, ecuObjectList["include_zone_object"])
                if os.path.exists(includeZonePath):
                    with open(includeZonePath, encoding="utf-8") as includeZoneFile:
                        ecuObjectList["zones"].update(json.load(includeZoneFile))
                else:
                    self.writeToOutputView(i18n().tr("Include Zone file not found: ") + includeZonePath)

            self.__expandEnumRefs(ecuObjectList)
            self.updateEcuZonesAndKeys(ecuObjectList)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.writeToOutputView(f"{i18n().tr('Could not open zone file')} ({filename}): {exc}")
            return

        self.ecuObjectList = ecuObjectList
        self._zoneFileStem = Path(filename).stem
        self._lastReadBackupName = None
        self.ui.setCurrentCSVFile("")
        self.rememberZoneFile(filename)

        success = self.configureCommunication()
        if success:
            self.ui.readZone.setEnabled(True)
            self.ui.writeZone.setEnabled(True)
            self.ui.flashEcu.setEnabled(False)
            self.ui.clearEcuFaults.setEnabled(True)
            self.ui.readEcuFaults.setEnabled(True)
            self.ui.rebootEcu.setEnabled(True)
            self.ui.commandsMenu.setEnabled(True)
            self.ui.disableEcoMode.setEnabled(True)
            self.ui.disableEcoModeAction.setEnabled(True)
            self.ui.visioparkCalibrationAction.setEnabled(True)
            self.ui.bruteforceKeyAction.setEnabled(True)
            self.ui.canFrameSnifferAction.setEnabled(True)
            self.updateEcuTxRxLabel()

    def rememberZoneFile(self, filename: str):
        identity = os.path.normcase(filename)
        paths = [path for path in self._recentZoneFiles if os.path.normcase(path) != identity]
        self._recentZoneFiles = [filename] + paths[:RECENT_ZONE_FILES_LIMIT - 1]
        self.settings.setValue(RECENT_ZONE_FILES_KEY, self._recentZoneFiles)
        self.ui.setRecentZoneFiles(self._recentZoneFiles)
    @Slot()
    def readZone(self):
        if self._readingZones:
            return
        if not self.serialController.isOpen():
            self.writeToOutputView(i18n().tr("Port not open!"))
            return

        reader = {
            "uds": self.udsCommunication,
            "kwp_is": self.kwpisCommunication,
            "kwp_hab": self.kwphabCommunication,
        }.get(self.ecuObjectList.get("protocol"))
        if reader is None:
            self.writeToOutputView(i18n().tr("Protocol not supported yet!"))
            return

        zones = self.ecuObjectList["zones"]
        if self.ui.ecuComboBox.currentIndex() > 0:
            zone = self.ui.ecuComboBox.currentText()
            zones = {zone: zones[zone]}
        ecu = ">" + self.ecuObjectList["tx_id"] + ":" + self.ecuObjectList["rx_id"]
        lin = "L" + self.ecuObjectList["lin_id"] if "lin_id" in self.ecuObjectList else ""

        self._resetCSVSnapshot()
        self._csvRows = []
        self.ui.treeView.clearZoneListValues()
        self._readingZones = True
        self._pendingReadBackupName = self._csvFilename()
        self.setEnabled(False)
        try:
            reader.setZonesToRead(ecu, lin, zones)
        except Exception as exc:
            self._closeReadCSV()
            self.setEnabled(True)
            self.writeToOutputView(f"{i18n().tr('Could not start the read')}: {exc}")


    @Slot()
    def writeZone(self):
        if getattr(self, "_zoneWriteWorker", None) is not None:
            return
        if self.serialController.isOpen():
            # Setup text of changed zones and put it into MessageBox
            virginWrite = self.ui.virginWriteZone.isChecked()
            self.ui.virginWriteZone.setCheckState(Qt.Unchecked)
            text = ""
            changeCount = 0
            valueList = self.ui.treeView.getZoneListOfHexValue(virginWrite)
            for tabList in valueList:
                for zone in tabList:
                    text += str(zone) + "\r\n"
                    changeCount += 1
            if changeCount == 0:
                self.writeToOutputView(i18n().tr("Nothing changed"))
                return

            # Give some option to check values and to cancel the write
            changedialog = MessageDialog(self, i18n().tr("Write zone(s) to ECU"), i18n().tr("Write"), text)
            if MessageDialog.Rejected == changedialog.exec():
                return

            # Get the corresponding ECU Key from Combobox
            index = self.ui.ecuKeyComboBox.currentIndex()
            key = self.ui.ecuKeyComboBox.itemData(index)
            # Setup CAN_EMIT_ID
            ecu = ">" + self.ecuObjectList["tx_id"] + ":" + self.ecuObjectList["rx_id"]

            # Setup LIN_ID if present
            lin = ""
            if "lin_id" in self.ecuObjectList:
                lin = "L" + self.ecuObjectList["lin_id"]

            communication = {
                "uds": self.udsCommunication,
                "kwp_is": self.kwpisCommunication,
                "kwp_hab": self.kwphabCommunication,
            }.get(self.ecuObjectList["protocol"])
            if communication is None:
                self.writeToOutputView(i18n().tr("Protocol not supported yet!"))
                return
            arguments = (False, ecu, lin, key, valueList,
                         self.ui.writeSecureTraceability.isChecked())
            if self.diagtool_type.lower() == "bluetooth":
                self.startBluetoothZoneWrite(communication, arguments)
            else:
                communication.writeZoneList(*arguments)
        else:
            self.writeToOutputView(i18n().tr("Port not open!"))


    def startEngineRoutine(self, routine):
        if getattr(self, "_zoneWriteWorker", None) is not None:
            return
        if not self.serialController.isOpen():
            self.writeToOutputView("Port not open!")
            return
        title, rid, argument, description = ENGINE_ROUTINES[routine]
        target = dict(self.ecuObjectList or {})
        if not target.get('tx_id') or not target.get('rx_id'):
            self.writeToOutputView("Load an ECU JSON first so its address can be restored afterwards.")
            return
        target['bus'] = self.ui.canPinsComboBox.currentData() or 'DIAG'
        message = (description + "\n\nCompatibility is not checked automatically. "
                   "You are responsible for selecting the appropriate routine.\n"
                   "This runs the routine only: no automatic DTC clearing, voltage check, "
                   "ECU reset or ignition-cycle wizard.\n\n"
                   "Target: engine ECU 6A8/688 (regardless of the open JSON).\n"
                   "Start command: 3101" + rid + argument + "\nRun this routine?")
        if QMessageBox.question(self, title, message, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        worker = EngineRoutineWorker(self.udsCommunication, routine, target,
                                     addressedBySelectLine(self.serialController), self)
        self._startDiagnosticWorker(worker, self.engineRoutineOutcome)

    @Slot(bool)
    def engineRoutineOutcome(self, ok):
        self.writeToOutputView("Engine routine completed; see result above" if ok else
                               "Engine routine incomplete - see log above")

    def startBluetoothZoneWrite(self, communication, arguments):
        self._startDiagnosticWorker(ZoneWriteWorker(communication, arguments, self), self.zoneWriteOutcome)

    def _startDiagnosticWorker(self, worker, outcome):
        self._zoneWriteWorker = worker
        # Disable inputs, not their parent containers: the main console
        # stays enabled for selection, scrolling and copying.
        names = ("command", "sendCommand", "openCSVFile", "saveCSVFile",
                 "openZoneFile", "syncZoneFiles", "diagtoolTypeComboBox",
                 "canPinsComboBox", "wsIpInput", "portNameComboBox",
                 "ConnectPort", "SearchConnectPort", "DisconnectPort",
                 "ecuComboBox", "ecuKeyComboBox", "readZone", "writeZone",
                 "flashEcu", "rebootEcu", "readEcuFaults", "clearEcuFaults",
                 "disableEcoMode", "writeSecureTraceability", "virginWriteZone",
                 "treeView", "mainMenu")
        self._zoneWriteControls = [(getattr(self.ui, name), getattr(self.ui, name).isEnabled())
                                   for name in names]
        for widget, enabled in self._zoneWriteControls:
            widget.setEnabled(False)
        self._zoneWriteWorker.log.connect(self.outputToTextEditCallback)
        self._zoneWriteWorker.outcome.connect(outcome)
        self._zoneWriteWorker.finished.connect(self.zoneWriteFinished)
        self._zoneWriteWorker.start()

    @Slot(bool)
    def zoneWriteOutcome(self, ok):
        self.writeToOutputView("Bluetooth write completed" if ok else
                               "Bluetooth write incomplete — see zone results above")

    @Slot()
    def zoneWriteFinished(self):
        for widget, enabled in self._zoneWriteControls:
            widget.setEnabled(enabled)
        pending = getattr(self, "_csvPendingBaseline", set())
        if pending:
            current = self._csvViewValues()
            for zone in pending:
                self._csvBaseline[zone] = current.get(zone)
            pending.clear()
        self._zoneWriteWorker.deleteLater()
        self._zoneWriteWorker = None

    def closeEvent(self, event):
        if getattr(self, "_zoneWriteWorker", None) is not None:
            self.writeToOutputView("Wait for the active diagnostic operation to finish before closing.")
            event.ignore()
        else:
            self._closeReadCSV()
            super().closeEvent(event)


    @Slot()
    def flashEcu(self):
        if self.serialController.isOpen():
            if self.ecuObjectList["protocol"] != "uds":
                self.writeToOutputView(i18n().tr("Protocol not supported yet!"))
                return

            # Check if we have the correct sketch version for Arduino. Only Vlud V1.9 sketch is supported.
            if self.diagtool_type.lower() == "serial":
                cmd = "V"
                self.writeToOutputView("> " + cmd)
                receiveData = self.serialController.sendReceive(cmd)
                self.writeToOutputView("< " + receiveData)
                if float(receiveData) > 1.9:
                    self.writeToOutputView(i18n().tr("Flashing only supported with sketch version V1.9"))
                    return

            path = os.path.join(os.path.dirname(__file__), "ulp")
            fileName = QFileDialog.getOpenFileName(self, i18n().tr("CAUTION... Flash CAL/ULP File"), path, i18n().tr("CAL Files") + "(*.cal)" + ";;" + i18n().tr("ULP Files") + "(*.ulp)")
            if fileName[0] == "":
                return

            # TODO: Make this more elegant
            # Give time to Close Dialog and Repaint
            QApplication.processEvents(QEventLoop.AllEvents, 1000)

            flashFile = DecodeCalUlpFile()
            fileOk = flashFile.decodeCalUlpFile(fileName[0], False)
            if fileOk == False:
                self.writeToOutputView(i18n().tr("File contains errors") + ": " + fileName[0])
                return

            # Give a warning and some option to cancel the Flash
            msg = QMessageBox()
            msg.setIcon(QMessageBox.Warning)
            msg.addButton(QMessageBox.Cancel)
            msg.addButton(QMessageBox.Ok)
            msg.setDefaultButton(QMessageBox.Cancel)
            msg.setWindowTitle(i18n().tr("CAUTION: Use at your own RISK!!!"))
            msg.setText(i18n().tr("Flashing ECU with:") + os.linesep + fileName[0] + os.linesep + os.linesep + i18n().tr("Do NOT Interrupt the flashing process!!!"))
            if QMessageBox.Cancel == msg.exec():
                return

            # Disable UI to prevent interruption
            self.setEnabled(False)

            self.writeToOutputView(i18n().tr("Fashing file") + ":" + fileName[0] )

            # Setup CAN_EMIT_ID
            ecu = ">" + self.ecuObjectList["tx_id"] + ":" + self.ecuObjectList["rx_id"]
            if self.ecuObjectList["protocol"] == "uds":
                self.udsCommunication.flashEcu(ecu, flashFile)
            else:
                self.writeToOutputView(i18n().tr("Protocol not supported yet!"))

            # Enable UI again
            self.setEnabled(True)
        else:
            self.writeToOutputView(i18n().tr("Port not open!"))


    @Slot()
    def rebootEcu(self):
        if self.serialController.isOpen():
            # Setup CAN_EMIT_ID
            ecu = ">" + self.ecuObjectList["tx_id"] + ":" + self.ecuObjectList["rx_id"]

            if self.ecuObjectList.get("name") in ("IVI", "BSRF", "RTBM"):
                # IVI/BSRF/RTBM require extended session and DTC read before reboot
                commands = [ecu, "1003", "190209", "1103"]
                for cmd in commands:
                    self.writeToOutputView("> " + cmd)
                    receiveData = self.serialController.sendReceive(cmd)
                    self.writeToOutputView("< " + receiveData)
                    if receiveData == "Timeout":
                        break
            elif self.ecuObjectList["protocol"] == "uds":
                self.udsCommunication.rebootEcu(ecu)
            elif self.ecuObjectList["protocol"] == "kwp_hab":
                self.kwphabCommunication.rebootEcu(ecu)
            else:
                self.writeToOutputView(i18n().tr("Protocol not supported yet!"))
        else:
            self.writeToOutputView(i18n().tr("Port not open!"))

    @Slot()
    def readEcuFaults(self):
        if self.serialController.isOpen():
            # Setup CAN_EMIT_ID
            ecu = ">" + self.ecuObjectList["tx_id"] + ":" + self.ecuObjectList["rx_id"]

            if self.ecuObjectList["protocol"] == "uds":
                dtc = self.udsCommunication.readEcuFaults(ecu)
                ParseDTC.parse(dtc, self.ecuObjectList.get("dtc_lookup", ""))
            else:
                self.writeToOutputView(i18n().tr("Protocol not supported yet!"))
        else:
            self.writeToOutputView(i18n().tr("Port not open!"))

    @Slot()
    def clearEcuFaults(self):
        if self.serialController.isOpen():
            # Setup CAN_EMIT_ID
            ecu = ">" + self.ecuObjectList["tx_id"] + ":" + self.ecuObjectList["rx_id"]

            # Give some option to cancel the Clear Fault Codes
            changedialog = MessageDialog(self, i18n().tr("Clearing Fault Codes of ECU:"), i18n().tr("Ok"), ecu)
            if MessageDialog.Rejected == changedialog.exec():
                return

            if self.ecuObjectList["protocol"] == "uds":
                self.udsCommunication.clearEcuFaults(ecu)
            else:
                self.writeToOutputView(i18n().tr("Protocol not supported yet!"))
        else:
            self.writeToOutputView(i18n().tr("Port not open!"))

    def selectEcuAddress(self, txId: str, rxId: str, protocol: str = "uds",
                         bus: str = "DIAG") -> bool:
        """Point the adapter at one fixed ECU on any transport. Both the
        ">tx:rx" line and configure() are issued; each transport uses one.
        Only the VCI reads `bus`; the ELM ignores it."""
        if not addressedBySelectLine(self.serialController):
            self.writeToOutputView("> configure tx=" + txId + " rx=" + rxId
                                   + " " + protocol + " " + bus)
            try:
                configured = self.serialController.configure(txId, rxId, protocol,
                                                             bus=bus)
            except Exception as error:                      # transport specific
                self.writeToOutputView("< " + str(error))
                return False
            self.writeToOutputView("< " + ("OK" if configured else "FAILED"))
            if configured is False:
                return False

        ecu = ">" + txId + ":" + rxId
        self.writeToOutputView("> " + ecu)
        receiveData = self.serialController.sendReceive(ecu)
        self.writeToOutputView("< " + str(receiveData))
        return bool(receiveData) and receiveData != "Timeout"

    def restoreEcuAddress(self):
        """Hand addressing back to the ECU selected in the main window."""
        if addressedBySelectLine(self.serialController):
            return
        if isinstance(self.ecuObjectList, dict) and self.ecuObjectList.get("tx_id"):
            self.configureCommunication()

    def sleepKeepingUiAlive(self, seconds: float):
        """time.sleep() that keeps the window repainting while it waits."""
        end = time.monotonic() + seconds
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.05, remaining))
            QApplication.processEvents(QEventLoop.AllEvents, 10)

    @Slot()
    def disableEcoMode(self):
        """Exit the energy saving mode as DiagBox does.

        Follows campaign/act/exiting_energy_saving_mode.s, branch BSI2010
        (BMF/BSI2010_EV, 752/652). No SecurityAccess: DiagBox uses none and the
        routine is not flagged secured in DSD.

        10 03 is required. The flowchart never asks for it - its OpenECU node
        does, out of sight - and the car answers 7F 31 22 without it."""
        if not self.serialController.isOpen():
            self.writeToOutputView(i18n().tr("Port not open!"))
            return

        txId, rxId = "752", "652"
        recoRequest, recoReply = "22F080", "62F080"        # ECUVE reco
        session, sessionReply = "1003", "5003"             # extended session
        closeSession = "1001"                              # ECUVE fini
        startRoutine, startReply = "3101DF0A3C", "7101DF0A"
        pollRoutine, pollReply = "3103DF0A", "7103DF0A"
        pollInterval, timeout, settle = 0.25, 10.0, 0.5    # Waitms, chrono, Waitms
        outcomes = {"02": "OK", "03": "NOK", "04": "STOP"}

        def classify(reply, expected):
            """(status, failure); status is frame byte 5."""
            if not reply or reply == "Timeout":
                return None, "ERROR"
            if reply[:2] == "7F":
                return None, "NACK"
            if not reply.startswith(expected) or len(reply) < len(expected) + 2:
                return None, "ERROR"
            return reply[len(expected):len(expected) + 2], None

        # OpenECU BMF/BSI2010_EV
        if not self.selectEcuAddress(txId, rxId):
            self.writeToOutputView("Eco mode: could not address the BSI on "
                                   + txId + "/" + rxId + ".")
            self.restoreEcuAddress()
            return

        opened = False
        try:
            if not self.udsCommunication.writeECUCommand(recoRequest).startswith(recoReply):
                self.writeToOutputView("Eco mode: no " + recoReply + " answer to the "
                                       "identification read, is this a BSI2010?")
                return
            if not self.udsCommunication.writeECUCommand(session).startswith(sessionReply):
                self.writeToOutputView("Eco mode: the ECU refused session " + session + ".")
                return
            opened = True
            self.writeToOutputView("Eco mode: extended session " + session + " open.")

            self.writeToOutputView("Eco mode: exit from energy economy mode in progress...")
            started = time.monotonic()
            reply = self.udsCommunication.writeECUCommand(startRoutine)
            status, failure = classify(reply, startReply)

            # DiagBox order: wait, poll, stopwatch, frame, status - so a late
            # answer still counts as late.
            while failure is None and status == "01":
                self.sleepKeepingUiAlive(pollInterval)
                reply = self.udsCommunication.writeECUCommand(pollRoutine)
                if time.monotonic() - started >= timeout:
                    failure = "TIMEOUT"
                    break
                status, failure = classify(reply, pollReply)

            outcome = failure if failure else outcomes.get(status, "ERROR")

            if outcome == "OK":
                message = "energy economy mode exited"
            elif outcome == "NOK":
                detail = reply[10:12] if len(reply) >= 12 else ""   # byte 6
                message = ("not performed, telecoding error" if detail == "07"
                           else "not performed")
            elif outcome == "TIMEOUT":
                message = "took too long"
            elif outcome == "NACK":
                nrc = reply[4:6] if len(reply) >= 6 else "?"
                message = "refused by the ECU, NRC " + nrc
                if nrc == "22":
                    message += " (conditions not correct; the extended session is "
                    message += "already open, so that is not the cause)"
            else:
                message = "routine communication error"

            self.writeToOutputView("Eco mode: status " + str(status) + " -> " + outcome
                                   + " (" + message + "), "
                                   + ("%.1f" % (time.monotonic() - started)) + " s")
            self.sleepKeepingUiAlive(settle)
        finally:
            if opened:
                self.udsCommunication.writeECUCommand(closeSession)   # fini
            self.restoreEcuAddress()

    @Slot()
    def visioparkCalibration(self):
        if not self.serialController.isOpen():
            self.writeToOutputView(i18n().tr("Port not open!"))
            return

        # Get key from currently loaded JSON
        index = self.ui.ecuKeyComboBox.currentIndex()
        if index < 0:
            self.writeToOutputView("No ECU key selected. Load NAC or RCC zone file first.")
            return
        key = self.ui.ecuKeyComboBox.itemData(index)

        ecu = ">764:664"

        # Select NAC/RCC ECU
        self.writeToOutputView("> " + ecu)
        receiveData = self.serialController.sendReceive(ecu)
        self.writeToOutputView("< " + receiveData)
        if receiveData == "Timeout":
            return

        # Start diagnostic session (1003)
        if not self.udsCommunication.startDiagnosticMode():
            return

        # Unlock ECU with key from JSON (2703 -> compute seed -> 2704)
        seed = self.udsCommunication.unlockingServiceForConfiguration(key)
        if len(seed) == 0:
            self.udsCommunication.stopDiagnosticMode()
            return

        time.sleep(2)

        if not self.udsCommunication.sendUnlockingResponseForConfiguration(seed):
            self.udsCommunication.stopDiagnosticMode()
            return

        # Start dynamic Visiopark calibration routine
        self.writeToOutputView("Starting Visiopark dynamic calibration...")
        receiveData = self.udsCommunication.writeECUCommand("3101DF0C")
        if len(receiveData) < 4 or receiveData[:4] != "7101":
            self.writeToOutputView("Failed to start calibration: " + receiveData)
            self.udsCommunication.stopDiagnosticMode()
            return

        # Open polling dialog
        dialog = VisioparkCalibrationDialog(self.udsCommunication, self.writeToOutputView, self)
        dialog.exec()

        # Stop diagnostic session (1001)
        self.udsCommunication.stopDiagnosticMode()

    @Slot()
    def bruteforceKey(self):
        if not self.serialController.isOpen():
            self.writeToOutputView(i18n().tr("Port not open!"))
            return
        if not isinstance(self.ecuObjectList, dict) or not self.ecuObjectList.get("tx_id"):
            self.writeToOutputView("No ECU loaded. Load an ECU zone file first.")
            return
        tx = self.ecuObjectList.get("tx_id", "")
        rx = self.ecuObjectList.get("rx_id", "")
        proto = self.ecuObjectList.get("protocol", "uds")
        dialog = EcuKeyBruteforceDialog(
            self.serialController, tx, rx, proto, self.writeToOutputView, self
        )
        dialog.exec()

    @Slot()
    def openCanFrameSniffer(self):
        """Open the CAN-frame sniffer + PIN extractor dialog.

        Uses the existing PyPSADiag serial connection (must be connected
        via the main "Connect" button first).  The dialog drives the
        adapter into ATMA (Monitor All) mode on the 500 kbps HS-CAN-DIAG
        bus (OBD pins 6/14), aggregates frames with IDs 0x072 (challenge,
        ECM) and 0x0A8 (response, BSI), and feeds captured pairs to the
        PIN extractor to recover the 4-char ASCII PIN.

        All status / error / debug output goes to PyPSADiag's main console.
        Non-modal — user can keep working in the main window while sniff
        is running.
        """
        if not self.serialController.isOpen():
            self.writeToOutputView(
                "[PinExtractor] Connect to OBD via PyPSADiag main window first "
                "(serial mode, ELM327 adapter on COM port).")
            return

        # The dialog borrows the raw pyserial.Serial held by the SerialPort
        # transport.  VCI / Bluetooth / WebSocket modes don't expose a raw
        # serial object, so we bail out cleanly if that's the case.
        transport = getattr(self.serialController, 'transport', None)
        raw_serial = getattr(transport, 'serialPort', None)
        if raw_serial is None or not hasattr(raw_serial, 'is_open'):
            self.writeToOutputView(
                "[PinExtractor] Requires a serial-port connection (Arduino "
                "or raw ELM327 adapter on COM port).  Current transport "
                "does not expose a raw serial object.")
            return

        # The sniffer drives raw_serial directly (ATMA monitor mode) and does
        # NOT take the adapter's I/O lock. Suspend the BluetoothAdapter
        # keep-alive for the dialog's lifetime — otherwise its periodic
        # ATI/3E80 writes abort ATMA every 2 s and the sniffer captures
        # nothing. getattr() keeps this a no-op for serial/VCI transports.
        pause = getattr(transport, 'pause_keep_alive', None)
        resume = getattr(transport, 'resume_keep_alive', None)
        if callable(pause):
            pause()

        # Lazy import so sniffer deps don't slow main startup
        from CanFrameSniffDialog import CanFrameSniffDialog
        # Keep a reference so the dialog isn't GC'd when this slot returns
        self._canFrameSnifferDialog = CanFrameSniffDialog(
            serial_port=raw_serial,
            log_callback=self.writeToOutputView,
            parent=self)
        if callable(resume):
            self._canFrameSnifferDialog.finished.connect(lambda *_: resume())
        self._canFrameSnifferDialog.show()

    @Slot()
    def csvReadCallback(self, value: list):
        # Did we had an empty line in CSV? Then skip it.
        if len(value) >= 2:
            self.ui.treeView.changeZoneOption(value[0], value[1])
        self._rememberCSVRow(value)

    @Slot()
    def readZoneListDoneCallback(self):
        if self._readingZones and not self._csvRows:
            self.writeToOutputView(i18n().tr("No data to save as CSV"))
        self._closeReadCSV()
        self.ui.flashEcu.setEnabled(True)

        # Enable UI again
        self.setEnabled(True)
        if getattr(self, "_csvRows", None) is not None:
            self._csvBaseline = self._csvViewValues()
            self._csvPendingBaseline = set()

    @Slot()
    def updateZoneDataback(self, zoneData: str, value: str):
        self.ui.treeView.changeZoneOption(zoneData, value)
        if getattr(self, "_csvRows", None) is not None:
            zone = zoneData.upper()
            for row in reversed(self._csvRows):
                if len(row) >= 2 and row[0].upper() == zone:
                    row[1] = value
                    if self.ui.treeView.isEnabled():
                        self._csvBaseline[zone] = self._csvViewValues().get(zone)
                    else:
                        if not hasattr(self, "_csvPendingBaseline"):
                            self._csvPendingBaseline = set()
                        self._csvPendingBaseline.add(zone)
                    break

    @Slot()
    def outputToTextEditCallback(self, text: str):
        self.writeToOutputView(text)

    @Slot()
    def serialPacketReceiverCallback(self, packet: list, time: float):
        self.writeToOutputView(str(packet))
        if not self._readingZones or not _csvRowHasData(packet):
            return

        self._rememberCSVRow(packet)
        if self._pendingReadBackupName is not None:
            filename = self._pendingReadBackupName
            self._pendingReadBackupName = None
            try:
                backup, self.stream, self.csvWriter = self._createReadBackup(filename, packet)
            except OSError as exc:
                self.writeToOutputView(f"{i18n().tr('Could not create the CSV backup')}: {exc}")
                return
            self._lastReadBackupName = backup.name
            self.ui.setCurrentCSVFile(str(backup))
            self.writeToOutputView(f"{i18n().tr('CSV backup')}: {backup}")
        elif self.csvWriter is not None:
            try:
                self.csvWriter.writerow(packet)
                self.stream.flush()
            except OSError as exc:
                self.csvWriter = None
                self.writeToOutputView(f"{i18n().tr('Could not write to the CSV backup')}: {exc}")


if __name__ == "__main__":
  if sys.platform == "win32":
    import WindowsTaskbar

    WindowsTaskbar.set_process_app_id()

  script_path = Path(__file__).resolve()
  QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
  app = QApplication(sys.argv)
  try:
    prepare_config()
  except OSError as error:
    QMessageBox.critical(None, "PyPSADiag", str(error))
    sys.exit(1)

  popup_style = FlatPopups(app)
  app.installEventFilter(popup_style)
  app.setWindowIcon(QIcon(str(script_path.parent / "extras" / "linux" / "icon.png")))

  window = MainWindow(app)
  if sys.platform == "win32" and not getattr(sys, "frozen", False):
    WindowsTaskbar.set_source_window_icon(app, window, script_path)
  window.show()

  sys.exit(app.exec())
