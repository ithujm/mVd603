# -*- coding: utf-8 -*-
import os
import asyncio
import re
import logging
from datetime import datetime
from typing import Optional
from urllib.parse import urljoin
from pathlib import Path

from scrapling import StealthyFetcher
from models import VideoInfo, CrawlConfig, CrawlResult

logger = logging.getLogger(__name__)


class MissavCrawler:

    def __init__(self, config: CrawlConfig):
        self.config = config
        self.base_url = config.site_url.rstrip("/")
        self.fetcher = None

    async def __aenter__(self):
        self.fetcher = StealthyFetcher()
        return self

    async def __aexit__(self, *args):
        pass

    async def search(self, progress_callback=None) -> CrawlResult:
        result = CrawlResult(
            keyword=self.config.keyword,
            timestamp=datetime.now().isoformat(),
        )
        for page_num in range(1, self.config.max_pages + 1):
            url = self._build_search_url(page_num)
            logger.info("search page %d: %s", page_num, url)
            try:
                page = await self.fetcher.async_fetch(
                    url, headless=self.config.headless,
                    timeout=self.config.timeout_ms,
                )
                videos = self._parse_search_results(page)
                result.videos.extend(videos)
                if progress_callback:
                    progress_callback(page_num, len(result.videos))
            except Exception as e:
                logger.error("page %d error: %s", page_num, e)
        return result

    async def fetch_streams(self, video: VideoInfo) -> VideoInfo:
        captured_urls = []

        async def on_page_setup(page_obj):
            async def handle_response(response):
                url = response.url
                if ".m3u8" in url.lower():
                    captured_urls.append(url)
            page_obj.on("response", handle_response)

        try:
            await self.fetcher.async_fetch(
                video.page_url,
                headless=self.config.headless,
                timeout=self.config.timeout_ms,
                network_idle=True,
                disable_resources=False,
                wait=2000,
                page_setup=on_page_setup,
            )
        except Exception as e:
            logger.error("fetch error [%s]: %s", video.video_id, e)

        video.m3u8_url = self._pick_best_m3u8(list(set(captured_urls)))
        if video.m3u8_url:
            logger.info("  m3u8: %s", video.m3u8_url[:80])

        video.preview_url = "https://fourhoi.com/{}/preview.mp4".format(video.video_id)
        return video

    def _pick_best_m3u8(self, urls):
        if not urls:
            return ""
        def score(url):
            u = url.lower()
            if "/video." in u or u.endswith("/video"): return 100
            for kw, s in [("2160p",60),("4k",59),("1440p",50),("1080p",40),
                           ("720p",30),("480p",20),("360p",10)]:
                if kw in u: return s
            return 5
        return sorted(set(urls), key=score, reverse=True)[0]

    async def crawl_all(self, progress_callback=None, stream_callback=None) -> CrawlResult:
        result = await self.search(progress_callback)
        sem = asyncio.Semaphore(self.config.concurrent_streams)
        completed = 0
        total = len(result.videos)
        lock = asyncio.Lock()

        async def fetch_one(video):
            nonlocal completed
            async with sem:
                v = await self.fetch_streams(video)
            async with lock:
                completed += 1
                if stream_callback:
                    stream_callback(completed, total, v.title)
            return v

        tasks = [fetch_one(v) for v in result.videos]
        result.videos = await asyncio.gather(*tasks)
        return result

    def _build_search_url(self, page):
        keyword = self.config.keyword.strip()
        if page == 1:
            return "{}/search/{}".format(self.base_url, keyword)
        return "{}/search/{}?page={}".format(self.base_url, keyword, page)

    def _parse_search_results(self, page):
        videos = []
        selectors = ["a[href*='/dm']", "a[href*='/video']"]
        seen_ids = set()
        for selector in selectors:
            for card in page.css(selector):
                href = card.attrib.get("href", "")
                if not href: continue
                vid = self._extract_video_id(href)
                if not vid or vid in seen_ids: continue
                seen_ids.add(vid)
                title = card.get_all_text().strip()
                if not title or len(title) < 3:
                    parent = card.parent
                    for _ in range(3):
                        if parent is None: break
                        imgs = parent.css("img")
                        if imgs:
                            alt = imgs[0].attrib.get("alt", "").strip()
                            if alt and len(alt) >= 3:
                                title = alt
                                break
                        parent = parent.parent
                if not title or len(title) < 3:
                    title = vid
                page_url = urljoin(self.base_url, href)
                videos.append(VideoInfo(title=title, video_id=vid, page_url=page_url))
            if videos: break
        logger.info("parsed %d videos", len(videos))
        return videos

    def _extract_video_id(self, href):
        for pat in [r"/dm/(.+?)(?:\?|$)", r"/video/(.+?)(?:\?|$)", r"/([a-zA-Z]+-\d+)(?:\?|$)"]:
            m = re.search(pat, href)
            if m: return m.group(1)
        return ""