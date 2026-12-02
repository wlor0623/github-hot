"""近 7 天爆款潜力引擎：4 级精确 7 天增量 + 反刷星过滤 + 潜力黑马评分 + 阶段标签。"""

import math
import re
from datetime import datetime, timezone

from src import gh_api, tracker

# 常见批量刷星 / SEO 恶意软件仓库的模板化描述特征
_SPAM_TEMPLATE_RE = re.compile(
    r"^(fast,\s*)?free\s+(open-source\s+)?(windows|mac|macos|android|pc)\b",
    re.IGNORECASE,
)


def _age_days(created_at: str | None, now: datetime) -> float | None:
    if not created_at:
        return None
    try:
        dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        return max(0.0, (now - dt).total_seconds() / 86400.0)
    except ValueError:
        return None


def _detect_spam(item: dict, anti_cfg: dict, probe_info: dict | None = None) -> list[str]:
    """返回命中反刷星 / 异常规则的原因列表（空列表表示正常仓库）。"""
    reasons: list[str] = []
    if item.get("is_archived"):
        reasons.append("已归档仓库")
    if item.get("is_fork"):
        reasons.append("Fork 仓库")

    stars = item.get("stars") or 0
    forks = item.get("forks")
    issues = item.get("open_issues")
    desc = (item.get("description") or "").strip()

    min_stars_ratio = anti_cfg.get("min_stars_for_ratio", 200)
    min_fork_ratio = anti_cfg.get("min_fork_ratio", 0.012)
    min_issues_exempt = anti_cfg.get("min_issues_exempt", 5)
    template_fork_ratio = anti_cfg.get("template_fork_ratio", 0.03)

    fork_ratio = (forks / stars) if (forks is not None and stars > 0) else None

    if fork_ratio is not None:
        if stars >= 1000 and forks <= 2:
            reasons.append(f"千星仓库仅 {forks} 个 Fork（{fork_ratio * 100:.2f}%）")
        elif stars >= min_stars_ratio and fork_ratio < min_fork_ratio and (issues or 0) < min_issues_exempt:
            reasons.append(
                f"极低 Fork 比（{forks}/{stars} = {fork_ratio * 100:.1f}%）且 Issue 极少"
            )

        if desc and _SPAM_TEMPLATE_RE.match(desc) and fork_ratio < template_fork_ratio:
            reasons.append(f"疑似刷星模板描述 + 低 Fork 比（{fork_ratio * 100:.1f}%）")

        if not desc and stars >= 500 and fork_ratio < template_fork_ratio and (issues or 0) == 0:
            reasons.append(f"空描述 + 0 Issue + 低 Fork 比（{fork_ratio * 100:.1f}%）")

    if probe_info and probe_info.get("burst_suspicious"):
        if fork_ratio is None or fork_ratio < 0.05:
            reasons.append(f"疑似集中脉冲刷星（集中在 {probe_info.get('burst_hours')}h 内）")

    return reasons


def _score_breakout(item: dict, b_cfg: dict) -> float:
    """计算 0~100 爆款潜力分（潜力黑马优先：聚焦 200~20k 星、高增速、正在加速且社区健康）。"""
    stars = item["stars"]
    delta_7d = item["delta_7d"]
    vel_7d = item["velocity_7d"]
    growth = item["growth_rate_7d"]
    accel = item.get("acceleration")
    age = item.get("age_days")
    forks = item.get("forks")
    issues = item.get("open_issues") or 0

    # 1) 绝对势能分（0~50）：7天绝对增量为主，确保真涨几千星的强黑马稳居前列
    abs_score = min(50.0, 9.2 * math.log1p(delta_7d / 45.0) + 4.0 * math.log1p(vel_7d / 20.0))

    # 2) 相对爆发力分（0~25）：7天相对增幅，突出小体量翻倍黑马
    rel_score = min(25.0, 9.5 * math.log1p(min(growth, 20.0) * 1.8))

    # 3) 动量加速度分（0~15）：正在加速爆发加分，已熄火降权
    if accel is not None:
        mom_score = min(15.0, 8.0 * min(max(accel, 0.15), 1.9))
    elif age is not None and age <= 7.5:
        mom_score = 8.2
    else:
        mom_score = 7.0

    # 4) 社区健康分（0~10）
    health = 0.0
    if forks is not None and stars > 0:
        fr = forks / stars
        if fr >= 0.03:
            health += min(6.0, 3.0 + 15.0 * min(fr, 0.2))
        elif fr >= 0.015:
            health += 2.0
    else:
        health += 3.0  # 缺失 fork 数据时给中性分
    if issues > 0:
        health += min(4.0, 1.3 * math.log1p(issues))

    raw = abs_score + rel_score + mom_score + health
    if not (item.get("description") or "").strip():
        raw *= 0.93

    # 5) 体量聚焦系数（潜力黑马优先，压制 50k+ 老巨无霸霸屏）
    sweet_max = b_cfg.get("sweet_spot_max_stars", 20000)
    giant_th = b_cfg.get("giant_stars_threshold", 50000)
    if stars <= sweet_max:
        size_factor = 1.0
    elif stars <= giant_th:
        span = max(1, giant_th - sweet_max)
        size_factor = 1.0 - 0.35 * ((stars - sweet_max) / span)
    else:
        size_factor = max(0.35, 0.65 * (giant_th / stars) ** 0.5)

    return round(min(99.9, raw * size_factor), 1)


