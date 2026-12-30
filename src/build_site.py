"""组装 GitHub Pages 站点 public/：site/ 静态文件 + 加密后的每日快照与日报。

所有数据内容（index.json / snapshots / reports）经访问密码（环境变量
SITE_PASSWORD）派生密钥 AES-GCM 加密后落盘到 data/enc/，站点前端输入
密码解锁后才能解密渲染；密码本身不进仓库（Actions 里走 Secrets）。
"""

import json
import os
import shutil
from datetime import datetime, timezone

from src import config, gate_crypto, tracker

ROOT = config.ROOT


def build() -> None:
    password = (os.environ.get("SITE_PASSWORD") or "").strip()
    if not password:
        raise SystemExit(
            "[site] 缺少站点访问密码：请设置环境变量 SITE_PASSWORD 后再组装"
            "（GitHub Actions 里对应仓库 Secrets 的 SITE_PASSWORD）"
        )

    pub = ROOT / "public"
    if pub.exists():
        shutil.rmtree(pub)
    enc = pub / "data" / "enc"
    (enc / "snapshots").mkdir(parents=True)

    for f in (ROOT / "site").iterdir():
        if f.is_file():
            shutil.copy2(f, pub / f.name)

    salt, key = gate_crypto.new_gate(password)

    def enc_write(rel: str, data: bytes) -> None:
        path = enc / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = gate_crypto.encrypt_bytes(key, data)
        path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")

    snaps = sorted((ROOT / "data" / "snapshots").glob("*.json"))
    for f in snaps:
        enc_write(f"snapshots/{f.name}", f.read_bytes())
    reports = sorted((ROOT / "reports").glob("*.md"))
    for f in reports:
        enc_write(f"reports/{f.stem}.json", f.read_bytes())

    state = tracker.load(ROOT / "data")
    index = {
        "dates": [f.stem for f in snaps],
        "latest": snaps[-1].stem if snaps else None,
        "tracked": sorted(state.get("repos", {})),
        "site_url": config.DEFAULTS["site_url"],
        "repo_url": config.DEFAULTS["repo_url"],
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    index_bytes = json.dumps(index, ensure_ascii=False, indent=2).encode("utf-8")
    enc_write("index.json", index_bytes)
    # 仓库内也留一份明文（工作数据源，不随站点发布）
    (ROOT / "data" / "index.json").write_text(index_bytes.decode("utf-8"), encoding="utf-8")

    (enc / "meta.json").write_text(
        json.dumps(gate_crypto.build_meta(salt, key), separators=(",", ":")), encoding="utf-8"
    )
    print(
        f"[site] public/ 组装完成：{len(snaps)} 份快照 · {len(reports)} 份日报"
        f" · 数据已加密（需访问密码解锁）"
    )


if __name__ == "__main__":
    build()
