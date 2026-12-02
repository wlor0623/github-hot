"""Star 涨速追踪：state.json 状态管理 + 精确 6h/24h/7d 增量计算 + 历史快照回填 + 改名去重。

state.json 结构：
    {"updated_at": ..., "repos": {"owner/name": {
        "repo_id": 123456,
        "first_seen": "2026-11-22", "last_seen": "2026-12-03",
        "stars": 12345, "forks": 600, "open_issues": 12,
        "created_at": "...", "pushed_at": "...", "is_archived": false, "is_fork": false,
        "language": "Python", "description": "...", "avatar": "...", "topics": [...],
        "samples": [{"ts": iso, "stars": int}, ...],      # 最近 36 次采样（覆盖 ~9 天）
        "daily_stars": {"2026-11-22": 10000, ...}         # 近 30 天每日快照 star
    }}}
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

# 6h 采样一次 × 36 ≈ 9 天细粒度覆盖
SAMPLES_KEEP = 36
# 每日归档保留近 30 天
DAILY_KEEP = 30

# 24h 增量优先匹配 12~36h 窗口内最接近 24h 的采样点
D24_TARGET_HOURS = 24.0
D24_PREF_MIN = 12.0
D24_PREF_MAX = 36.0


def state_path(data_dir: Path) -> Path:
    return data_dir / "state.json"


def load(data_dir: Path) -> dict:
    path = state_path(data_dir)
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {"updated_at": None, "repos": {}}


def save(data_dir: Path, state: dict) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    with open(state_path(data_dir), "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def backfill_daily_from_snapshots(data_dir: Path, state: dict) -> int:
    """用已有 data/snapshots/*.json 中的 stars_sample 回填 state.repos[*].daily_stars。

    仅对已在 state['repos'] 中存在的仓库补齐缺失日期，避免拉回过期仓库。
    返回补充的 (repo, date) 条目数。
    """
    snap_dir = data_dir / "snapshots"
    if not snap_dir.exists():
        return 0
    repos = state.get("repos") or {}
    if not repos:
        return 0

    snaps = sorted(snap_dir.glob("*.json"))[-DAILY_KEEP:]
    added = 0
    for snap_file in snaps:
        day = snap_file.stem
        try:
            with open(snap_file, encoding="utf-8") as f:
                snap = json.load(f)
        except Exception:
            continue
        stars_map = snap.get("stars_sample") or {}
        for name, stars in stars_map.items():
            rec = repos.get(name)
            if rec is None or not isinstance(stars, int):
                continue
            daily = rec.setdefault("daily_stars", {})
            if day not in daily:
                daily[day] = stars
                added += 1
    return added


def _pick_24h_base(samples: list[dict], now: datetime) -> tuple[dict | None, float | None]:
    """在采样列表中选择最接近 24 小时前的基准点（修复旧版从最早点直接 break 的 56.6h Bug）。"""
    parsed = []
    for s in samples:
        try:
            ts = datetime.fromisoformat(s["ts"])
        except Exception:
            continue
        age_h = (now - ts).total_seconds() / 3600.0
        if age_h >= 1.0:
            parsed.append((age_h, s))
    if not parsed:
        return None, None

    # 1) 优先在 [12h, 36h] 中找最接近 24h 的点
    in_pref = [(abs(h - D24_TARGET_HOURS), h, s) for h, s in parsed if D24_PREF_MIN <= h <= D24_PREF_MAX]
    if in_pref:
        in_pref.sort(key=lambda x: x[0])
        _, h, s = in_pref[0]
        return s, round(h, 1)

    # 2) 次选：所有 >= 4h 的点中找最接近 24h 的
    gt4 = [(abs(h - D24_TARGET_HOURS), h, s) for h, s in parsed if h >= 4.0]
    if gt4:
        gt4.sort(key=lambda x: x[0])
        _, h, s = gt4[0]
        return s, round(h, 1)

    # 3) 兜底：取最老一条（刚首次采样 1~4h）
    h, s = max(parsed, key=lambda x: x[0])
    return s, round(h, 1)


def compute_deltas(state: dict, current: dict, now: datetime | None = None) -> list[dict]:
    """对比当前采样与历史采样，返回 24h 涨幅条目列表（按归一化日速降序）。"""
    now = now or datetime.now(timezone.utc)
    gains = []
    for name, info in current.items():
        if not info:
            continue
        canonical = info.get("full_name") or name
        stars = info["stars"]
        rec = state["repos"].get(canonical) or state["repos"].get(name) or {}
        samples = rec.get("samples") or []
        d6 = d24 = rate_24h = None
        window_hours = None
        if samples:
            d6 = stars - samples[-1]["stars"]
            base, window_hours = _pick_24h_base(samples, now)
            if base is not None and window_hours is not None:
                d24 = stars - base["stars"]
                # 按实际时间跨度归一化为 24h 速度（仅当窗口 >= 4h 时归一化，避免极短窗口放大噪声）
                if window_hours >= 4.0:
                    rate_24h = round(d24 * 24.0 / window_hours)
                else:
                    rate_24h = d24
        gains.append({
            "full_name": canonical,
            "repo_id": info.get("repo_id") or rec.get("repo_id"),
            "url": f"https://github.com/{canonical}",
            "stars": stars,
            "forks": info.get("forks", rec.get("forks")),
            "open_issues": info.get("open_issues", rec.get("open_issues")),
            "delta_6h": d6,
            "delta_24h": d24,
            "rate_24h": rate_24h,
            "window_hours": window_hours,
            "avatar": info.get("avatar", "") or rec.get("avatar", ""),
            "description": info.get("description") or rec.get("description", ""),
            "language": info.get("language") or rec.get("language"),
        })

    # 按 repo_id 去重（防止改名旧条目与新条目同时出现）
    dedup = {}
    for g in gains:
        k = g["repo_id"] or g["full_name"].lower()
        if k not in dedup or (g["rate_24h"] or -1) > (dedup[k]["rate_24h"] or -1):
            dedup[k] = g
    result = list(dedup.values())
    result.sort(key=lambda g: (g["rate_24h"] is None, -(g["rate_24h"] or 0)))
    return result


def compute_7d_from_history(rec: dict, current_stars: int, today_str: str,
                            now: datetime | None = None) -> dict:
    """基于仓库历史 daily_stars 和 samples 尝试计算精确 7 天增量与走势 sparkline。

    返回：
        {
            "delta_7d": int | None,      # 若找到 6~8 天前基准则给出归一化 7 天增量
            "span_days": float | None,
            "sparkline": list[int],      # 最近 7~8 天的按日 star 序列（含今日）
        }
    """
    now = now or datetime.now(timezone.utc)
    today_dt = datetime.strptime(today_str, "%Y-%m-%d").date()
    daily = dict(rec.get("daily_stars") or {})
    daily[today_str] = current_stars

    # 组装最近 8 天走势点（按日期升序，缺失日跳过）
    spark_dates = sorted(d for d in daily if 0 <= (today_dt - datetime.strptime(d, "%Y-%m-%d").date()).days <= 7)
    sparkline = [daily[d] for d in spark_dates]

    # 1) 优先在 daily_stars 中找距今 6~8 天（最接近 7 天）的基准点
    best_daily = None
    for d, s_val in daily.items():
        if d == today_str:
            continue
        try:
            diff_days = (today_dt - datetime.strptime(d, "%Y-%m-%d").date()).days
        except ValueError:
            continue
        if 6 <= diff_days <= 8:
            dist = abs(diff_days - 7)
            if best_daily is None or dist < best_daily[0]:
                best_daily = (dist, float(diff_days), s_val)

    if best_daily is not None:
        _, span_days, base_stars = best_daily
        raw_delta = max(0, current_stars - base_stars)
        norm_delta = round(raw_delta * 7.0 / span_days)
        return {"delta_7d": norm_delta, "span_days": span_days, "sparkline": sparkline}

    # 2) 次选：检查细粒度 samples 是否有 6~8 天前的点
    best_sample = None
    for s in rec.get("samples") or []:
        try:
            ts = datetime.fromisoformat(s["ts"])
        except Exception:
            continue
        age_days = (now - ts).total_seconds() / 86400.0
        if 5.8 <= age_days <= 8.2:
            dist = abs(age_days - 7.0)
            if best_sample is None or dist < best_sample[0]:
                best_sample = (dist, age_days, s["stars"])

    if best_sample is not None:
        _, span_days, base_stars = best_sample
        raw_delta = max(0, current_stars - base_stars)
        norm_delta = round(raw_delta * 7.0 / span_days)
        return {"delta_7d": norm_delta, "span_days": round(span_days, 2), "sparkline": sparkline}

    return {"delta_7d": None, "span_days": None, "sparkline": sparkline}


def _merge_records(old_rec: dict, new_rec: dict) -> dict:
    """将改名前旧记录的历史采样与每日归档合并入新记录。"""
    merged_daily = dict(old_rec.get("daily_stars") or {})
    merged_daily.update(new_rec.get("daily_stars") or {})
    new_rec["daily_stars"] = merged_daily

    seen_ts = {s["ts"]: s for s in (old_rec.get("samples") or [])}
    for s in (new_rec.get("samples") or []):
        seen_ts[s["ts"]] = s
    new_rec["samples"] = sorted(seen_ts.values(), key=lambda x: x["ts"])[-SAMPLES_KEEP:]
    if old_rec.get("first_seen") and (not new_rec.get("first_seen") or old_rec["first_seen"] < new_rec["first_seen"]):
        new_rec["first_seen"] = old_rec["first_seen"]
    return new_rec


def update(state: dict, current: dict, seen_names: set[str],
           retention_days: int, today: str, meta_by_name: dict | None = None) -> dict:
    """写入本次采样并维护状态：更新元数据/采样队列/每日归档，合并改名仓库，裁剪过期仓库。"""
    repos = state["repos"]
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    metas = meta_by_name or {}

    for req_name, info in current.items():
        if not info:
            continue  # 拉取失败的仓库不更新采样，保留旧基准

        canonical = info.get("full_name") or req_name
        # 如果仓库改名了（req_name != canonical），迁移旧历史记录到新名
        if canonical != req_name and req_name in repos:
            old_rec = repos.pop(req_name)
            if canonical in repos:
                _merge_records(old_rec, repos[canonical])
            else:
                repos[canonical] = old_rec

        rec = repos.setdefault(canonical, {
            "first_seen": today,
            "last_seen": today,
            "samples": [],
            "daily_stars": {},
        })
        if req_name in seen_names or canonical in seen_names:
            rec["last_seen"] = today

        meta = metas.get(canonical) or metas.get(req_name) or {}
        for field in ("repo_id", "forks", "open_issues", "created_at", "pushed_at",
                      "is_archived", "is_fork", "language", "description", "avatar", "topics"):
            val = info.get(field)
            if val is None or val == "" or val == []:
                val = meta.get(field)
            if val is not None and val != "" and val != []:
                rec[field] = val
            elif field in ("is_archived", "is_fork") and field in info:
                rec[field] = bool(info[field])

        rec["stars"] = info["stars"]
        rec.setdefault("avatar", "")

        # 写入细粒度采样（保留 36 条 ≈ 9 天）
        samples = rec.setdefault("samples", [])
        samples.append({"ts": now_iso, "stars": info["stars"]})
        rec["samples"] = samples[-SAMPLES_KEEP:]

        # 写入每日归档（保留近 30 天）
        daily = rec.setdefault("daily_stars", {})
        daily[today] = info["stars"]
        if len(daily) > DAILY_KEEP:
            for old_day in sorted(daily)[:-DAILY_KEEP]:
                del daily[old_day]

    # 按 repo_id 去重（清理历史遗留的同一仓库不同别名，保留 last_seen 最新者）
    by_id: dict[int, list[str]] = {}
    for name, rec in repos.items():
        rid = rec.get("repo_id")
        if rid:
            by_id.setdefault(rid, []).append(name)
    for rid, names in by_id.items():
        if len(names) <= 1:
            continue
        names.sort(key=lambda n: (repos[n].get("last_seen", ""), len(repos[n].get("samples") or [])), reverse=True)
        keeper = names[0]
        for dup in names[1:]:
            _merge_records(repos.pop(dup), repos[keeper])

    # 长期未出现的仓库移出跟踪（防止无限膨胀）
    today_dt = datetime.strptime(today, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    expired = [n for n, r in repos.items()
               if (today_dt - datetime.strptime(r.get("last_seen", today), "%Y-%m-%d").replace(tzinfo=timezone.utc)).days > retention_days]
    for n in expired:
        del repos[n]

    state["updated_at"] = now_iso
    return state
