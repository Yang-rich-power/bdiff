"""bdiff sync：影子同步——源仓库每次提交的白话分身。

首跑自动建镜像仓库+装hook（零LLM调用）→ 之后每次提交前 hook 触发同步：
只投影本次变更的代码文件（改/新=整篇业务故事，删=影子删除）。
没被提交触碰过的文件在镜像里没有讲解——影子跟提交流走，诚实，不回溯编造。
"""
from __future__ import annotations

import difflib
from datetime import datetime
from pathlib import Path

from ..config import load_config
from ..context import ContextCollector
from ..gitrepo import (
    FileDiff,
    GitError,
    commit,
    commit_message,
    diff_worktree,
    head_commit,
    init_repo,
    is_git_repo,
    run_git,
)
from ..langs import Symbol, adapter_for, is_code_file, precise_touched
from ..llm import LLMClient, LLMError
from ..manifest import Manifest, sha256_text
from ..mirror import Mirror
from ..prompts import (
    SYSTEM_PROMPT,
    build_commit_story_prompt,
    build_story_prompt,
    build_story_rewrite_prompt,
)
from ..validators import GateResult, check_story_shape, validate_coverage, validate_section
from ..workspace import find_repo, mirror_root_for
from .hook import ensure_installed

MAX_REWRITES = 2  # 闸门失败重写上限

MIRROR_README = """# {name} 的白话影子仓库（SHADOW.md）

源仓库每次提交的白话分身：被提交变更触碰的代码文件，在这里有对应的人话讲解；
每次提交还有一篇总览（`_commits/`），讲清这次改动的前因/方案/流程/影响。

- 影子从安装之后开始跟随提交；之前的代码没有影子（诚实，不回溯编造）。
- 审阅提交时看 `bdiff diff` 的白话变更（总览在最前），不逐行读代码。
"""


