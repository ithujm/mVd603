"""Video stream downloader - yt-dlp for m3u8, aria2c/http for preview"""
import os
import re
import time
import shutil
import logging
import threading
import subprocess
from pathlib import Path
from typing import Optional, Callable
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)


def sanitize_filename(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip().strip(".")[:200] or "untitled"


def find_exe(name: str, *extra_paths) -> Optional[str]:
    path = shutil.which(name)
    if path: return path
    cwd = os.path.join(os.getcwd(), name)
    if os.path.exists(cwd): return cwd
    for p in extra_paths:
        if os.path.exists(p): return p
    return None


@dataclass
class DownloadTask:
    video_title: str
    video_id: str
    m3u8_url: str = ""
    preview_url: str = ""
    page_url: str = ""


class StreamDownloader:

    def __init__(self, download_dir: str):
        self.root_dir = Path(download_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.root_dir / "download.log"

    def _log(self, msg: str):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write("[{}] {}\n".format(ts, msg))
        except Exception: pass

    def _vid_dir(self, video_id: str) -> Path:
        d = self.root_dir / sanitize_filename(video_id)
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ---- main entry ----

    def download_task(self, task, progress_callback=None, stop_event=None):
        vid_dir = self._vid_dir(task.video_id)
        results = {}

        def dl_m3u8():
            if task.m3u8_url:
                results["m3u8"] = self._download_m3u8(task, vid_dir, progress_callback, stop_event)
                if progress_callback:
                    progress_callback(task.video_id, "done" if results["m3u8"] else "failed")
            else:
                results["m3u8"] = False

        def dl_preview():
            if task.preview_url:
                results["preview"] = self._download_preview(task, vid_dir, progress_callback, stop_event)
                if progress_callback:
                    progress_callback(task.video_id, "done_preview" if results["preview"] else "failed_preview")
            else:
                results["preview"] = False

        jobs = [j for j, c in [(dl_m3u8, task.m3u8_url), (dl_preview, task.preview_url)] if c]
        if len(jobs) == 2:
            with ThreadPoolExecutor(max_workers=2) as pool:
                for f in as_completed([pool.submit(j) for j in jobs]):
                    try: f.result()
                    except: pass
        else:
            for j in jobs: j()

        m3u8_ok, preview_ok = results.get("m3u8", False), results.get("preview", False)
        self._log("{}: m3u8={}, preview={}".format(task.video_id, m3u8_ok, preview_ok))
        return (m3u8_ok, preview_ok)

    # ---- m3u8: yt-dlp ----

    def _download_m3u8(self, task, vid_dir, progress_callback, stop_event) -> bool:
        name = sanitize_filename(task.video_id)
        output = str(vid_dir / "{}.mp4".format(name))
        if os.path.exists(output) and os.path.getsize(output) > 1048576:
            if progress_callback: progress_callback(task.video_id, "skipped (m3u8)")
            return True

        ytdlp = find_exe("yt-dlp")
        ffmpeg = find_exe("ffmpeg",
            r"D:\install_apps\ffmpeg.exe",
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "ffmpeg", "bin", "ffmpeg.exe"),
        )
        if not ffmpeg:
            if progress_callback: progress_callback(task.video_id, "ffmpeg missing")
            return False
        if not ytdlp:
            if progress_callback: progress_callback(task.video_id, "yt-dlp missing")
            return False

        part_file = output + ".part"
        if os.path.exists(part_file):
            os.remove(part_file)

        referer = task.page_url or "https://missav.ai"

        cmd = [
            ytdlp,
            "--ffmpeg-location", ffmpeg,
            "-o", output,
            "--user-agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "--add-header", "Referer:{}".format(referer),
            "--hls-prefer-native",
            "--concurrent-fragments", "6",
            "--no-check-certificate", "--retries", "10",
            "--fragment-retries", "5", "--socket-timeout", "30",
            "--continue", "--no-overwrites", "--ignore-errors",
            task.m3u8_url,
        ]

        self._log("yt-dlp: {}".format(task.video_id))
        if progress_callback: progress_callback(task.video_id, "downloading (yt-dlp)")
        return self._run_proc(cmd, task.video_id, progress_callback, stop_event)

    # ---- preview: aria2c > http ----

    def _download_preview(self, task, vid_dir, progress_callback, stop_event) -> bool:
        name = sanitize_filename(task.video_id)
        output = str(vid_dir / "{}_preview.mp4".format(name))
        if os.path.exists(output) and os.path.getsize(output) > 0:
            if progress_callback: progress_callback(task.video_id, "skipped (preview)")
            return True

        aria2c = find_exe("aria2c",
            r"C:\hjm\CodesAll\happy_show\aria2\aria2-1.36.0-win-64bit-build1\aria2c.exe",
        )
        if aria2c:
            cmd = [
                aria2c, "--dir", str(vid_dir), "--out", "{}_preview.mp4".format(name),
                "--max-connection-per-server=16", "--split=16",
                "--console-log-level=notice", "--summary-interval=0", task.preview_url,
            ]
            if progress_callback: progress_callback(task.video_id, "downloading (aria2c)")
            return self._run_proc(cmd, task.video_id, progress_callback, stop_event)

        if progress_callback: progress_callback(task.video_id, "downloading (http)")
        try:
            with httpx.Client(follow_redirects=True, timeout=600) as client:
                with client.stream("GET", task.preview_url, headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
                }) as resp:
                    with open(output, "wb") as f:
                        for chunk in resp.iter_bytes(65536):
                            if stop_event and stop_event.is_set():
                                if progress_callback: progress_callback(task.video_id, "cancelled")
                                return False
                            f.write(chunk)
            if progress_callback: progress_callback(task.video_id, "completed")
            return True
        except Exception as e:
            if progress_callback: progress_callback(task.video_id, "error: {}".format(e))
            return False

    # ---- proc runner ----

    def _run_proc(self, cmd, vid, progress_callback, stop_event) -> bool:
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            def reader():
                try:
                    for raw in proc.stdout:
                        try: line = raw.decode("utf-8").strip()
                        except UnicodeDecodeError:
                            try: line = raw.decode("gbk").strip()
                            except Exception: line = raw.decode("utf-8", errors="replace").strip()
                        if line and progress_callback: progress_callback(vid, line)
                except Exception: pass
            t = threading.Thread(target=reader, daemon=True)
            t.start()
            while proc.poll() is None:
                if stop_event and stop_event.is_set():
                    proc.terminate()
                    try: proc.wait(timeout=5)
                    except subprocess.TimeoutExpired: proc.kill()
                    if progress_callback: progress_callback(vid, "cancelled")
                    return False
                time.sleep(0.5)
            t.join(timeout=2)
            if proc.returncode == 0:
                if progress_callback: progress_callback(vid, "completed")
                return True
            if progress_callback: progress_callback(vid, "error: exit {}".format(proc.returncode))
            return False
        except Exception as e:
            if progress_callback: progress_callback(vid, "error: {}".format(e))
            return False


