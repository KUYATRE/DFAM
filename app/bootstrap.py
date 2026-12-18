"""Windows application identity, one-file resources and the Qt event loop."""

import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from app.logging_setup import logger
from app.main_window import MainWindow
from app.paths import DEFAULT_PROC_LOG_DIR
from fluent_ui import app_stylesheet, configure_fluent


def build_app_stylesheet() -> str:
    return app_stylesheet()


def resource_path(rel: str) -> str:
    if hasattr(sys, "_MEIPASS"):
        return str(Path(sys._MEIPASS) / rel)
    return str(Path(__file__).resolve().parents[1] / rel)


def set_appusermodel_id(app_id: str):
    if sys.platform.startswith("win"):
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)


def main():
    logger.info("[APP] starting")

    set_appusermodel_id("com.dfam.logplotter")

    icon_path = resource_path("icons/LP_icon_big.ico")

    app = QApplication(sys.argv)
    configure_fluent(app)
    app.setWindowIcon(QIcon(icon_path))
    app.setStyleSheet(build_app_stylesheet())

    root_dir = r"C:\hmi\System\RecipeProcLog"
    alarm_dir = r"C:\hmi\System\AlarmHistoryLog"
    history_dir = r"C:\hmi\System\RecipeHistoryLog"
    proc_log_dir = DEFAULT_PROC_LOG_DIR

    win = MainWindow(
        root_dir=root_dir,
        alarm_dir=alarm_dir,
        history_dir=history_dir,
        proc_log_dir=proc_log_dir,
    )
    win.setWindowIcon(QIcon(icon_path))
    win.show()

    win.setWindowIcon(QIcon(icon_path))

    rc = app.exec()
    logger.info(f"[APP] exit code={rc}")
    sys.exit(rc)
