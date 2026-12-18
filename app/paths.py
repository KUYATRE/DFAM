"""Log directory settings, HMI defaults and the path editor."""

from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QMessageBox,
    QVBoxLayout,
)
from qfluentwidgets import PushButton as QPushButton
from qfluentwidgets import TitleLabel

from fluent_ui import FluentLineEdit as QLineEdit
from ui_theme import apply_chrome_input_styles

DEFAULT_PROC_LOG_DIR = r"C:\hmi\System\ProcLog"


def read_paths(settings: QSettings, root_dir: Path, alarm_dir: Path,
               history_dir: Path, proc_log_dir: Path) -> tuple[Path, Path, Path, Path]:
    def existing(key, default):
        value = settings.value(key, str(default), type=str)
        return Path(value).resolve() if value and Path(value).exists() else default

    root = existing("paths/root_dir", root_dir)
    alarm = existing("paths/alarm_dir", alarm_dir)
    history = existing("paths/history_dir", history_dir)
    # Keep the gas source even if the drive is temporarily unavailable.
    proc = settings.value("paths/proc_log_dir", str(proc_log_dir), type=str).strip()
    return root, alarm, history, Path(proc).resolve() if proc else proc_log_dir


def write_paths(settings: QSettings, root: Path, alarm: Path, history: Path, proc: Path):
    settings.setValue("paths/root_dir", str(root))
    settings.setValue("paths/alarm_dir", str(alarm))
    settings.setValue("paths/history_dir", str(history))
    settings.setValue("paths/proc_log_dir", str(proc))
    settings.sync()


class AppSettingsDialog(QDialog):
    def __init__(self, root_dir: str = "", alarm_dir: str = "", history_dir: str = "", parent=None,
                 *, proc_log_dir: str = DEFAULT_PROC_LOG_DIR):
        super().__init__(parent)
        self.setWindowTitle("Log Path Settings")
        self.resize(860, 380)

        self.root_edit = QLineEdit(root_dir)
        self.alarm_edit = QLineEdit(alarm_dir)
        self.history_edit = QLineEdit(history_dir)
        self.proc_log_edit = QLineEdit(proc_log_dir)
        self.proc_log_edit.setPlaceholderText(DEFAULT_PROC_LOG_DIR)
        self.root_edit.setToolTip("RecipeProcLog folder for Process Logs and Heater Life.")
        self.proc_log_edit.setToolTip("ProcLog folder for Gas Usage.")

        self.root_btn = QPushButton("Browse...")
        self.alarm_btn = QPushButton("Browse...")
        self.history_btn = QPushButton("Browse...")
        self.proc_log_btn = QPushButton("Browse...")

        self.root_btn.clicked.connect(lambda: self._pick_dir(self.root_edit))
        self.alarm_btn.clicked.connect(lambda: self._pick_dir(self.alarm_edit))
        self.history_btn.clicked.connect(lambda: self._pick_dir(self.history_edit))
        self.proc_log_btn.clicked.connect(lambda: self._pick_dir(self.proc_log_edit))

        form = QFormLayout()

        row1 = QHBoxLayout()
        row1.addWidget(self.root_edit, 1)
        row1.addWidget(self.root_btn, 0)
        form.addRow("Root dir", row1)

        row2 = QHBoxLayout()
        row2.addWidget(self.alarm_edit, 1)
        row2.addWidget(self.alarm_btn, 0)
        form.addRow("Alarm dir", row2)

        row3 = QHBoxLayout()
        row3.addWidget(self.history_edit, 1)
        row3.addWidget(self.history_btn, 0)
        form.addRow("History dir", row3)

        row4 = QHBoxLayout()
        row4.addWidget(self.proc_log_edit, 1)
        row4.addWidget(self.proc_log_btn, 0)
        form.addRow("ProcLog (Gas Usage)", row4)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(16)
        lay.addWidget(TitleLabel("Log Path Settings", self))
        lay.addLayout(form)
        lay.addWidget(btns)

        apply_chrome_input_styles(self)

    def _pick_dir(self, edit: QLineEdit):
        start = edit.text().strip() or str(Path.cwd())
        path = QFileDialog.getExistingDirectory(self, "Select directory", start)
        if path:
            edit.setText(path)

    def _on_accept(self):
        root_dir = self.root_edit.text().strip()
        alarm_dir = self.alarm_edit.text().strip()
        history_dir = self.history_edit.text().strip()
        proc_log_dir = self.proc_log_edit.text().strip()

        if not root_dir:
            QMessageBox.warning(self, "Settings", "Enter the process log folder (root_dir).")
            return
        if not Path(root_dir).exists():
            QMessageBox.warning(self, "Settings", "The process log folder (root_dir) does not exist.")
            return

        if alarm_dir and not Path(alarm_dir).exists():
            QMessageBox.warning(self, "Settings", "The alarm log folder (alarm_dir) does not exist.")
            return

        if history_dir and not Path(history_dir).exists():
            QMessageBox.warning(self, "Settings", "The run history folder (history_dir) does not exist.")
            return

        if not proc_log_dir:
            QMessageBox.warning(self, "Settings", "Enter the ProcLog folder for Gas Usage.")
            return
        if Path(proc_log_dir).exists() and not Path(proc_log_dir).is_dir():
            QMessageBox.warning(self, "Settings", "Select a folder for the ProcLog path.")
            return

        self.accept()

    def values(self):
        return (
            self.root_edit.text().strip(),
            self.alarm_edit.text().strip(),
            self.history_edit.text().strip(),
            self.proc_log_edit.text().strip(),
        )
