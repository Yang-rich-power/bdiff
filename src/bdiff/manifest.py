"""manifest.json：镜像仓库根的机器事实账本。md路径 → 代码文件锚定信息 + 小节状态。

机器事实：code_hash 不匹配=过期；代码文件没了=孤儿；代码有而md没覆盖=缺口。不靠感觉。
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

from .langs import code_extensions

MANIFEST_NAME = "manifest.json"


def sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


@dataclass
class SectionState:
    status: str = "ok"  # ok | stale
    updated_at: str = ""


@dataclass
class Entry:
    code: str  # 仓库相对路径
    code_hash: str = ""
    commit: str = ""
    updated_at: str = ""
    level: str = "core"  # core=全符号投影 brief=一句话档（diff触碰后升级core）
    sections: dict[str, SectionState] = field(default_factory=dict)


class Manifest:
    def __init__(self, mirror: Path):
        self.mirror = mirror
        self.path = mirror / MANIFEST_NAME
        self.entries: dict[str, Entry] = {}  # key: md 相对路径（POSIX）
        self.project: dict | None = None  # 项目分级标记（None=尚未分级）

    # ---- IO ----
    @classmethod
    def load(cls, mirror: Path) -> "Manifest":
        m = cls(mirror)
        if m.path.exists():
            raw = json.loads(m.path.read_text(encoding="utf-8"))
            m.project = raw.get("project")  # 旧manifest无此键 → None，向后兼容
            for md_rel, d in raw.get("entries", {}).items():
                secs = {k: SectionState(**v) for k, v in (d.get("sections") or {}).items()}
                m.entries[md_rel] = Entry(
                    code=d["code"], code_hash=d.get("code_hash", ""),
                    commit=d.get("commit", ""), updated_at=d.get("updated_at", ""),
                    level=d.get("level", "core"),
                    sections=secs,
                )
        return m

    def save(self) -> None:
        self.mirror.mkdir(parents=True, exist_ok=True)
        data = {
            "generator": "bdiff/0.1",
            "entries": {k: asdict(v) for k, v in sorted(self.entries.items())},
        }
        if self.project:
            data["project"] = self.project
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- 锚定 ----
    def md_path_for(self, code_rel: str) -> str:
        if code_rel.endswith(".md"):
            return code_rel  # 代码本身就是md：镜像同路径即其说明
        suffix = Path(code_rel).suffix.lower()
        if suffix and suffix in code_extensions():  # 代码扩展名从语言注册表派生
            return code_rel[: -len(suffix)] + ".md"
        return code_rel + ".md"

    def code_path_for(self, md_rel: str) -> str:
        return md_rel[:-3] if md_rel.endswith(".md") else md_rel

    def get(self, md_rel: str) -> Entry | None:
        return self.entries.get(md_rel)

    def set_entry(self, code_rel: str, code_hash: str, commit: str, sections: list[str], level: str = "core") -> Entry:
        md_rel = self.md_path_for(code_rel)
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        e = self.entries.get(md_rel) or Entry(code=code_rel)
        e.code_hash = code_hash
        e.commit = commit
        e.updated_at = now
        e.level = level
        e.sections = {s: SectionState(status="ok", updated_at=now) for s in sections}
        self.entries[md_rel] = e
        return e

    def remove(self, md_rel: str) -> None:
        self.entries.pop(md_rel, None)

    # ---- 健康度（机器事实，不靠感觉） ----
    def health(self, code_repo: Path, code_files: dict[str, str]) -> dict:
        """code_files: 仓库相对路径 → 当前内容hash。返回三数字 + 明细。"""
        covered, stale, orphan, missing, fresh = [], [], [], [], []
        code_to_md = {e.code: md for md, e in self.entries.items()}

        for md_rel, e in self.entries.items():
            cur = code_files.get(e.code)
            if cur is None:
                orphan.append(e.code)
            elif cur != e.code_hash:
                stale.append(e.code)
            else:
                fresh.append(e.code)

        for code_rel, _h in code_files.items():
            if code_rel not in code_to_md:
                missing.append(code_rel)

        total_code = len(code_files)
        return {
            "coverage": len(fresh) / total_code if total_code else 0.0,
            "freshness": len(fresh) / len(self.entries) if self.entries else 0.0,
            "orphans": len(orphan),
            "missing": sorted(missing),
            "stale": sorted(stale),
            "orphan_files": sorted(orphan),
        }
