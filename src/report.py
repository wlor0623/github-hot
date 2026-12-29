"""日报与推送摘要生成：Markdown 报告落盘 + 纯文本推送摘要（以「近 7 天爆款潜力榜」为首屏核心）。"""

from datetime import datetime, timezone

SOURCE_LABELS = {
    "snapshot_7d": "7天快照",
    "new_repo": "新创建",
    "stargazers_api": "星标实测",
    "trending_weekly": "周榜实测",
}


def fmt_stars(n) -> str:
    """12345 -> 12.3k，890 -> 890"""
    if n is None:
        return "-"
    if n >= 1000:
        v = n / 1000
        return f"{v:.1f}k".replace(".0k", "k")
    return str(n)


def fmt_pct(rate: float | None) -> str:
    if rate is None:
        return "-"
    pct = round(rate * 100)
    if pct >= 1000:
        return f"+{rate:.0f}x"
    return f"+{pct}%"


def fmt_age(age_days: float | None) -> str:
    if age_days is None:
        return "-"
    if age_days < 1:
        return "<1天"
    if age_days < 60:
        return f"{int(round(age_days))}天"
    return f"{int(round(age_days / 30))}个月"


def cut(text, limit=50) -> str:
    text = (text or "").replace("\n", " ").replace("|", "/").strip()
    return text[:limit] + "…" if len(text) > limit else text


def desc(it: dict, limit: int) -> str:
    """展示用描述：优先中文翻译（description_zh），回退原文英文。"""
    return cut(it.get("description_zh") or it.get("description"), limit)


def _age_days(created_at: str | None) -> int:
    if not created_at:
        return 0
    dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    return max(0, (datetime.now(timezone.utc) - dt).days)


def _fmt_created(created_at: str | None) -> str:
    """创建时间展示：`12-08 · 1天前`（每天更新场景下按发布日期看新鲜度）。"""
    age = _age_days(created_at)
    date_txt = ""
    if created_at:
        dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        date_txt = dt.strftime("%m-%d")
    return f"{date_txt} · {fmt_age(float(age))}前" if date_txt else fmt_age(float(age))


def build_digest(
    cfg: dict,
    breakout: list,
    trending_daily: list,
    radar: list,
    gains: list,
    surges: list,
    date_str: str,
    filtered_count: int = 0,
) -> str:
    """生成纯文本推送摘要（三个 webhook 渠道共用，首屏 7日新星 + 爆款潜力榜）。"""
    digest_cfg = cfg["digest"]
    lines = [f"🚀 GitHub 7天爆款与热门日报 {date_str}"]

    # 首屏：7日新星（按发布时间倒序，最新发布排最前）
    top_r = sorted(radar, key=lambda it: it.get("created_at") or "", reverse=True)[
        :digest_cfg.get("radar_top", 10)
    ]
    if top_r:
        days = cfg.get("radar", {}).get("days", 7)
        lines += ["", f"🆕 7日新星（近{days}天创建 · 按发布时间倒序）"]
        for i, it in enumerate(top_r, 1):
            age_txt = fmt_age(float(_age_days(it.get("created_at"))))
            lines.append(
                f"{i}. {it['full_name']}  ★{fmt_stars(it['stars'])}（{age_txt}前创建）"
            )
            if it.get("description"):
                lines.append(f"   {desc(it, 48)}")

    top_b = breakout[:digest_cfg.get("breakout_top", 10)]
    if top_b:
        spam_note = f" · 已过滤{filtered_count}个刷星库" if filtered_count else ""
        lines += ["", f"🔥 近7天爆款潜力 TOP{len(top_b)}（黑马优先{spam_note}）"]
        for i, it in enumerate(top_b, 1):
            tags = (" [" + "/".join(it["badges"]) + "]") if it.get("badges") else ""
            age_txt = fmt_age(it.get("age_days"))
            lines.append(
                f"{i}. {it['full_name']}  +{fmt_stars(it['delta_7d'])}/7d"
                f"（★{fmt_stars(it['stars'])} · {fmt_pct(it.get('growth_rate_7d'))} · {age_txt}）{tags}"
            )
            if it.get("description"):
                lines.append(f"   {desc(it, 48)}")

    # 补充 7 天纯增量 TOP5 中没进黑马前 10 的大户
    shown = {it["full_name"] for it in top_b}
    pure_extra = [
        it for it in sorted(breakout, key=lambda x: -x["delta_7d"])
        if it["full_name"] not in shown
    ][:5]
    if pure_extra:
        lines += ["", "⚡ 近7天纯增量大热项目"]
        for it in pure_extra:
            lines.append(
                f"- {it['full_name']}  +{fmt_stars(it['delta_7d'])}/7d（★{fmt_stars(it['stars'])}）"
            )

    if surges:
        th = cfg["surge"]["daily_threshold"]
        lines += ["", f"📈 24h 涨速告警（日速 ≥ {th}）"]
        for g in surges[:8]:
            rate = g.get("rate_24h", g.get("delta_24h"))
            lines.append(f"- {g['full_name']} +{rate}/24h（★{fmt_stars(g['stars'])}）")

    if not top_b and trending_daily:
        top_t = trending_daily[:digest_cfg["trending_top"]]
        lines += ["", f"🔥 Trending 日榜 TOP{len(top_t)}（全站）"]
        for i, it in enumerate(top_t, 1):
            lines.append(f"{i}. {it['full_name']}  ★{fmt_stars(it['stars'])}（今日 +{it['period_stars']}）")

    lines += ["", f"👉 完整交互榜单：{cfg['site_url']}"]
    return "\n".join(lines)


