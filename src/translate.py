"""仓库描述中文翻译：调用 B 站 Index-Translate 免费公共 API（OpenAI 兼容 /v1/chat/completions）。

- 结果按原文 md5 落盘缓存到 data/translations.json（workflow 会 git add data，跨天复用）。
- 已是中文 / 空文本直接跳过；失败、超时自动回退英文，不阻塞主流程。
- 并发受 translate.concurrency 控制，单次运行新翻条数上限 translate.max_per_run。
"""

import hashlib
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor

import requests

from src import config

API_BASE = "https://index-translate.bilibili.com/v1"
MODEL = "Index-Translate-35B-A3B"
CACHE_PATH = config.ROOT / "data" / "translations.json"
CACHE_MAX_ENTRIES = 5000  # 缓存上限，超过后按插入顺序淘汰最旧条目

# 含 CJK 字符（含中文标点）即视为无需翻译
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff01-\uff5e]")

_cache_lock = threading.Lock()


def _hash_text(text: str) -> str:
    return hashlib.md5(text.strip().encode("utf-8")).hexdigest()


def _load_cache() -> dict:
    if CACHE_PATH.exists():
        try:
            with open(CACHE_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_cache(cache: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=0)


def _needs_translation(text: str) -> bool:
    text = (text or "").strip()
    if not text:
        return False
    # 中文字符占比过半即视为中文
    cjk = len(_CJK_RE.findall(text))
    return cjk * 2 < len(text)


def _translate_one(text: str, timeout: int) -> str | None:
    prompt = (
        "请将以下文本翻译为中文，直接输出翻译结果，不要进行任何解释。\n\n"
        + text.strip()
    )
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.3,
        "max_tokens": 512,
        "stream": False,
        # 关闭思维链，防止 CoT 内容替代译文
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        resp = requests.post(
            f"{API_BASE}/chat/completions",
            json=payload,
            timeout=timeout,
            headers={"Content-Type": "application/json", "User-Agent": "Index-Translate-Client/1.0"},
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        # 兜底剥离 <think> 思维块
        if "<think>" in content:
            content = content.split("</think>", 1)[-1]
        zh = content.strip()
        return zh or None
    except Exception:
        return None


def translate_texts(texts: list[str], t_cfg: dict | None = None) -> dict[str, str]:
    """批量翻译去重后的文本列表，返回 {原文: 译文}（仅包含成功条目）。

    - 缓存命中的直接复用；缓存未命中的按上限 max_per_run 排队翻译。
    - 超出本次上限的文本跳过（下次运行会优先补上）。
    """
    cfg = t_cfg if t_cfg is not None else config.load().get("translate", {})
    if not cfg.get("enabled", True):
        return {}

    todo: list[str] = []  # 需要新翻的原文（去重、保序）
    for t in texts:
        t = (t or "").strip()
        if t and _needs_translation(t) and t not in todo:
            todo.append(t)

    if not todo:
        return {}

    with _cache_lock:
        cache = _load_cache()
        pending = [t for t in todo if _hash_text(t) not in cache]
        budget = int(cfg.get("max_per_run", 300))
        to_call = pending[:budget]
        result: dict[str, str] = {}
        for t in todo:
            h = _hash_text(t)
            if h in cache:
                result[t] = cache[h]
        if to_call:
            print(f"[translate] 缓存命中 {len(todo) - len(pending)} 条 · 新翻 {len(to_call)} 条（超限顺延 {max(0, len(pending) - len(to_call))} 条）")

            def one(t: str):
                zh = _translate_one(t, int(cfg.get("timeout", 60)))
                return t, zh

            ok = 0
            with ThreadPoolExecutor(max_workers=int(cfg.get("concurrency", 6))) as pool:
                for t, zh in pool.map(one, to_call):
                    if zh:
                        result[t] = zh
                        cache[_hash_text(t)] = zh
                        ok += 1
            # 淘汰最旧条目，防缓存无限膨胀
            if len(cache) > CACHE_MAX_ENTRIES:
                cache = dict(list(cache.items())[-CACHE_MAX_ENTRIES:])
            _save_cache(cache)
            print(f"[translate] 新翻成功 {ok}/{len(to_call)} 条")
        return result


def apply_translations(items: list[dict], zh_map: dict[str, str]) -> int:
    """就地给 item 注入 description_zh（命中翻译映射时），返回注入条数。"""
    n = 0
    for it in items:
        desc = (it.get("description") or "").strip()
        if desc and desc in zh_map and not it.get("description_zh"):
            it["description_zh"] = zh_map[desc]
            n += 1
    return n
