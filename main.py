"""Launch DFAM and preserve imports used by existing scripts."""

from app.bootstrap import build_app_stylesheet, main, resource_path, set_appusermodel_id
from app.chart_view import PowerChartView
from app.chart_widgets import MenuSelectButton, StickyTip
from app.history_dialog import DateRangeDialog, HistoryChartView, HistoryDialog, HistoryScan, HistoryTableModel
from app.main_window import MainWindow, TreeFilterProxyModel
from app.paths import AppSettingsDialog, DEFAULT_PROC_LOG_DIR
from app.plot_area import PlotArea, TitleBar
from app.plot_dialogs import CompareDialog, FilterableList, RefLineDialog, XRangeDialog, YColumnsDialog, YScaleDialog
from app.plot_panel import CsvPlotPanel, NONE_ITEM
from boat_timeline import BoatTimelineDialog
from fluent_ui import APP_VERSION
from gas_usage_dialog import GasUsageDialog
from heater_life_dialog import HeaterLifeDialog
from heater_monitor import HeaterMonitor
from latest_tube_logs import LatestTubeDialog
from process_logs.discovery import parse_log_filename, scan_logs, tube_folder_number
from process_logs.history import HistoryLogMeta, extract_history_meta_from_first_row, scan_history_logs
from process_logs.statistics import calculate_step_statistics
from PySide6.QtWidgets import QMessageBox
from reference_comparison import ReferenceComparisonDialog
from step_statistics import StepStatisticsDialog

__all__ = [
    "build_app_stylesheet", "main", "resource_path", "set_appusermodel_id", "PowerChartView",
    "MenuSelectButton", "StickyTip", "DateRangeDialog", "HistoryChartView", "HistoryDialog",
    "HistoryScan", "HistoryTableModel", "MainWindow", "TreeFilterProxyModel", "AppSettingsDialog",
    "DEFAULT_PROC_LOG_DIR", "PlotArea", "TitleBar", "CompareDialog", "FilterableList", "RefLineDialog",
    "XRangeDialog", "YColumnsDialog", "YScaleDialog", "CsvPlotPanel", "NONE_ITEM", "APP_VERSION",
    "parse_log_filename", "scan_logs", "tube_folder_number", "HistoryLogMeta",
    "extract_history_meta_from_first_row", "scan_history_logs", "calculate_step_statistics",
    "QMessageBox", "BoatTimelineDialog", "GasUsageDialog", "HeaterLifeDialog", "HeaterMonitor",
    "LatestTubeDialog", "ReferenceComparisonDialog", "StepStatisticsDialog",
]

if __name__ == "__main__":
    main()
