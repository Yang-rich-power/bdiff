"""bdiff sync：增量投影主流程。

变更定位 → 现取上下文 → LLM按小节生成 → 保真闸门（失败带原因重写，有上限）→
只重写受影响小节落盘 → manifest锚定 → 镜像仓库自动commit。
"""
from __future__ import annotations

import difflib
import time
from pathlib import Path

from ..config import Config, load_config
from ..context import ContextCollector
from ..gitrepo import FileDiff, GitError, commit, diff_worktree, head_commit, run_git
from ..langs import Symbol, adapter_for, is_code_file, precise_touched
from ..llm import LLMClient, LLMError
from ..manifest import Manifest, sha256_text
from ..mirror import Mirror
from ..prompts import (
    PROJECT_MAP_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    build_overview_prompt,
    build_project_map_prompt,
    build_rewrite_prompt,
    build_section_prompt,
)
from ..validators import GateResult, validate_coverage, validate_section
from ..workspace import find_repo, require_mirror

MAX_REWRITES = 2  # 闸门失败重写上限


def cmd_sync(
    paths: list[str] | None = None,
    all_files: bool = False,
    dry_run: bool = False,
    quiet: bool = False,
    client: LLMClient | None = None,  # 测试注入点
    repo: Path | None = None,
) -> int:
    repo = repo or find_repo()
    mirror_dir = require_mirror(repo)
    cfg = load_config()
    if client is None:
        if not cfg.llm_ready:
            print("错误: 未配置LLM API key。设置 BDIFF_API_KEY 或 ~/.bdiff/config.toml 的 llm.api_key")
            return 2
        client = LLMClient(cfg.api_base, cfg.api_key or "", cfg.model, cfg.timeout, cfg.max_retries)

    manifest = Manifest.load(mirror_dir)
    mirror = Mirror(mirror_dir)
    head = head_commit(repo) or "none"
    collector = ContextCollector(repo)

    # ---- 变更定位 ----
    diffs: dict[str, FileDiff] = {fd.path: fd for fd in diff_worktree(repo, paths)}
    targets: set[str] = set(diffs)
    code_files: dict[str, str] = {}
    did_classify = False
    if all_files:
        code_files = _code_file_hashes(repo, paths)
        if dry_run and _need_classify(mirror_dir, manifest) and not quiet:
            print("[dry-run] 首次全量将先做项目分级（PROJECT.md + 一句话档），核心文件才全符号投影。")
        # ---- 项目分级：首投先分级，边缘文件只留一句话；分级失败降级全投影 ----
        if not dry_run and _need_classify(mirror_dir, manifest):
            pmap = _classify_project(client, repo, mirror, manifest, head, sorted(code_files), quiet)
            if pmap:
                did_classify = True
                targets -= set(pmap["brief"])
                targets -= set(pmap.get("auto_brief") or [])
                manifest.save()  # 分级即落盘：中途挂掉也不重分类、一句话档不重写
        health = manifest.health(repo, code_files)
        targets.update(health["missing"])
        targets.update(health["stale"])
        targets.difference_update(health["orphan_files"])
    if paths:
        targets = {t for t in targets if _match(t, paths)}
        # 显式路径=强制完整建档：补上未变更但缺档/一句话档的文件
        if not all_files:
            code_files = _code_file_hashes(repo, paths)
        for rel in code_files:
            if rel in targets:
                continue
            entry = manifest.get(manifest.md_path_for(rel))
            if (entry and entry.level == "brief") or mirror.read(rel) is None:
                targets.add(rel)

    if not targets:
        if did_classify:
            manifest.save()
            commit(mirror_dir, "bdiff sync: 项目分级完成（PROJECT.md）")
            if not quiet:
                print("项目分级完成：PROJECT.md 已生成，无需同步其他文件。")
        elif not quiet:
            print("没有需要同步的变更。")
        return 0

    deleted = sorted(p for p, fd in diffs.items() if fd.is_deleted)
    for rel in deleted:
        mirror.delete(rel)
        manifest.remove(manifest.md_path_for(rel))

    synced, failed = [], []
    for rel in sorted(targets - set(deleted)):
        try:
            ok = _sync_one(rel, diffs.get(rel), repo, mirror, manifest, client, collector, head, all_files, dry_run, quiet)
            (synced if ok else failed).append(rel)
            if ok and not dry_run:
                manifest.save()  # 逐文件进度落盘：中断后重跑只补未完成的
        except (LLMError, GitError) as e:
            failed.append(rel)
            print(f"[失败] {rel}: {e}")

    if dry_run:
        if not quiet:
            print(f"[dry-run] 会同步 {len(synced)} 个文件，失败 {len(failed)} 个，未落盘。")
        return 1 if failed else 0

    manifest.save()
    if synced or deleted or failed or did_classify:
        msg = _commit_message(synced, deleted, failed, did_classify)
        commit(mirror_dir, msg)
    if not quiet:
        for rel in synced:
            print(f"[已同步] {rel}")
        print(f"完成: 同步{len(synced)} 删除{len(deleted)} 失败{len(failed)}；镜像已commit。")
    for rel in failed:
        print(f"[失败] {rel}（旧说明保留，代码hash未锚定）")
    return 1 if failed else 0


