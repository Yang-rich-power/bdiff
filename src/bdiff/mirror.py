"""镜像 md 读写：frontmatter 程序写入（LLM不可触碰），小节按 `## 符号名` 锚定。

sync 只重写受影响小节，禁止整文件重写——保证镜像 git diff 干净对应代码 diff。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .langs import code_extensions

FRONTMATTER_KEYS = ("code", "code_hash", "commit", "generator")


@dataclass
class MirrorDoc:
    code_path: str
    code_hash: str = ""
    commit: str = ""
    generator: str = "bdiff/0.1"
    overview: str = ""  # 文件总述（# 标题下、第一个 ## 之前）
    sections: dict[str, str] = field(default_factory=dict)  # 符号名 → 正文
    section_order: list[str] = field(default_factory=list)

    @classmethod
    def parse(cls, text: str) -> "MirrorDoc":
        doc = cls(code_path="")
        lines = text.splitlines()
        i = 0
        if lines and lines[0].strip() == "---":
            i = 1
            while i < len(lines) and lines[i].strip() != "---":
                line = lines[i]
                key, _, val = line.partition(":")
                key = key.strip()
                val = val.strip()
                if key in FRONTMATTER_KEYS:
                    if key == "code":
                        doc.code_path = val
                    elif key == "code_hash":
                        doc.code_hash = val
                    elif key == "commit":
                        doc.commit = val
                    elif key == "generator":
                        doc.generator = val
                i += 1
            i += 1  # 跳过结尾 ---
        # # 标题
        while i < len(lines) and not lines[i].startswith("# "):
            i += 1
        i += 1 if i < len(lines) and lines[i].startswith("# ") else 0
        # 总述 = 到第一个 ## 之前
        buf: list[str] = []
        while i < len(lines) and not lines[i].startswith("## "):
            buf.append(lines[i])
            i += 1
        doc.overview = "\n".join(buf).strip("\n")
        # 小节
        cur_name: str | None = None
        cur_buf: list[str] = []
        while i < len(lines):
            line = lines[i]
            if line.startswith("## "):
                if cur_name is not None:
                    doc.sections[cur_name] = "\n".join(cur_buf).strip("\n")
                cur_name = line[3:].strip()
                doc.section_order.append(cur_name)
                cur_buf = []
            elif cur_name is not None:
                cur_buf.append(line)
            i += 1
        if cur_name is not None:
            doc.sections[cur_name] = "\n".join(cur_buf).strip("\n")
        return doc

    def render(self) -> str:
        out = ["---"]
        out.append(f"code: {self.code_path}")
        out.append(f"code_hash: {self.code_hash}")
        out.append(f"commit: {self.commit}")
        out.append(f"generator: {self.generator}")
        out.append("---")
        out.append("")
        title = Path(self.code_path).name
        out.append(f"# {title}")
        out.append("")
        if self.overview:
            out.append(self.overview)
            out.append("")
        for name in self.section_order:
            out.append(f"## {name}")
            out.append("")
            out.append(self.sections.get(name, ""))
            out.append("")
        return "\n".join(out).rstrip("\n") + "\n"


_SECT_HEAD = re.compile(r"^## (.+)$")


def rewrite_sections(text: str, updates: dict[str, str]) -> tuple[str, list[str]]:
    """原位替换已有小节正文；新符号追加。返回(新文本, 实际写入的小节名)。

    这是"只重写受影响小节"的机械保证：未提到的小节一字节不动。
    """
    doc = MirrorDoc.parse(text)
    applied: list[str] = []
    for name, body in updates.items():
        if name in doc.sections:
            doc.sections[name] = body.strip("\n")
            applied.append(name)
        else:
            doc.sections[name] = body.strip("\n")
            doc.section_order.append(name)
            applied.append(name)
    return doc.render(), applied


class Mirror:
    """镜像仓库目录的文件操作。"""

    def __init__(self, mirror_root: Path):
        self.root = mirror_root

    def path_for(self, code_rel: str) -> Path:
        if code_rel.endswith(".md"):
            return self.root / code_rel
        suffix = Path(code_rel).suffix.lower()
        if suffix and suffix in code_extensions():  # 代码扩展名从语言注册表派生
            return self.root / (code_rel[: -len(suffix)] + ".md")
        return self.root / (code_rel + ".md")

    def read(self, code_rel: str) -> MirrorDoc | None:
        p = self.path_for(code_rel)
        if not p.exists():
            return None
        return MirrorDoc.parse(p.read_text(encoding="utf-8"))

    def write_sections(self, code_rel: str, updates: dict[str, str]) -> list[str]:
        """只重写 updates 里的小节，其余原样保留。返回实际写入的小节名。"""
        p = self.path_for(code_rel)
        if p.exists():
            text = p.read_text(encoding="utf-8")
        else:
            doc = MirrorDoc(code_path=code_rel)
            doc.overview = "（文件总述待补：尚未运行针对此文件的同步）"
            text = doc.render()
        new_text, applied = rewrite_sections(text, updates)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(new_text, encoding="utf-8")
        return applied

    def write_overview(self, code_rel: str, overview: str) -> None:
        p = self.path_for(code_rel)
        doc = self.read(code_rel) or MirrorDoc(code_path=code_rel)
        doc.overview = overview.strip("\n")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(doc.render(), encoding="utf-8")

    def write_brief(self, code_rel: str, overview: str) -> None:
        """一句话档：只有总述、无符号小节。分级投影的边缘文件形态。"""
        doc = MirrorDoc(code_path=code_rel)
        doc.overview = overview.strip("\n")
        p = self.path_for(code_rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(doc.render(), encoding="utf-8")

    def write_root_doc(self, name: str, text: str) -> None:
        """镜像根的说明文档（如 PROJECT.md），程序生成，LLM不可触碰。"""
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def delete(self, code_rel: str) -> bool:
        p = self.path_for(code_rel)
        if p.exists():
            p.unlink()
            return True
        return False
