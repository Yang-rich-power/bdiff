"""bdiff CLI：子命令分发。体验对齐git子命令。"""
from __future__ import annotations

import argparse
import sys

from .commands.init import cmd_init
from .commands.sync import cmd_sync
from .commands.status import cmd_status
from .commands.view import cmd_diff, cmd_read, cmd_read_overview
from .commands.hook import cmd_hook


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bdiff", description="白话版Git：代码仓库的白话镜像，人审白话不审代码")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_init = sub.add_parser("init", help="扫描代码树，建镜像骨架+manifest（不调LLM）")
    sp_init.add_argument("--exclude", action="append", default=[], help="额外排除glob（可多次）")

    sp_sync = sub.add_parser("sync", help="增量投影：变更定位→小节重写→过闸→落盘→镜像commit")
    sp_sync.add_argument("paths", nargs="*", help="限定路径（默认全仓库增量）")
    sp_sync.add_argument("--all", action="store_true", help="把未覆盖/过期文件全部纳入本次同步")
    sp_sync.add_argument("--dry-run", action="store_true", help="只报告将做什么，不落盘不commit")

    sub.add_parser("status", help="覆盖率/新鲜率/孤儿数（健康度三数字）")

    sp_diff = sub.add_parser("diff", help="白话diff（镜像仓库git diff的包装）")
    sp_diff.add_argument("range", nargs="?", default="HEAD~1", help="git范围，如 HEAD~3 或两个commit")
    sp_diff.add_argument("--stat", action="store_true", help="只看统计")

    sp_read = sub.add_parser("read", help="看某文件的白话说明")
    sp_read.add_argument("path", nargs="?", default=None, help="代码文件路径（仓库相对路径）")
    sp_read.add_argument("--symbol", help="只看某符号小节")
    sp_read.add_argument("--overview", action="store_true", help="看项目总览（PROJECT.md）")

    sp_hook = sub.add_parser("hook", help="pre-commit 自动同步（install/uninstall）")
    sp_hook.add_argument("action", choices=["install", "uninstall"], help="安装/卸载")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "init":
            return cmd_init(excludes=args.exclude)
        if args.cmd == "sync":
            return cmd_sync(paths=args.paths or None, all_files=args.all, dry_run=args.dry_run)
        if args.cmd == "status":
            return cmd_status()
        if args.cmd == "diff":
            return cmd_diff(args.range, args.stat)
        if args.cmd == "read":
            if args.overview:
                return cmd_read_overview()
            if not args.path:
                print("错误: 用法 bdiff read <路径> 或 bdiff read --overview")
                return 1
            return cmd_read(args.path, args.symbol)
        if args.cmd == "hook":
            return cmd_hook(args.action)
    except KeyboardInterrupt:
        print("\n中断。")
        return 130
    except Exception as e:  # 统一错误出口
        print(f"错误: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
