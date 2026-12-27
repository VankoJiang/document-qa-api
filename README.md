# Document Q&A API (Volcengine Ark)

English | [简体中文](README.zh-CN.md)

A document Q&A service made for phone assistants. Send links to files or upload them, ask questions in plain language, and get a streamed answer with citations to the source.

- **Documents**: PDF (including scans), Word (.docx), PowerPoint (.pptx), Excel (.xlsx), TXT, Markdown, CSV, HTML
- **Images**: PNG, JPG, WebP
- **Web pages**: public links
- **Recordings**: MP3, WAV, M4A, AAC, up to 120 minutes each

Text is extracted from digital files on the server, without calling a model. Only scanned pages, images and recordings are sent to a model for recognition.

> **The code is open source, but the models are a paid cloud service.** Answers, scan recognition and transcription all run on Volcengine Ark, so you need your own API key and pay for what you use. Text extraction, search and the SQLite database run on your own server. It cannot run fully offline.
>
> This project is not affiliated with Volcengine. There is also a separate web app, [Document Q&A Plugin](https://github.com/VankoJiang/document-qa-plugin). It uses a different cloud service, and neither project depends on the other's code.

## Quick start

You need Python 3.10 or later and a [Volcengine Ark API key](https://docs.volcengine.com/docs/ark/chat-api?lang=zh) with the Doubao and DeepSeek models enabled. Recordings also need `ffmpeg`.

```bash
git clone https://github.com/VankoJiang/document-qa-api.git
cd document-qa-api
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

```bash
export ARK_API_KEY=your-ark-key
export DOCQA_API_KEYS=vendor-a:a-random-key-of-16-or-more-characters
.venv/bin/python -m docqa_api.server
```

The service runs at `http://127.0.0.1:8780`, with interactive API docs at `/docs`. `DOCQA_API_KEYS` holds the keys you give to callers: one per tenant, separated by commas. Tenants cannot see each other's files.

Error messages and location labels are in Chinese. Answers use the language of the question.

## Ask a question

```bash
curl -N http://127.0.0.1:8780/v1/chat \
  -H "Authorization: Bearer CALLER_KEY" -H "Content-Type: application/json" \
  -d '{
    "stream": true,
    "messages": [{"role": "user", "content": "Compare the payment terms of the two contracts"}],
    "files": [
      {"type": "doc", "name": "contract-a.pdf", "url": "https://example.com/a.pdf"},
      {"id": "file_already_submitted"}
    ]
  }'
```

| Field | Description |
|---|---|
| `messages` | Alternating user and assistant messages, starting and ending with user. The service does not store conversations, so send the full history each time |
| `messages[].files` | Files added in that turn. They stay available in later turns |
| `files` | Shorthand for the current turn's files. Each item has an `id`, or a `type` (`doc`, `link`, `audio`) and a `url` |
| `stream` | `false` by default |
| `max_tokens` | Maximum answer length, 4096 by default |
| `wait_seconds` | How long to wait for files, 60 by default. After that, the answer uses what has been read so far and `coverage` says so |

Streamed events, in order:

| Event | Content |
|---|---|
| `status` | `reading` (with the progress of each file) or `answering` |
| `delta` | A piece of the answer in `text` |
| `citations` | For each `[n]` in the answer: file name, location (page, slide, sheet or time) and source text. The source text is empty when the model looked at a scanned page directly |
| `done` | File states, how much of the material was covered, whether the answer was cut off, and token usage |
| `error` | `code` and `message`, if something fails while answering |

Without streaming, the response has the same information in `answer`, `citations`, `files`, `coverage`, `truncated` and `usage`. `usage` covers only the question and answer, not the recognition of scans and recordings.

## Read files early

Submit a file as soon as the user picks it. It is often ready by the time they finish typing.

| Endpoint | Purpose |
|---|---|
| `POST /v1/files` | Submit a link: `{"type": "doc", "url": "...", "name": "a.pdf"}` |
| `POST /v1/files/upload` | Upload a file: the body is the file content, and `X-File-Name` is the URL-encoded file name |
| `GET /v1/files/{id}` | Check progress. Questions can be asked once `askable` is `true` |
| `DELETE /v1/files/{id}` | Delete a file and its text |

Use the `id` in multi-turn conversations. Signed links change every time, so sending the `url` again processes the file again.

Scanned pages are recognised one by one. If there are only one or two, the model answers by looking at the pages directly instead of waiting, and `coverage.pages_viewed` gives their number. With three or more, the answer waits for recognition.

Recordings are split at pauses into pieces of up to 40 seconds, which are transcribed in parallel. Citations point to a time, estimated from the cut points and the amount of text, so it can be off by some seconds. Speakers are not told apart.

## Use it from an AI agent

The project includes a skill, [`skills/document-qa-api`](skills/document-qa-api/SKILL.md), that lets an agent ask about files, links and recordings through a running service. For Claude Code, copy it into your skills directory:

```bash
mkdir -p ~/.claude/skills && cp -R skills/document-qa-api ~/.claude/skills/
```

Set `DOCQA_KEY` to a caller key in the environment the agent runs in, then say something like "Use document-qa-api to compare these two contracts". For other agents, point them to `SKILL.md`. You can also run the script yourself; it needs only Python 3:

```bash
DOCQA_KEY=CALLER_KEY python3 skills/document-qa-api/scripts/docqa_api.py ask "What are the key points?" --file report.pdf
```

The script connects to `http://127.0.0.1:8780` by default. Set `DOCQA_API_URL` to use another address, with HTTPS if it is on another machine.

## Errors

All errors look like `{"error": {"code": "...", "message": "..."}}`. Common codes: `unauthorized`, `invalid_request`, `file_not_found`, `unsupported_type`, `file_too_large`, `file_encrypted`, `file_corrupted`, `page_empty`, `url_forbidden`, `url_unreachable`, `files_not_ready`, `model_busy`, `model_error`. If only some of the files fail, the question is still answered and the failed ones are listed in `coverage.skipped_files`.

## Settings

| Variable | Default | Description |
|---|---|---|
| `DOCQA_MODEL` | `doubao-seed-2-0-mini-260428` | Answers questions. Any other text model on Ark can be used |
| `DOCQA_FALLBACK_MODEL` | `deepseek-v4-1-flash-261214` | Used when the main model is busy, fails, or stays silent for 25 seconds. Set it to the main model to turn this off |
| `DOCQA_RECOGNIZE_MODEL` | `doubao-seed-2-0-mini-260428` | Reads scans, images and recordings. Must accept PDF and audio input |
| `DOCQA_DATA_DIR` | `data` | Data folder |
| `DOCQA_RETENTION_HOURS` | `72` | How long text is kept before it is deleted |
| `DOCQA_MAX_FILE_MB` | `200` | File size limit. Images are always limited to 10 MB |
| `DOCQA_MAX_FILES` | `20` | Files per conversation |
| `DOCQA_CONTEXT_CHARS` | `200000` | Most characters of source text sent to the model at once. Beyond that, only relevant passages are sent |
| `DOCQA_RECOGNIZE_WORKERS` | `6` | Scanned pages recognised at the same time |

## Cost

With the default models, a question about up to 30,000 Chinese characters of text costs about ¥0.0003–0.005. Scans cost about ¥0.0014 per page and recordings about ¥0.09 per hour. Long documents cost far more: see [the cost breakdown](docs/cost.md).

## Data and security

- Original files are deleted once processed. Only the extracted text is kept, and deleting a file removes it too.
- Source text is sent to Volcengine Ark when a question is asked. Scanned pages, images and recordings are sent as they are.
- Links to private network addresses are refused, including after redirects.
- The service listens only on your own machine by default. To offer it to others, put it behind an HTTPS gateway that limits request rates.

## Known limits

- Old .doc, .xls and .ppt files are not supported. Pictures and charts inside Office files are not read.
- Pages that need a login or load their text with scripts cannot be read.
- For very long material, passages are chosen by keywords and related terms, so some content may be missed. `coverage.complete` is then `false`.
- Transcripts are made by a model and may get names and numbers wrong, so do not rely on them word for word. Models are also poor at counting items, so check such answers.
- Recordings of one to two hours, noisy meetings, very large files and many simultaneous users have not been tested yet.
- It uses SQLite on one machine and does not support several instances. There is no built-in rate limiting or usage reporting.

## Tests

The automated tests use a simulated Ark service and cost nothing:

```bash
.venv/bin/python -m unittest
```

With the service running, check it against the real models (small cost):

```bash
DOCQA_KEY=CALLER_KEY .venv/bin/python scripts/live_check.py
```

Compare models on accuracy, speed and cost:

```bash
ARK_API_KEY=your-ark-key .venv/bin/python scripts/compare_models.py
```

## License

[MIT](LICENSE)
