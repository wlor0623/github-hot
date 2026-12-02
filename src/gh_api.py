"""GitHub API 客户端：token 注入、限速退避重试、GraphQL 批量元数据、Stargazers 7 天增量反推。"""

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

API_BASE = "https://api.github.com"
GRAPHQL_URL = "https://api.github.com/graphql"


class RateLimitError(Exception):
    """API 配额耗尽（重试无意义，应尽快停止剩余请求）。"""


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _rest_repo_to_info(data: dict) -> dict:
    return {
        "repo_id": data.get("id"),
        "full_name": data.get("full_name", ""),
        "stars": data.get("stargazers_count", 0),
        "forks": data.get("forks_count", 0),
        "open_issues": data.get("open_issues_count", 0),
        "created_at": data.get("created_at"),
        "pushed_at": data.get("pushed_at"),
        "is_archived": bool(data.get("archived")),
        "is_fork": bool(data.get("fork")),
        "language": data.get("language"),
        "description": (data.get("description") or "")[:240],
        "avatar": (data.get("owner") or {}).get("avatar_url", ""),
        "topics": list(data.get("topics") or [])[:8],
    }


def _gql_repo_to_info(node: dict) -> dict:
    lang = (node.get("primaryLanguage") or {}).get("name")
    topics_nodes = ((node.get("repositoryTopics") or {}).get("nodes") or [])
    topics = [((t.get("topic") or {}).get("name") or "") for t in topics_nodes]
    topics = [t for t in topics if t][:8]
    return {
        "repo_id": node.get("databaseId"),
        "full_name": node.get("nameWithOwner", ""),
        "stars": node.get("stargazerCount", 0),
        "forks": node.get("forkCount", 0),
        "open_issues": (node.get("issues") or {}).get("totalCount", 0),
        "created_at": node.get("createdAt"),
        "pushed_at": node.get("pushedAt"),
        "is_archived": bool(node.get("isArchived")),
        "is_fork": bool(node.get("isFork")),
        "language": lang,
        "description": (node.get("description") or "")[:240],
        "avatar": (node.get("owner") or {}).get("avatarUrl", ""),
        "topics": topics,
    }


