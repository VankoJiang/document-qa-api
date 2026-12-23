"""HTTP layer. Run: python -m docqa_api.server"""
import argparse
import hashlib
import hmac
import json
import logging
import os
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal, Optional
from urllib.parse import unquote

import anyio.to_thread
from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, model_validator

from .ark import Ark
from .config import ApiError, Settings
from .service import Service, public

log = logging.getLogger("docqa")
MAX_JSON = 2 * 1024 * 1024


class UrlFile(BaseModel):
    type: Literal["doc", "link", "audio"] = Field(description="doc 文档或图片，link 网页，audio 录音")
    url: str = Field(max_length=4096)
    name: Optional[str] = Field(None, max_length=300, description="带扩展名的文件名；链接里没有扩展名时必填")


class FileRef(BaseModel):
    id: Optional[str] = Field(None, max_length=64, description="已提交文件的 id；与 type、url 二选一")
    type: Optional[Literal["doc", "link", "audio"]] = None
    url: Optional[str] = Field(None, max_length=4096)
    name: Optional[str] = Field(None, max_length=300)

    @model_validator(mode="after")
    def one_source(self):
        if bool(self.id) == bool(self.url) or (self.url and not self.type):
            raise ValueError("每个文件请只提供 id，或同时提供 type 和 url")
        return self


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=20000)
    files: list[FileRef] = Field(default_factory=list, max_length=100, description="这一轮新增的文件，后续轮次继续有效")


class ChatRequest(BaseModel):
    messages: list[Message] = Field(min_length=1, max_length=100)
    files: list[FileRef] = Field(default_factory=list, max_length=100, description="等同于写在最后一条消息里")
    stream: bool = False
    max_tokens: int = Field(4096, ge=1, le=16384)
    wait_seconds: float = Field(60, ge=0, le=300, description="最多等文件处理多久；超时后用已读完的部分回答")

    @model_validator(mode="after")
    def turns(self):
        if any(item.role != ("user" if i % 2 == 0 else "assistant") for i, item in enumerate(self.messages)) \
                or len(self.messages) % 2 == 0:
            raise ValueError("messages 须由 user 和 assistant 交替组成，并以 user 开头和结尾")
        if not self.messages[-1].content.strip():
            raise ValueError("最后一条消息不能为空")
        return self


def create_app(settings):
    @asynccontextmanager
    async def lifespan(app):
        anyio.to_thread.current_default_thread_limiter().total_tokens = 200
        app.state.service = Service(settings)
        yield
        app.state.service.close()

    app = FastAPI(title="文档问答 API", version="0.1.0", lifespan=lifespan)
    bearer = HTTPBearer(auto_error=False)

    def tenant(credentials: Annotated[Optional[HTTPAuthorizationCredentials], Depends(bearer)]):
        given = credentials.credentials.encode() if credentials else b""
        found = None
        for key, name in settings.api_keys.items():
            if hmac.compare_digest(key.encode(), given):
                found = name
        if not found:
            raise ApiError("unauthorized", "API Key 无效。", 401)
        return found

    Tenant = Annotated[str, Depends(tenant)]

    @app.exception_handler(ApiError)
    async def known(request, error):
        return JSONResponse(error.body(), error.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, error):
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"] if part != "body")
        message = first["msg"].removeprefix("Value error, ")
        return JSONResponse(ApiError("invalid_request", f"{where}：{message}" if where else message).body(), 400)

    @app.exception_handler(Exception)
    async def unknown(request, error):
        return JSONResponse(ApiError("internal_error", "服务内部错误。").body(), 500)

    @app.middleware("http")
    async def limit_json(request: Request, call_next):
        if request.method == "POST" and request.url.path != "/v1/files/upload":
            length = request.headers.get("content-length", "")
            if not length.isdigit():
                return JSONResponse(ApiError("length_required", "请求须带 Content-Length。").body(), 411)
            if int(length) > MAX_JSON:
                return JSONResponse(ApiError("request_too_large", "请求过大。").body(), 413)
        return await call_next(request)

    @app.get("/healthz", summary="健康检查")
    def health():
        return {"status": "ok"}

    @app.post("/v1/files", status_code=202, summary="提交链接并开始预读")
    def add_file(body: UrlFile, tenant: Tenant, request: Request):
        return public(request.app.state.service.add_url(tenant, body.type, body.url, body.name))

    @app.post("/v1/files/upload", status_code=202, summary="直接上传文件并开始预读", openapi_extra={"requestBody": {
        "required": True, "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
    async def upload(request: Request, tenant: Tenant,
                     x_file_name: Annotated[str, Header(max_length=2000, description="URL 编码后的文件名，须带扩展名")]):
        service, size, sha = request.app.state.service, 0, hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=Path(settings.data_dir) / "raw", prefix="upload-", delete=False) as target:
            path = Path(target.name)
        try:
            async with await anyio.open_file(path, "wb") as target:
                async for block in request.stream():
                    size += len(block)
                    if size > settings.max_file_bytes:
                        raise ApiError("file_too_large", f"文件超过 {settings.max_file_bytes // 1048576} MB 上限。", 413)
                    sha.update(block)
                    await target.write(block)
            if not size:
                raise ApiError("file_empty", "文件为空。")
            row = await anyio.to_thread.run_sync(service.add_upload, tenant, unquote(x_file_name), path, sha.hexdigest())
            return public(row)
        finally:
            path.unlink(missing_ok=True)

    @app.get("/v1/files/{file_id}", summary="查询处理进度")
    def get_file(file_id: str, tenant: Tenant, request: Request):
        return public(request.app.state.service.file(tenant, file_id))

    @app.delete("/v1/files/{file_id}", summary="删除文件及其文字")
    def delete_file(file_id: str, tenant: Tenant, request: Request):
        request.app.state.service.delete(tenant, file_id)
        return {"id": file_id, "deleted": True}

    @app.post("/v1/chat", summary="根据文件回答问题")
    def chat(body: ChatRequest, tenant: Tenant, request: Request):
        messages = [item.model_dump(exclude_none=True) for item in body.messages]
        messages[-1]["files"] += [item.model_dump(exclude_none=True) for item in body.files]
        events = request.app.state.service.chat(tenant, messages, body.max_tokens, body.wait_seconds)
        if body.stream:
            # Fetch the first event now so that bad requests still get a proper HTTP status.
            first = next(events)
            return StreamingResponse(sse(first, events), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        result = {"answer": ""}
        for event, data in events:
            if event == "delta":
                result["answer"] += data["text"]
            elif event in ("citations", "done"):
                result.update(data)
        return result

    return app


def sse(first, events):
    def line(event, data):
        return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
    try:
        yield line(*first)
        for event, data in events:
            yield ": ping\n\n" if event == "ping" else line(event, data)
    except ApiError as error:
        yield line("error", error.body()["error"])
    except Exception:
        log.exception("chat failed")
        yield line("error", {"code": "internal_error", "message": "服务内部错误。"})


def main():
    import uvicorn
    parser = argparse.ArgumentParser(description="文档问答 API（火山方舟版）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8780)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings.from_env()
    ark = Ark(settings)
    try:
        ark.check()
    except ApiError as error:
        raise SystemExit(f"启动失败：{error.message}")
    finally:
        ark.close()
    uvicorn.run(create_app(settings), host=args.host, port=args.port)
    # Do not wait for page or audio requests still in flight; they resume at the next start.
    logging.shutdown()
    os._exit(0)


if __name__ == "__main__":
    main()
