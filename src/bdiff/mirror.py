"""镜像 md 读写：frontmatter 程序写入（LLM不可触碰），正文 = 业务故事（总述 + 主题小节）。

故事型投影：变更文件整篇重写（LLM 一次讲完），未变更文件一个字节不碰——
镜像 git diff 依然只出现在真正变更的文件上。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .langs import code_extensions

FRONTMATTER_KEYS = ("code", "code_hash", "commit", "generator")


@dataclass
class MirrorDoc:
    code_path: str
    code_hash: str = ""
    commit: str = ""
    generator: str = "bdiff/0.4"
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

    def write_story(self, code_rel: str, overview: str, sections: dict[str, str]) -> None:
        """整篇故事落盘：总述 + 全部小节整体替换（保留 frontmatter）。"""
        doc = self.read(code_rel) or MirrorDoc(code_path=code_rel)
        doc.code_path = code_rel
        doc.overview = overview.strip("\n")
        doc.sections = {k: v.strip("\n") for k, v in sections.items()}
        doc.section_order = list(sections.keys())
        p = self.path_for(code_rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(doc.render(), encoding="utf-8")

    def delete(self, code_rel: str) -> bool:
        p = self.path_for(code_rel)
        if p.exists():
            p.unlink()
            return True
        return False

    def write_commit_story(self, story: dict, when: str, change_list: list[str]) -> Path:
        """提交总览落盘：`_commits/时间戳.md`（`_`开头字典序排最前，bdiff diff 先读总览）。

        总览不是文件影子（无 code_hash 锚定），不走 Manifest；轻 frontmatter 仅记来源信息。
        """
        out = [
            "---",
            "kind: commit-story",
            f"when: {when}",
            f"files: {len(change_list)}",
            'generator: "bdiff/0.4"',
            "---",
            "",
            f"# 提交总览 {when}",
            "",
            story["overview"].strip("\n"),
            "",
        ]
        for name, body in story["sections"].items():
            out.append(f"## {name}")
            out.append("")
            out.append(body.strip("\n"))
            out.append("")
        d = self.root / "_commits"
        d.mkdir(parents=True, exist_ok=True)
        base = when.replace(" ", "-").replace(":", "")
        p = d / f"{base}.md"
        n = 1
        while p.exists():  # 同秒重跑：加序号后缀，不覆盖已有总览
            n += 1
            p = d / f"{base}-{n}.md"
        p.write_text("\n".join(out), encoding="utf-8")
        return p