def cmd_sync(
    paths: list[str] | None = None,
    dry_run: bool = False,
    quiet: bool = False,
    client: LLMClient | None = None,  # 测试注入点
    repo: Path | None = None,
) -> int:
    repo = repo or find_repo()
    mirror_dir = mirror_root_for(repo)
    first_time = not (mirror_dir / "manifest.json").exists()
    if first_time:
        _setup_mirror(repo, mirror_dir)
        Manifest(mirror_dir).save()  # 空账本立即落盘：镜像骨架完整存在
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

    # ---- 变更定位：工作区 vs HEAD（hook 在提交前触发，正对本次提交内容） ----
    diffs = {fd.path: fd for fd in diff_worktree(repo, paths)}
    health = manifest.health(repo, _code_file_hashes(repo, None))
    targets: set[str] = {p for p in diffs if is_code_file(p) and not diffs[p].is_deleted}
    # 兜底：讲过但内容又变了（上次闸门失败后已提交、hook未装时期的漏网）→ 重讲
    targets |= set(health["stale"])
    skipped_other = sum(1 for p in diffs if not is_code_file(p))
    deleted = sorted(p for p in diffs if diffs[p].is_deleted)

    forced: set[str] = set()
    if paths:  # 显式路径=强制重建（快照式，无diff）
        forced = {r for r in _code_file_hashes(repo, paths) if _match(r, paths)}
        targets |= forced

    # 孤儿清理：代码已删 → 影子删除
    for rel in health["orphan_files"]:
        mirror.delete(rel)
        manifest.remove(manifest.md_path_for(rel))

    if not targets and not deleted:
        if not quiet:
            if first_time:
                print(f"影子已开启: {mirror_dir}")
                print("pre-commit hook 已安装；从下一次 git commit 开始，每次提交自动生成白话影子。")
            elif skipped_other:
                print(f"没有需要同步的代码变更（非代码文件 {skipped_other} 个不投影）。")
            else:
                print("没有需要同步的变更。")
        return 0

    if dry_run:
        if not quiet:
            preview = sorted(targets - set(deleted))
            print(f"[dry-run] 将同步 {len(preview)} 个: " + ", ".join(preview[:10]))
            if deleted:
                print(f"[dry-run] 将删除影子 {len(deleted)} 个: " + ", ".join(deleted[:10]))
        return 0

    for rel in deleted:
        mirror.delete(rel)
        manifest.remove(manifest.md_path_for(rel))

    synced, skipped, failed = [], [], []
    for rel in sorted(targets):
        try:
            st = _project(rel, diffs.get(rel), repo, mirror, manifest, client, collector, head, quiet,
                          force=rel in forced, commit_context=_commit_context(repo, diffs))
            if st == "done":
                synced.append(rel)
                manifest.save()  # 逐文件进度落盘：中断后重跑只补未完成的
            elif st == "skip":
                skipped.append(rel)
            else:
                failed.append(rel)
        except (LLMError, GitError) as e:
            failed.append(rel)
            print(f"[失败] {rel}: {e}")

    # 提交总览：本次真讲了新故事才生成（skip=新鲜跳过，不重复生成总览）
    commit_story_ok = True
    if synced:
        change_list = [f"{'新增' if d.is_new else '删除' if d.is_deleted else '修改'} {p}" for p, d in sorted(diffs.items())]
        story_overviews, story_texts = [], []
        for rel in synced:
            doc = mirror.read(rel)
            if doc is not None:
                story_overviews.append(f"{rel}: {doc.overview}")
                story_texts.append(_story_text({"overview": doc.overview, "sections": doc.sections}))
        commit_story_ok = _commit_story(
            client, commit_message(repo), change_list, repo, diffs, story_overviews, story_texts, mirror, quiet,
        )

    manifest.save()
    commit(mirror_dir, _commit_message(synced, deleted, failed))
    if not quiet:
        for rel in synced:
            print(f"[已同步] {rel}")
        tail = "" if commit_story_ok else "；提交总览生成失败（本次提交的前因后果缺档）"
        print(f"完成: 同步{len(synced)} 跳过{len(skipped)} 删除{len(deleted)} 失败{len(failed)}；镜像已commit{tail}。")
    for rel in failed:
        print(f"[失败] {rel}（旧说明保留，代码hash未锚定）")
    return 1 if (failed or not commit_story_ok) else 0


def _commit_context(repo: Path, diffs: dict[str, FileDiff]) -> str:
    """本次提交全景（喂给每个文件的故事）：提交信息 + 全部变更文件清单。"""
    msg = commit_message(repo)
    lines = [f"提交信息: {msg[:500]}" if msg else "提交信息: （未获取到——从diff推断意图）"]
    lines += [f"{'新增' if d.is_new else '删除' if d.is_deleted else '修改'} {p}" for p, d in sorted(diffs.items())]
    return "\n".join(lines)


def _commit_story(
    client: LLMClient,
    message: str,
    change_list: list[str],
    repo: Path,
    diffs: dict[str, FileDiff],
    story_overviews: list[str],
    story_texts: list[str],
    mirror: Mirror,
    quiet: bool,
) -> bool:
    """生成提交总览（前因/方案/流程/后果）：轻闸门（禁语+证据链），失败重写≤2次。

    证据链 corpora 含已过闸门的文件故事全文——总览综合各文件故事时引用它们讲过的
    名字是安全的（增量diff视角窄，只算diff会误杀总览对既有机制的复述）。
    """
    diff_parts = []
    for rel in sorted(diffs):
        fd = diffs[rel]
        if fd.is_deleted:
            diff_parts.append(f"--- {rel}（整个文件删除）")
            continue
        abs_p = repo / rel
        if not abs_p.exists():
            continue
        try:
            new_src = abs_p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        diff_parts.append(_diff_text(_old_source(repo, rel), new_src, rel)[:1800])
    diff_overview = "\n\n".join(diff_parts)
    corpora = [message, diff_overview, "\n".join(story_texts)]

    def _gen(prev: str | None, errors: list[str]) -> dict | None:
        if prev is None:
            prompt = build_commit_story_prompt(message, change_list, diff_overview, story_overviews)
        else:
            prompt = build_story_rewrite_prompt("本次提交总览", diff_overview[:12000], errors, prev, [])
        try:
            data = client.chat(SYSTEM_PROMPT, prompt)
            return _parse_story(LLMClient.parse_json_object(data))
        except LLMError:
            return None

    story = _gen(None, [])
    gate = None
    tries = 0
    while True:
        if story is None:
            gate = GateResult(ok=False, errors=["LLM未返回有效总览（overview+sections）"])
        else:
            g = validate_section(_story_text(story), need_change_pair=False, corpora=corpora)
            gate = GateResult(ok=not g.errors, errors=g.errors, warnings=g.warnings)
        if gate.ok or story is None or tries >= MAX_REWRITES:
            break
        tries += 1
        story = _gen(_story_text(story), gate.errors)

    if story is None or not gate.ok:
        if not quiet:
            for e in gate.errors[:4]:
                print(f"[总览闸门未过] {e}")
        return False
    when = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    mirror.write_commit_story(story, when, change_list)
    return True


