"""语言适配器：从源码提取符号及行区间，定位 diff hunk 触及的符号。

Python 用缩进规则；Java 系用括号深度线性扫描（字符串字面量/注释容忍）。
未知语言降级为仅文件级总述（诚实标注，不装懂）。
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from .gitrepo import FileDiff, Hunk


@dataclass(frozen=True)
class Symbol:
    name: str
    kind: str  # class | interface | enum | function | method
    start: int  # 1-based
    end: int


class LanguageAdapter(ABC):
    name: str = ""
    extensions: tuple[str, ...] = ()

    @abstractmethod
    def symbols(self, source: str) -> list[Symbol]: ...

    def touched(self, source: str, hunks: list[Hunk]) -> list[Symbol]:
        """diff 新行落在哪个符号体内就触及哪个符号；纯删除行用旧区间判断。"""
        syms = self.symbols(source)
        out: list[Symbol] = []
        for s in syms:
            for h in hunks:
                hit = False
                if h.new_count > 0:
                    lo, hi = h.new_start, h.new_start + h.new_count - 1
                    hit = s.start <= hi and lo <= s.end
                elif h.old_count > 0:
                    lo, hi = h.old_start, h.old_start + h.old_count - 1
                    hit = s.start <= hi and lo <= s.end
                elif h.old_count == 0 and h.new_count == 0:
                    hit = s.start <= h.old_start <= s.end or s.start <= h.new_start <= s.end
                if hit:
                    out.append(s)
                    break
        return out


class FallbackAdapter(LanguageAdapter):
    name = "fallback"
    extensions = ()

    def symbols(self, source: str) -> list[Symbol]:
        return []


class PythonAdapter(LanguageAdapter):
    """缩进规则：def/class 结束于下一个缩进不大于其起始缩进的非空行之前。"""

    name = "python"
    extensions = (".py",)

    _decl = re.compile(r"^(\s*)(?:async\s+def|def|class)\s+(\w+)")

    def symbols(self, source: str) -> list[Symbol]:
        lines = source.splitlines()
        out: list[Symbol] = []
        stack: list[tuple[Symbol, int]] = []  # (符号, 起始缩进)

        def close(end_line: int, min_indent: int) -> None:
            while stack and stack[-1][1] >= min_indent:
                sym, _ = stack.pop()
                out.append(Symbol(sym.name, sym.kind, sym.start, end_line))

        for i, line in enumerate(lines, 1):
            if not line.strip() or line.lstrip()[0] in "#\"'":
                continue
            m = self._decl.match(line)
            if m:
                indent = len(m.group(1))
                close(i - 1, indent)
                kw = "class" if line.lstrip().startswith("class") else "def"
                cls_indent = next((s[1] for s in reversed(stack) if s[0].kind == "class"), None)
                kind = (
                    "class" if kw == "class"
                    else "method" if cls_indent is not None and indent > cls_indent
                    else "function"
                )
                stack.append((Symbol(m.group(2), kind, i, i), indent))
                continue
            if stack:
                indent = len(line) - len(line.lstrip())
                if indent <= stack[-1][1]:
                    close(i - 1, indent)
        close(len(lines), 0)
        return out


class JavaAdapter(LanguageAdapter):
    """括号深度线性扫描。声明在其所属体的第一层深度被识别，深度回落即闭合。"""

    name = "java"
    extensions = (".java", ".kt", ".cs", ".ts", ".js", ".jsx", ".tsx", ".go", ".c", ".h", ".cpp")

    _cls = re.compile(
        r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*"
        r"(?:public|protected|private|final|abstract|static|sealed|non-sealed|\s)*"
        r"\b(class|interface|enum|record)\s+(\w+)",
    )
    _method = re.compile(
        r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*"
        r"(?:public|protected|private|static|final|synchronized|native|default|abstract|<[^>]+>|\s)+"
        r"(?:[\w\[\]<>,\.\?\s]+\s+)?([\w]+)\s*\([^;]*",
    )
    _ctrl = re.compile(r"^\s*(if|for|while|switch|catch|else|do|try|new|return|throw)\b")

    def symbols(self, source: str) -> list[Symbol]:
        lines = source.splitlines()
        out: list[Symbol] = []
        stack: list[tuple[Symbol, int]] = []  # (符号, 声明行的深度)
        depth = 0
        in_block = False
        for i, line in enumerate(lines, 1):
            s = self._clean(line)
            if in_block:
                if "*/" in s:
                    s = s[s.index("*/") + 2:]
                    in_block = False
                else:
                    continue
            if "/*" in s and "*/" not in s:
                s = s[: s.index("/*")]
                in_block = True
            s = s.strip()
            if not s:
                continue

            body_depth = stack[-1][1] + 1 if stack else 0
            if depth == body_depth:
                decl = self._match_decl(s)
                if decl is not None:
                    is_ctor = (
                        decl.kind == "method"
                        and stack
                        and stack[-1][0].kind in ("class", "interface", "enum", "record")
                        and decl.name == stack[-1][0].name
                    )
                    if is_ctor:
                        pass  # 构造器并入类小节，避免同名撞section
                    elif "{" in s:
                        stack.append((Symbol(decl.name, decl.kind, i, i), depth))
                    elif decl.kind in ("function", "method") and s.endswith(";"):
                        out.append(Symbol(decl.name, decl.kind, i, i))  # 抽象方法，无体

            depth += s.count("{") - s.count("}")
            while stack and depth <= stack[-1][1]:
                sym, _d = stack.pop()
                out.append(Symbol(sym.name, sym.kind, sym.start, i))

        while stack:
            sym, _d = stack.pop()
            out.append(Symbol(sym.name, sym.kind, sym.start, len(lines)))
        return out

    def _match_decl(self, s: str) -> Symbol | None:
        mc = self._cls.match(s)
        if mc:
            return Symbol(mc.group(2), mc.group(1), 0, 0)
        if self._ctrl.match(s):
            return None
        mm = self._method.match(s)
        if mm and "(" in s:
            name = mm.group(1)
            if name in ("if", "for", "while", "switch", "catch", "return", "new", "throw"):
                return None
            return Symbol(name, "method", 0, 0)
        return None

    _str = re.compile(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'')

    def _clean(self, line: str) -> str:
        line = self._str.sub('""', line)
        idx = line.find("//")
        if idx >= 0:
            line = line[:idx]
        return line


_ADAPTERS: list[LanguageAdapter] = [PythonAdapter(), JavaAdapter()]
_FALLBACK: LanguageAdapter = FallbackAdapter()


def adapter_for(path: str) -> LanguageAdapter:
    suffix = Path(path).suffix.lower()
    for a in _ADAPTERS:
        if suffix in a.extensions:
            return a
    return _FALLBACK


def code_extensions() -> tuple[str, ...]:
    """全部已注册适配器的扩展名并集——"什么是代码文件"的唯一事实源。

    镜像命名、manifest键规则、引用搜索路径都从这里派生；新增语言适配器后自动生效。
    """
    return tuple(sorted({e for a in _ADAPTERS for e in a.extensions}))


def is_code_file(path: str) -> bool:
    return adapter_for(path) is not _FALLBACK


def touched_symbols(path: str, new_source: str, fd: FileDiff) -> list[Symbol]:
    return adapter_for(path).touched(new_source, fd.hunks)


def precise_touched(symbols: list[Symbol], hunks: list[Hunk]) -> list[Symbol]:
    """每个 hunk 取最小包含符号：方法内的改动不连带类小节；类体裸露行（字段）才触类。"""
    if not symbols:
        return []
    out: list[Symbol] = []
    seen: set[int] = set()
    for h in hunks:
        lines = list(h.new_lines) if h.new_count > 0 else list(h.old_lines)
        if not lines:
            continue
        for ln in lines:
            containing = [s for s in symbols if s.start <= ln <= s.end]
            if not containing:
                continue
            smallest = min(containing, key=lambda s: s.end - s.start)
            if id(smallest) not in seen:
                seen.add(id(smallest))
                out.append(smallest)
    return sorted(out, key=lambda s: s.start)
