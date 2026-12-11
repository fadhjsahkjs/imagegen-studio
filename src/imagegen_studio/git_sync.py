"""Check a tracked branch at session start and fast-forward a clean worktree."""

import argparse
import json
import os
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic


@dataclass(frozen=True)
class SyncResult:
    status: str
    message: str
    ahead: int = 0
    behind: int = 0
    details: tuple[str, ...] = ()


def session_start_sync(
    repo_dir: Path, *, fetch_timeout: float = 4, total_timeout: float = 8
) -> SyncResult:
    deadline = monotonic() + total_timeout
    env = os.environ.copy()
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(name, None)
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", SSH_ASKPASS_REQUIRE="never")

    def git(*args: str, timeout: float = total_timeout, quiet: bool = False):
        remaining = min(timeout, deadline - monotonic())
        if remaining <= 0:
            raise subprocess.TimeoutExpired(args, timeout)
        output = subprocess.DEVNULL if quiet else subprocess.PIPE
        return subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.quotePath=false", *args],
            cwd=repo_dir, env=env, stdin=subprocess.DEVNULL, stdout=output,
            stderr=output, timeout=remaining, encoding="utf-8", errors="replace",
        )

    def check_worktree(git_dir: Path) -> SyncResult | None:
        markers = (
            "MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD",
            "REVERT_HEAD", "sequencer", "BISECT_START",
        )
        active = tuple(name for name in markers if (git_dir / name).exists())
        if active:
            return SyncResult("operation_in_progress", "当前有 Git 操作进行中，请处理完后再同步。", details=active)
        status = git("status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")
        if status.returncode:
            return SyncResult("git_error", "无法读取 Git 工作区状态。")
        if status.stdout:
            return SyncResult(
                "dirty_worktree", "工作区有未提交、已暂存或未跟踪的文件，已保留本地改动。",
                details=tuple(status.stdout.splitlines()),
            )
        return None

    try:
        git_dir = git("rev-parse", "--absolute-git-dir")
        is_worktree = git("rev-parse", "--is-inside-work-tree")
        if git_dir.returncode or is_worktree.stdout.strip() != "true":
            return SyncResult("not_a_worktree", "当前目录不在 Git 工作区内。")
        git_dir = Path(git_dir.stdout.strip())
        local_status = check_worktree(git_dir)
        if local_status is not None and local_status.status != "dirty_worktree":
            return local_status
        branch = git("symbolic-ref", "--quiet", "--short", "HEAD")
        if branch.returncode:
            return local_status or SyncResult("no_upstream", "当前处于分离 HEAD，请切换到跟踪分支。")
        branch_name = branch.stdout.strip()
        remote = git("config", "--get", f"branch.{branch_name}.remote")
        merge_ref = git("config", "--get", f"branch.{branch_name}.merge")
        if remote.returncode or merge_ref.returncode or remote.stdout.strip() == ".":
            return local_status or SyncResult("no_upstream", "当前分支没有远程上游，请先配置跟踪分支。")

        try:
            fetched = git(
                "fetch", "--no-tags", "--no-recurse-submodules", "--no-auto-maintenance",
                "--no-write-fetch-head", "--", remote.stdout.strip(), merge_ref.stdout.strip(),
                timeout=fetch_timeout, quiet=True,
            )
            fetch_issue = None if not fetched.returncode else "git fetch 失败，请检查远程配置和连线。"
        except subprocess.TimeoutExpired:
            fetch_issue = "git fetch 超时，请检查局域网或 VPN。"
        if local_status:
            return local_status
        if fetch_issue:
            return SyncResult("fetch_failed", fetch_issue)

        if git("rev-parse", "--verify", "@{u}").returncode:
            return SyncResult("no_upstream", "当前跟踪分支不可用，请检查远程分支。")
        counts = git("rev-list", "--left-right", "--count", "HEAD...@{u}")
        if counts.returncode:
            return SyncResult("git_error", "无法比较当前分支和上游历史。")
        ahead, behind = map(int, counts.stdout.split())
        if ahead:
            commits = git("log", "--left-right", "--oneline", "-n", "12", "HEAD...@{u}")
            details = tuple(commits.stdout.splitlines())
            if behind:
                return SyncResult(
                    "diverged",
                    f"本地和上游已分叉，各有 {ahead} 和 {behind} 个独有提交。"
                    "请用 git log --left-right --oneline HEAD...@{u} 和 git diff HEAD @{u} 查看差异。",
                    ahead, behind, details,
                )
            return SyncResult("ahead", f"本地领先上游 {ahead} 个提交，请核对后手动推送。", ahead, behind, details)
        if not behind:
            return SyncResult("up_to_date", "本地和上游已同步。")

        if local_status := check_worktree(git_dir):
            return local_status
        if git("symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip() != branch_name:
            return SyncResult("branch_changed", "同步检查期间分支已切换，已停止快进。")
        merged = git("-c", "merge.autostash=false", "merge", "--ff-only", "@{u}", quiet=True)
        if merged.returncode:
            return SyncResult("fast_forward_failed", "Git 拒绝快进，请检查工作区和分支。", ahead, behind)
        return SyncResult("fast_forwarded", f"已快进同步上游的 {behind} 个提交。", ahead, behind)
    except subprocess.TimeoutExpired:
        return SyncResult("timeout", "Git 同步检查已到时限，请手动查看当前状态。")
    except OSError:
        return SyncResult("git_error", "无法运行 Git，请检查 Git 安装和工作区路径。")


def main() -> None:
    parser = argparse.ArgumentParser(description="Check and fast-forward a clean Git worktree")
    parser.add_argument("repo_dir", type=Path)
    parser.add_argument("--fetch-timeout", type=float, default=4)
    parser.add_argument("--total-timeout", type=float, default=8)
    parser.add_argument("--claude-hook", action="store_true")
    args = parser.parse_args()
    result = session_start_sync(
        args.repo_dir, fetch_timeout=args.fetch_timeout, total_timeout=args.total_timeout,
    )
    if args.claude_hook:
        message = f"Git {result.status} · {result.message}"
        if result.details:
            message += "\n" + "\n".join(result.details[:12])
        print(json.dumps({"systemMessage": message}, ensure_ascii=True))
    else:
        print(json.dumps(asdict(result), ensure_ascii=False))


if __name__ == "__main__":
    main()
