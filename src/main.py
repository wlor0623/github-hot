"""入口编排：python -m src.main [--mode daily|sample|auto] [--dry-run]

- daily：Trending 抓取 → 4 窗口雷达发现 → 批量 star 采样 → 近 7 天爆款引擎 → 快照/日报落盘 → 推送
- sample：仅对跟踪仓库采样 star 并更新状态；出现真实涨速告警时推送短消息
- auto：命中 DAILY_CRON，或当日北京时间 ≥ 07:00 且尚无今日快照时自动跑 daily，其余跑 sample
- --dry-run：只写本地文件，不推送（提交由 workflow 的 git 步骤负责）
"""

import argparse
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from src import (
    breakout as breakout_mod,
    config,
    gh_api,
    notify,
    radar as radar_mod,
    report,
    tracker,
    trending as trending_mod,
    translate as translate_mod,
)

ROOT = config.ROOT
DATA_DIR = ROOT / "data"
REPORTS_DIR = ROOT / "reports"
TZ = ZoneInfo("Asia/Shanghai")


def resolve_mode(mode_arg: str, now: datetime | None = None) -> str:
    """auto 模式：按 cron 判断，并在当日 07:00 后缺失今日快照时自动补跑 daily。"""
    if mode_arg != "auto":
        return mode_arg
    schedule = os.environ.get("TRIGGERED_SCHEDULE", "")
    if schedule == config.DAILY_CRON:
        return "daily"
    now = now or datetime.now(TZ)
    today_snap = DATA_DIR / "snapshots" / f"{now.strftime('%Y-%m-%d')}.json"
    if now.hour >= 7 and not today_snap.exists():
        print(f"[auto] 当日快照 {today_snap.name} 尚不存在，自动升级为 daily 补跑")
        return "daily"
    return "sample"


def _collect_meta(board: dict, radar_candidates: list[dict]) -> dict:
    """从榜单与多窗口雷达合并 {full_name: meta} 元数据。"""
    metas: dict[str, dict] = {}
    for it in radar_candidates:
        metas[it["full_name"]] = {
            "repo_id": it.get("repo_id"),
            "description": it.get("description", ""),
            "language": it.get("language"),
            "forks": it.get("forks"),
            "open_issues": it.get("open_issues"),
            "created_at": it.get("created_at"),
            "pushed_at": it.get("pushed_at"),
            "is_archived": it.get("is_archived", False),
            "is_fork": it.get("is_fork", False),
            "avatar": it.get("avatar", ""),
            "topics": it.get("topics") or [],
        }
    for since_items in board.values():
        for items in since_items.values():
            for it in items:
                metas.setdefault(it["full_name"], {
                    "description": it.get("description", ""),
                    "language": it.get("language"),
                    "forks": it.get("forks"),
                    "avatar": it.get("avatar", ""),
                })
    return metas


def _filter_surges(gains: list[dict], threshold: int, anti_cfg: dict) -> list[dict]:
    """筛选真实 24h 涨速告警：使用归一化日速、排除过短采样窗口与疑似刷星库。"""
    surges = []
    for g in gains:
        rate = g.get("rate_24h")
        win_h = g.get("window_hours")
        if rate is None or rate < threshold:
            continue
        if win_h is not None and win_h < 4.0:
            continue
        if breakout_mod._detect_spam(g, anti_cfg):
            continue
        surges.append(g)
    return surges


def _translate_descriptions(cfg: dict, radar_items: list, breakout_list: list,
                            board: dict, gains: list) -> None:
    """批量翻译展示位仓库描述（Index-Translate → 中文），就地注入 description_zh。

    优先级：7日新星 > 爆款榜 > 涨幅榜 > Trending（超出单次上限的顺延到下次运行补齐）。
    """
    ordered: list[dict] = []
    for items in (radar_items, breakout_list, gains):
        for it in items:
            if (it.get("description") or "").strip():
                ordered.append(it)
    for since_items in board.values():
        for items in since_items.values():
            for it in items:
                if (it.get("description") or "").strip():
                    ordered.append(it)
    zh_map = translate_mod.translate_texts(
        [it["description"].strip() for it in ordered], cfg.get("translate", {})
    )
    n = translate_mod.apply_translations(ordered, zh_map)
    print(f"[translate] 注入中文描述 {n} 条（映射 {len(zh_map)} 条）")


