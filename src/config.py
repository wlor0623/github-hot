"""读取项目配置 config.json（浅层默认值 + 递归合并覆盖）。"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# monitor.yml 里每日全量运行对应的 cron，二者必须一致
DAILY_CRON = "0 0 * * *"

DEFAULTS = {
    "languages": ["", "python", "typescript", "rust", "go"],
    "trending_sinces": ["daily", "weekly"],
    "radar": {
        "days": 7,
        "min_stars": 20,
        "top": 50,
        "windows": {
            "new_7d": {"min_stars": 20, "per_page": 100},
            "rising_30d": {"min_stars": 150, "per_page": 100},
            "sleeper_180d": {"min_stars": 300, "max_stars": 25000, "per_page": 80},
            "active_updated": {"min_stars": 500, "max_stars": 20000, "per_page": 50},
        },
    },
    "breakout": {
        "window_days": 7,
        "min_delta_7d": 100,
        "sweet_spot_max_stars": 20000,
        "giant_stars_threshold": 50000,
        "stargazers_probe_limit": 50,
        "stargazers_max_stars": 40000,
        "top": 120,
        "anti_spam": {
            "min_stars_for_ratio": 200,
            "min_fork_ratio": 0.012,
            "min_issues_exempt": 5,
            "template_fork_ratio": 0.03,
            "burst_share_threshold": 0.85,
        },
    },
    "surge": {"daily_threshold": 500},
    "track_retention_days": 30,
    "digest": {"breakout_top": 10, "trending_top": 10, "radar_top": 10, "gainers_top": 10},
    "notify": {"feishu": True, "dingtalk": True, "wecom": True},
    "translate": {
        "enabled": True,
        "max_per_run": 300,   # 单次 daily 最多新翻条数（防止首次全量跑爆时长）
        "concurrency": 6,     # 翻译并发数
        "timeout": 60,        # 单条请求超时秒数
    },
    "site_url": "https://wlor0623.github.io/github-hot/",
    "repo_url": "https://github.com/wlor0623/github-hot",
}


def _merge(base: dict, override: dict) -> None:
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v


def load() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))  # 深拷贝默认值
    path = ROOT / "config.json"
    if path.exists():
        with open(path, encoding="utf-8") as f:
            _merge(cfg, json.load(f))
    return cfg
