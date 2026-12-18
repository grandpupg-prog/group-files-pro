#!/usr/bin/env python3
"""Group Files Pro — Arabic desktop GUI (PySide6) over core.py."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QDesktopServices, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QMenu,
    QSpinBox,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import core
from core import Config, State, detect_category, detect_level, load_csv_into_state

APP_NAME = "Group Files Pro"
STATUS_AR = {"pending": "⏳ متبقي", "completed": "✅ مكتمل", "failed": "❌ فاشل"}
STATUS_COLOR = {"pending": "#fbbf24", "completed": "#34d399", "failed": "#f87171"}


def resource_path(name: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / name


def data_dir() -> Path:
    """Data lives beside the EXE when writable, else in Documents."""
    if getattr(sys, "frozen", False):
        beside = Path(sys.executable).resolve().parent
    else:
        beside = Path(__file__).resolve().parent
    try:
        probe = beside / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return beside
    except OSError:
        fallback = Path.home() / "Documents" / "GroupFilesPro"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


class QtLogHandler(logging.Handler):
    def __init__(self, emit):
        super().__init__()
        self.emit = emit

    def emit(self, record):
        self.emit(self.format(record))


class Worker(QThread):
    log_line = Signal(str)
    progress = Signal(int, int, str, bool)
    need_user = Signal()
    done = Signal(str)

    def __init__(self, cfg: Config, action: str, items=None, ext_filter=None,
                 limit=None):
        super().__init__()
        self.cfg = cfg
        self.action = action
        self.items = items
        self.ext_filter = ext_filter
        self.limit = limit
        self.stop_flag = threading.Event()
        self.user_ready = threading.Event()

    def stop(self):
        self.stop_flag.set()

    def confirm_user_ready(self):
        self.user_ready.set()

    async def _wait_for_user(self):
        self.need_user.emit()
        while not self.user_ready.is_set():
            if self.stop_flag.is_set():
                raise RuntimeError("تم الإيقاف قبل بدء السحب.")
            await asyncio.sleep(0.2)

    async def _run(self):
        state = State(self.cfg.db_file)
        try:
            if self.action == "scrape":
                await core.with_browser(
                    self.cfg,
                    lambda b: core.scrape_links(
                        b, self.cfg, state, wait_for_user=self._wait_for_user),
                )
            else:
                await core.with_browser(
                    self.cfg,
                    lambda b: core.run_downloads(
                        b, self.cfg, state,
                        ext_filter=self.ext_filter,
                        limit=self.limit,
                        retry_failed=(self.action == "retry"),
                        items=self.items,
                        progress=lambda i, n, item, ok: self.progress.emit(
                            i, n, item["title"], ok),
                        should_stop=self.stop_flag.is_set,
                    ),
                )
        finally:
            state.close()

    def run(self):
        handler = QtLogHandler(self.log_line.emit)
        handler.setFormatter(logging.Formatter("%(message)s"))
        core.log.addHandler(handler)
        core.log.setLevel(logging.INFO)
        try:
            asyncio.run(self._run())
            self.done.emit("خلصنا ✅")
        except Exception as exc:  # surfaced in the GUI log, never swallowed
            self.log_line.emit(f"❌ {exc}")
            self.done.emit("حصلت مشكلة، شوف السجل تحت.")
        finally:
            core.log.removeHandler(handler)


STYLE = """
QWidget { background: #0b1020; color: #e5e7eb;
          font-family: "Segoe UI", Tahoma, Arial; font-size: 14px; }
QFrame#card { background: #151b31; border: 1px solid #26304f;
              border-radius: 14px; }
QLabel#cardTitle { color: #94a3b8; font-size: 13px; }
QLabel#cardValue { font-size: 24px; font-weight: 700; }
QLabel#appTitle { font-size: 30px; font-weight: 800; color: white;
                  background: transparent; }
QLabel#appSub { font-size: 15px; color: #dbeafe; background: transparent; }
QPushButton { background: #1e293b; border: 1px solid #334155;
              border-radius: 10px; padding: 9px 10px; font-weight: 600; }