class GitHubClient:
    def __init__(self):
        # GH_TOKEN（用户 PAT）优先，其次 Actions 自带的 GITHUB_TOKEN
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
        self.has_token = bool(token)
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-hot-monitor",
        })
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"

    def get(self, path: str, params: dict | None = None, retries: int = 3,
            headers: dict | None = None):
        """GET 请求：429/5xx/403 指数退避重试，最终失败抛异常。"""
        url = path if path.startswith("http") else API_BASE + path
        delay = 2
        for attempt in range(1, retries + 1):
            try:
                resp = self.session.get(url, params=params, headers=headers, timeout=30)
            except requests.RequestException:
                if attempt == retries:
                    raise
                time.sleep(delay)
                delay *= 2
                continue
            if resp.status_code == 200:
                return resp.json()
            # 配额耗尽：重试无意义，立即熔断
            if resp.status_code == 403 and resp.headers.get("X-RateLimit-Remaining") == "0":
                raise RateLimitError("GitHub API 配额耗尽（未配 token 时仅 60 次/小时）")
            # 限速 / 服务端抖动 → 退避重试；其余状态码直接报错
            if resp.status_code == 403 or resp.status_code == 429 or resp.status_code >= 500:
                if attempt == retries:
                    resp.raise_for_status()
                wait = int(resp.headers.get("Retry-After") or 0) or delay
                time.sleep(min(wait, 60))
                delay *= 2
                continue
            resp.raise_for_status()
        raise RuntimeError(f"GET {url} 重试耗尽")

    def graphql(self, query: str, retries: int = 3) -> dict:
        """POST GraphQL 请求（需要 token）。"""
        if not self.has_token:
            raise RuntimeError("GraphQL API 需要配置 GH_TOKEN / GITHUB_TOKEN")
        delay = 2
        for attempt in range(1, retries + 1):
            try:
                resp = self.session.post(GRAPHQL_URL, json={"query": query}, timeout=35)
            except requests.RequestException:
                if attempt == retries:
                    raise
                time.sleep(delay)
                delay *= 2
                continue
            if resp.status_code == 200:
                body = resp.json()
                # 配额耗尽常见于 errors[0].type == RATE_LIMITED
                for err in body.get("errors") or []:
                    if err.get("type") == "RATE_LIMITED":
                        raise RateLimitError("GitHub GraphQL API 配额耗尽")
                return body
            if resp.status_code == 403 and resp.headers.get("X-RateLimit-Remaining") == "0":
                raise RateLimitError("GitHub API 配额耗尽")
            if resp.status_code in (403, 429) or resp.status_code >= 500:
                if attempt == retries:
                    resp.raise_for_status()
                wait = int(resp.headers.get("Retry-After") or 0) or delay
                time.sleep(min(wait, 60))
                delay *= 2
                continue
            resp.raise_for_status()
        raise RuntimeError("GraphQL 重试耗尽")

    def _fetch_batch_graphql(self, batch: list[str]) -> tuple[dict, list[str]]:
        """单次 GraphQL 查询最多 35 个仓库，返回 (命中映射, 未命中列表)。"""
        parts = []
        valid_pairs = []
        for idx, full_name in enumerate(batch):
            if "/" not in full_name:
                continue
            owner, name = full_name.split("/", 1)
            alias = f"r{idx}"
            valid_pairs.append((alias, full_name))
            parts.append(
                f"{alias}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{"
                " databaseId nameWithOwner stargazerCount forkCount"
                " issues(states: OPEN) { totalCount }"
                " createdAt pushedAt isArchived isFork description"
                " primaryLanguage { name }"
                " owner { avatarUrl }"
                " repositoryTopics(first: 8) { nodes { topic { name } } }"
                " }"
            )
        if not parts:
            return {}, list(batch)
        query = "query { " + " ".join(parts) + " }"
        body = self.graphql(query)
        data = body.get("data") or {}
        found = {}
        missing = []
        for alias, full_name in valid_pairs:
            node = data.get(alias)
            if node:
                found[full_name] = _gql_repo_to_info(node)
            else:
                missing.append(full_name)
        return found, missing

    def _fetch_rest(self, full_names: list[str], workers: int = 8) -> dict:
        result: dict = {}
        stop = threading.Event()

        def one(name: str):
            if stop.is_set():
                raise RateLimitError("已熔断")
            data = self.get(f"/repos/{name}")
            return name, _rest_repo_to_info(data)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(one, n): n for n in full_names}
            for fut in futures:
                try:
                    name, info = fut.result()
                    result[name] = info
                except RateLimitError:
                    stop.set()
                    result[futures[fut]] = None
                except Exception:
                    result[futures[fut]] = None
        return result

    def fetch_stars(self, full_names: list[str], workers: int = 8,
                    known_info: dict | None = None) -> dict:
        """批量拉取仓库最新 star 与完整元数据。

        - known_info: 本次运行已通过 Search API 刚拉到最新元数据的仓库映射，直接复用省配额。
        - 有 token 时优先走 GraphQL（每批 35 个），未命中（如改名重定向）或异常再回退 REST。
        - 返回 {requested_name: info_dict | None}。
        """
        result: dict = {}
        known = known_info or {}
        to_fetch = []
        for n in full_names:
            if n in known and known[n]:
                result[n] = known[n]
            else:
                to_fetch.append(n)

        if not to_fetch:
            return result

        fallback_rest: list[str] = []
        if self.has_token:
            batch_size = 35
            for i in range(0, len(to_fetch), batch_size):
                batch = to_fetch[i:i + batch_size]
                try:
                    found, missing = self._fetch_batch_graphql(batch)
                    result.update(found)
                    fallback_rest.extend(missing)
                except RateLimitError:
                    for n in to_fetch[i:]:
                        result.setdefault(n, None)
                    return result
                except Exception:
                    fallback_rest.extend(batch)
        else:
            fallback_rest = to_fetch

        if fallback_rest:
            # 对 GraphQL 未命中项（如仓库改名，REST 会 301 跟随到新名）或无 token 场景走 REST
            rest_res = self._fetch_rest(fallback_rest, workers=workers)
            result.update(rest_res)
        return result

    def estimate_7d_stars_via_stargazers(
        self,
        full_name: str,
        total_stars: int,
        days: int = 7,
        max_calls: int = 10,
        now: datetime | None = None,
    ) -> dict | None:
        """通过 Stargazers 时间戳（逆向指数探针 + 二分查找）精准反推近 N 天 star 增量。

        仅在已配置 token 且 total_stars <= 40000（REST 400 页上限）时工作。
        返回:
            {
                "delta_7d": int,
                "delta_24h": int | None,
                "burst_hours": float | None,      # 近 7 天 star 的实际覆盖小时数（越小越像瞬间刷星）
                "burst_suspicious": bool,
                "calls": int,
            }
        或 None（无法估算 / 无 token / 限流）。
        """
        if not self.has_token or total_stars <= 0 or total_stars > 40000:
            return None

        now = now or datetime.now(timezone.utc)
        cutoff_7d = now - timedelta(days=days)
        cutoff_24h = now - timedelta(hours=24)
        per_page = 100
        last_page = min(400, (total_stars + per_page - 1) // per_page)
        star_headers = {"Accept": "application/vnd.github.star+json"}

        cache: dict[int, list[datetime]] = {}
        calls = 0

        def get_page(p: int) -> list[datetime] | None:
            nonlocal calls
            if p in cache:
                return cache[p]
            if calls >= max_calls or p < 1 or p > 400:
                return None
            calls += 1
            data = self.get(
                f"/repos/{full_name}/stargazers",
                params={"per_page": per_page, "page": p},
                retries=2,
                headers=star_headers,
            )
            if not isinstance(data, list):
                return None
            ts_list = [t for item in data if (t := _parse_iso(item.get("starred_at"))) is not None]
            cache[p] = ts_list
            return ts_list

        try:
            # 1) 取最后一页（处理可能因取消 star 导致 last_page 变空的情况，最多回退 1 页）
            last_ts = get_page(last_page)
            if not last_ts and last_page > 1:
                last_page -= 1
                last_ts = get_page(last_page)
            if not last_ts:
                return None

            total_observed = (last_page - 1) * per_page + len(last_ts)
            newest_ts = last_ts[-1]

            # 最后一条 star 都早于 7 天前 → 7 天增量为 0
            if newest_ts < cutoff_7d:
                return {
                    "delta_7d": 0,
                    "delta_24h": 0,
                    "burst_hours": None,
                    "burst_suspicious": False,
                    "calls": calls,
                }

            # 统计 24h 增量（如果最后一页就能覆盖 24h 边界则顺手精确给出）
            delta_24h = None
            if last_ts[0] < cutoff_24h:
                delta_24h = sum(1 for t in last_ts if t >= cutoff_24h)
            elif last_page == 1:
                delta_24h = sum(1 for t in last_ts if t >= cutoff_24h)

            # 2) 最后一页本身就跨越 7 天边界，或总共只有 1 页 → 直接精确计算
            if last_page == 1 or last_ts[0] < cutoff_7d:
                before = sum(1 for t in last_ts if t < cutoff_7d)
                in_window = [t for t in last_ts if t >= cutoff_7d]
                delta_7d = len(in_window)
                earliest_in_7d = in_window[0] if in_window else newest_ts
            else:
                # 3) 逆向指数跨步探针：找第一个 ts[0] < cutoff_7d 的页 lo
                hi = last_page  # 已知整页 >= cutoff_7d
                lo = 1
                step = 1
                boundary_page = None
                while hi > 1 and calls < max_calls:
                    probe = max(1, hi - step)
                    pts = get_page(probe)
                    if not pts:
                        break
                    if pts[0] >= cutoff_7d:
                        hi = probe
                        if probe == 1:
                            break
                        step *= 2
                    elif pts[-1] < cutoff_7d:
                        lo = probe
                        break
                    else:
                        boundary_page = probe
                        break

                # 4) 二分查找 [lo, hi]
                if boundary_page is None and hi > 1:
                    while lo + 1 < hi and calls < max_calls:
                        mid = (lo + hi) // 2
                        mts = get_page(mid)
                        if not mts:
                            break
                        if mts[0] >= cutoff_7d:
                            hi = mid
                        elif mts[-1] < cutoff_7d:
                            lo = mid
                        else:
                            boundary_page = mid
                            break

                # 5) 计算精确边界索引与 7 天最早 star 时间
                if boundary_page is not None:
                    bts = cache[boundary_page]
                    before = sum(1 for t in bts if t < cutoff_7d)
                    idx_7d = (boundary_page - 1) * per_page + before
                    in_page = [t for t in bts if t >= cutoff_7d]
                    earliest_in_7d = in_page[0] if in_page else newest_ts
                elif hi == 1 and 1 in cache and cache[1] and cache[1][0] >= cutoff_7d:
                    idx_7d = 0
                    earliest_in_7d = cache[1][0]
                else:
                    # lo 整页 < cutoff_7d，hi 整页 >= cutoff_7d
                    idx_7d = (hi - 1) * per_page
                    earliest_in_7d = cache[hi][0] if hi in cache and cache[hi] else newest_ts

                delta_7d = max(0, total_observed - idx_7d)

            burst_hours = round(max(0.0, (newest_ts - earliest_in_7d).total_seconds() / 3600), 2)
            # 若 7 天新增 >= 250 星但全挤在不到 1.5 小时内，且最新一条已静默超过 12 小时 → 典型一次性刷星脉冲
            hours_since_last = (now - newest_ts).total_seconds() / 3600
            burst_suspicious = (
                delta_7d >= 250
                and burst_hours < 1.5
                and hours_since_last >= 12
            )
            return {
                "delta_7d": delta_7d,
                "delta_24h": delta_24h,
                "burst_hours": burst_hours,
                "burst_suspicious": burst_suspicious,
                "calls": calls,
            }
        except RateLimitError:
            raise
        except Exception:
            return None