def _setup_mirror(repo: Path, mirror_dir: Path) -> None:
    """首跑：建镜像仓库 + SHADOW.md + 装 hook。零LLM调用。

    说明文档命名 SHADOW.md 而非 README.md：镜像根文档不占用源仓库常见路径
    （README.md 的影子位留给 md_path_for 映射，避免同名冲突）。
    """
    if not is_git_repo(mirror_dir):
        init_repo(mirror_dir)
    readme = mirror_dir / "SHADOW.md"
    if not readme.exists():
        readme.write_text(MIRROR_README.format(name=repo.name), encoding="utf-8")
    ensure_installed(repo)


def _project(
    rel: str,
    fd: FileDiff | None,
    repo: Path,
    mirror: Mirror,
    manifest: Manifest,
    client: LLMClient,
    collector: ContextCollector,
    head: str,
    quiet: bool,
    force: bool = False,  # 显式路径=强制重建，跳过新鲜检查
    commit_context: str = "",
) -> str:
    """投影单个变更文件：故事生成→闸门→带因重写→落盘锚定。

    返回状态：done=本次真讲了新故事；skip=新鲜/无实质变更，未调LLM；fail=闸门未过。
    """
    abs_p = repo / rel
    if not abs_p.exists():
        return "fail"
    new_source = abs_p.read_text(encoding="utf-8", errors="replace")
    old_source = _old_source(repo, rel)
    is_new_file = old_source == ""
    adapter = adapter_for(rel)

    # 已讲过且内容未变 → 跳过（重复sync幂等：不重投、不重复生成提交总览）
    if not force:
        doc_now = mirror.read(rel)
        if doc_now is not None and doc_now.code_hash == sha256_text(new_source):
            return "skip"

    hunks = fd.hunks if fd else []
    symbols_new = adapter.symbols(new_source)
    old_symbols = adapter.symbols(old_source) if old_source else []

    if is_new_file:
        targets: list[Symbol] = list(symbols_new)
        touched_names = [s.name for s in symbols_new]
        changed_pair = False
        cov_names = {s.name for s in symbols_new}
    else:
        touched = precise_touched(symbols_new, hunks) if hunks else []
        removed = [s for s in old_symbols if s.name not in {n.name for n in symbols_new}] if hunks else []
        if not touched and not removed:
            # 无增量diff（stale兜底/强制重建路径）：整篇重投当前状态
            targets = list(symbols_new)
            touched_names = [s.name for s in symbols_new]
            changed_pair = False
            cov_names = {s.name for s in symbols_new}
        else:
            targets = touched + removed
            touched_names = [s.name for s in touched]
            changed_pair = any(s.name in {s.name for s in old_symbols} for s in touched)
            cov_names = {s.name for s in touched}

    if not targets:
        # 仅注释/空白变更：讲过则补锚定hash（否则每次sync都误判stale重投）；
        # 没讲过且无符号可讲（纯注释文件）——保持无档，零成本跳过
        doc = mirror.read(rel)
        if doc is not None:
            manifest.set_entry(rel, sha256_text(new_source), head, list(doc.sections.keys()) or doc.section_order)
        return "skip"

    context_text = collector.collect(rel, touched_names[:6], fd) if fd else ""
    diff_text = _diff_text(old_source, new_source, rel)
    existing = mirror.read(rel)
    symbol_names = {s.name for s in symbols_new}

    story = _gen_story(client, rel, new_source, diff_text, symbols_new, touched_names, context_text, existing, is_new_file, commit_context)
    corpora = [new_source, old_source, context_text, diff_text]

    def _gate(st: dict | None) -> GateResult:
        if st is None:
            return GateResult(ok=False, errors=["LLM未返回有效故事（overview+sections）"])
        g = validate_section(_story_text(st), need_change_pair=changed_pair, corpora=corpora)
        shape = check_story_shape(st["sections"], symbol_names)
        return GateResult(ok=not (g.errors + shape), errors=g.errors + shape, warnings=g.warnings)

    gate = _gate(story)
    tries = 0
    while not gate.ok and story is not None and tries < MAX_REWRITES:
        tries += 1
        story = _rewrite_story(client, rel, new_source, gate.errors, story, touched_names)
        gate = _gate(story)

    if story is not None and gate.ok:
        cov = validate_coverage(_story_text(story), cov_names)
        if not cov.ok:
            gate = GateResult(ok=False, errors=gate.errors + cov.errors, warnings=gate.warnings)

    if story is None or not gate.ok:
        if story is not None and not quiet:
            for e in gate.errors[:4]:
                print(f"[闸门未过] {rel}: {e}")
        return "fail"

    mirror.write_story(rel, story["overview"], story["sections"])
    _anchor(mirror, rel, rel_code_hash=sha256_text(new_source), head=head)
    manifest.set_entry(rel, sha256_text(new_source), head, list(story["sections"].keys()))
    return "done"


