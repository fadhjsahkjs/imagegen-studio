# 服务端与多机 Windows 接入

## 1. 服务端的私有裸仓库

在获准接入服务端后，用现有的专用 SSH 仓库账户运行下列脚本。脚本创建 `main` 裸仓库，目录只开放给所有者，远端拒绝非快进推送和删除分支。将两台 Windows 设备的 SSH 公钥按服务端现有方式授予该仓库账户。

```sh
sh scripts/git_sync/init_bare_repo.sh /srv/git-private/imagegen-studio.git
```

原设备先在要共享的仓库里确认根目录、当前分支、远程和将推送的提交历史。确认私有远程名和路径后，首次推送保留原历史。下面的例子采用 `main`，`git-user` 替换为实际仓库账户。

```powershell
git rev-parse --show-toplevel
git remote -v
git status --short --branch
git remote add origin ssh://git-user@<server-host>/srv/git-private/imagegen-studio.git
git push -u origin main
```

已有远程时先核对，并使用现有远程名或为服务端另选一个名字。第二台在自己的工作目录克隆，检查 `git branch -vv` 显示正确的跟踪分支。

```powershell
git clone ssh://git-user@<server-host>/srv/git-private/imagegen-studio.git C:/workspace/imagegen-studio
git -C C:/workspace/imagegen-studio branch -vv
```

仓库保存正文、设计、提示词草案、版面 HTML、脚本和可共享的渠道经验。把实用经验整理到可审阅的文档或记忆条目，提交后显式推送。访问凭据、登录缓存、设备配置和工作台数据卷分别留在各自环境。

## 2. 服务端安装工作台

由服务端管理员准备 `imagegen-studio` 服务账户，把审阅后的代码放在 `/opt/imagegen-studio`，以该路径创建虚拟环境并安装包，例如 `python3 -m venv /opt/imagegen-studio/.venv` 和 `/opt/imagegen-studio/.venv/bin/python -m pip install /opt/imagegen-studio`。将数据目录放在服务端本地卷，并赋予服务账户读写权限。

将 [环境模板](../deploy/studio.env.example) 安装为 `/etc/imagegen-studio/studio.env`，所有者为 root，权限 `0600`。填入已验证的同机 CPA origin、CPA 密钥、两个不同的工作台令牌及监听地址。监听模板默认回环，双机接入时填服务端的局域网或 VPN 地址。CPA 密钥仅存此服务环境。

将 [systemd 模板](../deploy/systemd/imagegen-studio.service) 安装到 `/etc/systemd/system/imagegen-studio.service`。核对路径后执行 `systemctl daemon-reload` 和 `systemctl enable --now imagegen-studio.service`。服务使用一个 Uvicorn worker，SQLite 和对象池由该进程写入。使用 `systemctl status imagegen-studio` 和 `GET /api/v1/health` 核对服务、schema 版本、WAL 和启动恢复数量。

## 3. 两台 Windows 安装 art

在两个工作副本分别创建虚拟环境，安装同一版本。可在各机的本机环境或启动终端设置工作台地址及对应令牌。下列 `STUDIO_URL` 与 `STUDIO_AGENT_TOKEN` 是客户端接入约定，M0 的 `art` 版本和 JSON 入口可用，连接工作台的业务命令从 M1 接入。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
$env:STUDIO_URL = 'http://<server-host>:8765'
$env:STUDIO_AGENT_TOKEN = '<该会话的工作台 agent 令牌>'
.\.venv\Scripts\art.exe --version --json
Invoke-RestMethod "$env:STUDIO_URL/api/v1/health"
Invoke-RestMethod "$env:STUDIO_URL/api/v1/session" -Headers @{
    Authorization = "Bearer $env:STUDIO_AGENT_TOKEN"
}
```

浏览器会话使用用户令牌。CLI 和 agent 使用 agent 令牌。`/api/v1/session` 返回对应的 `actor_kind`。两台 Windows 只配置工作台地址和工作台访问令牌。

## 4. Claude Code 启动钩子

在两台机器各自的 `.claude/settings.local.json` 合并以下项目设置，将两处路径替换为该机工作副本的绝对路径。启动 Claude 后用 `/hooks` 查看注册结果。此例由 Claude 在后台启动 PowerShell，脚本限制 fetch 最长 4 秒，Git 检查最长 8 秒。后台钩子的结果会在后续对话轮次提供给 Claude。 [Claude Code 钩子文档](https://code.claude.com/docs/en/hooks#run-hooks-in-the-background)

```json
{
  "autoMemoryDirectory": "C:/workspace/imagegen-studio/agent-memory/claude",
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup|resume",
        "hooks": [
          {
            "type": "command",
            "command": "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"C:/workspace/imagegen-studio/scripts/git_sync/session_start_sync.ps1\" -ClaudeHook",
            "async": true
          }
        ]
      }
    ]
  }
}
```

可直接运行 `powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File .\scripts\git_sync\session_start_sync.ps1` 查看结构化状态。仅在工作区、索引均干净且本地严格落后时快进。遇到本地改动、未跟踪文件、合并或变基进行中、本地领先、分叉、无上游或连线错误时，状态提供中文说明。分叉时从对应分支执行

```powershell
git log --left-right --oneline 'HEAD...@{u}'
git diff HEAD '@{u}' -- agent-memory/claude
```

默认同步脚本上两级目录的仓库。用于独立文字工作区时，在钩子命令末尾加上 `-RepoDir "C:/workspace/writing-workspace"`，路径替换为目标仓库目录。

## 5. 迁移项目记忆

1. 在每台机器用 Claude `/memory` 确认当前项目记忆目录，分别把原目录完整备份到本机带日期的独立目录。保留各自的 `MEMORY.md`、主题文件和原路径记录。
2. 在工作副本的 `agent-memory/claude/` 以备份为输入逐文件比较。对于同名异版，先用 `git diff --no-index` 比对两份文件，确认哪些段落应合并。将经审阅的内容和索引作为普通 Git 提交，确保另一台可以按提交 ID 找回两侧原文。
3. 在两机的本机项目设置里分别绑定 `autoMemoryDirectory`，重开 Claude 后用 `/memory` 确认实际路径。在各机测试写入一条可识别的项目记忆，检查文件确实落在本机工作副本，然后按普通 Git 流程同步和审阅差异。 [Claude Code 记忆存储文档](https://code.claude.com/docs/en/memory#where-auto-memory-is-stored)
4. 日常如两机改了同一行，先 fetch 并查看提交差异，再由操作者合并，逐项核对旧索引与主题内容后提交推送。保留迁移备份直到两台都完成读写验证。