def _sync_one(
    rel: str,
    fd: FileDiff | None,
    repo: Path,
    mirror: Mirror,
    manifest: Manifest,
    client: LLMClient,
    collector: ContextCollector,
    head: str,
    all_files: bool,
    dry_run: bool,
    quiet: bool,
) -> bool:
    abs_p = repo / rel
    if not abs_p.exists():
        return False
    new_source = abs_p.read_text(encoding="utf-8", errors="replace")
    old_source = _old_source(repo, rel)
    is_new_file = old_source == ""
    adapter = adapter_for(rel)

    hunks = fd.hunks if fd else []
    symbols_new = adapter.symbols(new_source)
    old_symbols = adapter.symbols(old_source) if old_source else []
    old_names = {s.name for s in old_symbols}

    entry = manifest.get(manifest.md_path_for(rel))
    is_brief = bool(entry and entry.level == "brief")

    if is_brief:
        # 一句话档被触碰：升级为全符号投影，成功后 level 改回 core
        targets: list[Symbol] = list(symbols_new)
        need_pair: set[str] = set()
    elif adapter.name == "fallback":
        targets: list[Symbol] = []
        need_pair: set[str] = set()
    elif is_new_file:
        targets = list(symbols_new)
        need_pair = set()
    else:
        touched = precise_touched(symbols_new, hunks) if hunks else []
        removed = (
            [s for s in old_symbols if s.name not in {n.name for n in symbols_new}]
            if hunks else []
        )
        need_pair = {s.name for s in touched if s.name in old_names}
        if not touched and not removed:
            # 无增量diff但镜像过期/未覆盖（--all路径）：全符号重新投影当前状态
            doc_now = mirror.read(rel)
            fresh = doc_now is not None and doc_now.code_hash == sha256_text(new_source)
            if fresh:
                return True
            targets = list(symbols_new)
            need_pair = set()
        else:
            targets = touched + removed

    if not targets and adapter.name != "fallback":
        return True  # 仅注释/空白变更等，无需小节更新

    if dry_run:
        return True

    context_text = collector.collect(rel, [s.name for s in targets[:6]], fd) if fd else ""
    diff_text = _diff_text(old_source, new_source, rel)

    updates: dict[str, str] = {}
    failures: dict[str, list[str]] = {}

    # ---- 文件总述 ----
    overview_needed = is_new_file or any(s.kind in ("class", "interface", "enum") for s in targets) or adapter.name == "fallback" or not mirror.read(rel)
    if overview_needed:
        ov = _gen_overview(client, rel, new_source, symbols_new, is_new_file)
        if ov is not None:
            updates["__overview__"] = ov

    # ---- 小节正文（生成→过闸→带因重写）----
    existing = mirror.read(rel)
    existing_sections = existing.sections if existing else {}
    corpora = [new_source, old_source, context_text, diff_text]
    for sym in targets:
        text = _gen_section(client, rel, old_source, new_source, diff_text, sym, context_text, existing_sections, is_new_file)
        if text is None:
            failures[sym.name] = ["LLM未返回该小节"]
            continue
        gate = validate_section(text, need_change_pair=sym.name in need_pair, corpora=corpora)
        tries = 0
        while not gate.ok and tries < MAX_REWRITES:
            tries += 1
            text = _rewrite_section(client, rel, new_source, diff_text, sym, gate.errors, text)
            if text is None:
                break
            gate = validate_section(text, need_change_pair=sym.name in need_pair, corpora=corpora)
        if gate.ok:
            updates[sym.name] = text
            if gate.warnings and not quiet:
                pass  # 句长告警落盘不阻断
        else:
            failures[sym.name] = gate.errors

    # ---- 覆盖闸 ----
    cov = validate_coverage({s.name for s in targets}, set(updates))
    if not cov.ok:
        failures.update({n: [f"覆盖闸: {n} 未产出"] for n in {s.name for s in targets} - set(updates)})

    if failures:
        return False

    # ---- 落盘：只重写受影响小节 + frontmatter程序写入 ----
    section_updates = {k: v for k, v in updates.items() if k != "__overview__"}
    if section_updates:
        mirror.write_sections(rel, section_updates)
    if "__overview__" in updates:
        mirror.write_overview(rel, updates["__overview__"])
    _anchor(mirror, rel, rel_code_hash=sha256_text(new_source), head=head)

    doc = mirror.read(rel)
    sections = list(doc.section_order) if doc else []
    manifest.set_entry(rel, sha256_text(new_source), head, sections)
    return True


