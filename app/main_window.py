"""Desktop navigation, file tree and lifetime of embedded tools."""

import re
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QDir, QSettings, QSortFilterProxyModel, Qt, QTimer, QTimeZone
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileSystemModel,
    QHBoxLayout,
    QMessageBox,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    DotInfoBadge,
    FluentWindow,
    NavigationItemPosition,
    TitleLabel,
)
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets import TreeView as QTreeView

from app.paths import DEFAULT_PROC_LOG_DIR, AppSettingsDialog, read_paths, write_paths
from app.plot_panel import CsvPlotPanel
from boat_timeline import BoatTimelineDialog
from fluent_ui import APP_VERSION, SettingsPage
from fluent_ui import FluentLineEdit as QLineEdit
from gas_usage_dialog import GasUsageDialog
from heater_life_dialog import HeaterLifeDialog
from heater_monitor import HeaterMonitor
from latest_tube_logs import LatestTubeDialog, tube_folder_number
from ui_theme import apply_chrome_input_styles, apply_shadow


class TreeFilterProxyModel(QSortFilterProxyModel):
    """
    QFileSystemModel용 트리 검색/필터
    - 파일명/경로 기준으로 필터
    - 디렉터리는 하위에 매칭 항목이 있으면 표시
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self._filter_text = ""
        self._utc = QTimeZone.utc()

    def setFilterText(self, text: str):
        text = (text or "").strip().lower()
        if text != self._filter_text:
            self.beginFilterChange()
            self._filter_text = text
            self.endFilterChange(self.Direction.Rows)

    @staticmethod
    @lru_cache(maxsize=8192)
    def _name_key(name):
        parts = tuple(int(part) if part.isdecimal() else part
                      for part in re.split(r"(\d+)", name.casefold()))
        return parts, name

    def lessThan(self, left, right):
        model = self.sourceModel()
        if not isinstance(model, QFileSystemModel):
            return super().lessThan(left, right)

        if (model.isDir(left) or model.isDir(right)) and left.parent() == model.index(model.rootPath()):
            def tube_key(index):
                if model.isDir(index):
                    name = model.fileName(index)
                    number = tube_folder_number(name)
                    if number is not None:
                        return (0, number, self._name_key(name))
                return (1,)

            left_key, right_key = tube_key(left), tube_key(right)
            if left_key != right_key:
                # Qt reverses the comparator for a descending header.
                return left_key > right_key if self.sortOrder() == Qt.DescendingOrder else left_key < right_key

        if left.column() == 3:
            # Sorting by instant avoids a local time conversion for every comparison.
            left_time = model.lastModified(left, self._utc)
            right_time = model.lastModified(right, self._utc)
            if left_time != right_time:
                return left_time < right_time
        elif left.column() != 0:
            return super().lessThan(left, right)

        # Natural filename order also breaks ties between identical timestamps.
        return self._name_key(model.fileName(left)) < self._name_key(model.fileName(right))

    def filterAcceptsRow(self, source_row, source_parent):
        if not self._filter_text:
            return True

        model = self.sourceModel()
        idx = model.index(source_row, 0, source_parent)
        if not idx.isValid():
            return False

        name = str(model.fileName(idx)).lower()
        path = str(model.filePath(idx)).lower()

        if self._filter_text in name or self._filter_text in path:
            return True

        if model.isDir(idx):
            for i in range(model.rowCount(idx)):
                if self.filterAcceptsRow(i, idx):
                    return True

        return False


class MainWindow(FluentWindow):
    def __init__(self, root_dir: str | Path, alarm_dir: str | Path, history_dir: str | Path,
                 proc_log_dir: str | Path = DEFAULT_PROC_LOG_DIR):
        super().__init__()
        self.root_dir, self.alarm_dir, self.history_dir, self.proc_log_dir = read_paths(
            QSettings("DFAM", "LogPlotter"), Path(root_dir).resolve(), Path(alarm_dir).resolve(),
            Path(history_dir).resolve(), Path(proc_log_dir).resolve(),
        )
        self._configure_window()
        self._build_workspace()
        self._build_navigation()
        self._start_monitor()
        self._configure_navigation()

    def _configure_window(self):
        self.setWindowTitle(f"Log Plotter {APP_VERSION}")

        screen = QApplication.primaryScreen()
        geo = screen.availableGeometry()
        w = int(geo.width() * 0.90)
        h = int(geo.height() * 0.85)
        self.resize(w, h)
        self.move(geo.x() + int(geo.width() * 0.05), geo.y() + int(geo.height() * 0.05))

    def _build_workspace(self):
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)
        splitter.setHandleWidth(10)

        self._add_browser(splitter)

        self.plot_panel = CsvPlotPanel(
            alarm_dir=self.alarm_dir,
            history_dir=self.history_dir,
            proc_log_dir=self.proc_log_dir,
        )
        self.plot_panel.root_dir = self.root_dir
        self.plot_panel.historyRequested.connect(self.on_history_requested)
        self.plot_panel.exportRequested.connect(self.on_export_requested)
        self.plot_panel.setMinimumWidth(0)
        self.plot_panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.plot_panel.latestCompareRequested.connect(self.on_latest_compare_requested)
        self.plot_panel.compareRequested.connect(self.on_compare_requested)
        splitter.addWidget(self.plot_panel)

        splitter.setSizes([260, 900])
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 6)
        self.workspace = QWidget()
        self.workspace.setObjectName("logWorkspace")
        page_layout = QVBoxLayout(self.workspace)
        page_layout.setContentsMargins(20, 20, 20, 12)
        page_layout.setSpacing(12)
        heading = QHBoxLayout()
        heading.addWidget(TitleLabel("Process Logs", self.workspace))
        heading.addStretch()
        heading.addWidget(CaptionLabel("PROCESS ANALYTICS", self.workspace))
        page_layout.addLayout(heading)
        page_layout.addWidget(splitter, 1)
        self.addSubInterface(self.workspace, FIF.DOCUMENT, "Process Logs")

    def _add_browser(self, splitter: QSplitter):
        self.model = QFileSystemModel()
        self.model.setRootPath(str(self.root_dir))
        self.model.setFilter(QDir.AllDirs | QDir.Files | QDir.NoDotAndDotDot)
        self.model.setNameFilters(["*.csv"])
        self.model.setNameFilterDisables(False)

        self.proxy_model = TreeFilterProxyModel(self)
        self.proxy_model.setSourceModel(self.model)

        self.tree_search = QLineEdit()
        self.tree_search.setPlaceholderText("Search files and folders")
        self.tree_search.setClearButtonEnabled(True)
        self.tree_search.textChanged.connect(self.on_tree_search_changed)
        self.tree_search.setStyleSheet(
            "QLineEdit{"
            "background:white;"
            "border:1px solid #d9dee7;"
            "border-radius:12px;"
            "padding:8px 10px;"
            "font-size:12px;"
            "}"
            "QLineEdit:focus{border:1px solid #60a5fa;}"
        )

        self.tree = QTreeView()
        self.tree.setModel(self.proxy_model)
        self.tree.setRootIndex(self.proxy_model.mapFromSource(self.model.index(str(self.root_dir))))
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setAlternatingRowColors(True)
        self.tree.setStyleSheet(
            "QTreeView{"
            "background:white;"
            "border:1px solid #d9dee7;"
            "padding:6px;"
            "alternate-background-color:#f8fafc;"
            "}"
            "QTreeView::item{padding: 4px 2px;}"
            "QTreeView::item:hover{background: #e6f4f7;}"
            "QTreeView::item:selected{background: #cfe8f0; color: #111827;}"
            "QHeaderView::section{"
            "background:#f8fafc;"
            "border:none;"
            "border-bottom:1px solid #e5e7eb;"
            "padding:8px;"
            "font-weight:600;"
            "color:#6b7280;"
            "}"
        )

        for col in range(self.model.columnCount()):
            if col not in (0, 3):
                self.tree.hideColumn(col)

        self.tree.setAnimated(True)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(3, Qt.DescendingOrder)
        self.tree.doubleClicked.connect(self.on_tree_double_clicked)
        self.tree.setMinimumWidth(210)
        self.tree.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)

        left_panel = QWidget()
        left_panel.setStyleSheet("background: transparent;")
        left_lay = QVBoxLayout(left_panel)
        left_lay.setContentsMargins(6, 6, 6, 6)
        left_lay.setSpacing(0)

        self.tree_card = CardWidget()
        self.tree_card.setBorderRadius(8)
        self.tree_card.setObjectName("treeCard")
        apply_shadow(self.tree_card, blur=14, y_offset=2)

        tree_card_lay = QVBoxLayout(self.tree_card)
        tree_card_lay.setContentsMargins(10, 10, 10, 10)
        tree_card_lay.setSpacing(0)
        tree_card_lay.addWidget(self.tree_search, 0)
        tree_card_lay.addWidget(self.tree, 1)

        left_lay.addWidget(self.tree_card, 1)
        splitter.addWidget(left_panel)

    def _build_navigation(self):
        self.gas_page = GasUsageDialog(self.proc_log_dir, self, embedded=True)
        self.gas_page.setObjectName("gasUsageDialog")
        self.addSubInterface(self.gas_page, FIF.IOT, "Gas Usage")
        self.settings_page = SettingsPage(self.open_settings_dialog, self)
        self.settings_page.refresh_paths(self)
        self.addSubInterface(self.settings_page, FIF.SETTING, "Settings", NavigationItemPosition.BOTTOM)
        self.navigationInterface.addItem("history", FIF.HISTORY, "Run History",
                                         onClick=self.plot_panel.show_history_dialog, selectable=False)
        self.navigationInterface.addItem("boatTimeline", FIF.HISTORY, "Boat Timeline",
                                         onClick=self.show_boat_timeline, selectable=False)
        heater_item = self.navigationInterface.addItem("heaterLife", FIF.IOT, "Heater Life",
                                                      onClick=self.show_heater_life, selectable=False)
        self.heater_button = heater_item.itemWidget
        self.heater_badge = DotInfoBadge.error(parent=self.heater_button)
        self.heater_badge.setFixedSize(9, 9)
        badge_layout = QHBoxLayout(self.heater_button)
        badge_layout.setContentsMargins(0, 3, 4, 0)
        badge_layout.addWidget(self.heater_badge, 0, Qt.AlignRight | Qt.AlignTop)

    def _start_monitor(self):
        self.heater_monitor = HeaterMonitor(self)
        self.heater_monitor.alertsChanged.connect(self.set_heater_badge)
        self.set_heater_badge(0, 0)

    def _configure_navigation(self):
        self.setMinimumSize(1000, 680)
        self.navigationInterface.setMinimumExpandWidth(850)
        self.navigationInterface.setExpandWidth(188)
        self.navigationInterface.setReturnButtonVisible(False)
        self.navigationInterface.expand(useAni=False)
        self.plot_panel.btn_gas_usage.clicked.disconnect()
        self.plot_panel.btn_gas_usage.clicked.connect(lambda: self.switchTo(self.gas_page))
        self.plot_panel.btn_gas_usage.hide()
        self.plot_panel.btn_history.hide()
        if QApplication.platformName() == "offscreen":
            self.setMicaEffectEnabled(False)
        apply_chrome_input_styles(self)


    def set_heater_badge(self, suspected, held):
        self.heater_badge.setVisible(bool(suspected or held))
        text = f"Heater Life · 이상 의심 {suspected}개 · 판정 보류 {held}개" if suspected or held else "Heater Life"
        self.heater_button.setToolTip(text)
        self.heater_button.setAccessibleDescription(text)

    def show_heater_life(self):
        dialog = HeaterLifeDialog(self.root_dir, self)
        dialog.exec()
        dialog.deleteLater()

    def show_boat_timeline(self):
        settings = QSettings("DFAM", "LogPlotter")
        daily = "RecipeDailyHistoryLog"
        default = self.history_dir.parent / daily
        if not default.is_dir() and not self.history_dir.is_dir() and (Path.cwd() / daily).is_dir():
            default = Path.cwd() / daily
        directory = Path(settings.value("paths/boat_history_dir", str(default), type=str))
        dialog = BoatTimelineDialog(directory, self, history_dir=self.history_dir)
        dialog.folderChanged.connect(lambda path: settings.setValue("paths/boat_history_dir", path))
        dialog.exec()
        dialog.deleteLater()

    def reload_tree_root(self):
        self.model.setRootPath(str(self.root_dir))
        src_root = self.model.index(str(self.root_dir))
        proxy_root = self.proxy_model.mapFromSource(src_root) if hasattr(self, "proxy_model") else src_root

        if hasattr(self, "proxy_model"):
            self.tree.setModel(self.proxy_model)
            self.tree.setRootIndex(proxy_root)
        else:
            self.tree.setModel(self.model)
            self.tree.setRootIndex(src_root)

        self.tree.collapseAll()
        self.plot_panel.set_sources(self.root_dir, self.alarm_dir, self.history_dir, self.proc_log_dir)

        if hasattr(self, "gas_page"):
            self.gas_page.root_edit.setText(str(self.proc_log_dir))
            self.settings_page.refresh_paths(self)
        self.heater_monitor.set_sources(self.root_dir, self.history_dir)

    def open_settings_dialog(self):
        if self.gas_page.worker is not None:
            QMessageBox.information(self, "Calculation in Progress", "Wait for the gas usage calculation to finish or cancel it before changing log paths.")
            return
        dlg = AppSettingsDialog(
            root_dir=str(self.root_dir),
            alarm_dir=str(self.alarm_dir),
            history_dir=str(self.history_dir),
            proc_log_dir=str(self.proc_log_dir),
            parent=self,
        )
        if dlg.exec() != QDialog.Accepted:
            return

        root_dir, alarm_dir, history_dir, proc_log_dir = dlg.values()

        self.root_dir = Path(root_dir).resolve()
        self.alarm_dir = Path(alarm_dir).resolve() if alarm_dir else Path(".").resolve()
        self.history_dir = Path(history_dir).resolve() if history_dir else Path(".").resolve()
        self.proc_log_dir = Path(proc_log_dir).resolve()

        write_paths(QSettings("DFAM", "LogPlotter"), self.root_dir, self.alarm_dir,
                    self.history_dir, self.proc_log_dir)
        self.reload_tree_root()

    def _install_system_menu(self):
        # Settings now has a permanent navigation entry.
        pass

    def closeEvent(self, event):
        if hasattr(self, "gas_page") and self.gas_page.worker is not None:
            self.gas_page.cancel_calculation()
            event.ignore()
            QTimer.singleShot(100, self.close)
            return
        self.heater_monitor.stop()
        super().closeEvent(event)

    def on_tree_search_changed(self, text: str):
        self.proxy_model.setFilterText(text)
        if text.strip():
            self.tree.expandAll()
        else:
            self.tree.collapseAll()
            self.tree.setRootIndex(self.proxy_model.mapFromSource(self.model.index(str(self.root_dir))))

    def on_history_requested(self, area):
        self.plot_panel.show_history_dialog(area)

    def on_export_requested(self, area):
        self.plot_panel.export_history_to_excel()

    def on_compare_requested(self, area):
        idxs = self.tree.selectionModel().selectedRows()
        paths = []
        for idx in idxs:
            src_idx = self.proxy_model.mapToSource(idx)
            p = Path(self.model.filePath(src_idx))
            if p.is_file() and p.suffix.lower() == ".csv":
                paths.append(p)

        if paths:
            self.plot_panel.compare_files(paths, target_area=area)
        else:
            QMessageBox.information(self, "Compare", "Please select CSV files from tree view.")

    def on_latest_compare_requested(self, area):
        dialog = LatestTubeDialog(self.root_dir, self,
                                  excluded=(self.history_dir, self.alarm_dir, self.proc_log_dir))
        try:
            if dialog.exec() == QDialog.Accepted:
                labels = dialog.selected_runs()
                self.plot_panel.compare_files(list(labels), target_area=area, tube_labels=labels)
        finally:
            dialog.deleteLater()

    def on_tree_double_clicked(self, index):
        src_index = self.proxy_model.mapToSource(index)
        path = Path(self.model.filePath(src_index))

        if path.is_dir():
            if self.tree.isExpanded(index):
                self.tree.collapse(index)
            else:
                self.tree.expand(index)
            return

        self.plot_panel.load_csv(path)
