# Imagegen Studio（生图工作台）

面向个人与 AI Agent 协作的自托管单用户生图工作台（FastAPI + SQLite + React / TypeScript / Vite）。  
聚焦四个核心工程问题：**防重复扣费的字面发图引擎、完整可追溯的修订与衍生谱系、1:1 原像素精审与同尺度验脸对比、以及一致热备与存量迁移**。

---

## 0.2.0 更新

- 已安装 0.2.0 的客户端可用 `art update --check` 查询 NAS 版本，用 `art update` 校验签名并更新。首次从 0.1.0 升级请参考 [Windows 安装与发布指南](docs/dual-machine-setup.md)。
- `art resume` 接续最近的创作上下文，`art handoff` 记录讨论摘要，`art branch` 管理分支。任务指派只用于提示，生成委托显示实际运行结果。
- 队列支持按运行 ID 批量取消，多个方案可共用来源修订。已发送请求不自动重发。
- 预览可一键复制长边最多 960 像素的无批注 PNG。审图组可直接进入精审和双图对比。
- 更新服务端前备份数据库。首次启动会将数据库升级到版本 5，老版本回退应使用升级前备份。

### 从 0.1.0 首次更新到 0.2.0

已配置工作台地址和令牌的 Windows 设备，可在当前 `art` 所在的终端环境中执行下面的命令。脚本从此仓库的 `v0.2.0` 标签获取，安装包由配置的 NAS 通过已认证接口提供。此处的哈希只适用于这一份签发的发行包，重新构建的同版本 wheel 不应沿用。

```powershell
.\scripts\install-art.ps1 -Version 0.2.0 -Sha256 931f812637fa48a1261ed711c4c187962144b4e1e6454e2d5eb25dbab89d2964
art resume --json
```

以后运行 `art update --check` 可只检查版本，运行 `art update` 即可更新。

## 核心能力

- **字面请求与防重发保险丝**
  - 原样冻结并透传 `/v1/images/generations`（JSON）与 `/v1/images/edits`（按序 `multipart/form-data`），支持参考图顺位与分工句记录。
  - 单节点异步调度，默认每模型并发 4 路、全站最多 6 个生成任务、自动重试 `0` 次；遇到断开/超时/停止词或进程重启后状态进入 `unknown`（结果未知），绝不自动重发，支持人工原图补录（`reconcile`）与单独无凭据补取图片 URL。
  - 支持按项目/小项目或版位开启批量审批门控。
- **暗房 / 美术馆双主题工作台 UI**
  - 默认深炭灰暗房主题，支持一键切换暖灰浅色主题并持久化；支持顶栏 `#短ID` 跨实体快跳（成图 / 运行 / 审图组 / 版位 / 资产）与 `?` 快捷键表。
  - **收件箱**：3 秒活动态短轮询（空闲零轮询 + 切回窗口自动刷新），聚合审图组（含 CSP/sandbox 隔离整页 HTML 预览）、待审批与结果未知卡片。
  - **版位工作台**：网格（仅拉 WebP 缩略图、hover/选中操作条 + `P/X/F` 快捷键）、精审（OpenSeadragon 1:1 原像素按需加载、翻图保持视口、W3C 原图坐标整图/框选/钉点批注与作者分色）、对比（并排/卷帘、`face_roi` 同尺度锁定锚点对齐、中文词级 Diff 与运行参数差异）。
  - **配方与衍生谱系抽屉**：自动高亮提示词中的 `参考图1/2` 序号并与参考图卡片双向联动、缺失序号标红；网页端可「只改提示词直发」或「换图/调参委托给 Agent」；支持拖拽导入外部修图的多父衍生谱系。
- **资产库、频谱检查与后处理工具**
  - 内容寻址（SHA-256）去重对象池、EXIF 方向统一、UTF-8 `iTXt` PNG 元数据无损导出、资产反向引用查询与旧图目录索引。
  - 内置独立子进程限时的 2D FFT 高频频谱检测面板与 5 个本地后处理脚本（`scripts/postprocess/`：`crop`、`paste_back`、`pad`、`blur_head`、`chroma`）。
- **CLI、存量迁移与一致热备**
  - 提供 `art` CLI（支持 `--json` 机器可读输出与明确退出码）供本地与 Agent 自动化调用。
  - 支持只读扫描历史生图目录（`art import scan / apply / rollback`）、SQLite Online Backup API 一致快照 + 隔离恢复校验 + `restic` / `systemd` 备份模板。

---

## 目录结构

```text
├── src/imagegen_studio/   # FastAPI 后端、调度引擎、SQLite 迁移、CLI、内置假网关、备份与迁移模块
├── frontend/              # React + TypeScript + Vite 前端源码（生产产物输出至 frontend/dist）
├── scripts/
│   ├── postprocess/       # 本地无损后处理脚本（裁剪、贴回、补边、头部模糊、色键）
│   └── git_sync/          # 私有裸仓库初始化与 Windows SessionStart 同步脚本
├── deploy/                # 服务端环境变量模板、systemd 服务/定时备份与 restic 恢复脚本
├── docs/                  # 渠道手册、多机接入指南、迁移与隔离恢复手册
├── fixtures/seeds/        # 合成示例种子包与 JSON Schema
└── tests/                 # 后端验收测试（pytest）与浏览器端到端测试（Playwright）
```

---

## 本机快速启动

### 环境要求

- Python `>= 3.11`
- Node.js `>= 20`（用于构建前端与运行 Playwright）

### 1. 安装后端依赖与 `art` CLI

```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install -e ".[test]"
```

### 2. 构建前端静态产物

```bash
npm ci
npm run build
```

构建完成后静态资源会输出到 `frontend/dist/`。

### 3. 配置环境变量并启动服务

参考 [deploy/studio.env.example](deploy/studio.env.example)，在当前终端设置必需变量（PowerShell 示例）：

```powershell
$env:STUDIO_DATA_DIR = ".\data"
$env:STUDIO_FRONTEND_DIST_DIR = ".\frontend\dist"
$env:STUDIO_CPA_ORIGIN = "http://127.0.0.1:8317"
$env:STUDIO_CPA_API_KEY = "<your-cpa-api-key>"
$env:STUDIO_USER_TOKEN = "<your-web-login-token>"
$env:STUDIO_AGENT_TOKEN = "<your-agent-api-token>"

uvicorn imagegen_studio.server.app:create_app --factory --host 127.0.0.1 --port 8765 --workers 1
```

> 服务采用单 worker 进程写入 SQLite（WAL 模式）与对象池，请始终保持 `--workers 1`。  
> 启动后访问 `http://127.0.0.1:8765`，使用 `STUDIO_USER_TOKEN` 登录网页工作台；CLI 与 Agent 使用 `STUDIO_AGENT_TOKEN`。

---

## 运行验收测试

所有自动化测试均使用内置的本地真实 TCP 假网关（`imagegen_studio.fake_gateway`），**不会产生任何外部 API 调用或费用**。

```bash
# 后端全量验收测试
pytest -q tests/acceptance

# 浏览器端到端测试（需先执行 npm run build 且安装 Chromium）
npx playwright install chromium
npx playwright test
```

---

## 进阶文档

- [渠道手册与假网关说明](docs/channel-handbook.md)
- [服务端部署与多机接入指南](docs/dual-machine-setup.md)
- [存量旧图迁移与隔离恢复手册](docs/migration-and-backup.md)
- [示例种子包 Schema 说明](fixtures/seeds/SCHEMA.md)
