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

第一次从源码安装时，在两个工作副本分别创建虚拟环境。日常使用时每台设备配置工作台地址和自己的接入令牌，模型与图片数据由 NAS 提供。已经安装旧版的设备可直接使用下方的首次升级流程。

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

### 通过 NAS 更新客户端

用 `art --version` 确认当前版本。0.2.0 起，`art update --check` 只检查签名和版本，`art update` 安装更新并重新验证，两个命令均支持 `--json`。已是最新版或本机版本更高时不会重复安装或降级。更新沿用当前 Python 环境、工作台地址和令牌，只向当前工作台请求清单和安装包，不访问公共包索引。请保留 Python 3.11 以上环境和 pip。Windows 通过系统 PowerShell 验签，其他系统通过 OpenSSL 验签。

对于已装 0.1.0 的 Windows 设备，从可信的 GitHub 版本标签获取 [install-art.ps1](../scripts/install-art.ps1)，从发布说明核对版本及完整 SHA-256 后执行以下命令。脚本读取原有环境变量，检查当前启动器所属环境并从 NAS 下载指定版本。若无法自动识别 Python，可用 `-Python` 指定解释器的完整路径。

```powershell
.\scripts\install-art.ps1 -Version 0.2.0 -Sha256 <发布说明提供的64位哈希>
art resume --json
```

首次升级和后续升级会把已安装的可编辑客户端切换为发行包，保留源码和未提交改动。专门用于开发的环境请用 Git 同步源码。客户端升级不更新正在运行的 NAS 服务。发布含新依赖的版本时应另行说明依赖升级办法。

### 发布新版

正式版本以 `src/imagegen_studio/__init__.py` 中的 `__version__` 为准。命令行、服务端健康检查和 wheel 元数据都读取该值。使用三段式版本号，修复升末位，兼容的新功能升次位，不兼容变更升主位。同一版本不替换安装包。

1. 在可信的 Windows 发布机使用 PowerShell 7.2 以上。首次独立建立自己的发布渠道时，在构建首包前用 `scripts/publish-art.ps1 -Initialize` 初始化密钥。脚本会拒绝覆盖现有公钥。私钥由当前 Windows 账户的 DPAPI 保护，位于本机应用数据目录。公钥随客户端发布。其他维护者独立部署时应使用自己的公钥重新构建首包，密钥变更需用可信渠道重新引导。
2. 调整版本，完成测试，在干净的源码目录执行 `uv build --wheel`，再用 `./scripts/publish-art.ps1 -Wheel <wheel路径> -OutDir <独立发布目录>` 对正式包签名。私钥文件不进入 Git、安装包或 NAS。
3. 在 NAS 将 `STUDIO_ART_RELEASE_DIR` 指向服务只读的发布目录。由管理员先上传版本化 wheel，最后原子替换 `latest.json`。保留旧包供首次升级。客户端从需要认证的 `/api/v1/art/latest` 获取清单，文件路径固定为同一工作台的 `/api/v1/art/<文件名>`。
4. 从另一环境执行 `art update --check --json`，核对签名、版本、安装和接续。签名校验保护更新包，工作台的访问令牌仍应通过可信网络传输。

### 换模型继续讨论

新会话先运行 `art resume --json`。默认打开最近活动的版位，已知目标时用 `art resume --slot <版位ID> --json`。返回最近 3 条交接摘要、6 个修订、8 次运行及成图、3 个审图组、最多 10 条未解决批注和未结束的请求。需要完整配方时再用 `art revision show <修订ID> --json`，需要看图时用 `art pull --asset <资产SHA> --json`。这些命令不会提交生图。

先核对用户已决定的部分、还在比较的方案和当前的疑问。指定对象只用来提示交接关系。换模型时可以沿用现有分支，直接接续讨论，无须领取、转派或解锁。交接摘要只记录必要的美术信息，不粘贴聊天全文和凭据。