def _story_text(st: dict) -> str:
    """故事整篇文本（闸门校验对象）：overview + 全部小节。"""
    body = "\n\n".join(f"## {k}\n\n{v}" for k, v in st["sections"].items())
    return st["overview"] + "\n\n" + body


def _parse_story(obj) -> dict | None:
    ov = str(obj.get("overview", "")).strip()
    secs = obj.get("sections")
    if not ov or not isinstance(secs, dict):
        return None
    sections = {str(k): str(v).strip() for k, v in secs.items() if str(v).strip()}
    return {"overview": ov, "sections": sections}


def _gen_story(client, rel, new_source, diff_text, symbols, touched, context_text, existing, is_new_file, commit_context="") -> dict | None:
    prompt = build_story_prompt(
        rel, new_source, diff_text, symbols, touched, context_text,
        existing.overview if existing else "", existing.sections if existing else {}, is_new_file,
        commit_context,
    )
    try:
        data = client.chat(SYSTEM_PROMPT, prompt)
        return _parse_story(LLMClient.parse_json_object(data))
    except LLMError:
        return None


def _rewrite_story(client, rel, new_source, errors, previous, touched) -> dict | None:
    prompt = build_story_rewrite_prompt(rel, new_source, errors, _story_text(previous), touched)
    try:
        data = client.chat(SYSTEM_PROMPT, prompt)
        return _parse_story(LLMClient.parse_json_object(data))
    except LLMError:
        return None


def _anchor(mirror: Mirror, rel: str, rel_code_hash: str, head: str) -> None:
    from ..mirror import MirrorDoc

    doc = mirror.read(rel)
    if doc is None:
        doc = MirrorDoc(code_path=rel)
    doc.code_hash = rel_code_hash
    doc.commit = head
    doc.generator = "bdiff/0.4"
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
