"""Select recent RecipeProcLog runs using filename metadata only."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
from threading import Event

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QHeaderView, QLabel, QTableWidgetItem, QVBoxLayout,
)
from qfluentwidgets import ListView, TableWidget


@dataclass(frozen=True)
class LogMeta:
    path: Path
    tube: str
    recipe: str
    job_id: str
    date_str: str
    time_str: str
    dt: datetime | None


def parse_log_filename(path: Path) -> LogMeta | None:
    if path.suffix.lower() != ".csv":
        return None
    fields = path.stem.rsplit("_", 3)
    if len(fields) != 4 or "_" not in fields[0]:
        return None
    prefix, job, day, time = fields
    tube, recipe = prefix.split("_", 1)
    if not re.fullmatch(r"[0-9]{8}", day) or not re.fullmatch(r"[0-9]{4}(?:[0-9]{2})?", time):
        return None
    try:
        started = datetime(int(day[:4]), int(day[4:6]), int(day[6:]),
                           int(time[:2]), int(time[2:4]), int(time[4:] or 0))
    except ValueError:
        started = None
    return LogMeta(path, tube, recipe.strip(), job, day, time, started)


_TUBE_FOLDER = re.compile(r"(?:TUBE|(?:AR|RP)CVD\d+-)(\d+)", re.I)
_OTHER_LOG_FOLDERS = {"alarmhistorylog", "recipehistorylog", "recipedailyhistorylog", "proclog"}


def tube_folder_number(name: str) -> int | None:
    match = _TUBE_FOLDER.fullmatch(name)
    return int(match[1]) if match else None


def recipe_log_directories(root: Path, cancelled, excluded=()):
    if not root.is_dir():
        raise OSError(f"Process Logs folder is unavailable: {root}")

    def raise_error(error):
        raise error

    for folder, directories, files in root.walk(on_error=raise_error):
        if cancelled():
            return
        directories[:] = [name for name in directories
                          if name.casefold() not in _OTHER_LOG_FOLDERS and folder / name not in excluded]
        relative = folder.relative_to(root)
        tube_folder = next((parent for parent in (relative, *relative.parents)
                            if _TUBE_FOLDER.fullmatch(parent.name)), None)
        yield folder, tube_folder, files


def scan_latest_runs(root: Path, cancelled: Event, excluded=()):
    """Keep up to five runs for each (tube folder, recipe), and five overall."""
    groups = {}
    for folder, tube_folder, files in recipe_log_directories(root, cancelled.is_set, excluded):
        relative = folder.relative_to(root)
        if tube_folder is not None:
            groups.setdefault(str(tube_folder), {})
        for name in files:
            if cancelled.is_set():
                return {}
            run = parse_log_filename(folder / name)
            if run is None or run.dt is None or not run.tube or not run.recipe:
                continue
            if tube_folder is not None:
                tube = str(tube_folder)
            else:
                tube = str(relative) if relative.parts else run.tube
            by_recipe = groups.setdefault(tube, {})
            for key in (None, run.recipe):
                recent = by_recipe.setdefault(key, [])
                recent.append(run)
                recent.sort(key=lambda entry: (entry.dt, entry.path), reverse=True)
                del recent[5:]
    return groups


class LatestRunScan(QObject):
    completed = Signal(object, str)

    def __init__(self, root, excluded):
        super().__init__()
        self.root = root
        self.excluded = excluded
        self.cancelled = Event()

    def run(self):
        try:
            groups = scan_latest_runs(self.root, self.cancelled, self.excluded)
            error = ""
        except OSError as exc:
            groups, error = {}, str(exc)
        if not self.cancelled.is_set():
            self.completed.emit(groups, error)


class LatestTubeDialog(QDialog):
    def __init__(self, root, parent=None, *, excluded=()):
        super().__init__(parent)
        self.setWindowTitle("Compare latest logs by tube")
        self.resize(920, 465)
        self.groups = {}
        self.checked = set()
        self.choices = {}
        self.recipe = QComboBox()
        self.recipe.setView(ListView(self.recipe))
        self.recipe.addItem("All recipes")
        self.recipe.setEnabled(False)
        self.recipe.currentIndexChanged.connect(self.show_runs)
        self.table = TableWidget()
        self.table.setWordWrap(False)
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["Tube folder", "Recipe", "Run time", "Log file (latest 5)"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.itemChanged.connect(self._check_changed)
        self.status = QLabel("Finding runs by filename…")
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.compare = buttons.button(QDialogButtonBox.Ok)
        self.compare.setText("Compare")
        self.compare.setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.addRow("Recipe", self.recipe)
        layout.addLayout(form)
        layout.addWidget(self.table)
        layout.addWidget(self.status)
        layout.addWidget(buttons)
        self.scan = LatestRunScan(root, excluded)
        self.scan.completed.connect(self._loaded, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(QRunnable.create(self.scan.run))

    @Slot(object, str)
    def _loaded(self, groups, error):
        if self.scan.cancelled.is_set():
            return
        self.groups = groups
        if error:
            self.status.setText(error)
            return
        recipes = {r for by_recipe in groups.values() for r in by_recipe if r is not None}
        for name in sorted(recipes, key=str.casefold):
            self.recipe.addItem(name, name)
        self.recipe.setEnabled(bool(recipes))
        self.show_runs()

    @Slot()
    def show_runs(self):
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.choices.clear()
        for tube in sorted(self.groups, key=str.casefold):
            row = self.table.rowCount()
            self.table.insertRow(row)
            runs = self.groups[tube].get(self.recipe.currentData(), [])
            item = QTableWidgetItem(tube)
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable if runs else Qt.NoItemFlags)
            item.setCheckState(Qt.Checked if runs and tube in self.checked else Qt.Unchecked)
            self.table.setItem(row, 0, item)
            if not runs:
                message = "No run for this recipe" if self.recipe.currentData() else "No matching log"
                self.table.setItem(row, 3, QTableWidgetItem(message))
                continue
            picker = QComboBox()
            picker.setView(ListView(picker))
            for run in runs:
                picker.addItem(run.path.name, run)
                picker.setItemData(picker.count() - 1, str(run.path), Qt.ToolTipRole)
            self.table.setCellWidget(row, 3, picker)
            self.table.setRowHeight(row, max(self.table.rowHeight(row), picker.sizeHint().height() + 2))
            self.choices[tube] = picker
            picker.currentIndexChanged.connect(lambda _, r=row, p=picker: self._show_run(r, p))
            self._show_run(row, picker)
        self.table.blockSignals(False)
        self._update_count()

    def _show_run(self, row, picker):
        run = picker.currentData()
        picker.setToolTip(str(run.path))
        self.table.setItem(row, 1, QTableWidgetItem(run.recipe))
        self.table.setItem(row, 2, QTableWidgetItem(run.dt.strftime("%Y-%m-%d %H:%M:%S")))

    @Slot(QTableWidgetItem)
    def _check_changed(self, item):
        if item.column() == 0:
            if item.checkState() == Qt.Checked:
                self.checked.add(item.text())
            else:
                self.checked.discard(item.text())
            self._update_count()

    def selected_runs(self):
        return {picker.currentData().path: tube for tube, picker in self.choices.items()
                if tube in self.checked}

    def _update_count(self):
        count = len(self.selected_runs())
        self.compare.setEnabled(count >= 2)
        if not self.choices:
            self.status.setText("No matching process logs.")
        elif count < 2:
            self.status.setText("Select at least two tubes.")
        else:
            self.status.setText(f"{count} tubes selected")

    def done(self, result):
        self.scan.cancelled.set()
        super().done(result)
