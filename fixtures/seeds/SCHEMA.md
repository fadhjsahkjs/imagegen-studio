# 种子包格式 v1

```text
fixtures/seeds/
  schema.json
  luna_veil_sample/
    manifest.json
    images/
      locked-anchor.png
      hand-pose.png
      a1.png
      …
```

[JSON Schema（Draft 2020-12）](schema.json) 定义 `manifest.json` 的字段、必填项、类型及枚举。用 UTF-8 保存。主键为稳定字符串，显示名可以使用中文。修订、运行、成图和批注的时间采用带时区的 ISO 8601，样例以 UTC 的 `Z` 结尾。数据库导入时统一为 UTC。

| 清单字段 | 内容 |
|---|---|
| `projects`、`subjects`、`directions`、`slots`、`branches` | 从大项目到分支，每一级引用直接上级。方向有 `active/rejected/final` 三种状态。小项目审批默认关闭，版位的 `null` 继承上级，阈值 `0` 关闭版位的批量审批阈值。 |
| `revisions` | 按分支的正整数 `seq` 标识顺序，`parent_id` 可为空。父修订可来自同版位其他分支，父链必须无环。`refs` 数组下标即顺序，每项含 SHA、角色和分工。已绑定修订需要基准字面请求。 |
| `runs` | 每项含修订 ID、完整字面请求、预计张数、状态和时间。运行实际请求与基准请求可使用不同模型，提示词和文件顺序必须与该修订一致。 |
| `images` | 每次候选以独立 ID 记录，包含版位、运行、零基序号、资产 SHA、来源及判定。成功运行必须收齐产物。版位的 `final_image_id` 指向同版位的一张未淘汰图。 |
| `annotations` | 整图、框选或钉点批注，含作者和 `user/agent` 身份。W3C JSON 的目标是成图 ID，框选用 `xywh=pixel:x,y,w,h`，点为 1×1 像素。 |
| `files` | 每项含 `images/` 下相对路径、小写 SHA-256、字节数、MIME、宽高。v1 种子包使用 PNG。清单中的路径与 SHA 各自唯一，同一资产可由多个修订或成图引用。 |

JSON 生图的字面请求使用 `endpoint`、`encoding: "json"` 和 `body`。编辑用 `encoding: "multipart"` 与有序 `parts`，文本项为 `{name, value}`，文件项为 `{name: "image[]", asset_sha, filename, mime}`。同名文件项可以重复。编辑请求恰有一个 `model` 和一个 `prompt`，种子未指定 `n` 时按一张校验。

`imagegen_studio.seeds.load_seed(path)` 还校验跨表引用、父链、字面请求与修订的一致性、批注坐标及实际 PNG 文件的字节数、尺寸与 SHA-256。需要换成真实小图时，原样放入 PNG 文件，更新清单的文件条目和所有对应 `asset_sha`，按实际构图调整批注坐标后运行加载器。已有历史请使用新的种子包保存。

露娜样例的图片、运行和定稿均为演示数据。运行 `python scripts/generate_sample_seed.py` 可重新生成该样例和 JSON Schema。
