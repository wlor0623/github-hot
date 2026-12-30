# github-hot — GitHub 7天爆款与热门项目监控

全自动监控 GitHub 上**最近 7 天 Star 增长最快、最具爆款潜质**的开源仓库：跑在 GitHub Actions 云端（免费、不依赖本机开机），结果通过 **网页报告站 + 仓库内日报 + 消息推送** 三路输出。

## 核心能力

| 模块 | 说明 |
|---|---|
| 🚀 **7天爆款潜力榜（核心首屏）** | 综合 4 路全站候选发现、4 级精确近 7 天 Star 增量（历史快照 / 新建实测 / Stargazers 时间戳二分反推 / Trending 周榜）、反刷星过滤与黑马潜力评分（聚焦 200~20k 星高速起飞项目，同时支持一键切换「7天纯增量 TOP」「极速新星」「沉寂起飞」「加速爆发」） |
| 🛡️ **透明反刷星过滤** | 自动拦截极低 Fork 比（如 2000 星 / 0~2 Fork）、模板化木马/SEO 农场库与短时脉冲刷星仓库，并在页面底部透明留档供核查 |
| 🔍 **4 窗口全站候选雷达** | 不限编程语言与领域，同时扫描 `0~7天极速新星`、`8~30天起飞黑马`、`31~180天沉寂爆发`、`近7天活跃更新中腰部库`，按 `repo_id` 自动合并改名仓库 |
| 📈 **精确 24h 涨速追踪** | 每 6 小时采样，自动选取最接近 24h 的基准点并归一化日速，保留 30 天每日归档；单日涨幅达阈值触发 ⚡ 告警（已过滤刷星库） |
| 🔥 **Trending 榜单镜像** | 同步抓取 github.com/trending 日榜/周榜作对照参考 |

## 输出到哪

- **网页报告站**：<https://wlor0623.github.io/github-hot/> —— 默认首屏「🚀 7天爆款榜」（含多视角切换、体量/语言/搜索筛选、7 天 SVG 走势图、反刷星核查）+ 24h 涨幅 + Trending + 历史对比曲线
- **仓库内日报**：[reports/](reports/) 每天一份 Markdown；[data/snapshots/](data/snapshots/) 每天一份 JSON 快照
- **消息推送**：飞书 / 钉钉 / 企业微信群机器人（Secrets 里配了哪个推哪个，推送内容置顶近 7 天爆款 TOP10）

## 🔒 访问密码（数据加密保护）

站点部署的全部数据内容（快照 / 日报 / 索引）都以访问密码派生密钥
（PBKDF2-SHA256 ×150k → AES-256-GCM）加密后落盘，浏览器输入密码解锁后才能解密渲染；
密码本身不进仓库（加密文件里只有 salt 和密文，改密码无需重跑采集）。

- 密码存放在仓库 Secrets 的 `SITE_PASSWORD`（Actions「组装站点」步骤读取）；
  本地测试用 `SITE_PASSWORD=你的密码 python -m src.build_site`
- 换密码：更新 Secret 后重跑一次 workflow 即可，历史数据无需重新采集
- ⚠️ 注意：仓库内 `data/`、`reports/` 的明文源数据仍随仓库提交（Actions 的数据存储），
  若要彻底私有需把仓库设为 Private（私库部署 Pages 需 GitHub Pro 及以上）

## 架构

```
.github/workflows/monitor.yml      # 唯一工作流
  ├─ 每天 08:00 (北京时间) 全量：4 窗口发现 + GraphQL 批量元数据 + 7天爆款引擎 + 日报 + 推送 + 部署站点
  └─ 每天 14:00 / 20:00 / 02:00    star 采样（若当日 07:00 后尚缺日报，auto 模式自动补跑全量，防 cron 漏更）

src/
  main.py       # 编排入口：--mode daily|sample|auto，--dry-run 本地测试不推送
  config.py     # 读 config.json
  gh_api.py     # GraphQL 批量元数据 + REST 降级 + Stargazers 时间戳二分反推 7 天真实增量
  radar.py      # 4 窗口全站候选发现 + repo_id 去重
  breakout.py   # 近 7 天爆款潜力引擎：4 级 delta_7d + 反刷星过滤 + 潜力评分 + 阶段标签 + Sparkline
  tracker.py    # star 状态管理 + 精确 24h/7d 增量 + 历史快照回填 + 改名合并
  trending.py   # 解析 trending 页 HTML
  notify.py     # 飞书 / 钉钉(支持加签) / 企业微信 webhook
  report.py     # 置顶爆款榜的日报与推送摘要生成
  build_site.py # 组装 Pages 站点 public/

site/           # 静态网页（ECharts 本地内嵌，无 CDN 依赖）
data/           # state.json + snapshots/*.json（提交入库）
reports/        # 每日 Markdown 日报（提交入库）
```

## 使用

### 云端（默认，无需维护）

推送本仓库后 Actions 自动按 cron 运行；也可在 **Actions → monitor → Run workflow** 手动触发（可选 `daily` / `sample` 模式）。

首次部署需启用 Pages：仓库 **Settings → Pages → Source 选 "GitHub Actions"**（一次性）。

### 本地手动跑

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt        # Windows；Linux/macOS 用 .venv/bin/pip
.venv/Scripts/python -m src.main --mode daily --dry-run
.venv/Scripts/python -m src.build_site
```

`--dry-run` 只写 `data/` 和 `reports/`，不推送不提交。本地访问 GitHub 不稳时先 `export HTTPS_PROXY=http://127.0.0.1:7890`；本地配置 `GH_TOKEN` 可开启 GraphQL 批量拉取与 Stargazers 7 天增量精准反推。

### 配置（config.json）

| 字段 | 默认 | 说明 |
|---|---|---|
| `radar.windows` | 4 窗口 | `new_7d` / `rising_30d` / `sleeper_180d` / `active_updated` 扫描门槛与条数 |
| `breakout.min_delta_7d` | 100 | 进入 7 天爆款榜的最低 7 天新增 Star 数 |
| `breakout.sweet_spot_max_stars` | 20000 | 黑马潜力聚焦上限（超过后逐步压权，切「7天纯增量 TOP」仍完整可见） |
| `breakout.stargazers_probe_limit` | 50 | 每次全量最多对多少个无本地 7 天快照的新发现老库做 Stargazers 时间戳反推 |
| `surge.daily_threshold` | 500 | 24h 归一化 Star 增量告警阈值 |
| `track_retention_days` | 30 | 跟踪仓库多少天未出现后移出 |
| `digest.*_top` | 10 | 日报/推送各榜取前 N |

### Secrets 清单（Settings → Secrets and variables → Actions）

| Secret | 必填 | 说明 |
|---|---|---|
| `GH_TOKEN` | 建议 | PAT（5000 次/小时）；不配则自动用 Actions 自带 `GITHUB_TOKEN`（1000 次/小时，已支持 GraphQL 与 Stargazers 反推） |
| `FEISHU_WEBHOOK` | 否 | 飞书群机器人 Webhook 地址 |
| `DINGTALK_WEBHOOK` | 否 | 钉钉群机器人 Webhook 地址 |
| `DINGTALK_SECRET` | 否 | 钉钉机器人「加签」密钥（安全设置选加签时必配） |
| `WECOM_WEBHOOK` | 否 | 企业微信群机器人 Webhook 地址 |
