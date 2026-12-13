# 渠道手册

下表是 M0 字面请求和本地假网关示例。目标 CPA 网关的 origin、真实模型 ID、尺寸档位、数量上限、返回形态和错误证据待接入后补录。

| 项目 | JSON 生图 | Multipart 编辑 |
|---|---|---|
| 端点 | `POST /v1/images/generations` | `POST /v1/images/edits` |
| Content-Type | `application/json` | `multipart/form-data`，由 HTTP 库生成 boundary |
| 字面请求 | `encoding: "json"`，用 `body` 保存原字段和值 | `encoding: "multipart"`，用 `parts` 数组保存每一项 |
| 常用字段 | `model`、`prompt`、`size`、`n` | 文本字段按到达顺序传送，每张参考图使用一个同名 `image[]` 文件 part |

```json
{
  "endpoint": "/v1/images/generations",
  "encoding": "json",
  "body": {"model": "sample-image-v1", "prompt": "露娜抬手掀起头纱。", "size": "256x256", "n": 1}
}
```

```json
{
  "endpoint": "/v1/images/edits",
  "encoding": "multipart",
  "parts": [
    {"name": "model", "value": "sample-image-v1"},
    {"name": "prompt", "value": "第一张锁定脸型，第二张只参考抬手姿势。"},
    {"name": "image[]", "asset_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "filename": "anchor.png", "mime": "image/png"},
    {"name": "image[]", "asset_sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "filename": "pose.png", "mime": "image/png"},
    {"name": "size", "value": "256x256"}
  ]
}
```

文件 SHA 对应工作台已登记的原字节。修订中逐项写角色和分工，并保持与请求的文件 part 同序。提示词和字段由调用者确定。真实渠道确认某个参数可以省略时，字面请求保留该省略。

默认每个模型最多并发 4 个生成请求，整个工作台同时处理最多 6 个生成任务（含落图），由 `STUDIO_DEFAULT_MODEL_POLICY`、`STUDIO_MODEL_POLICIES` 和 `STUDIO_MAX_CONCURRENCY` 控制。并发以运行计，单次请求中的张数 `n` 不会被拆分。自动生成重试初始为 0。只有网关明确未受理、结构化错误命中配置且有剩余次数时，发送器才可重试。停止词 `submission outcome is unknown` 和 `upstream request failed` 优先。请求可能已送达后的断开、读超时或服务重启，按结果未知停下。拿到图片 URL 后，使用独立的无认证 GET 取图，取图中断只补取已知产物。工作台记录模型、时间、耗时、`usage` 和可得的 CPA 请求 ID。

### 本地假网关

安装项目的 `test` 依赖后，可运行 `python -m imagegen_studio.fake_gateway --log-dir .pytest_cache/fake-cpa --port 0`，或在测试中使用 `running_gateway(tmp_path / "fake-cpa")`。监听地址为本机回环。服务从 `X-Fake-Scenario`、模型映射、同名场景模型、队列、默认场景依次选用剧本。POST `/__fake/scenario` 一次替换队列、模型映射和默认场景，例如

```json
{
  "queue": [{"kind": "rate_limit_429", "retry_after": 3}, "b64"],
  "by_model": {
    "slow-url": {"kind": "slow", "delay_seconds": 0.8, "result": "url", "download": "disconnect"},
    "stop-on-429": {"kind": "rate_limit_429", "stop_phrase": "submission outcome is unknown"}
  },
  "default": "b64"
}
```

`download` 可选 `ok`、`fail`、`disconnect`。用 GET `/__fake/requests` 和 `/__fake/downloads` 查看独立请求日志，用 POST `/__fake/reset` 清空两份日志和剧本。每次生图 POST 的日志先写盘，再发响应或断开。
