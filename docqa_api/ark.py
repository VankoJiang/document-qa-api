"""Volcengine Ark client. Replace this module to use another model provider."""
import base64
import json
import logging
import time
from pathlib import Path

import httpx

from .config import ApiError

log = logging.getLogger("docqa")
INLINE_AUDIO = 10 * 1024 * 1024
RETRY = {429, 500, 502, 503, 504}
FIRST_WORDS = 25  # seconds to wait before trying the fallback model


class Ark:
    def __init__(self, settings):
        self.model, self.recognize_model = settings.model, settings.recognize_model
        self.fallback_model = settings.fallback_model
        self.http = httpx.Client(base_url=settings.ark_base_url, headers={"Authorization": f"Bearer {settings.ark_api_key}"},
                                 timeout=httpx.Timeout(300, connect=10),
                                 limits=httpx.Limits(max_connections=100, max_keepalive_connections=20))

    def close(self):
        self.http.close()

    def body(self, messages, max_tokens, stream, model=None):
        body = {"model": model or self.model, "messages": messages, "max_tokens": max_tokens, "stream": stream,
                "temperature": 0.2, "thinking": {"type": "disabled"}}
        if stream:
            body["stream_options"] = {"include_usage": True}
        return body

    def open(self, method, path, *, stream=False, attempts=3, **options):
        for attempt in range(attempts):
            last = attempt == attempts - 1
            try:
                response = self.http.send(self.http.build_request(method, path, **options), stream=stream)
            except httpx.TransportError:
                if last:
                    raise ApiError("model_unavailable", "暂时无法连接模型服务。", 502) from None
            else:
                if response.status_code < 400:
                    return response
                try:
                    response.read()
                except httpx.TransportError:
                    pass
                finally:
                    response.close()
                if response.status_code not in RETRY or last:
                    raise self.error(response)
            time.sleep(0.5 * 3 ** attempt)

    @staticmethod
    def error(response):
        try:
            code = str(response.json()["error"].get("code") or response.status_code)
        except (ValueError, KeyError, TypeError, AttributeError, httpx.ResponseNotRead):
            code = str(response.status_code)
        if response.status_code == 429:
            return ApiError("model_busy", "模型服务繁忙，请稍后重试。", 503)
        if response.status_code in (401, 403):
            return ApiError("model_auth", f"模型服务鉴权失败（{code[:80]}），请检查服务端的 ARK_API_KEY。", 502)
        return ApiError("model_error", f"模型服务返回错误（{code[:80]}）。", 502)

    def check(self):
        """Fail early on a bad key. Listing files is free."""
        try:
            self.open("GET", "/files", params={"limit": 1}, attempts=2)
        except ApiError as error:
            if error.code == "model_auth":
                raise

    def complete(self, messages, max_tokens=4096, model=None, timeout=300, attempts=3):
        """Returns (text, finish_reason, usage)."""
        response = self.open("POST", "/chat/completions", json=self.body(messages, max_tokens, False, model),
                             attempts=attempts, timeout=httpx.Timeout(timeout, connect=10))
        try:
            data = response.json()
            choice = data["choices"][0]
            return choice["message"].get("content") or "", choice.get("finish_reason"), data.get("usage") or {}
        except (ValueError, KeyError, IndexError, TypeError):
            raise ApiError("model_error", "模型服务返回的数据无法识别。", 502) from None

    def stream(self, messages, max_tokens=4096, model=None):
        """Yields ("text", str), then ("end", (finish_reason, usage)).

        Without an explicit model, a busy or slow model is replaced before any text was sent.
        """
        backup = self.fallback_model if not model and self.fallback_model != self.model else None
        started = False
        try:
            for item in self.stream_one(messages, max_tokens, model or self.model, FIRST_WORDS if backup else 120, 1 if backup else 3):
                started = True
                yield item
            return
        except ApiError as error:
            if started or not backup or error.code == "model_auth":
                raise
            log.warning("%s failed (%s), using %s", self.model, error.code, backup)
        yield from self.stream_one(messages, max_tokens, backup, 60, 2)

    def stream_one(self, messages, max_tokens, model, timeout, attempts):
        response = self.open("POST", "/chat/completions", stream=True, attempts=attempts, json=self.body(messages, max_tokens, True, model),
                             timeout=httpx.Timeout(timeout, connect=10))
        reason, usage, finished = None, {}, False
        try:
            for line in response.iter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    finished = True
                    break
                data = json.loads(payload)
                if data.get("error"):
                    raise ApiError("model_error", "模型服务在生成过程中出错。", 502)
                usage = data.get("usage") or usage
                for choice in data.get("choices") or []:
                    reason = choice.get("finish_reason") or reason
                    text = (choice.get("delta") or {}).get("content")
                    if text:
                        yield "text", text
        except (httpx.TransportError, ValueError):
            raise ApiError("model_interrupted", "模型回答中断，请重试。", 502) from None
        finally:
            response.close()
        if not finished and not reason:
            raise ApiError("model_interrupted", "模型回答中断，请重试。", 502)
        yield "end", (reason, usage)

    def upload(self, path, name, mime):
        """Upload a file that Ark deletes after a day, and wait until it is usable."""
        with open(path, "rb") as source:
            data = self.open("POST", "/files", attempts=1, files={"file": (name, source, mime)},
                             data={"purpose": "user_data", "expire_at": str(int(time.time()) + 86400 + 300)}).json()
        remote, deadline = data["id"], time.monotonic() + 300
        while data.get("status") == "processing" and time.monotonic() < deadline:
            time.sleep(1)
            data = self.open("GET", f"/files/{remote}").json()
        if data.get("status") != "active":
            self.delete(remote)
            raise ApiError("audio_failed", "模型服务无法处理该音频。")
        return remote

    def delete(self, remote):
        """Best effort: Ark also expires the file by itself."""
        try:
            self.open("DELETE", f"/files/{remote}", attempts=2)
        except ApiError:
            pass


def encoded(path):
    return base64.b64encode(Path(path).read_bytes()).decode()


def pdf_part(path):
    return {"type": "file", "file": {"file_data": f"data:application/pdf;base64,{encoded(path)}", "filename": "page.pdf"}}


def image_part(path, mime):
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded(path)}"}}


def audio_part(path, ext, remote):
    if remote:
        return {"type": "input_audio", "input_audio": {"file_id": remote}}
    return {"type": "input_audio", "input_audio": {"data": encoded(path), "format": ext.lstrip(".")}}
