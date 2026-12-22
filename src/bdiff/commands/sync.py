"""bdiff sync：增量投影主流程。

变更定位 → 现取上下文 → LLM按小节生成 → 保真闸门（失败带原因重写，有上限）→
只重写受影响小节落盘 → manifest锚定 → 镜像仓库自动commit。
"""
from __future__ import annotations

import difflib
from pathlib import Path

from ..config import Config, load_config
from ..context import ContextCollector
from ..gitrepo import FileDiff, GitError, commit, diff_worktree, head_commit, run_git
from ..langs import Symbol, adapter_for, precise_touched
from ..llm import LLMClient, LLMError
from ..manifest import Manifest, sha256_text
from ..mirror import Mirror
from ..prompts import SYSTEM_PROMPT, build_overview_prompt, build_rewrite_prompt, build_section_prompt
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
    if all_files:
        code_files = _code_file_hashes(repo, paths)
        health = manifest.health(repo, code_files)
        targets.update(health["missing"])
        targets.update(health["stale"])
        targets.difference_update(health["orphan_files"])
    if paths:
        targets = {t for t in targets if _match(t, paths)}

    if not targets:
        if not quiet:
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
        except (LLMError, GitError) as e:
            failed.append(rel)
            print(f"[失败] {rel}: {e}")

    if dry_run:
        if not quiet:
            print(f"[dry-run] 会同步 {len(synced)} 个文件，失败 {len(failed)} 个，未落盘。")
        return 1 if failed else 0

    manifest.save()
    if synced or deleted or failed:
        msg = _commit_message(synced, deleted, failed)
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

    if adapter.name == "fallback":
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


def _commit_message(synced: list[str], deleted: list[str], failed: list[str]) -> str:
    parts = [f"bdiff sync: 同步{len(synced)} 删除{len(deleted)}"]
    if synced:
        parts.append("更新: " + ", ".join(Path(s).name for s in synced[:8]))
    if deleted:
        parts.append("删除: " + ", ".join(Path(s).name for s in deleted[:5]))
    if failed:
        parts.append("失败(未落盘): " + ", ".join(Path(s).name for s in failed[:5]))
    return "\n".join(parts)
