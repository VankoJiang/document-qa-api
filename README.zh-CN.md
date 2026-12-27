# 文档问答 API（火山方舟版）

[English](README.md) | 简体中文

给手机助手用的文档问答服务：传入文件链接或直接上传，用自然语言提问，流式返回答案和原文引用。

- **文档**：PDF（含扫描件）、Word（.docx）、PPT（.pptx）、Excel（.xlsx）、TXT、Markdown、CSV、HTML
- **图片**：PNG、JPG、WebP
- **网页**：公开网页链接
- **录音**：MP3、WAV、M4A、AAC，单次最长 120 分钟

电子版文件在服务器上直接提取文字，不调用模型；只有扫描页、图片和录音才交给模型识别。

> **代码开源，但背后的模型是收费的云服务。** 回答、扫描识别和录音转写都由火山方舟完成，需要自备 API Key，并按用量付费。文字提取、检索和 SQLite 数据库在你自己的服务器上运行。目前不能完全离线使用。
>
> 本项目与火山引擎没有关联。另有一个独立的网页版项目：[文档问答插件](https://github.com/VankoJiang/document-qa-plugin)，两者使用不同的云服务，代码互不依赖。

## 启动

需要 Python 3.10 以上，以及已开通豆包和 DeepSeek 模型的[火山方舟 API Key](https://docs.volcengine.com/docs/ark/chat-api?lang=zh)。处理录音还需要安装 `ffmpeg`。

```bash
git clone https://github.com/VankoJiang/document-qa-api.git
cd document-qa-api
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

```bash
export ARK_API_KEY=你的方舟密钥
export DOCQA_API_KEYS=vendor-a:至少16位的随机密钥
.venv/bin/python -m docqa_api.server
```

服务地址是 `http://127.0.0.1:8780`，可交互的接口文档在 `/docs`。`DOCQA_API_KEYS` 是发给调用方的密钥，每个租户一个，多个用逗号分隔，租户之间看不到彼此的文件。

## 提问

```bash
curl -N http://127.0.0.1:8780/v1/chat \
  -H "Authorization: Bearer 调用方密钥" -H "Content-Type: application/json" \
  -d '{
    "stream": true,
    "messages": [{"role": "user", "content": "对比两份合同的付款条款"}],
    "files": [
      {"type": "doc", "name": "合同A.pdf", "url": "https://example.com/a.pdf"},
      {"id": "file_已提交的文件"}
    ]
  }'
```

| 字段 | 说明 |
|---|---|
| `messages` | user、assistant 交替，以 user 开头和结尾。服务不保存对话，每次传完整历史 |
| `messages[].files` | 该轮新增的文件，后续轮次继续有效 |
| `files` | 当前轮文件的简写。每项为 `id`，或 `type`（`doc`、`link`、`audio`）加 `url` |
| `stream` | 默认 `false` |
| `max_tokens` | 答案长度上限，默认 4096 |
| `wait_seconds` | 最多等文件处理多久，默认 60；超时后用已读完的部分回答，`coverage` 会注明 |

流式事件依次为：

| 事件 | 内容 |
|---|---|
| `status` | `reading`（含每个文件的进度）或 `answering` |
| `delta` | 答案文字片段 `text` |
| `citations` | 答案中 `[n]` 对应的文件名、位置（页、幻灯片、工作表、时间点）和原文；直接看扫描页回答时原文为空 |
| `done` | 文件状态、资料覆盖情况、是否截断、token 用量 |
| `error` | 生成中途出错时的 `code` 和 `message` |

非流式返回同样的内容：`answer`、`citations`、`files`、`coverage`、`truncated`、`usage`。`usage` 只含问答本身，不含扫描页和录音识别。

## 预读：让用户感觉更快

用户一选中文件就提交，等问题打完时通常已经读好。

| 接口 | 用途 |
|---|---|
| `POST /v1/files` | 提交链接：`{"type": "doc", "url": "...", "name": "a.pdf"}` |
| `POST /v1/files/upload` | 上传文件：请求体为文件内容，`X-File-Name` 为 URL 编码后的文件名 |
| `GET /v1/files/{id}` | 查询进度；`askable` 为 `true` 时即可提问 |
| `DELETE /v1/files/{id}` | 删除文件及其文字 |

多轮对话请用 `id`。带签名的链接每次都不同，重复传 `url` 会重复处理。

扫描页会逐页识别成文字。只有一两页时，不等识别完，先让模型直接看页面回答，`coverage.pages_viewed` 是直接看的页数；三页以上时等识别完再回答。

录音在停顿处切成不超过 40 秒的小段，同时转写。回答能引用到时间点；时间按切点和字数推算，可能有几秒误差。不区分说话人。

## 给 AI agent 使用

项目自带一个 skill：[`skills/document-qa-api`](skills/document-qa-api/SKILL.md)。agent 可以用它通过已启动的服务，对文件、链接和录音提问。在 Claude Code 中使用时，把它复制到 skills 目录：

```bash
mkdir -p ~/.claude/skills && cp -R skills/document-qa-api ~/.claude/skills/
```

在 agent 的运行环境里把 `DOCQA_KEY` 设为调用方密钥，然后说“用 document-qa-api 对比这两份合同”即可。其他 agent 可以直接读取 `SKILL.md`。也可以自己运行脚本，只需要 Python 3：

```bash
DOCQA_KEY=调用方密钥 python3 skills/document-qa-api/scripts/docqa_api.py ask "有哪些要点？" --file report.pdf
```

脚本默认连接 `http://127.0.0.1:8780`。服务在其他地址时请设置 `DOCQA_API_URL`，跨机器访问请使用 HTTPS。

## 错误

统一格式为 `{"error": {"code": "...", "message": "..."}}`。常见 `code`：`unauthorized`、`invalid_request`、`file_not_found`、`unsupported_type`、`file_too_large`、`file_encrypted`、`file_corrupted`、`page_empty`、`url_forbidden`、`url_unreachable`、`files_not_ready`、`model_busy`、`model_error`。多个文件中有个别失败时仍会回答，失败的列在 `coverage.skipped_files`。

## 设置

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `DOCQA_MODEL` | `doubao-seed-2-0-mini-260428` | 回答问题的模型，可换成方舟上的其他文本模型 |
| `DOCQA_FALLBACK_MODEL` | `deepseek-v4-1-flash-261214` | 主模型繁忙、出错或 25 秒没有回应时改用它；与主模型相同则不切换 |
| `DOCQA_RECOGNIZE_MODEL` | `doubao-seed-2-0-mini-260428` | 识别扫描页、图片和录音的模型，需支持 PDF 和音频输入 |
| `DOCQA_DATA_DIR` | `data` | 数据目录 |
| `DOCQA_RETENTION_HOURS` | `72` | 文字保留时长，到期自动删除 |
| `DOCQA_MAX_FILE_MB` | `200` | 单文件上限；图片固定为 10 MB |
| `DOCQA_MAX_FILES` | `20` | 一次对话的文件数上限 |
| `DOCQA_CONTEXT_CHARS` | `200000` | 一次最多发给模型的资料字数；超出后只选相关段落 |
| `DOCQA_RECOGNIZE_WORKERS` | `6` | 同时识别的扫描页数 |

## 成本

按默认模型，资料在 3 万字以内时，每次提问约 0.0003–0.005 元；扫描件约 0.0014 元/页，录音约 0.09 元/小时。长文档明显更贵，详见[成本核算](docs/cost.zh-CN.md)。

## 数据与安全

- 原文件处理完即删除，只保留提取的文字。删除文件会同时清除文字。
- 提问时，资料文字会发送给火山方舟；扫描页、图片和录音会发送原内容。
- 下载链接时拒绝内网地址，重定向后也会重新检查。
- 服务默认只监听本机。对外提供时请放在 HTTPS 网关后面，并在网关限流。

## 已知限制

- 不支持旧版 .doc、.xls、.ppt；不读取 Office 文件里的图片和图表。
- 需要登录或靠脚本加载正文的网页无法读取。
- 超长资料按关键词和扩展词挑选段落，可能漏掉内容，`coverage.complete` 会是 `false`。
- 录音由模型转写，可能听错人名和数字，不适合要求逐字准确的场景。模型不擅长统计条数，这类回答需要核对。
- 一到两小时的录音、嘈杂的会议、超大文件和大量用户同时使用，都还没有测试过。
- 使用单机 SQLite，暂不支持多实例；没有内置限流和用量统计。

## 测试

自动测试使用模拟的方舟服务，不产生费用：

```bash
.venv/bin/python -m unittest
```

服务启动后，可用真实模型验收，会产生少量费用：

```bash
DOCQA_KEY=调用方密钥 .venv/bin/python scripts/live_check.py
```

对比不同模型的正确率、速度和费用：

```bash
ARK_API_KEY=方舟密钥 .venv/bin/python scripts/compare_models.py
```

## 许可证

[MIT](LICENSE)