def _gen_overview(client, rel, new_source, symbols, is_new_file) -> str | None:
    prompt = build_overview_prompt(rel, new_source, symbols, is_new_file)
    try:
        data = client.chat(SYSTEM_PROMPT, prompt)
        obj = LLMClient.parse_json_object(data)
        ov = str(obj.get("overview", "")).strip()
        if not ov:
            return None
        gate = validate_section(ov, need_change_pair=False, corpora=[new_source])
        return ov if gate.ok else None
    except LLMError:
        return None


def _gen_section(client, rel, old_source, new_source, diff_text, sym: Symbol, context_text, existing_sections, is_new_file) -> str | None:
    prompt = build_section_prompt(rel, old_source, new_source, diff_text, [sym], context_text, existing_sections, is_new_file)
    try:
        data = client.chat(SYSTEM_PROMPT, prompt)
        obj = LLMClient.parse_json_object(data)
        return str(obj.get(sym.name, "")).strip() or None
    except LLMError:
        return None


def _rewrite_section(client, rel, new_source, diff_text, sym: Symbol, errors: list[str], previous: str) -> str | None:
    prompt = build_rewrite_prompt(rel, sym.name, new_source, diff_text, errors, previous)
    try:
        data = client.chat(SYSTEM_PROMPT, prompt)
        obj = LLMClient.parse_json_object(data)
        return str(obj.get(sym.name, "")).strip() or None
    except LLMError:
        return None


def _need_classify(mirror_dir: Path, manifest: Manifest) -> bool:
    return not (mirror_dir / "PROJECT.md").exists() or manifest.project is None


# 分类清单容量：代码文件最多300，非代码文件最多120，防大仓打爆输出
SHOW_CODE_CAP = 300
SHOW_OTHER_CAP = 120
# 清单里每个目录最多抽样的非代码文件数：机械公平分配，不判断语义
SAMPLE_PER_DIR = 10
AUTO_BRIEF_LINE = "（产物/数据类文件，分级清单截断未逐个讲解；`bdiff sync <路径>` 可补建档。）"
LEFTOVER_BRIEF_LINE = "（边缘文件，分级时未单独讲解；`bdiff sync <路径>` 可补建档。）"