# ---- TXT export ----

def export_streams_txt(tasks, filepath):
    try:
        with open(filepath, "w", encoding="utf-8") as f:
            f.write("# Stream URLs - {}\n".format(datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
            f.write("# Copy any line to your download tool\n\n")
            for t in tasks:
                if t.m3u8_url:
                    f.write("# {}\n{}\n\n".format(t.video_title[:60], t.m3u8_url))
        return True
    except Exception:
        return False


def open_with_tool(m3u8_urls, tool_path=""):
    import tempfile
    try:
        fd, tmp = tempfile.mkstemp(suffix=".txt", prefix="streams_")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for url in m3u8_urls: f.write(url + "\n")
        if tool_path and os.path.exists(tool_path):
            subprocess.Popen([tool_path, tmp], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            os.startfile(tmp)
        return True
    except Exception:
        return False


# ---- concurrent ----

def download_tasks(tasks, download_dir, external_tool="", max_workers=3,
                   progress_callback=None, stop_event=None):
    downloader = StreamDownloader(download_dir)
    results = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {}
        for task in tasks:
            if stop_event and stop_event.is_set():
                results.append((task.video_title, False, False))
                continue
            future = executor.submit(downloader.download_task, task, progress_callback, stop_event)
            futures[future] = task
        for future in as_completed(futures):
            task = futures[future]
            try:
                m3u8_ok, preview_ok = future.result()
                results.append((task.video_title, m3u8_ok, preview_ok))
            except Exception:
                results.append((task.video_title, False, False))
    return results