```powershell
art handoff --slot $slotId --agent Claude --text "已定线条和纸张质感。脸部 A、B 待选，先讨论眼神，暂不发图。"
art annotate --image $imageId --agent Gemini --source user-feedback --text "保留动作，手部需要再看。"
art resume --slot $slotId --json
```

`submit`、`annotate`、`review add`、`handoff` 可指定 `--agent` 和 `--agent-model`（也可用环境变量 `STUDIO_AGENT_NAME` 和 `STUDIO_AGENT_MODEL`）。后者表示对话模型，和配方中的生图模型分开。未指定执行者时 CLI 尝试根据会话环境识别，无法识别时记录为 agent。署名不改变权限。批注来源可选 `suggestion`（模型建议，默认）、`user-feedback`（代记用户反馈）、`user-decision`（代记用户明确决定）。代记内容不进入盲审，也不自动定稿。

生成委托的对外状态跟随实际运行。只有成功出图才显示生成完成，待批、排队、已发出、结果未知、失败和取消都分别显示。审图委托仍由会话主动完成。用 `art requests --id <委托ID> --json` 查一条，或加 `--status done --wait` 等待指定结果。已有运行 ID 时先查运行，避免重复发图。

### 连续创作时复用同一分支

生图分支属于版位，和代码仓库的 Git 分支分开管理。每次接手时按版位和名称取得分支，例如在 PowerShell 中执行以下命令。将 `$slotId` 设为目标版位的 ID，`$recipe` 设为已准备好的配方路径。

```powershell
art branch list --slot $slotId --json
$result = art branch ensure claude --slot $slotId --json | ConvertFrom-Json
if (-not $result.ok) { throw '分支不可用，请核对分支列表' }
$branchId = $result.data.id
art submit --file $recipe --branch $branchId --draft
```

同一版位并发执行 `ensure` 会复用同一个活动分支。只有同名归档分支时会提示恢复。后续提交沿用 `$branchId`，每次新方案各占一个修订。上例只建草稿，正式提交沿用原来的发图和审批流程。

网页的「管理分支」和命令行都支持改名、归档、恢复。

- `art branch rename <分支ID> <新名称>` 保留原 ID。
- `art branch archive <分支ID>` 从活动列表移除，图片和历史链接保留。先处理待批、排队、执行中任务和绑定此分支的发图委托。已归档分支的草稿会保留，恢复后才能提交。
- `art branch restore <分支ID>` 恢复原分支。重名时加 `--name <新名称>`。主分支 `main` 始终保留。

### 从对话执行生成、取消和审批

同一轮多个独立方案，先对每份配方执行 `art submit --file <配方> --branch <分支ID> --parent <来源修订ID> --json`，收齐运行 ID 后再按需 `art wait <运行ID> --json`。首轮没有来源修订时省略 `--parent`。不要逐份提交后等待上一张完成。默认同模型并发 4 路，全站最多 6 个生成任务。用 `art status --json` 的 `queue` 查看实际并发配置和当前运行、排队、待批数量。

- 仅取消本轮指定的排队任务可执行 `art run cancel <运行ID1> <运行ID2> --json`。按返回的 `items` 向用户说明哪些已取消、哪些已发出或状态已变。别把其他会话的任务一并取消。
- 遇到分支更新冲突，读取返回的 `head_revision_id`，用 `art revision show <修订ID> --json` 核对其他模型的改动。继续原分支时用原配方、原来源以及 `--expected-head <核对后的修订ID>`。仍有冲突就重新核对。不要因为丢失回包而重新提交。
- `art submit --wait` 和 `art wait` 碰到待批会立即返回 `pending_approval`。此时尚未生成，不要重新发图。用户在对话中明确批准或拒绝后，核对每个运行 ID 和配方。具有工作台用户权限的环境可执行 `art run approve <运行ID> --json` 或 `art run reject <运行ID> --reason <原因> --json`。普通 agent 令牌无审批权限。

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
