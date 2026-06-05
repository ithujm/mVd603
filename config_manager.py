"""Configuration management - JSON persistence"""
import json
from pathlib import Path
from models import CrawlConfig

DEFAULT_CONFIG_PATH = Path.home() / ".missav_crawler_config.json"


class ConfigManager:

    def __init__(self, config_path: str = str(DEFAULT_CONFIG_PATH)):
        self.config_path = Path(config_path)

    def load(self) -> CrawlConfig:
        if self.config_path.exists():
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return CrawlConfig.from_dict(data)
            except (json.JSONDecodeError, KeyError) as e:
                print("config load failed, using defaults: {}".format(e))
        return CrawlConfig()

    def save(self, config: CrawlConfig):
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(config.to_dict(), f, ensure_ascii=False, indent=2)

    @property
    def exists(self) -> bool:
        return self.config_path.exists()
