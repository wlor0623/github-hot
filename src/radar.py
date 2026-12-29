"""多窗口全站候选发现雷达：覆盖 0~7 天极速新星、8~30 天起飞黑马、31~180 天沉寂爆发及近期活跃中腰部库。"""

import time
from datetime import datetime, timedelta, timezone


def _normalize_item(it: dict, window_name: str) -> dict:
    return {
        "repo_id": it.get("id"),
        "full_name": it["full_name"],
        "url": it["html_url"],
        "description": (it.get("description") or "")[:240],
        "language": it.get("language"),
        "stars": it.get("stargazers_count", 0),
        "forks": it.get("forks_count", 0),
        "open_issues": it.get("open_issues_count", 0),
        "avatar": (it.get("owner") or {}).get("avatar_url", ""),
        "created_at": it.get("created_at"),
        "pushed_at": it.get("pushed_at"),
        "is_archived": bool(it.get("archived")),
        "is_fork": bool(it.get("fork")),
        "topics": list(it.get("topics") or [])[:8],
        "discovery_windows": [window_name],
    }


def search_multi_window(client, cfg: dict) -> dict:
    """运行 4 窗口全站 Search API 发现（7 日新星窗口双路检索：stars 倒序 + created 倒序），按 repo_id 去重合并。

    返回：
        {
            "candidates": [...],      # 全部去重后的候选仓库（含完整元数据）
            "new_7d": [...],          # 窗口 A（近 N 天新建）前 top 条，兼容旧 radar 展示
            "window_counts": {...},   # 各窗口命中条数
            "warnings": [...],        # 单窗口失败时的降级告警
        }
    """
    radar_cfg = cfg.get("radar", {})
    days = radar_cfg.get("days", 7)
    top = radar_cfg.get("top", 30)
    win_cfg = radar_cfg.get("windows", {})

    now = datetime.now(timezone.utc)
    d7 = (now - timedelta(days=days)).strftime("%Y-%m-%d")
    d30 = (now - timedelta(days=30)).strftime("%Y-%m-%d")
    d180 = (now - timedelta(days=180)).strftime("%Y-%m-%d")

    w_new = win_cfg.get("new_7d", {"min_stars": radar_cfg.get("min_stars", 50), "per_page": 100})
    w_rise = win_cfg.get("rising_30d", {"min_stars": 150, "per_page": 100})
    w_sleep = win_cfg.get("sleeper_180d", {"min_stars": 300, "max_stars": 25000, "per_page": 80})
    w_upd = win_cfg.get("active_updated", {"min_stars": 500, "max_stars": 20000, "per_page": 50})

    queries = [
        # 7 日新星双路检索：stars 倒序拿本周爆款新库，created 倒序补真正刚发布的低星新库
        ("new_7d", f"created:>{d7} stars:>={w_new.get('min_stars', 20)} fork:false",
         "stars", min(w_new.get("per_page", 100), 100)),
        ("new_7d", f"created:>{d7} stars:>={w_new.get('min_stars', 20)} fork:false",
         "created", min(w_new.get("per_page", 100), 100)),
        ("rising_30d", f"created:{d30}..{d7} pushed:>{d7} stars:>={w_rise.get('min_stars', 150)} fork:false",
         "stars", min(w_rise.get("per_page", 100), 100)),
        ("sleeper_180d",
         f"created:{d180}..{d30} pushed:>{d7} stars:{w_sleep.get('min_stars', 300)}..{w_sleep.get('max_stars', 25000)} fork:false",
         "stars", min(w_sleep.get("per_page", 80), 100)),
        ("active_updated",
         f"pushed:>{d7} stars:{w_upd.get('min_stars', 500)}..{w_upd.get('max_stars', 20000)} fork:false",
         "updated", min(w_upd.get("per_page", 50), 100)),
    ]

    by_key: dict = {}
    new_7d_list: list[dict] = []
    window_seen: dict[str, set] = {}
    warnings: list[str] = []

    for idx, (win_name, q, sort_by, per_page) in enumerate(queries):
        if idx > 0:
            time.sleep(0.5)  # 轻度节流，避免 Search API 二次限速
        try:
            data = client.get("/search/repositories", params={
                "q": q,
                "sort": sort_by,
                "order": "desc",
                "per_page": per_page,
            })
            items = data.get("items", [])
            window_seen.setdefault(win_name, set())
            for raw in items:
                norm = _normalize_item(raw, win_name)
                if win_name == "new_7d":
                    new_7d_list.append(norm)
                window_seen[win_name].add(norm["repo_id"] or norm["full_name"].lower())
                key = norm["repo_id"] or norm["full_name"].lower()
                if key in by_key:
                    existing = by_key[key]
                    if win_name not in existing["discovery_windows"]:
                        existing["discovery_windows"].append(win_name)
                    if norm["stars"] > existing["stars"]:
                        norm["discovery_windows"] = existing["discovery_windows"]
                        by_key[key] = norm
                else:
                    by_key[key] = norm
        except Exception as e:
            window_counts[win_name] = 0
            warnings.append(f"radar[{win_name}]: {type(e).__name__}: {e}")

    window_counts = {k: len(v) for k, v in window_seen.items()}

    candidates = list(by_key.values())
    candidates.sort(key=lambda x: -x["stars"])
    # 7 日新星按创建时间倒序：最新发布的排最前（每天看新仓库的场景）；双路检索结果先去重
    seen_keys: set = set()
    new_7d_dedup: list[dict] = []
    for it in new_7d_list:
        k = it["repo_id"] or it["full_name"].lower()
        if k not in seen_keys:
            seen_keys.add(k)
            new_7d_dedup.append(it)
    new_7d_dedup.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return {
        "candidates": candidates,
        "new_7d": new_7d_dedup[:top],
        "window_counts": window_counts,
        "warnings": warnings,
    }


def search(client, cfg: dict) -> list[dict]:
    """向后兼容旧接口：返回最近 N 天创建的高星新仓库列表。"""
    return search_multi_window(client, cfg)["new_7d"]
