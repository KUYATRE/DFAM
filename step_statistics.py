"""Step statistics dialog and public calculation API."""
from pathlib import Path

import pandas as pd
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QHeaderView,
    QLabel, QMessageBox, QSplitter, QTableWidgetItem, QVBoxLayout, QWidget,
)
from qfluentwidgets import PushButton as QPushButton, TableWidget as QTableWidget
from fluent_ui import FluentLineEdit as QLineEdit
from process_logs.statistics import (
    StepStatistics, SUMMARY_COLUMNS as SUMMARY_COLUMNS, METRIC_COLUMNS as METRIC_COLUMNS,
    export_statistics_tables as export_statistics_tables, export_step_statistics,
    calculate_step_statistics as calculate_step_statistics,
)


class StepStatisticsDialog(QDialog):
    compareRequested = Signal()

    def __init__(self, result: StepStatistics, source: Path, parent=None):
        super().__init__(parent)
        self.result, self.source = result, Path(source)
        self.setWindowTitle("Step Statistics")
        self.resize(1100, 740)
        layout = QVBoxLayout(self)
        title = QLabel(f"{self.source.name}  |  {len(result.summary)} step segments")
        title.setWordWrap(True)
        title.setStyleSheet("font-size:15px; font-weight:600; padding:6px;")
        layout.addWidget(title)
        notes = QLabel("\n".join(result.notes))
        notes.setWordWrap(True)
        layout.addWidget(notes)
        splitter = QSplitter(Qt.Vertical)
        self.steps_table = self._table()
        self._fill(self.steps_table, result.summary)
        splitter.addWidget(self.steps_table)
        detail = QWidget()
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        self.sensor_filter = QLineEdit()
        self.sensor_filter.setPlaceholderText("Search sensors in selected step...")
        self.sensor_filter.setClearButtonEnabled(True)
        detail_layout.addWidget(self.sensor_filter)
        self.sensors_table = self._table()
        detail_layout.addWidget(self.sensors_table)
        splitter.addWidget(detail)
        splitter.setSizes([280, 280])
        layout.addWidget(splitter, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.compare_button = QPushButton("Compare to reference...")
        buttons.addButton(self.compare_button, QDialogButtonBox.ActionRole)
        self.compare_button.clicked.connect(self.compareRequested.emit)
        export = QPushButton("Export all steps (Excel)")
        buttons.addButton(export, QDialogButtonBox.ActionRole)
        export.clicked.connect(self.export_excel)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.steps_table.itemSelectionChanged.connect(self.refresh_sensors)
        self.sensor_filter.textChanged.connect(self.refresh_sensors)
        if not result.summary.empty:
            self.steps_table.selectRow(0)

    @staticmethod
    def _table():
        table = QTableWidget()
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setAlternatingRowColors(True)
        table.setWordWrap(False)
        table.verticalHeader().hide()
        # Keep cell updates cheap. _fill fits the columns after the batch is complete.
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        return table

    @staticmethod
    def _fill(table, frame):
        table.setColumnCount(len(frame.columns))
        table.setHorizontalHeaderLabels(list(frame.columns))
        table.setRowCount(len(frame))
        for row, values in enumerate(frame.itertuples(index=False, name=None)):
            for col, value in enumerate(values):
                text = "—" if pd.isna(value) else (f"{value:.6g}" if isinstance(value, float) else str(value))
                item = QTableWidgetItem(text)
                item.setToolTip("" if pd.isna(value) else str(value))
                table.setItem(row, col, item)
        table.resizeColumnsToContents()

    def refresh_sensors(self):
        row = self.steps_table.currentRow()
        metrics = self.result.metrics
        if row < 0:
            self._fill(self.sensors_table, metrics.iloc[:0])
            return
        segment = self.result.summary.iloc[row]["Segment"]
        filtered = metrics.loc[metrics["Segment"].eq(segment)]
        text = self.sensor_filter.text().strip()
        if text:
            filtered = filtered.loc[filtered["Sensor"].str.contains(text, case=False, regex=False)]
        self._fill(self.sensors_table, filtered.drop(columns=["Segment", "Step", "Occurrence"]))

    def export_excel(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save Step Statistics",
                                             str(self.source.with_name(self.source.stem + "_steps.xlsx")),
                                             "Excel files (*.xlsx)")
        if not path:
            return
        try:
            export_step_statistics(self.result, path, self.source)
        except Exception as exc:
            QMessageBox.critical(self, "Export failed", f"Could not save the Excel workbook.\n{exc}")
            return
        QMessageBox.information(self, "Export", f"Workbook saved.\n{path}")
