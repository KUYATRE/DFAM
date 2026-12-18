"""Reference comparison dialog and public calculation API."""
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel,
    QMessageBox, QSplitter, QVBoxLayout, QWidget,
)
from qfluentwidgets import PushButton as QPushButton
from fluent_ui import FluentLineEdit as QLineEdit, FluentComboBox as QComboBox
from step_statistics import StepStatisticsDialog
from process_logs.statistics import (
    STATISTICS, ReferenceComparison as ReferenceComparison, StepStatistics as StepStatistics,
    STEP_COLUMNS as STEP_COLUMNS, SENSOR_COLUMNS as SENSOR_COLUMNS,
    compare_step_statistics, export_reference_comparison,
)


class ReferenceComparisonDialog(QDialog):
    def __init__(self, target, target_path, reference_loader, parent=None):
        super().__init__(parent)
        self.target, self.target_path = target, Path(target_path)
        self.reference_loader = reference_loader
        self.reference_path = None
        self.result = None
        self.setWindowTitle("Reference Comparison")
        self.resize(1200, 780)
        layout = QVBoxLayout(self)
        target_label = QLabel(f"Target: {self.target_path}")
        target_label.setWordWrap(True)
        layout.addWidget(target_label)
        row = QHBoxLayout()
        self.reference_label = QLabel("Reference: Select a log to compare.")
        self.reference_label.setWordWrap(True)
        row.addWidget(self.reference_label, 1)
        self.choose_button = QPushButton("Select reference CSV...")
        self.choose_button.clicked.connect(self.choose_reference)
        row.addWidget(self.choose_button)
        layout.addLayout(row)
        description = QLabel("Delta = target − reference  |  Percent delta = delta / |reference| × 100 (blank for a zero reference)\n"
                             "Steps match by number and occurrence. Statistics cover each full step and do not classify runs as normal or abnormal.")
        description.setWordWrap(True)
        layout.addWidget(description)
        self.status = QLabel("Select a reference log to see differences in step durations and sensor statistics.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        splitter = QSplitter(Qt.Vertical)
        self.steps_table = StepStatisticsDialog._table()
        splitter.addWidget(self.steps_table)
        detail = QWidget()
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        filters = QHBoxLayout()
        self.sensor_filter = QLineEdit()
        self.sensor_filter.setPlaceholderText("Search sensors in selected step...")
        self.sensor_filter.setClearButtonEnabled(True)
        filters.addWidget(self.sensor_filter, 1)
        self.statistic = QComboBox()
        self.statistic.addItems(STATISTICS + ["All statistics"])
        filters.addWidget(self.statistic)
        detail_layout.addLayout(filters)
        self.sensors_table = StepStatisticsDialog._table()
        detail_layout.addWidget(self.sensors_table)
        splitter.addWidget(detail)
        splitter.setSizes([280, 280])
        layout.addWidget(splitter, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.notes_button = QPushButton("Calculation notes")
        self.notes_button.setEnabled(False)
        self.notes_button.clicked.connect(self.show_notes)
        buttons.addButton(self.notes_button, QDialogButtonBox.ActionRole)
        self.export_button = QPushButton("Export comparison (Excel)")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self.export_excel)
        buttons.addButton(self.export_button, QDialogButtonBox.ActionRole)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.steps_table.itemSelectionChanged.connect(self.refresh_sensors)
        self.sensor_filter.textChanged.connect(self.refresh_sensors)
        self.statistic.currentTextChanged.connect(self.refresh_sensors)

    def choose_reference(self):
        start = self.reference_path or self.target_path
        path, _ = QFileDialog.getOpenFileName(self, "Select reference log", str(start.parent), "CSV files (*.csv)")
        if path:
            self.set_reference_path(path)

    def set_reference_path(self, path):
        try:
            reference = self.reference_loader(Path(path))
            result = compare_step_statistics(reference, self.target)
        except Exception as exc:
            QMessageBox.critical(self, "Reference load failed", f"Could not read the reference log.\n{exc}")
            return False
        self.reference_path, self.result = Path(path), result
        self.reference_label.setText(f"Reference: {self.reference_path}")
        self.choose_button.setText("Change reference CSV...")
        self.steps_table.blockSignals(True)
        StepStatisticsDialog._fill(self.steps_table, result.steps.drop(
            columns=["Pair", "Reference duration basis", "Target duration basis"]))
        self.steps_table.clearSelection()
        self.steps_table.blockSignals(False)
        count = int(result.steps["Match"].eq("Matched").sum())
        self.status.setText(f"Matched steps: {count} of {len(result.steps)} segments shown. "
                            "See the Time comparison and Match columns for missing data or differences in calculation basis.")
        self.export_button.setEnabled(True)
        self.notes_button.setEnabled(True)
        if not result.steps.empty:
            self.steps_table.selectRow(0)
        self.refresh_sensors()
        return True

    def refresh_sensors(self):
        if self.result is None:
            return
        row = self.steps_table.currentRow()
        metrics = self.result.sensors
        if row < 0 or row >= len(self.result.steps):
            filtered = metrics.iloc[:0]
        else:
            pair = self.result.steps.iloc[row]["Pair"]
            filtered = metrics.loc[metrics["Pair"].eq(pair)]
        text = self.sensor_filter.text().strip()
        if text:
            filtered = filtered.loc[filtered["Sensor"].str.contains(text, case=False, regex=False)]
        if self.statistic.currentText() != "All statistics":
            filtered = filtered.loc[filtered["Statistic"].eq(self.statistic.currentText())]
        StepStatisticsDialog._fill(self.sensors_table, filtered.drop(columns=["Pair", "Step", "Occurrence"]))

    def show_notes(self):
        if self.result is not None:
            QMessageBox.information(self, "Calculation notes", "\n\n".join(self.result.notes))

    def export_excel(self):
        if self.result is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save Reference Comparison",
                                             str(self.target_path.with_name(self.target_path.stem + "_comparison.xlsx")),
                                             "Excel files (*.xlsx)")
        if not path:
            return
        try:
            export_reference_comparison(self.result, path, self.reference_path, self.target_path)
        except Exception as exc:
            QMessageBox.critical(self, "Export failed", f"Could not save the Excel workbook.\n{exc}")
            return
        QMessageBox.information(self, "Export", f"Workbook saved.\n{path}")
