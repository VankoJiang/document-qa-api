"""Command-line client for the Document Q&A API. Needs only Python 3.

DOCQA_KEY       caller key, one of the keys in the server's DOCQA_API_KEYS
DOCQA_API_URL   service address, http://127.0.0.1:8780 by default
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

AUDIO = {".mp3", ".wav", ".m4a", ".aac"}
DOCS = {".pdf", ".docx", ".pptx", ".xlsx", ".doc", ".ppt", ".xls", ".txt", ".md", ".csv", ".png", ".jpg", ".jpeg", ".webp"}
FILE_ID = re.compile(r"file_[0-9a-f]{32}")


class ClientError(Exception):
    def __init__(self, code, message, **extra):
        super().__init__(message)
        self.body = {"error": {"code": code, "message": message}, **extra}


class Client:
    def __init__(self, server, key):
        self.server, self.key = server.rstrip("/"), key
        parts = urlsplit(self.server)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ClientError("invalid_server", "DOCQA_API_URL must be an http or https address.")
        local = parts.hostname in ("127.0.0.1", "localhost", "::1")
        self.opener = build_opener(ProxyHandler({})) if local else build_opener()

    def call(self, method, path, body=None, headers=None, timeout=60):
        if body is not None and not hasattr(body, "read"):
            body, headers = json.dumps(body).encode(), {"Content-Type": "application/json"}
        request = Request(self.server + path, data=body, headers=headers or {}, method=method)
        request.add_unredirected_header("Authorization", f"Bearer {self.key}")
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as error:
            try:
                problem = json.load(error)["error"]
                code, message = problem["code"], problem["message"]
            except (ValueError, KeyError, TypeError):
                code, message = "http_error", f"HTTP {error.code}"
            raise ClientError(code, message) from None
        except TimeoutError:
            raise ClientError("timeout", "The service did not answer in time.") from None
        except (URLError, OSError) as error:
            raise ClientError("unreachable", f"Cannot reach the service at {self.server}: {getattr(error, 'reason', error)}") from None
        except ValueError:
            raise ClientError("bad_response", "The service returned an unreadable response.") from None

    def status(self):
        self.call("GET", "/healthz", timeout=10)
        try:
            self.call("GET", "/v1/files/none", timeout=10)  # an unknown file is only reported to a valid key
        except ClientError as error:
            if error.body["error"]["code"] != "file_not_found":
                raise
        return {"status": "ok", "server": self.server}

    def add(self, source, kind=None, name=None):
        """Submits a path or link, or looks up an id. Returns the file's state."""
        if re.match(r"https?://", source, re.I):
            body = {"type": kind or link_type(source), "url": source}
            return self.call("POST", "/v1/files", {**body, **({"name": name} if name else {})})
        path = Path(source).expanduser()
        if path.is_file():
            with open(path, "rb") as file:
                return self.call("POST", "/v1/files/upload", file, {
                    "X-File-Name": quote(name or path.name), "Content-Type": "application/octet-stream",
                    "Content-Length": str(path.stat().st_size)}, timeout=600)
        if FILE_ID.fullmatch(source):
            return self.call("GET", f"/v1/files/{source}")
        raise ClientError("not_found", f"Not a file, link or file id: {source}")

    def ask(self, question, sources, kind, name, wait):
        files = [self.add(source, kind, name) for source in sources]
        try:
            return self.call("POST", "/v1/chat", {
                "messages": [{"role": "user", "content": question}], "wait_seconds": wait,
                "files": [{"id": file_id} for file_id in dict.fromkeys(file["id"] for file in files)]}, timeout=wait + 180)
        except ClientError as error:
            error.body["files"] = [{"id": file["id"], "name": file["name"]} for file in files]  # to ask again
            raise


def link_type(url):
    ext = PurePosixPath(unquote(urlsplit(url).path)).suffix.lower()
    return "audio" if ext in AUDIO else "doc" if ext in DOCS else "link"


def seconds(text):
    value = float(text)
    if not 0 <= value <= 300:
        raise argparse.ArgumentTypeError("must be between 0 and 300")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="check the service and the key")
    asker = commands.add_parser("ask", help="ask about files, links or recordings")
    asker.add_argument("question")
    asker.add_argument("--file", action="append", required=True, metavar="SOURCE", help="path, link or file id; repeatable")
    asker.add_argument("--wait", type=seconds, default=90, help="seconds to wait for files, 90 by default")
    adder = commands.add_parser("add", help="start processing without asking")
    adder.add_argument("source", nargs="+")
    for command in (asker, adder):
        command.add_argument("--type", choices=("doc", "link", "audio"), help="for links whose type is not clear")
        command.add_argument("--name", help="file name with extension, for a single source")
    for name, text in (("get", "show progress"), ("delete", "delete a file and its text")):
        commands.add_parser(name, help=text).add_argument("id")
    args = parser.parse_args()
    if getattr(args, "name", None) and len(args.file if args.command == "ask" else args.source) > 1:
        parser.error("--name works with a single source")
    try:
        key = os.getenv("DOCQA_KEY", "").strip()
        if not key:
            raise ClientError("missing_key", "Set DOCQA_KEY to one of the keys in the server's DOCQA_API_KEYS.")
        client = Client(os.getenv("DOCQA_API_URL") or "http://127.0.0.1:8780", key)
        if args.command == "status":
            result = client.status()
        elif args.command == "ask":
            result = client.ask(args.question, args.file, args.type, args.name, args.wait)
        elif args.command == "add":
            result = {"files": [client.add(source, args.type, args.name) for source in args.source]}
        else:
            result = client.call("GET" if args.command == "get" else "DELETE", f"/v1/files/{quote(args.id, safe='')}")
    except ClientError as error:
        print(json.dumps(error.body, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
