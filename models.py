"""Data models"""
from dataclasses import dataclass, field, asdict
from typing import Optional
from pathlib import Path
import json


@dataclass
class VideoInfo:
    title: str
    video_id: str
    page_url: str
    m3u8_url: str = ""
    preview_url: str = ""

    @property
    def has_m3u8(self) -> bool:
        return bool(self.m3u8_url)


@dataclass
class CrawlConfig:
    keyword: str = "oksn"
    max_pages: int = 3
    site_url: str = "https://missav.ai"
    download_dir: str = str(Path.home() / "Downloads" / "missav")
    max_concurrent_downloads: int = 3
    external_tool: str = ""
    headless: bool = True
    concurrent_streams: int = 3
    timeout_ms: int = 30000

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "CrawlConfig":
        valid = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


@dataclass
class CrawlResult:
    keyword: str
    timestamp: str
    videos: list = field(default_factory=list)

    def to_json(self, path: str):
        data = {"keyword": self.keyword, "timestamp": self.timestamp, "videos": []}
        for v in self.videos:
            data["videos"].append({
                "title": v.title,
                "video_id": v.video_id,
                "page_url": v.page_url,
                "m3u8_url": v.m3u8_url,
                "preview_url": v.preview_url,
            })
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)