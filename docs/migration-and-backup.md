# 存量迁移与隔离恢复

## 在来源电脑扫描和确认

```powershell
art import scan "D:\旧图" --source laptop --out "D:\迁移清单\laptop.json" --json
```

清单路径必须在扫描目录外。电脑名应固定，清单内的 POSIX 相对路径用来定位原文件。同一来源的条目按稳定来源键去重，资产按 SHA-256 去重。清单时间、本机绝对路径和汇总字段不参与批次哈希。

- 逐条核对 `target`、`evidence` 和 `ambiguity_reason`。需要人工处理的条目在核对后设为 `confirmed: true`。只在已有明确依据或作出用户定稿决定时设置 `set_as_final`，每个版位选一张。未知的父图、修订和实发请求保持空值。
- 日报可用 `finals/`、文件名的定稿标记或同目录的 `final.json` 表示定稿。`final.json` 使用 `{"finals": ["成图.png"]}`，路径相对于该证据文件。
- 露娜的历史可以放在同一目录的种子 `manifest.json` 中，格式见 [种子包格式](../fixtures/seeds/SCHEMA.md)。另一种排法是将同一格式拆成 `hierarchy.json`（版本、说明和项目至分支五级）、`recipes.json`（修订）、`logs.json`（运行）、`images.json`（成图）、`annotations.json`（批注）和 `files.json`（文件哈希与尺寸）。修订、运行和批注也可在同名目录内每个 JSON 保存一条证据。字段和稳定 ID 沿用种子格式。
- 普通旧图在资产库的「旧图目录索引」按路径、来源和备注检索。可解码格式默认登记 PNG 预览。需要跨设备下载 PNG、JPEG 或 WebP 原件时，将该条的 `include_asset` 设为 `true`。只留目录记录时将 `preview_sha` 留空。

```powershell
$env:STUDIO_URL = 'http://127.0.0.1:8765'
# 在当前会话中设置 STUDIO_USER_TOKEN，或调用时传入 --token
art import apply "D:\迁移清单\laptop.json" --json
art legacy search --source laptop --q 旧图 --json
art import rollback "<batch_id>" --json
```

导入先查缺并上传，再提交清单。记录批次 ID，核对文件数、去重字节数、旧图条目和抽样谱系。原样重跑会返回既有记录。撤销会恢复仍由该批次控制的定稿指针，移除可安全撤回的成图与旧图条目。结构化历史运行的产出、有后续引用的成图和共用对象会保留。撤销后，同一清单的批次状态保持为 `rolled_back`，后续导入使用新的确认清单。

## 在服务端配置每日 restic 快照

将备份服务与 timer 模板安装到 `/etc/systemd/system/`。为 `/etc/imagegen-studio/backup.env` 设置以下变量，并使用受限权限保存 restic 凭据。备份账号需要读取 SQLite、其 WAL、对象池及可选 Git 仓库，以及写入临时区和独立备份仓库的权限。

```dotenv
STUDIO_DATA_DIR=/var/lib/imagegen-studio/data
STUDIO_BACKUP_TMPDIR=/var/lib/imagegen-studio/backup-tmp
STUDIO_BACKUP_GIT_REPO=/path/to/text-repository.git
RESTIC_REPOSITORY=/path/on/separate-storage/imagegen-studio
RESTIC_PASSWORD_FILE=/etc/imagegen-studio/restic.password
```

临时目录需预先创建，并容纳一份 SQLite 与对象池。Git 路径可省略。用同一账号及 restic 环境对新仓库执行一次 `restic init`，然后手动跑一次服务，确认仓库有带 `imagegen-studio` 标签的快照。

```bash
sudo systemctl daemon-reload
sudo systemctl start imagegen-studio-backup.service
sudo journalctl -u imagegen-studio-backup.service -n 30
sudo systemctl enable --now imagegen-studio-backup.timer
systemctl list-timers imagegen-studio-backup.timer
```

快照包括一致性数据库、当刻资产对象、待核对运行清单及可选 Git bundle。备份环境、服务配置和凭据由运维独立保存。每日快照的恢复点约为一天。 [restic 备份与路径说明](https://restic.readthedocs.io/en/stable/040_backup.html)

## 隔离恢复演练

```bash
export STUDIO_BACKUP_PYTHON=/opt/imagegen-studio/.venv/bin/python
# 在本会话中设置 RESTIC_REPOSITORY 和 RESTIC_PASSWORD_FILE。
bash deploy/backup/restore-restic.sh latest /path/to/isolated-data
```

恢复目标选一个新的空目录。已有本地快照可直接执行 `python -m imagegen_studio.backup restore-verify <snapshot-dir> <isolated-data-dir>`。报告包含 SQLite 完整性、外键、对象哈希、定稿谱系与待核对运行。可选的 `repo.bundle` 可用 Git 单独克隆到新目录。 [restic 恢复说明](https://restic.readthedocs.io/en/stable/050_restore.html)

在隔离服务的环境中设置 `STUDIO_DATA_DIR=/path/to/isolated-data`、`STUDIO_DISABLE_SCHEDULER=1`，用独立的本机监听端口和访问令牌启动工作台。检查 `/api/v1/health` 的 `scheduler_enabled` 为 `false`。打开版位定稿并核对原图 SHA-256、配方、参考分工、衍生来源和早期批注。

对报告中的每条 `pending_reconciliation_runs`，按运行时间、模型及有记录时的 CPA 请求 ID 核对网关日志。已出图的运行按原运行 ID 补录。其余运行由用户判断是否取消或继续。核对并处置这些运行后再恢复调度。
