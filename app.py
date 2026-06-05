# -*- coding: utf-8 -*-
"""PySide6 GUI - Video Stream Crawler & Downloader"""
import sys
import os
import asyncio
import json
import logging
import threading
from datetime import datetime

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem,
    QHeaderView, QSpinBox, QProgressBar, QFileDialog, QMessageBox,
    QGroupBox, QFormLayout, QTextEdit, QSplitter, QStatusBar, QDialog, QCheckBox,
)
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont, QColor

from models import CrawlConfig, VideoInfo, CrawlResult
from models import CrawlResult as CrawlResultModel
from crawler import MissavCrawler
from downloader import DownloadTask, download_tasks, export_streams_txt, open_with_tool
from config_manager import ConfigManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger(__name__)


# ============ Worker Threads ============

class CrawlWorker(QThread):
    progress = Signal(int, int)
    stream_progress = Signal(int, int, str)
    log_msg = Signal(str)
    finished = Signal(object)
    error = Signal(str)

    def __init__(self, config: CrawlConfig, parent=None):
        super().__init__(parent)
        self.config = config
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        async def _crawl():
            async with MissavCrawler(self.config) as crawler:
                self.log_msg.emit("开始搜索...")
                result = await crawler.crawl_all(
                    progress_callback=lambda p, t: self.progress.emit(p, t),
                    stream_callback=lambda c, t, title: self.stream_progress.emit(c, t, title),
                )
                self.log_msg.emit("搜索完成: {} 个视频".format(len(result.videos)))
                return result

        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            result = loop.run_until_complete(_crawl())
            self.finished.emit(result)
        except Exception as e:
            logger.exception("爬取失败")
            self.error.emit(str(e))
        finally:
            loop.close()


class DownloadWorker(QThread):
    log_msg = Signal(str)
    file_progress = Signal(str, str)
    task_finished = Signal(str, bool, bool)
    all_finished = Signal()

    def __init__(self, tasks, download_dir, external_tool, max_workers=3, parent=None):
        super().__init__(parent)
        self.tasks = tasks
        self.download_dir = download_dir
        self.external_tool = external_tool
        self.max_workers = max_workers
        self._stop_event = threading.Event()

    def cancel(self):
        self._stop_event.set()

    def run(self):
        def cb(title, status):
            self.file_progress.emit(title, status)

        results = download_tasks(
            self.tasks, self.download_dir, self.external_tool,
            self.max_workers, progress_callback=cb, stop_event=self._stop_event,
        )

        for title, m3u8_ok, preview_ok in results:
            self.task_finished.emit(title, m3u8_ok, preview_ok)

        self.all_finished.emit()


# ============ Config Dialog ============