def run_daily(cfg: dict, dry_run: bool) -> dict:
    warnings: list[str] = []
    client = gh_api.GitHubClient()
    now = datetime.now(TZ)
    date_str = now.strftime("%Y-%m-%d")
    generated_at = now.isoformat(timespec="seconds")

    # 1) Trending（失败自动降级）
    board = {}
    try:
        board = trending_mod.fetch_all(cfg)
        total = sum(len(v) for s in board.values() for v in s.values())
        print(f"[trending] 抓取 {total} 条")
    except Exception as e:
        warnings.append(f"trending: {type(e).__name__}: {e}")
        print(f"[trending] 失败，降级为无榜单: {e}")

    # 2) 多窗口全站候选雷达（单路失败自动降级）
    radar_items: list[dict] = []
    radar_candidates: list[dict] = []
    try:
        r_res = radar_mod.search_multi_window(client, cfg)
        radar_candidates = r_res["candidates"]
        radar_items = r_res["new_7d"]
        warnings.extend(r_res["warnings"])
        print(f"[radar] 4 窗口共发现 {len(radar_candidates)} 个去重候选 {r_res['window_counts']}")
    except Exception as e:
        warnings.append(f"radar: {type(e).__name__}: {e}")
        print(f"[radar] 失败，降级: {e}")

    # 3) 加载状态并从历史快照回填 daily_stars，批量拉取最新 star 与元数据
    state = tracker.load(DATA_DIR)
    backfilled = tracker.backfill_daily_from_snapshots(DATA_DIR, state)
    if backfilled:
        print(f"[tracker] 从历史快照回填 {backfilled} 条每日 star 记录")

    metas = _collect_meta(board, radar_candidates)
    # 雷达刚刚通过 Search API 拉到的新鲜完整数据直接复用，省去重复请求
    known_info = {
        it["full_name"]: {
            "repo_id": it.get("repo_id"),
            "full_name": it["full_name"],
            "stars": it["stars"],
            "forks": it.get("forks", 0),
            "open_issues": it.get("open_issues", 0),
            "created_at": it.get("created_at"),
            "pushed_at": it.get("pushed_at"),
            "is_archived": it.get("is_archived", False),
            "is_fork": it.get("is_fork", False),
            "language": it.get("language"),
            "description": it.get("description", ""),
            "avatar": it.get("avatar", ""),
            "topics": it.get("topics") or [],
        }
        for it in radar_candidates
    }

    trending_names = {
        it["full_name"]
        for since_items in board.values()
        for items in since_items.values()
        for it in items
    }
    names = sorted(set(state["repos"]) | trending_names | set(known_info))
    print(f"[tracker] 刷新 {len(names)} 个仓库元数据（复用雷达 {len(known_info)} 个，token={'有' if client.has_token else '无'}）…")
    current = client.fetch_stars(names, known_info=known_info)
    ok_count = sum(1 for v in current.values() if v)
    print(f"[tracker] 成功 {ok_count}/{len(names)}")

    # 4) 计算 24h 真实增量与涨速告警（排除刷星库与过短窗口）
    gains = tracker.compute_deltas(state, current)
    anti_cfg = cfg.get("breakout", {}).get("anti_spam", {})
    threshold = cfg["surge"]["daily_threshold"]
    surges = _filter_surges(gains, threshold, anti_cfg)

    # 5) 近 7 天爆款潜力引擎（含反刷星与 Stargazers 时间戳精准反推）
    b_res = breakout_mod.compute_breakouts(
        client=client,
        cfg=cfg,
        state=state,
        current=current,
        board=board,
        radar_candidates=radar_candidates,
        gains=gains,
        today_str=date_str,
    )
    breakout_list = b_res["breakout"]
    breakout_filtered = b_res["filtered"]
    breakout_stats = b_res["stats"]
    print(
        f"[breakout] 爆款榜 {breakout_stats['breakout_count']} 个 · "
        f"Stargazers反推 {breakout_stats['probed_count']} 个 · "
        f"过滤疑似刷星 {breakout_stats['filtered_count']} 个"
    )

    # 6) 更新并保存状态（只把干净的新发现与榜单仓库纳入长期跟踪，拒绝刷星垃圾污染跟踪池）
    filtered_names = {f["full_name"] for f in breakout_filtered}
    clean_current = {
        k: v for k, v in current.items()
        if v and (v.get("full_name") or k) not in filtered_names
    }
    clean_seen = (trending_names | {it["full_name"] for it in radar_candidates}) - filtered_names
    new_state = tracker.update(
        state, clean_current, clean_seen, cfg["track_retention_days"], date_str, metas
    )
    # 若历史 state 中已有被判定为刷星的仓库且不再干净，移出跟踪集
    for fn in filtered_names:
        new_state["repos"].pop(fn, None)

    for g in gains:
        rec = new_state["repos"].get(g["full_name"])
        if rec:
            g["description"] = rec.get("description") or g.get("description", "")
            g["language"] = rec.get("language") or g.get("language")
    tracker.save(DATA_DIR, new_state)

    # 6.5) 批量翻译展示位仓库描述（7日新星/爆款/涨幅/Trending），失败不阻塞主流程
    try:
        _translate_descriptions(cfg, radar_items, breakout_list, board, gains)
    except Exception as e:
        warnings.append(f"translate: {type(e).__name__}: {e}")
        print(f"[translate] 失败，跳过中文描述: {e}")

    # 7) 生成推送摘要与 Markdown 日报
    clean_gains = [g for g in gains if g["delta_24h"] is not None and g["full_name"] not in filtered_names]
    digest_text = report.build_digest(
        cfg,
        breakout_list,
        board.get("daily", {}).get("", []),
        radar_items,
        clean_gains,
        surges,
        date_str,
        filtered_count=breakout_stats["filtered_count"],
    )
    md_text = report.build_markdown(
        cfg,
        date_str,
        generated_at,
        breakout_list,
        breakout_filtered,
        breakout_stats,
        board,
        radar_items,
        clean_gains,
        surges,
        len(new_state["repos"]),
        warnings,
    )

    snapshot = {
        "date": date_str,
        "generated_at": generated_at,
        "breakout": breakout_list,
        "breakout_filtered": breakout_filtered,
        "breakout_stats": breakout_stats,
        "trending": board,
        "radar": [it for it in radar_items if it["full_name"] not in filtered_names],
        "gainers": clean_gains[:50],
        "surges": surges,
        "stars_sample": {
            (i.get("full_name") or n): i["stars"]
            for n, i in clean_current.items()
            if i
        },
        "tracked": sorted(new_state["repos"]),
        "digest": digest_text,
        "warnings": warnings,
    }
    snap_dir = DATA_DIR / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    with open(snap_dir / f"{date_str}.json", "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=2)

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    with open(REPORTS_DIR / f"{date_str}.md", "w", encoding="utf-8") as f:
        f.write(md_text)

    # 8) 推送
    if not dry_run:
        notify_results = notify.send_all(
            digest_text,
            title=f"GitHub 爆款与热门日报 {date_str}",
            channels=cfg.get("notify"),
        )
        for r in notify_results:
            print(f"[notify] {r['channel']}: {'OK' if r['ok'] else 'FAIL ' + r['detail']}")
    else:
        print("[notify] dry-run 跳过推送")

    return {
        "mode": "daily",
        "date": date_str,
        "tracked": len(new_state["repos"]),
        "breakout": len(breakout_list),
        "filtered_spam": breakout_stats["filtered_count"],
        "surges": len(surges),
        "warnings": warnings,
    }


def run_sample(cfg: dict, dry_run: bool) -> dict:
    client = gh_api.GitHubClient()
    now = datetime.now(TZ)
    date_str = now.strftime("%Y-%m-%d")
    state = tracker.load(DATA_DIR)
    names = sorted(state["repos"])
    print(f"[tracker] 采样 {len(names)} 个仓库（token={'有' if client.has_token else '无'}）…")
    current = client.fetch_stars(names)

    gains = tracker.compute_deltas(state, current)
    anti_cfg = cfg.get("breakout", {}).get("anti_spam", {})
    threshold = cfg["surge"]["daily_threshold"]
    surges = _filter_surges(gains, threshold, anti_cfg)

    tracker.update(state, current, set(), cfg["track_retention_days"], date_str)
    tracker.save(DATA_DIR, state)

    if surges and not dry_run:
        alert = report.build_alert(cfg, surges, now.strftime("%m-%d %H:%M"))
        for r in notify.send_all(alert, title="⚡ GitHub 涨速告警", channels=cfg.get("notify")):
            print(f"[notify] {r['channel']}: {'OK' if r['ok'] else 'FAIL ' + r['detail']}")
    elif surges:
        print(f"[notify] dry-run 跳过告警推送（{len(surges)} 条）")

    return {
        "mode": "sample",
        "date": date_str,
        "sampled": sum(1 for v in current.values() if v),
        "surges": len(surges),
    }


def main():
    parser = argparse.ArgumentParser(description="GitHub 热门与爆款项目监控")
    parser.add_argument("--mode", choices=["daily", "sample", "auto"], default="auto",
                        help="daily=全量 sample=仅采样 auto=按触发 cron 判断（默认）")
    parser.add_argument("--dry-run", action="store_true", help="只写本地文件，不推送")
    args = parser.parse_args()

    cfg = config.load()
    mode = resolve_mode(args.mode)
    print(f"=== github-hot monitor · mode={mode} · dry_run={args.dry_run} ===")

    summary = run_daily(cfg, args.dry_run) if mode == "daily" else run_sample(cfg, args.dry_run)
    print("=== 完成:", json.dumps(summary, ensure_ascii=False), "===")


if __name__ == "__main__":
    main()