def build_alert(cfg: dict, surges: list, now_str: str) -> str:
    """采样模式下的涨速告警短消息。"""
    th = cfg["surge"]["daily_threshold"]
    lines = [f"⚡ GitHub 涨速告警 {now_str}", f"（24h 归一化 star 增量 ≥ {th}，已滤刷星）", ""]
    for g in surges[:10]:
        rate = g.get("rate_24h", g.get("delta_24h"))
        lines.append(f"- {g['full_name']}  +{rate}/24h  ★{fmt_stars(g['stars'])}")
    return "\n".join(lines)


def build_markdown(
    cfg: dict,
    date_str: str,
    generated_at: str,
    breakout: list,
    breakout_filtered: list,
    breakout_stats: dict,
    board: dict,
    radar: list,
    gains: list,
    surges: list,
    tracked_count: int,
    warnings: list,
) -> str:
    """生成完整 Markdown 日报。"""
    digest_cfg = cfg["digest"]
    spam_cnt = breakout_stats.get("filtered_count", len(breakout_filtered))
    L = [
        f"# 🚀 GitHub 7天爆款与热门日报 · {date_str}",
        "",
        f"> 生成时间：{generated_at} · 爆款入围 {len(breakout)} 个 · "
        f"自动过滤疑似刷星 {spam_cnt} 个 · 跟踪仓库 {tracked_count} 个 · [网页版]({cfg['site_url']})",
    ]

    if warnings:
        L += ["", "> ⚠️ 部分数据源异常：" + "；".join(warnings)]

    def repo_table(rows, extra_header, fmt_extra):
        out = ["| # | 仓库 | 语言 | Star | " + extra_header + " | 描述 |",
               "|---|---|---|---|---|---|"]
        for i, it in enumerate(rows, 1):
            out.append(
                f"| {i} | [{it['full_name']}]({it['url']}) "
                f"| {it.get('language') or '-'} | {fmt_stars(it.get('stars'))} "
                f"| {fmt_extra(it)} | {desc(it, 40)} |"
            )
        return out

    # 1) 7日新星雷达（首屏：近 N 天创建 · 按发布时间倒序，最新发布排最前）
    if radar:
        r = cfg["radar"]
        radar_sorted = sorted(radar, key=lambda it: it.get("created_at") or "", reverse=True)
        L += ["", f"## 🆕 7日新星（近 {r['days']} 天创建 · 按发布时间倒序 · 已过滤刷星）", ""]
        L += repo_table(
            radar_sorted[:digest_cfg["radar_top"]], "创建（日期 · 库龄）", lambda it: _fmt_created(it.get("created_at"))
        )

    # 2) 近 7 天爆款潜力榜（黑马优先 TOP20）
    if breakout:
        L += ["", "## 🚀 近 7 天爆款潜力榜（黑马优先 TOP20）", ""]
        L += [
            "| # | 仓库 | 潜力分 | 7天增量 | 日均 | 7天增幅 | 24h | 总Star | 创建 | 标签 | 描述 |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for i, it in enumerate(breakout[:20], 1):
            d24 = "-" if it.get("delta_24h") is None else f"+{it['delta_24h']}"
            tags = " / ".join(it.get("badges") or []) or "-"
            L.append(
                f"| {i} | [{it['full_name']}]({it['url']}) "
                f"| **{it['breakout_score']}** "
                f"| **+{fmt_stars(it['delta_7d'])}** "
                f"| +{it['velocity_7d']}/d "
                f"| {fmt_pct(it.get('growth_rate_7d'))} "
                f"| {d24} "
                f"| {fmt_stars(it['stars'])} "
                f"| {fmt_age(it.get('age_days'))} "
                f"| {tags} "
                f"| {desc(it, 36)} |"
            )

        # 2b) 近 7 天纯增量 TOP10（不限体量）
        pure_top = sorted(breakout, key=lambda x: -x["delta_7d"])[:10]
        L += ["", "## ⚡ 近 7 天 Star 纯增量 TOP10（不限体量）", ""]
        L += ["| # | 仓库 | 语言 | 7天增量 | 总Star | Fork比 | 来源 | 描述 |",
              "|---|---|---|---|---|---|---|---|"]
        for i, it in enumerate(pure_top, 1):
            fr = f"{it['fork_ratio'] * 100:.1f}%" if it.get("fork_ratio") is not None else "-"
            src = SOURCE_LABELS.get(it.get("delta_7d_source"), it.get("delta_7d_source") or "-")
            L.append(
                f"| {i} | [{it['full_name']}]({it['url']}) "
                f"| {it.get('language') or '-'} "
                f"| **+{it['delta_7d']}** "
                f"| {fmt_stars(it['stars'])} "
                f"| {fr} "
                f"| {src} "
                f"| {desc(it, 40)} |"
            )

    # 3) 24h 真实涨幅
    top_g = [g for g in gains if g.get("rate_24h") is not None][:digest_cfg["gainers_top"]]
    if top_g:
        L += ["", f"## 📈 24h Star 涨幅 TOP{len(top_g)}（已修正采样窗口）", ""]
        L += ["| # | 仓库 | 语言 | Star | 24h折算 | 实测窗口 | 6h | 描述 |",
              "|---|---|---|---|---|---|---|---|"]
        for i, g in enumerate(top_g, 1):
            d6 = "-" if g["delta_6h"] is None else f"+{g['delta_6h']}"
            win = f"+{g['delta_24h']} ({g['window_hours']}h)" if g.get("window_hours") else "-"
            L.append(
                f"| {i} | [{g['full_name']}]({g['url']}) | {g.get('language') or '-'} "
                f"| {fmt_stars(g['stars'])} | +{g['rate_24h']} | {win} | {d6} | {desc(g, 38)} |"
            )

    # 4) 涨速告警
    if surges:
        th = cfg["surge"]["daily_threshold"]
        L += ["", f"## ⚡ 24h 涨速告警（日速 ≥ {th}）", ""]
        for g in surges[:15]:
            rate = g.get("rate_24h", g.get("delta_24h"))
            L.append(
                f"- **[{g['full_name']}]({g['url']})** 24h **+{rate}** → ★{fmt_stars(g['stars'])}"
                + (f" · {desc(g, 55)}" if g.get("description") else "")
            )

    # 5) Trending 镜像
    for since in board:
        title = {"daily": "🔥 Trending 日榜", "weekly": "📊 Trending 周榜"}.get(since, since)
        L += ["", f"## {title}"]
        for slug, items in board[since].items():
            name = "全站" if not slug else slug
            L += ["", f"### {name}（TOP{digest_cfg['trending_top']}）", ""]
            L += repo_table(items[:digest_cfg["trending_top"]], "增量", lambda it: f"+{it.get('period_stars', 0)}")

    # 6) 透明反刷星审计
    if breakout_filtered:
        L += ["", f"## 🛡️ 已过滤疑似刷星 / 异常仓库（共 {spam_cnt} 个，展示前 10）", ""]
        L += ["| 仓库 | Star | Fork | 过滤原因 |", "|---|---|---|---|"]
        for f_it in breakout_filtered[:10]:
            L.append(
                f"| [{f_it['full_name']}]({f_it['url']}) | {fmt_stars(f_it['stars'])} "
                f"| {f_it.get('forks', '-')} | {'；'.join(f_it.get('reasons') or [])} |"
            )

    if not any([breakout, board, radar, top_g]):
        L += ["", "（本次未采集到数据，请查看 Actions 日志）"]

    L += ["", "---", f"*追踪列表由多窗口雷达 ∪ Trending 自动维护并过滤疑似刷星仓库，{cfg['track_retention_days']} 天未活跃自动移出。*"]
    return "\n".join(L)