class ConfigDialog(QDialog):
    def __init__(self, config: CrawlConfig, parent=None):
        super().__init__(parent)
        self.config = config
        self.setWindowTitle("设置")
        self.setMinimumWidth(480)
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        group = QGroupBox("基本设置")
        form = QFormLayout(group)

        self.edit_dir = QLineEdit(self.config.download_dir)
        btn = QPushButton("浏览...")
        btn.clicked.connect(self._browse_dir)
        row = QHBoxLayout()
        row.addWidget(self.edit_dir)
        row.addWidget(btn)
        form.addRow("下载目录:", row)

        self.spin_concurrent = QSpinBox()
        self.spin_concurrent.setRange(1, 10)
        self.spin_concurrent.setValue(self.config.max_concurrent_downloads)
        self.spin_concurrent.setToolTip("同时下载的任务数")
        form.addRow("并发下载数:", self.spin_concurrent)

        self.spin_stream_concurrency = QSpinBox()
        self.spin_stream_concurrency.setRange(1, 10)
        self.spin_stream_concurrency.setValue(self.config.concurrent_streams)
        self.spin_stream_concurrency.setToolTip("同时获取流媒体链接的并发数")
        form.addRow("爬取并发数:", self.spin_stream_concurrency)

        self.chk_headless = QCheckBox("无头模式（不显示浏览器窗口）")
        self.chk_headless.setChecked(self.config.headless)
        form.addRow("", self.chk_headless)

        self.edit_tool = QLineEdit(self.config.external_tool)
        self.edit_tool.setPlaceholderText("留空则自动选择内置下载器（如 N_m3u8DL-RE 路径）")
        btn_tool = QPushButton("浏览...")
        btn_tool.clicked.connect(self._browse_tool)
        row_tool = QHBoxLayout()
        row_tool.addWidget(self.edit_tool)
        row_tool.addWidget(btn_tool)
        form.addRow("外部下载工具:", row_tool)

        self.spin_timeout = QSpinBox()
        self.spin_timeout.setRange(10, 120)
        self.spin_timeout.setValue(self.config.timeout_ms // 1000)
        self.spin_timeout.setSuffix(" 秒")
        form.addRow("超时时间:", self.spin_timeout)

        layout.addWidget(group)
        layout.addStretch()

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        save_btn = QPushButton("保存")
        save_btn.clicked.connect(self._save)
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(save_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

    def _browse_dir(self):
        path = QFileDialog.getExistingDirectory(self, "选择下载目录")
        if path:
            self.edit_dir.setText(path)

    def _browse_tool(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择外部下载工具", "",
            "可执行文件 (*.exe);;所有文件 (*.*)"
        )
        if path:
            self.edit_tool.setText(path)

    def _save(self):
        self.config.download_dir = self.edit_dir.text().strip()
        self.config.max_concurrent_downloads = self.spin_concurrent.value()
        self.config.concurrent_streams = self.spin_stream_concurrency.value()
        self.config.headless = self.chk_headless.isChecked()
        self.config.external_tool = self.edit_tool.text().strip()
        self.config.timeout_ms = self.spin_timeout.value() * 1000
        self.accept()


# ============ Main Window ============

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.config_manager = ConfigManager()
        self.config = self.config_manager.load()
        self.crawl_result = None
        self.crawl_worker = None
        self.download_worker = None

        self.setWindowTitle("视频流媒体爬取下载工具")
        self.setMinimumSize(1100, 720)
        self._build_ui()
        self._load_config_to_ui()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        # -- toolbar --
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("关键词:"))
        self.edit_keyword = QLineEdit()
        self.edit_keyword.setPlaceholderText("输入检索关键词，如 oksn")
        self.edit_keyword.setMinimumWidth(160)
        self.edit_keyword.returnPressed.connect(self._start_crawl)
        toolbar.addWidget(self.edit_keyword)

        toolbar.addWidget(QLabel("页数:"))
        self.spin_pages = QSpinBox()
        self.spin_pages.setRange(1, 20)
        self.spin_pages.setValue(3)
        toolbar.addWidget(self.spin_pages)

        self.btn_crawl = QPushButton("开始爬取")
        self.btn_crawl.clicked.connect(self._start_crawl)
        self.btn_crawl.setStyleSheet(
            "QPushButton { background-color: #2196F3; color: white; padding: 6px 14px; font-weight: bold; }"
        )
        toolbar.addWidget(self.btn_crawl)

        self.btn_stop_crawl = QPushButton("停止")
        self.btn_stop_crawl.clicked.connect(self._stop_crawl)
        self.btn_stop_crawl.setEnabled(False)
        toolbar.addWidget(self.btn_stop_crawl)

        toolbar.addStretch()

        self.btn_config = QPushButton("设置")
        self.btn_config.clicked.connect(self._open_config)
        toolbar.addWidget(self.btn_config)

        layout.addLayout(toolbar)

        # -- progress --
        prog_layout = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        prog_layout.addWidget(self.progress_bar)
        self.lbl_status = QLabel("就绪")
        prog_layout.addWidget(self.lbl_status)
        layout.addLayout(prog_layout)

        # -- splitter --
        splitter = QSplitter(Qt.Vertical)

        table_widget = QWidget()
        table_layout = QVBoxLayout(table_widget)
        table_layout.setContentsMargins(0, 0, 0, 0)

        btn_row = QHBoxLayout()
        self.btn_import = QPushButton("导入")
        self.btn_import.clicked.connect(self._import_result)
        btn_row.addWidget(self.btn_import)

        self.btn_export = QPushButton("导出结果")
        self.btn_export.clicked.connect(self._export_result)
        self.btn_export.setEnabled(False)
        btn_row.addWidget(self.btn_export)

        self.btn_dl_selected = QPushButton("下载选中")
        self.btn_dl_selected.clicked.connect(self._download_selected)
        self.btn_dl_selected.setEnabled(False)
        btn_row.addWidget(self.btn_dl_selected)

        self.btn_dl_all = QPushButton("下载全部")
        self.btn_dl_all.clicked.connect(self._download_all)
        self.btn_dl_all.setEnabled(False)
        btn_row.addWidget(self.btn_dl_all)

        self.btn_stop_dl = QPushButton("停止下载")
        self.btn_stop_dl.clicked.connect(self._stop_download)
        self.btn_stop_dl.setEnabled(False)
        btn_row.addWidget(self.btn_stop_dl)

        self.btn_open_dir = QPushButton("打开目录")
        self.btn_open_dir.clicked.connect(self._open_download_dir)
        btn_row.addWidget(self.btn_open_dir)

        self.btn_export_txt = QPushButton("导出TXT")
        self.btn_export_txt.clicked.connect(self._export_streams_txt)
        self.btn_export_txt.setEnabled(False)
        btn_row.addWidget(self.btn_export_txt)

        self.btn_third_tool = QPushButton("三方工具")
        self.btn_third_tool.clicked.connect(self._open_third_tool)
        self.btn_third_tool.setEnabled(False)
        btn_row.addWidget(self.btn_third_tool)

        btn_row.addStretch()
        table_layout.addLayout(btn_row)

        self.table = QTableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["标题", "视频ID", "正片(m3u8)", "预览(MP4)", "状态"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        table_layout.addWidget(self.table)

        splitter.addWidget(table_widget)

        log_widget = QWidget()
        log_layout = QVBoxLayout(log_widget)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_layout.addWidget(QLabel("日志输出:"))
        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.document().setMaximumBlockCount(500)
        log_font = QFont("Microsoft YaHei", 9)
        log_font.setStyleHint(QFont.Monospace)
        self.log_output.setFont(log_font)
        log_layout.addWidget(self.log_output)
        splitter.addWidget(log_widget)

        splitter.setSizes([450, 200])
        layout.addWidget(splitter)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("就绪 - 输入关键词后点击开始爬取")

    # ---- config ----

    def _load_config_to_ui(self):
        self.edit_keyword.setText(self.config.keyword)
        self.spin_pages.setValue(self.config.max_pages)

    def _open_config(self):
        dlg = ConfigDialog(self.config, self)
        if dlg.exec() == QDialog.Accepted:
            self.config_manager.save(self.config)
            self._log("配置已保存")

    # ---- crawl ----

    def _start_crawl(self):
        keyword = self.edit_keyword.text().strip()
        if not keyword:
            QMessageBox.warning(self, "提示", "请输入检索关键词")
            return

        self.config.keyword = keyword
        self.config.max_pages = self.spin_pages.value()

        self.table.setRowCount(0)
        self.btn_crawl.setEnabled(False)
        self.btn_stop_crawl.setEnabled(True)
        self.btn_export.setEnabled(False)
        self.btn_dl_selected.setEnabled(False)
        self.btn_dl_all.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.lbl_status.setText("正在搜索...")

        self.crawl_worker = CrawlWorker(self.config)
        self.crawl_worker.progress.connect(self._on_crawl_progress)
        self.crawl_worker.stream_progress.connect(self._on_stream_progress)
        self.crawl_worker.log_msg.connect(self._log)
        self.crawl_worker.finished.connect(self._on_crawl_finished)
        self.crawl_worker.error.connect(self._on_crawl_error)
        self.crawl_worker.start()


    def _stop_crawl(self):
        if self.crawl_worker and self.crawl_worker.isRunning():
            self.crawl_worker.cancel()
            self._log("用户停止爬取")
            self.crawl_worker.terminate()
            self.crawl_worker = None

        self.btn_crawl.setEnabled(True)
        self.btn_stop_crawl.setEnabled(False)
        self.progress_bar.setVisible(False)
        self.lbl_status.setText("已停止")

    def _on_crawl_progress(self, page, total):
        self.lbl_status.setText("已搜索 {} 页，找到 {} 个视频".format(page, total))

    def _on_stream_progress(self, current, total, title):
        self.progress_bar.setMaximum(total)
        self.progress_bar.setValue(current)
        short = title[:50] + "..." if len(title) > 50 else title
        self.lbl_status.setText("获取流媒体 [{}/{}]: {}".format(current, total, short))
        self._log("[{}/{}] {}".format(current, total, short))

    def _on_crawl_finished(self, result):
        self.crawl_result = result
        self._populate_table(result)
        self.btn_crawl.setEnabled(True)
        self.btn_stop_crawl.setEnabled(False)
        self.btn_export.setEnabled(True)
        self.btn_dl_selected.setEnabled(True)
        self.btn_dl_all.setEnabled(True)
        self.btn_export_txt.setEnabled(True)
        self.btn_third_tool.setEnabled(True)
        self.progress_bar.setVisible(False)

        with_streams = sum(1 for v in result.videos if v.m3u8_url)
        self.lbl_status.setText("完成! {} 个视频，{} 个有流媒体".format(len(result.videos), with_streams))
        self.status_bar.showMessage("爬取完成 - {} 个视频".format(len(result.videos)))
        self.crawl_worker = None

    def _on_crawl_error(self, msg):
        QMessageBox.critical(self, "爬取失败", "错误:\n{}".format(msg))
        self._log("错误: {}".format(msg))
        self.btn_crawl.setEnabled(True)
        self.btn_stop_crawl.setEnabled(False)
        self.progress_bar.setVisible(False)
        self.lbl_status.setText("出错")
        self.crawl_worker = None

    def _populate_table(self, result):
        self.table.setRowCount(len(result.videos))
        for i, v in enumerate(result.videos):
            self.table.setItem(i, 0, QTableWidgetItem(v.title))
            self.table.setItem(i, 1, QTableWidgetItem(v.video_id))

            # Column 2: m3u8
            if v.m3u8_url:
                item = QTableWidgetItem(v.m3u8_url)
                item.setToolTip(v.m3u8_url)
            else:
                item = QTableWidgetItem("无")
                item.setForeground(QColor("gray"))
            self.table.setItem(i, 2, item)

            # Column 3: Preview
            if v.preview_url:
                item = QTableWidgetItem(v.preview_url)
                item.setToolTip(v.preview_url)
            else:
                item = QTableWidgetItem("无")
                item.setForeground(QColor("gray"))
            self.table.setItem(i, 3, item)

            # Column 4: Status
            ok = v.has_m3u8
            si = QTableWidgetItem("OK" if ok else "--")
            si.setForeground(QColor("green") if ok else QColor("red"))
            self.table.setItem(i, 4, si)

        self.table.resizeRowsToContents()

    # ---- import / export ----

    def _import_result(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "导入结果", "",
            "JSON (*.json);;所有文件 (*.*)"
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            videos = []
            for item in data.get("videos", []):
                v = VideoInfo(
                    title=item.get("title", ""),
                    video_id=item.get("video_id", ""),
                    page_url=item.get("page_url", ""),
                    m3u8_url=item.get("m3u8_url", ""),
                    preview_url=item.get("preview_url", ""),
                )
                videos.append(v)
            self.crawl_result = CrawlResult(
                keyword=data.get("keyword", ""),
                timestamp=data.get("timestamp", ""),
                videos=videos,
            )
            self._populate_table(self.crawl_result)
            self.btn_export.setEnabled(True)
            self.btn_dl_selected.setEnabled(True)
            self.btn_dl_all.setEnabled(True)
            self.btn_export_txt.setEnabled(True)
            self.btn_third_tool.setEnabled(True)
            self._log("导入 {} 个视频".format(len(videos)))
            self.status_bar.showMessage("已导入 {} 个视频".format(len(videos)))
        except Exception as e:
            QMessageBox.critical(self, "导入失败", str(e))

    def _export_result(self):
        if not self.crawl_result:
            return
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出结果",
            "missav_{}_{}.json".format(self.config.keyword, ts),
            "JSON (*.json);;所有文件 (*.*)"
        )
        if path:
            self.crawl_result.to_json(path)
            self._log("已导出到 {}".format(path))
            QMessageBox.information(self, "导出成功", "已导出到:\n{}".format(path))

    # ---- download ----

    def _get_selected_videos(self):
        rows = set()
        for idx in self.table.selectedIndexes():
            rows.add(idx.row())
        if not rows:
            QMessageBox.warning(self, "提示", "请先选择要下载的视频（可按 Ctrl 多选）")
            return []
        return [self.crawl_result.videos[r] for r in sorted(rows)]

    def _download_selected(self):
        videos = self._get_selected_videos()
        if videos:
            self._start_downloads(videos)

    def _download_all(self):
        if not self.crawl_result:
            return
        videos = [v for v in self.crawl_result.videos if v.m3u8_url or v.preview_url]
        if not videos:
            QMessageBox.warning(self, "提示", "没有可下载的视频")
            return
        self._start_downloads(videos)

    def _start_downloads(self, videos):
        tasks = []
        for v in videos:
            if v.m3u8_url or v.preview_url:
                tasks.append(DownloadTask(
                    video_title=v.title,
                    m3u8_url=v.m3u8_url,
                    preview_url=v.preview_url,
                    video_id=v.video_id,
                    page_url=v.page_url,
                ))
        if not tasks:
            QMessageBox.warning(self, "提示", "选中视频都没有流媒体链接")
            return

        self.btn_dl_selected.setEnabled(False)
        self.btn_dl_all.setEnabled(False)
        self.btn_stop_dl.setEnabled(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, len(tasks))
        self.progress_bar.setValue(0)

        self._dl_success = 0
        self._dl_preview_ok = 0

        self.download_worker = DownloadWorker(
            tasks, self.config.download_dir,
            self.config.external_tool, self.config.max_concurrent_downloads,
        )
        self.download_worker.file_progress.connect(self._on_dl_progress)
        self.download_worker.task_finished.connect(self._on_dl_task_done)
        self.download_worker.all_finished.connect(self._on_all_dl_done)
        self.download_worker.start()

    def _stop_download(self):
        if self.download_worker and self.download_worker.isRunning():
            self.download_worker.cancel()
            self._log("用户停止下载")

    def _on_dl_progress(self, title, status):
        short = title[:50] + "..." if len(title) > 50 else title
        if status == "done":
            self._log("[正片] 完成 {}".format(short))
            self.lbl_status.setText("{} 正片完成".format(short[:30]))
            self._update_video_status(short[:50] if len(short)<=50 else title, "OK")
        elif status == "done_preview":
            self._log("[预览] 完成 {}".format(short))
            self.lbl_status.setText("{} 预览完成".format(short[:30]))
        elif status == "failed":
            self._log("[正片] 失败 {}".format(short))
        elif status == "failed_preview":
            self._log("[预览] 失败 {}".format(short))
        elif status.startswith("downloading"):
            self._update_video_status(title, "downloading")
        elif status == "cancelled":
            self._log("[{}] 已取消".format(short))
        elif status == "skipped (m3u8)":
            self._log("[正片] 跳过(已存在) {}".format(short))
        elif status == "skipped (preview)":
            self._log("[预览] 跳过(已存在) {}".format(short))
        elif status == "ffmpeg_missing":
            self._log("[正片] 错误: 未安装 ffmpeg")
        elif status == "yt-dlp_missing":
            self._log("[正片] 错误: 未安装 yt-dlp")
        elif "error:" in status:
            self._log("[{}] 错误: {}".format(short, status.split("error:",1)[-1].strip()))
        elif "frag" in status and "%" in status:
            pass
        elif "Retrying" in status:
            pass
        elif "(preview)" in status:
            pass
        elif status.strip():
            if any(kw in status for kw in ["ETA", "MiB/s", "GiB", "% of"]):
                msg = status.split("ETA")[0].strip() if "ETA" in status else status[:100]
                self._log("[{}] {}".format(short, msg))
    def _on_dl_task_done(self, title, m3u8_ok, preview_ok):
        if m3u8_ok:
            self._dl_success += 1
        if preview_ok:
            self._dl_preview_ok += 1
        self.progress_bar.setValue(self.progress_bar.value() + 1)

    def _on_all_dl_done(self):
        self.btn_dl_selected.setEnabled(True)
        self.btn_dl_all.setEnabled(True)
        self.btn_stop_dl.setEnabled(False)
        self.progress_bar.setVisible(False)
        self.lbl_status.setText("完成: {}正片 {}预览".format(self._dl_success, self._dl_preview_ok))
        self.status_bar.showMessage("下载完成: {} 正片, {} 预览".format(self._dl_success, self._dl_preview_ok))

    def _open_download_dir(self):
        os.makedirs(self.config.download_dir, exist_ok=True); os.startfile(self.config.download_dir)

    def _export_streams_txt(self):
        if not self.crawl_result or not self.crawl_result.videos:
            return
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        export_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "exports")
        os.makedirs(export_dir, exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(
            self, "导出流媒体TXT",
            os.path.join(export_dir, "streams_{}.txt".format(ts)),
            "TXT (*.txt);;所有文件 (*.*)"
        )
        if not path:
            return
        tasks = []
        for v in self.crawl_result.videos:
            if v.m3u8_url:
                tasks.append(DownloadTask(
                    video_title=v.title, video_id=v.video_id,
                    m3u8_url=v.m3u8_url, page_url=v.page_url,
                ))
        if export_streams_txt(tasks, path):
            self._log("TXT已导出: {}".format(path))
            self.status_bar.showMessage("TXT已导出: {}".format(path))
        else:
            QMessageBox.critical(self, "导出失败", "无法写入文件")

    def _open_third_tool(self):
        if not self.crawl_result or not self.crawl_result.videos:
            return
        urls = [v.m3u8_url for v in self.crawl_result.videos if v.m3u8_url]
        if not urls:
            QMessageBox.warning(self, "提示", "没有流媒体链接")
            return
        tool = self.config.external_tool
        if open_with_tool(urls, tool):
            self._log("已用第三方工具打开 {} 个链接".format(len(urls)))
            self.status_bar.showMessage("已用第三方工具打开 {} 个链接".format(len(urls)))
        else:
            QMessageBox.critical(self, "错误", "打开失败")

    # ---- log ----

    def _log(self, msg):
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_output.append("[{}] {}".format(ts, msg))
        sb = self.log_output.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _update_video_status(self, video_id, status):
        """Update the status column for a specific video by video_id"""
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 1)
            if item and item.text() == video_id:
                si = QTableWidgetItem(status)
                if "OK" in status or "done" in status:
                    si.setForeground(QColor("green"))
                elif "fail" in status.lower() or "error" in status.lower():
                    si.setForeground(QColor("red"))
                elif "downloading" in status:
                    si.setForeground(QColor("#2196F3"))
                else:
                    si.setForeground(QColor("orange"))
                self.table.setItem(row, 4, si)
                break

    # ---- close ----

    def closeEvent(self, event):
        if self.download_worker and self.download_worker.isRunning():
            self.download_worker.cancel()
            self.download_worker.wait(2000)
        if self.crawl_worker and self.crawl_worker.isRunning():
            self.crawl_worker.cancel()
            self.crawl_worker.terminate()
        event.accept()


# ============ Entry ============

def main():
    app = QApplication(sys.argv)
    app.setApplicationName("视频流媒体爬取下载工具")
    app.setStyle("Fusion")
    font = QFont("Microsoft YaHei", 10)
    app.setFont(font)

    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