QPushButton:hover { background: #273549; }
QPushButton:disabled { color: #64748b; background: #111827; }
QPushButton#primary { background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
                      stop:0 #2563eb, stop:1 #7c3aed); border: none; color: white; }
QPushButton#primary:hover { background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
                            stop:0 #3b82f6, stop:1 #8b5cf6); }
QPushButton#danger { background: #7f1d1d; border-color: #991b1b; }
QLineEdit, QComboBox, QSpinBox { background: #111827; border: 1px solid #334155;
                                 border-radius: 9px; padding: 8px 10px; }
QTableWidget { background: #0f172a; alternate-background-color: #131c33;
               border: 1px solid #26304f; border-radius: 12px;
               gridline-color: #1e293b; }
QHeaderView::section { background: #1e293b; color: #cbd5e1; padding: 9px;
                       border: none; font-weight: 700; }
QPlainTextEdit { background: #070b16; border: 1px solid #26304f;
                 border-radius: 12px; color: #a5f3fc;
                 font-family: Consolas, monospace; font-size: 12px; }
QProgressBar { background: #111827; border: 1px solid #334155;
               border-radius: 9px; height: 18px; text-align: center; }
QProgressBar::chunk { border-radius: 8px;
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
                stop:0 #06b6d4, stop:0.55 #3b82f6, stop:1 #8b5cf6); }
QCheckBox { spacing: 8px; }
"""


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — منزّل ملفات الجروبات")
        self.resize(1180, 820)
        self.setMinimumSize(960, 680)
        icon = resource_path("assets/icon.png")
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))

        self.base = data_dir()
        os.chdir(self.base)
        self.cfg = Config.load()
        self.worker: Worker | None = None
        self.items: list[dict] = []
        self.tray = self._setup_tray()

        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(12)

        layout.addWidget(self._header())
        layout.addLayout(self._stats_row())
        layout.addLayout(self._actions_row())
        layout.addLayout(self._filters_row())
        layout.addWidget(self._table(), stretch=1)

        self.current_label = QLabel("جاهز. استورد CSV أو اسحب روابط الجروب.")
        layout.addWidget(self.current_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        layout.addWidget(self.progress_bar)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(76)
        layout.addWidget(self.log_box)
        layout.addLayout(self._settings_row())

        self.refresh()
        self.log(f"📁 فولدر البيانات: {self.base}")
        if not self.cfg.csv_file.exists():
            self.log("ابدأ بزر «سحب روابط الجروب»، أو استورد file_links.csv جاهز.")

    # ------------------------------------------------------------- widgets
    def _header(self) -> QWidget:
        frame = QFrame()
        frame.setFixedHeight(112)
        frame.setStyleSheet(
            "QFrame { border-radius: 16px; border: 1px solid #26304f;"
            " background: qlineargradient(x1:0,y1:0,x2:1,y2:0,"
            " stop:0 #0f1e4d, stop:0.55 #1e1b4b, stop:1 #082f3a); }"
        )
        box = QHBoxLayout(frame)
        box.setContentsMargins(22, 12, 22, 12)
        text_box = QVBoxLayout()
        title = QLabel("Group Files Pro")
        title.setObjectName("appTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignRight)
        sub = QLabel("اسحب ملفات الجروب، حمّلها، ورتّبها ذكياً حسب المستوى والتصنيف")
        sub.setObjectName("appSub")
        sub.setAlignment(Qt.AlignmentFlag.AlignRight)
        sub.setWordWrap(True)
        text_box.addWidget(title)
        text_box.addWidget(sub)
        box.addLayout(text_box, stretch=1)
        banner = resource_path("assets/banner.jpg")
        if banner.exists():
            image = QLabel()
            pixmap = QPixmap(str(banner)).scaled(
                430, 88, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation)
            image.setPixmap(pixmap)
            image.setFixedSize(430, 88)
            image.setScaledContents(True)
            image.setStyleSheet("border-radius: 12px;")
            box.addWidget(image)
        return frame

    def _stats_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.stat_labels = {}
        for key, label, color in [
            ("total", "إجمالي الملفات", "#60a5fa"),
            ("completed", "✅ مكتمل", "#34d399"),
            ("pending", "⏳ متبقي", "#fbbf24"),
            ("failed", "❌ فاشل", "#f87171"),
        ]:
            card = QFrame()
            card.setObjectName("card")
            box = QVBoxLayout(card)
            name = QLabel(label)
            name.setObjectName("cardTitle")
            name.setAlignment(Qt.AlignmentFlag.AlignLeft)
            value = QLabel("0")
            value.setObjectName("cardValue")
            value.setStyleSheet(f"color: {color};")
            value.setAlignment(Qt.AlignmentFlag.AlignRight)
            box.addWidget(name)
            box.addWidget(value)
            self.stat_labels[key] = value
            row.addWidget(card)
        return row

    def _actions_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.btn_scrape = QPushButton("سحب الروابط")
        self.btn_download = QPushButton("تحميل المتبقي")
        self.btn_download.setObjectName("primary")
        self.btn_selected = QPushButton("تحميل المحدد")
        self.btn_retry = QPushButton("إعادة الفاشل")
        self.btn_stop = QPushButton("إيقاف")
        self.btn_stop.setObjectName("danger")
        self.btn_stop.setEnabled(False)
        self.btn_import = QPushButton("استيراد CSV")
        self.btn_report = QPushButton("تقرير")
        self.btn_open = QPushButton("التحميلات")
        for btn in [self.btn_scrape, self.btn_download, self.btn_selected,
                    self.btn_retry, self.btn_stop, self.btn_import,
                    self.btn_report, self.btn_open]:
            row.addWidget(btn)
        self.btn_scrape.clicked.connect(lambda: self.start_worker("scrape"))
        self.btn_download.clicked.connect(lambda: self.start_worker("download"))
        self.btn_selected.clicked.connect(self.download_selected)
        self.btn_retry.clicked.connect(lambda: self.start_worker("retry"))
        self.btn_stop.clicked.connect(self.stop_worker)
        self.btn_import.clicked.connect(self.import_csv)
        self.btn_report.clicked.connect(self.export_report)
        self.btn_open.clicked.connect(self.open_downloads)
        return row

    def _filters_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("🔍 ابحث باسم الملف…")
        self.search.textChanged.connect(self.render_table)
        row.addWidget(self.search, stretch=2)

        self.status_filter = self._combo(["كل الحالات", *STATUS_AR.values()])
        self.ext_filter = self._combo(
            ["كل الأنواع", "PDF", "RAR", "XLSX", "XLS", "DOCX", "ZIP", "PPTX"])
        self.level_filter = self._combo(
            ["كل المستويات", "المستوى الأول", "المستوى الثاني", "المستوى الثالث",
             "المستوى الرابع", "المستوى الخامس", "غير مصنف"])
        self.category_filter = self._combo(
            ["كل التصنيفات", "قوائم وأكواد", "جداول وامتحانات", "نتائج",
             "محاضرات وملخصات", "لوائح وقرارات", "كتب ومراجع", "عام"])
        for combo in [self.status_filter, self.ext_filter,
                      self.level_filter, self.category_filter]:
            combo.currentIndexChanged.connect(self.render_table)
            row.addWidget(combo)

        row.addWidget(QLabel("الحد:"))
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(0, 100000)
        self.limit_spin.setValue(0)
        self.limit_spin.setSpecialValueText("الكل")
        row.addWidget(self.limit_spin)
        return row

    @staticmethod
    def _combo(options) -> QComboBox:
        combo = QComboBox()
        combo.addItems(options)
        return combo

    def _table(self) -> QTableWidget:
        table = QTableWidget(0, 8)
        table.setHorizontalHeaderLabels(
            ["✓", "الملف", "النوع", "المستوى", "التصنيف الذكي",
             "الحالة", "محاولات", "الحجم"])
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in [0, 2, 3, 4, 5, 6, 7]:
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        table.verticalHeader().setDefaultSectionSize(30)
        table.setColumnWidth(0, 38)
        table.cellDoubleClicked.connect(self.open_item_file)
        self.table = table
        return table

    def _settings_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.organize_check = QCheckBox("ترتيب ذكي في فولدرات")
        self.organize_check.setChecked(self.cfg.organize)
        row.addWidget(self.organize_check)
        self.background_check = QCheckBox("تشغيل في الخلفية (متصفح مخفي)")
        self.background_check.setChecked(self.cfg.headless)
        self.background_check.setToolTip(
            "التحميل يشتغل من غير ما يفتح متصفح قدامك. "
            "سحب الروابط وتسجيل الدخول بيحتاجوا متصفح ظاهر أول مرة.")
        row.addWidget(self.background_check)
        self.btn_hide = QPushButton("تصغير للخلفية")
        self.btn_hide.clicked.connect(self.hide_to_tray)
        row.addWidget(self.btn_hide)
        row.addWidget(QLabel("دفعة:"))
        self.batch_spin = QSpinBox()
        self.batch_spin.setRange(1, 50)
        self.batch_spin.setValue(self.cfg.batch_size)
        row.addWidget(self.batch_spin)
        row.addWidget(QLabel("محاولات:"))
        self.retries_spin = QSpinBox()
        self.retries_spin.setRange(1, 5)
        self.retries_spin.setValue(self.cfg.max_retries)
        row.addWidget(self.retries_spin)
        row.addStretch()
        row.addWidget(QLabel("الإصدار 4.0"))
        return row

    # ---------------------------------------------------------------- data
    def log(self, message: str):
        self.log_box.appendPlainText(message)

    def refresh(self):
        state = State(self.cfg.db_file)
        try:
            if self.cfg.csv_file.exists():
                load_csv_into_state(self.cfg, state)
            self.items = state.all_items()
            counts = state.counts()
        finally:
            state.close()
        for key, label in self.stat_labels.items():
            label.setText(str(counts.get(key, 0)))
        self.render_table()

    def visible_items(self) -> list[dict]:
        query = self.search.text().strip().lower()
        status = self.status_filter.currentText()
        ext = self.ext_filter.currentText()
        level = self.level_filter.currentText()
        category = self.category_filter.currentText()
        result = []
        for item in self.items:
            if query and query not in item["title"].lower():
                continue
            if status != "كل الحالات" and STATUS_AR[item["status"]] != status:
                continue
            if ext != "كل الأنواع" and item["ext"] != f".{ext.lower()}":
                continue
            if level != "كل المستويات" and detect_level(item["title"]) != level:
                continue
            if category != "كل التصنيفات" and detect_category(item["title"]) != category:
                continue
            result.append(item)
        return result

    def render_table(self):
        items = self.visible_items()
        self.table.setRowCount(len(items))
        for row, item in enumerate(items):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable |
                           Qt.ItemFlag.ItemIsEnabled)
            check.setCheckState(Qt.CheckState.Unchecked)
            check.setData(Qt.ItemDataRole.UserRole, item["url"])
            self.table.setItem(row, 0, check)

            values = [
                item["title"],
                item["ext"].lstrip(".").upper(),
                detect_level(item["title"]),
                detect_category(item["title"]),
                STATUS_AR[item["status"]],
                str(item["attempts"]),
                f"{item['size'] / 1024:.0f} KB" if item["size"] else "—",
            ]
            for col, value in enumerate(values, start=1):
                cell = QTableWidgetItem(value)
                cell.setFlags(Qt.ItemFlag.ItemIsEnabled |
                              Qt.ItemFlag.ItemIsSelectable)
                if col == 5:
                    cell.setForeground(QColor(STATUS_COLOR[item["status"]]))
                self.table.setItem(row, col, cell)
        self.current_label.setText(
            f"معروض {len(items)} من {len(self.items)} ملف. "
            "علّم على ملفات واضغط «تحميل المحدد»، أو حمّل المتبقي كله.")

    # -------------------------------------------------------------- actions
    def apply_settings(self, action: str | None = None):
        self.cfg.organize = self.organize_check.isChecked()
        # Scraping needs a visible browser (manual login + Files tab);
        # downloads can run fully in the background once logged in.
        self.cfg.headless = self.background_check.isChecked() and action != "scrape"
        if action == "scrape" and self.background_check.isChecked():
            self.log("ℹ️ سحب الروابط هيفتح المتصفح ظاهر عشان تسجيل الدخول، "
                     "وبعدها التحميل يقدر يشتغل في الخلفية.")
        self.cfg.batch_size = self.batch_spin.value()
        self.cfg.max_retries = self.retries_spin.value()

    def set_busy(self, busy: bool):
        for btn in [self.btn_scrape, self.btn_download, self.btn_selected,
                    self.btn_retry, self.btn_import]:
            btn.setEnabled(not busy)
        self.btn_stop.setEnabled(busy)

    def start_worker(self, action: str, items=None):
        if self.worker and self.worker.isRunning():
            return
        self.apply_settings(action)
        ext_text = self.ext_filter.currentText()
        ext_filter = None if ext_text == "كل الأنواع" else {f".{ext_text.lower()}"}
        limit = self.limit_spin.value() or None
        self.worker = Worker(self.cfg, action, items=items,
                             ext_filter=ext_filter, limit=limit)
        self.worker.log_line.connect(self.log)
        self.worker.progress.connect(self.on_progress)
        self.worker.need_user.connect(self.on_need_user)
        self.worker.done.connect(self.on_worker_done)
        self.progress_bar.setValue(0)
        self.set_busy(True)
        self.worker.start()

    def download_selected(self):
        urls = []
        for row in range(self.table.rowCount()):
            check = self.table.item(row, 0)
            if check and check.checkState() == Qt.CheckState.Checked:
                urls.append(check.data(Qt.ItemDataRole.UserRole))
        by_url = {item["url"]: item for item in self.items}
        selected = [by_url[u] for u in urls
                    if u in by_url and by_url[u]["status"] != "completed"]
        if not selected:
            QMessageBox.information(
                self, APP_NAME,
                "علّم على ملف واحد على الأقل لسه ما اكتملش.")
            return
        self.log(f"☑️ تحميل {len(selected)} ملف محدد…")
        self.start_worker("download", items=selected)

    def stop_worker(self):
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.confirm_user_ready()
            self.log("⏹️ طلب إيقاف… هيقف بعد الملف الحالي.")

    def on_progress(self, index, total, title, ok):
        self.progress_bar.setValue(round(index / total * 100))
        self.current_label.setText(
            f"{'✅' if ok else '❌'} [{index}/{total}] {title}")

    def on_need_user(self):
        QMessageBox.information(
            self, APP_NAME,
            "سجّل دخولك في المتصفح، افتح الجروب ثم تبويب Files،\n"
            "وبعدها اضغط OK هنا عشان يبدأ السحب.")
        if self.worker:
            self.worker.confirm_user_ready()

    def _setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return None
        icon_path = resource_path("assets/icon.png")
        tray = QSystemTrayIcon(
            QIcon(str(icon_path)) if icon_path.exists() else QIcon(), self)
        tray.setToolTip(APP_NAME)
        menu = QMenu()
        show_action = QAction("إظهار التطبيق", self)
        show_action.triggered.connect(self.show_from_tray)
        stop_action = QAction("إيقاف الشغل الحالي", self)
        stop_action.triggered.connect(self.stop_worker)
        quit_action = QAction("خروج", self)
        quit_action.triggered.connect(self.quit_app)
        menu.addAction(show_action)
        menu.addAction(stop_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        tray.setContextMenu(menu)
        tray.activated.connect(
            lambda reason: self.show_from_tray()
            if reason == QSystemTrayIcon.ActivationReason.DoubleClick else None)
        tray.show()
        return tray

    def hide_to_tray(self):
        if self.tray is None:
            self.showMinimized()
            return
        self.hide()
        self.tray.showMessage(
            APP_NAME,
            "التطبيق شغال في الخلفية. دوس مرتين على الأيقونة عشان يظهر.",
            QSystemTrayIcon.MessageIcon.Information, 4000)

    def show_from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_app(self):
        if self.worker and self.worker.isRunning():
            self.stop_worker()
            self.worker.wait(5000)
        QApplication.quit()

    def on_worker_done(self, message: str):
        self.set_busy(False)
        self.current_label.setText(message)
        self.log(message)
        self.refresh()
        if self.tray is not None and not self.isVisible():
            self.tray.showMessage(
                APP_NAME, message,
                QSystemTrayIcon.MessageIcon.Information, 6000)

    def import_csv(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "اختر file_links.csv", str(self.base), "CSV (*.csv)")
        if not path:
            return
        shutil.copyfile(path, self.base / "file_links.csv")
        self.cfg.csv_file = Path("file_links.csv")
        self.log(f"📥 تم استيراد {Path(path).name}")
        self.refresh()

    def export_report(self):
        state = State(self.cfg.db_file)
        try:
            if self.cfg.csv_file.exists():
                load_csv_into_state(self.cfg, state)
            report = state.export_report()
        finally:
            state.close()
        self.log(f"📊 التقرير جاهز: {self.base / report}")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.base / report)))

    def open_downloads(self):
        folder = self.base / self.cfg.output
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def open_item_file(self, row, _col):
        check = self.table.item(row, 0)
        if not check:
            return
        url = check.data(Qt.ItemDataRole.UserRole)
        item = next((i for i in self.items if i["url"] == url), None)
        if item and item["local_path"] and Path(item["local_path"]).exists():
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(Path(item["local_path"]).resolve())))

    def closeEvent(self, event):
        # Closing while work runs just hides to the tray; it keeps going.
        if self.worker and self.worker.isRunning() and self.tray is not None:
            event.ignore()
            self.hide_to_tray()
            return
        if self.worker and self.worker.isRunning():
            answer = QMessageBox.question(
                self, APP_NAME, "فيه شغل شغال. تقفل وتوقف؟")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.stop_worker()
            self.worker.wait(5000)
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    app.setFont(QFont("Segoe UI", 11))
    app.setStyleSheet(STYLE)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