def _assign_badges(item: dict) -> list[str]:
    """为每个爆款仓库打 1~2 个高可读性趋势阶段标签。"""
    badges: list[str] = []
    age = item.get("age_days")
    accel = item.get("acceleration")
    vel_24h = item.get("delta_24h") or 0
    delta_7d = item["delta_7d"]
    growth = item["growth_rate_7d"]

    if accel is not None and accel >= 1.25 and vel_24h >= 80:
        badges.append("加速爆发")

    if age is not None and age <= 7.5:
        badges.append("7日新星")
    elif age is not None and age <= 30.0:
        badges.append("30日新星")
    elif age is not None and age > 30.0 and growth >= 0.35 and delta_7d >= 250:
        badges.append("沉寂起飞")

    if not badges and delta_7d >= 1000:
        badges.append("持续高热")

    if accel is not None and accel < 0.35 and delta_7d >= 200 and "加速爆发" not in badges:
        badges.append("热度趋缓")

    return badges[:2]


def compute_breakouts(
    client: gh_api.GitHubClient,
    cfg: dict,
    state: dict,
    current: dict,
    board: dict,
    radar_candidates: list[dict],
    gains: list[dict],
    today_str: str,
    now: datetime | None = None,
) -> dict:
    """汇总全部数据源，产出清洗排序后的近 7 天爆款潜力榜与透明反刷星清单。"""
    now = now or datetime.now(timezone.utc)
    b_cfg = cfg.get("breakout", {})
    anti_cfg = b_cfg.get("anti_spam", {})
    window_days = b_cfg.get("window_days", 7)
    min_delta_7d = b_cfg.get("min_delta_7d", 100)
    probe_limit = b_cfg.get("stargazers_probe_limit", 50)
    probe_max_stars = b_cfg.get("stargazers_max_stars", 40000)
    top_n = b_cfg.get("top", 120)

    # 索引 gains（含修复后的 24h 增量与归一化日速）
    gains_by_name = {g["full_name"]: g for g in gains}
    gains_by_id = {g["repo_id"]: g for g in gains if g.get("repo_id")}

    # 索引 Trending 日榜 / 周榜的 period_stars
    weekly_stars_map: dict[str, int] = {}
    daily_stars_map: dict[str, int] = {}
    trending_meta: dict[str, dict] = {}
    for since in ("weekly", "daily"):
        for items in (board.get(since) or {}).values():
            for it in items:
                fn = it["full_name"]
                trending_meta.setdefault(fn, it)
                ps = it.get("period_stars") or 0
                if since == "weekly":
                    weekly_stars_map[fn] = max(weekly_stars_map.get(fn, 0), ps)
                else:
                    daily_stars_map[fn] = max(daily_stars_map.get(fn, 0), ps)

    # 1) 汇总统一候选池（同时按 repo_id 与小写 full_name 双索引去重，杜绝新旧记录分裂）
    pool: dict = {}
    name_to_key: dict[str, object] = {}

    def upsert(rec_in: dict, discovery_windows: list[str] | None = None):
        fn = rec_in.get("full_name")
        if not fn:
            return
        fn_low = fn.lower()
        rid = rec_in.get("repo_id")
        # 优先复用已有键（无论先来的是有 repo_id 还是无 repo_id）
        key = None
        if rid and rid in pool:
            key = rid
        elif fn_low in name_to_key and name_to_key[fn_low] in pool:
            key = name_to_key[fn_low]
            # 若原先用字符串键存、现在拿到了 repo_id，则升级键为 repo_id
            if rid and key != rid:
                pool[rid] = pool.pop(key)
                key = rid
        else:
            key = rid if rid else fn_low

        name_to_key[fn_low] = key
        existing = pool.get(key)
        if existing is None:
            entry = {
                "repo_id": rid,
                "full_name": fn,
                "url": f"https://github.com/{fn}",
                "stars": rec_in.get("stars") or 0,
                "forks": rec_in.get("forks"),
                "open_issues": rec_in.get("open_issues"),
                "created_at": rec_in.get("created_at"),
                "pushed_at": rec_in.get("pushed_at"),
                "is_archived": bool(rec_in.get("is_archived", False)),
                "is_fork": bool(rec_in.get("is_fork", False)),
                "language": rec_in.get("language"),
                "description": (rec_in.get("description") or "")[:240],
                "avatar": rec_in.get("avatar") or "",
                "topics": list(rec_in.get("topics") or [])[:8],
                "discovery_windows": list(discovery_windows or []),
            }
            pool[key] = entry
        else:
            if (rec_in.get("stars") or 0) > existing["stars"]:
                existing["stars"] = rec_in["stars"]
                existing["full_name"] = fn
                existing["url"] = f"https://github.com/{fn}"
            for field in ("repo_id", "forks", "open_issues", "created_at", "pushed_at",
                          "language", "description", "avatar", "topics"):
                val = rec_in.get(field)
                if (existing.get(field) is None or existing.get(field) == "" or existing.get(field) == []) and val not in (None, "", []):
                    existing[field] = val
            if rec_in.get("is_archived"):
                existing["is_archived"] = True
            if rec_in.get("is_fork"):
                existing["is_fork"] = True
            for w in (discovery_windows or []):
                if w not in existing["discovery_windows"]:
                    existing["discovery_windows"].append(w)

    # 先塞多窗口雷达（元数据最全）
    for rc in radar_candidates:
        upsert(rc, rc.get("discovery_windows"))

    # 再塞本次拉取的最新 current
    for req_name, info in current.items():
        if not info:
            continue
        merged = dict(info)
        merged.setdefault("full_name", req_name)
        upsert(merged)

    # 再塞 state 中已有仓库（补齐历史但本轮拉取失败的元数据）
    for name, rec in (state.get("repos") or {}).items():
        if not rec.get("stars"):
            continue
        merged = dict(rec)
        merged["full_name"] = name
        upsert(merged)

    # 再塞 Trending 榜单中可能未进入 current 的条目
    for fn, t_it in trending_meta.items():
        upsert(t_it, ["trending"])

    # 2) 初筛反刷星 + 1~3 级 delta_7d 计算（零额外 API 开销）
    filtered: list[dict] = []
    ready: list[dict] = []
    need_probe: list[dict] = []

    for item in pool.values():
        stars = item["stars"]
        if stars < 50:
            continue

        fn = item["full_name"]
        rid = item.get("repo_id")
        state_rec = (state.get("repos") or {}).get(fn) or {}
        age = _age_days(item.get("created_at"), now)
        item["age_days"] = round(age, 1) if age is not None else None

        # 初次反刷星检测
        spam_reasons = _detect_spam(item, anti_cfg)
        if spam_reasons:
            filtered.append({
                "full_name": fn,
                "url": item["url"],
                "stars": stars,
                "forks": item.get("forks"),
                "open_issues": item.get("open_issues"),
                "language": item.get("language"),
                "description": item.get("description", ""),
                "created_at": item.get("created_at"),
                "reasons": spam_reasons,
            })
            continue

        # 绑定 24h 增量
        g = (gains_by_id.get(rid) if rid else None) or gains_by_name.get(fn)
        d24 = None
        if g and g.get("rate_24h") is not None:
            d24 = max(0, g["rate_24h"])
        elif fn in daily_stars_map:
            d24 = daily_stars_map[fn]
        item["delta_24h"] = d24

        # 1) 历史快照 7 天精确增量
        hist = tracker.compute_7d_from_history(state_rec, stars, today_str, now=now)
        item["sparkline"] = hist["sparkline"]
        d7 = None
        d7_source = None

        if hist["delta_7d"] is not None:
            d7 = hist["delta_7d"]
            d7_source = "snapshot_7d"
        # 2) 近 7 天内新建仓库 → 全部 star 即精确 7 天增量
        elif age is not None and age <= window_days + 0.5:
            d7 = stars
            d7_source = "new_repo"
            if len(item["sparkline"]) < 2:
                item["sparkline"] = [0, stars]
        # 3) Trending 周榜自带精确 7 天增量
        elif weekly_stars_map.get(fn, 0) > 0:
            d7 = weekly_stars_map[fn]
            d7_source = "trending_weekly"

        if d7 is not None:
            item["delta_7d"] = d7
            item["delta_7d_source"] = d7_source
            ready.append(item)
        elif client.has_token and 150 <= stars <= probe_max_stars:
            # 进入第 4 级 Stargazers 精确反推队列
            need_probe.append(item)

    # 3) 第 4 级：对最可能是黑马的无快照候选做 Stargazers 时间戳精确反推
    def _probe_priority(it: dict) -> float:
        age = it.get("age_days")
        stars = it["stars"]
        wins = set(it.get("discovery_windows") or [])
        boost = 2.0 if "rising_30d" in wins else (1.5 if "sleeper_180d" in wins else 1.0)
        avg_daily = stars / max(age or 90.0, 1.0)
        return avg_daily * boost

    need_probe.sort(key=_probe_priority, reverse=True)
    probed_count = 0
    for item in need_probe[:probe_limit]:
        try:
            probe = client.estimate_7d_stars_via_stargazers(
                item["full_name"], item["stars"], days=window_days, now=now
            )
        except gh_api.RateLimitError:
            print(f"[breakout] Stargazers 探针触发限流，已探查 {probed_count} 个，提前结束")
            break
        if not probe:
            continue
        probed_count += 1
        # 二次反刷星校验（突刺检测）
        spam_reasons = _detect_spam(item, anti_cfg, probe_info=probe)
        if spam_reasons:
            filtered.append({
                "full_name": item["full_name"],
                "url": item["url"],
                "stars": item["stars"],
                "forks": item.get("forks"),
                "open_issues": item.get("open_issues"),
                "language": item.get("language"),
                "description": item.get("description", ""),
                "created_at": item.get("created_at"),
                "reasons": spam_reasons,
            })
            continue

        item["delta_7d"] = probe["delta_7d"]
        item["delta_7d_source"] = "stargazers_api"
        if item.get("delta_24h") is None and probe.get("delta_24h") is not None:
            item["delta_24h"] = probe["delta_24h"]
        if len(item["sparkline"]) < 2 and probe["delta_7d"] > 0:
            item["sparkline"] = [max(0, item["stars"] - probe["delta_7d"]), item["stars"]]
        ready.append(item)

    # 4) 计算派生指标、爆款潜力分与阶段标签
    scored: list[dict] = []
    for item in ready:
        d7 = item["delta_7d"]
        age = item.get("age_days")
        # 对刚创建 <= 3 天的超新星略放宽门槛（80 星起），其余 >= min_delta_7d
        threshold = min(min_delta_7d, 80) if (age is not None and age <= 3.0) else min_delta_7d
        if d7 < threshold:
            continue

        stars = item["stars"]
        eff_days = min(float(window_days), max(0.5, age)) if age is not None else float(window_days)
        vel_7d = round(d7 / eff_days, 1)
        base_stars = max(stars - d7, 300)
        growth_rate = round(d7 / base_stars, 3)

        d24 = item.get("delta_24h")
        accel = round(d24 / max(vel_7d, 1.0), 2) if d24 is not None else None
        forks = item.get("forks")
        fork_ratio = round(forks / stars, 4) if (forks is not None and stars > 0) else None

        item["velocity_7d"] = vel_7d
        item["growth_rate_7d"] = growth_rate
        item["acceleration"] = accel
        item["fork_ratio"] = fork_ratio
        item["breakout_score"] = _score_breakout(item, b_cfg)
        item["badges"] = _assign_badges(item)
        scored.append(item)

    # 保留潜力榜前列 + 纯 7 天增量前列（确保前端切换「纯 7 天增量 TOP」不遗漏大户）
    by_score = sorted(scored, key=lambda x: (-x["breakout_score"], -x["delta_7d"]))
    by_delta = sorted(scored, key=lambda x: (-x["delta_7d"], -x["breakout_score"]))

    picked_keys: set[str] = set()
    final_list: list[dict] = []
    for it in by_score[:max(top_n - 20, 80)]:
        picked_keys.add(it["full_name"])
        final_list.append(it)
    for it in by_delta[:40]:
        if it["full_name"] not in picked_keys and len(final_list) < top_n:
            picked_keys.add(it["full_name"])
            final_list.append(it)

    final_list.sort(key=lambda x: (-x["breakout_score"], -x["delta_7d"]))
    for rank, it in enumerate(final_list, 1):
        it["rank"] = rank

    filtered.sort(key=lambda x: -x["stars"])

    return {
        "breakout": final_list,
        "filtered": filtered[:60],
        "stats": {
            "candidates_total": len(pool),
            "with_7d_count": len(ready),
            "probed_count": probed_count,
            "filtered_count": len(filtered),
            "breakout_count": len(final_list),
        },
    }