def _classify_project(
    client, repo: Path, mirror: Mirror, manifest: Manifest, head: str, file_list: list[str], quiet: bool
) -> dict | None:
    """一次性项目分级：LLM 看文件清单+符号摘要 → PROJECT.md + 边缘文件一句话档。

    职责划分：语义判断（core/brief/目录整体归档）全归LLM；程序只做机械保护——
    清单代码优先+容量上限、非代码文件每目录抽样≤10并标注目录总数（公平展示）、
    目录级归档机械展开锚定、LLM未标记的文件诚实兜底。程序不做任何语义宣称。
    失败返回 None，调用方降级为全量投影（下次 --all 会重试分级）。
    """
    code_rel = sorted(r for r in file_list if is_code_file(r))
    other_rel = sorted(r for r in file_list if not is_code_file(r))
    # 语义归LLM，程序只管公平：每目录抽样≤SAMPLE_PER_DIR个非代码文件进清单
    by_dir: dict[str, list[str]] = {}
    for rel in other_rel:
        by_dir.setdefault(Path(rel).parent.as_posix(), []).append(rel)
    shown_other: list[str] = []
    sampled_total: dict[str, int] = {}  # 抽样目录 → 该目录非代码文件总数
    for d in sorted(by_dir):
        members = by_dir[d]
        shown_other.extend(members[:SAMPLE_PER_DIR])
        if len(members) > SAMPLE_PER_DIR:
            sampled_total[d] = len(members)
        if len(shown_other) >= SHOW_OTHER_CAP:
            break
    shown_other = shown_other[:SHOW_OTHER_CAP]
    shown = code_rel[:SHOW_CODE_CAP] + shown_other
    shown_set = set(shown)
    auto_brief = [r for r in other_rel if r not in shown_set]

    file_index: dict[str, str] = {}
    for rel in shown:
        syms = ""
        adapter = adapter_for(rel)
        if adapter.name != "fallback":
            try:
                src = (repo / rel).read_text(encoding="utf-8", errors="replace")[:20000]
                names = [f"{s.name}({s.kind})" for s in adapter.symbols(src)][:15]
                syms = ", ".join(names)
            except OSError:
                pass
        file_index[rel] = syms
    # 大目录在清单末尾加目录条目：LLM做语义归档（可用目录路径），程序机械展开
    for d, n in sorted(sampled_total.items()):
        picked = sum(1 for r in shown_other if Path(r).parent.as_posix() == d)
        file_index[f"{d}/"] = f"（此目录共{n}个非代码文件，上面抽样了{picked}个）"
    try:
        data = client.chat(PROJECT_MAP_SYSTEM_PROMPT, build_project_map_prompt(file_index, total=len(file_list)))
        obj = LLMClient.parse_json_object(data)
    except LLMError:
        return None
    overview = str(obj.get("overview", "")).strip()
    if not overview:
        return None
    valid = set(file_index)
    core = [p for p in (obj.get("core") or []) if isinstance(p, str) and not p.endswith("/") and p in valid]
    brief_files: dict[str, str] = {}
    brief_dirs: dict[str, tuple[str, int]] = {}
    brief_raw = obj.get("brief")
    if isinstance(brief_raw, dict):
        for p, t in brief_raw.items():
            line = str(t).strip()
            if not (isinstance(p, str) and line):
                continue
            if p.endswith("/"):
                d = p.rstrip("/")
                if d in sampled_total:
                    brief_dirs[d] = (line, sampled_total[d])
            elif p in valid:
                brief_files[p] = line
            elif p.rstrip("/") in sampled_total:  # 目录键没带斜杠也认
                d = p.rstrip("/")
                brief_dirs[d] = (line, sampled_total[d])
    if not core and not brief_files and not brief_dirs:
        return None
    # 目录级归档机械展开锚定到文件；文件级键优先于目录级
    for d, (line, _n) in brief_dirs.items():
        for rel in by_dir[d]:
            brief_files.setdefault(rel, line)
    # 清单内LLM既没标core/brief/目录的非代码文件：诚实兜底，绝不进全投影循环
    briefed = set(brief_files)
    leftover = [p for p in shown_other if p not in briefed and p not in set(core)]

    mirror.write_root_doc("PROJECT.md", _render_project_md(overview, core, brief_files, brief_dirs))
    manifest.project = {"classified_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "files": len(file_list)}
    for rel, line in sorted(brief_files.items()):
        _write_brief_entry(repo, mirror, manifest, head, rel, line)
    for rel in auto_brief:
        if rel not in briefed:
            _write_brief_entry(repo, mirror, manifest, head, rel, AUTO_BRIEF_LINE)
    for rel in leftover:
        _write_brief_entry(repo, mirror, manifest, head, rel, LEFTOVER_BRIEF_LINE)
    if not quiet:
        auto_n = sum(1 for r in auto_brief if r not in briefed) + len(leftover)
        extra = f"；兜底一句话档 {auto_n} 个" if auto_n else ""
        dinfo = f"；整目录归档 {len(brief_dirs)} 个" if brief_dirs else ""
        print(f"[分级] 核心文件 {len(core)} 个→全投影；边缘文件 {len(brief_files)} 个→一句话档{dinfo}{extra}；PROJECT.md 已生成。")
    return {"overview": overview, "core": core, "brief": brief_files, "auto_brief": auto_brief, "brief_dirs": brief_dirs}


def _write_brief_entry(repo: Path, mirror: Mirror, manifest: Manifest, head: str, rel: str, line: str) -> None:
    try:
        src = (repo / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    mirror.write_brief(rel, line)
    _anchor(mirror, rel, rel_code_hash=sha256_text(src), head=head)
    manifest.set_entry(rel, sha256_text(src), head, [], level="brief")


def _render_project_md(overview: str, core: list[str], brief: dict[str, str], brief_dirs: dict | None = None) -> str:
    out = [
        "# PROJECT 总览",
        "",
        "> bdiff 自动生成的项目地图（分级投影的根）。边缘文件被 diff 触碰会自动升级为全投影；"
        "删除本文件后重跑 `bdiff sync --all` 可重新分级。",
        "",
        "## 项目脉络",
        "",
        overview,
        "",
        f"## 核心文件（全投影，{len(core)}个）",
        "",
    ]
    out += [f"- {p}" for p in core] or ["- （无）"]
    if brief_dirs:
        out += ["", f"## 边缘目录（整目录一句话档，{len(brief_dirs)}个）", ""]
        out += [f"- {d}/（{n}个文件）— {t}" for d, (t, n) in sorted(brief_dirs.items())]
    out += ["", f"## 边缘文件（一句话档，{len(brief)}个）", ""]
    out += [f"- {p} — {t}" for p, t in sorted(brief.items())] or ["- （无）"]
    return "\n".join(out).rstrip("\n") + "\n"


def _anchor(mirror: Mirror, rel: str, rel_code_hash: str, head: str) -> None:
    from ..mirror import MirrorDoc

    doc = mirror.read(rel)
    if doc is None:
        doc = MirrorDoc(code_path=rel)
    doc.code_hash = rel_code_hash
    doc.commit = head
    doc.generator = "bdiff/0.1"
    p = mirror.path_for(rel)
    p.write_text(doc.render(), encoding="utf-8")


def _old_source(repo: Path, rel: str) -> str:
    out = run_git(repo, "show", f"HEAD:{rel}", check=False)
    if out == "" and not run_git(repo, "ls-files", "--", rel, check=False).strip():
        return ""
    return out


def _diff_text(old: str, new: str, rel: str) -> str:
    lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), fromfile=f"a/{rel}", tofile=f"b/{rel}", lineterm=""))
    return "\n".join(lines[:400])


def _code_file_hashes(repo: Path, paths: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    rels = set()
    for flag in ([], ["--others", "--exclude-standard"]):
        ls = run_git(repo, "ls-files", *flag, check=False)
        rels.update(l.strip() for l in ls.splitlines() if l.strip())
    for rel in sorted(rels):
        if paths and not _match(rel, paths):
            continue
        p = repo / rel
        if p.is_file():
            try:
                out[rel] = sha256_text(p.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
    return out


def _match(rel: str, paths: list[str]) -> bool:
    return any(rel == pat or rel.startswith(pat.rstrip("/") + "/") for pat in paths)


def _commit_message(synced: list[str], deleted: list[str], failed: list[str], classified: bool = False) -> str:
    parts = [f"bdiff sync: 同步{len(synced)} 删除{len(deleted)}" + ("（含项目分级）" if classified else "")]
    if synced:
        parts.append("更新: " + ", ".join(Path(s).name for s in synced[:8]))
    if deleted:
        parts.append("删除: " + ", ".join(Path(s).name for s in deleted[:5]))
    if failed:
        parts.append("失败(未落盘): " + ", ".join(Path(s).name for s in failed[:5]))
    return "\n".join(parts)
