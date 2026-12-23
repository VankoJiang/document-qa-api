"""Small hand-made files, a fake Ark service and a fake public web server."""
import base64
import io
import json
import re
import threading
import time
import wave
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def pdf(pages):
    """pages: str for a text page, int for a scanned page whose width is that number."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               "<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8 /Length 1 >>\nstream\nA\nendstream"]
    kids = []
    for page in pages:
        if isinstance(page, int):
            content, resources, width = "q 10 0 0 10 0 0 cm /I Do Q", "/XObject << /I 4 0 R >>", page
        else:
            content, resources, width = f"BT /F 12 Tf 20 100 Td ({page}) Tj ET", "/Font << /F 3 0 R >>", 612
        objects.append(f"<< /Length {len(content)} >>\nstream\n{content}\nendstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} 792] /Contents {len(objects)} 0 R /Resources << {resources} >> >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for number, item in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{item}\nendobj\n".encode("latin-1")
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return out + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF".encode()


def package(parts):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
        for name, text in parts.items():
            target.writestr(name, text)
    return output.getvalue()


def docx(paragraphs, rows=()):
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    body += "<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>" for cell in row)
                                + "</w:tr>" for row in rows) + "</w:tbl>"
    return package({"word/document.xml": f'<w:document xmlns:w="urn:w"><w:body>{body}</w:body></w:document>'})


REL = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'


def pptx(slides):
    """Slide files are numbered in reverse to prove that presentation order is used."""
    count = len(slides)
    parts = {
        "ppt/presentation.xml": '<p xmlns:r="urn:r"><sldIdLst>' + "".join(
            f'<sldId id="{256 + i}" r:id="r{i}"/>' for i in range(count)) + "</sldIdLst></p>",
        "ppt/_rels/presentation.xml.rels": f"<Relationships {REL}>" + "".join(
            f'<Relationship Id="r{i}" Target="slides/slide{count - i}.xml"/>' for i in range(count)) + "</Relationships>"}
    for i, text in enumerate(slides):
        parts[f"ppt/slides/slide{count - i}.xml"] = f'<s xmlns:a="urn:a"><a:p><a:r><a:t>{text}</a:t></a:r></a:p></s>'
    return package(parts)


def xlsx():
    return package({
        "xl/workbook.xml": '<workbook xmlns:r="urn:r"><sheets><sheet name="报价" r:id="r1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships {REL}><Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/sharedStrings.xml": "<sst><si><t>交付日期</t></si><si><r><t>总</t></r><r><t>价</t></r></si></sst>",
        "xl/styles.xml": '<styleSheet><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>',
        "xl/worksheets/sheet1.xml": '<worksheet><sheetData><row><c r="A1" t="s"><v>0</v></c><c r="B1" s="1"><v>46379</v></c></row>'
                                    '<row><c r="A2" t="s"><v>1</v></c><c r="B2"><v>1280.5</v></c></row></sheetData></worksheet>'})


class Quiet(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, kind="application/json", status=200, **headers):
        body = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        for name, value in {"Content-Type": kind, "Content-Length": str(len(body)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def recording(sounds):
    """A WAV file from (seconds, loud) parts."""
    body = b"".join((b"\x00\x20\x00\xe0" if loud else b"\0\0\0\0") * int(seconds * 4000) for seconds, loud in sounds)
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(8000)
        file.writeframes(body)
    return out.getvalue()


class FakeWeb:
    def __init__(self):
        self.files, self.hits = {}, []
        web = self

        class Handler(Quiet):
            def do_GET(self):
                web.hits.append(self.path)
                item = web.files.get(self.path)
                if item is None:
                    self.reply(b"missing", "text/plain", 404)
                elif isinstance(item, str):
                    self.reply(b"", "text/plain", 302, Location=item)
                else:
                    self.reply(*item)

        self.server, self.url = serve(Handler)

    def add(self, path, body, kind="application/octet-stream"):
        self.files[path] = (body, kind)
        return self.url + path


class FakeArk:
    """Answers like Ark, and records every request."""

    def __init__(self):
        self.chats = []
        self.fail, self.page_delay, self.bad_pages = [], {}, set()
        self.transcribe_gate = threading.Event()
        self.transcribe_gate.set()
        self.transcripts, self.lock = [], threading.Lock()
        self.answer = ["根据资料，结论", "如下 [", "1", "][999]，见 [2026] 年。"]
        self.finish, self.cut = "stop", False
        ark = self

        class Handler(Quiet):
            def do_GET(self):
                if self.headers["Authorization"] != "Bearer ark-test":
                    return self.reply({"error": {"code": "AuthenticationError"}}, status=401)
                self.reply({"id": self.path.split("/")[-1], "status": "active"})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                assert self.headers["Authorization"] == "Bearer ark-test"
                body = json.loads(raw)
                ark.chats.append(body)
                if ark.fail:
                    return self.reply({"error": {"code": "Fake", "message": "secret detail"}}, status=ark.fail.pop(0))
                if body["stream"]:
                    return self.stream()
                text, reason = ark.complete(body["messages"][-1]["content"])
                if text is None:
                    return self.reply({"error": {"code": "BadPage"}}, status=400)
                self.reply({"choices": [{"message": {"content": text}, "finish_reason": reason}],
                            "usage": {"prompt_tokens": 7, "completion_tokens": 3}})

            def stream(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for piece in ark.answer:
                    self.event({"choices": [{"delta": {"content": piece}}]})
                    time.sleep(0.05)
                if ark.cut:
                    return
                self.event({"choices": [{"delta": {}, "finish_reason": ark.finish}]})
                self.event({"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 20}})
                self.wfile.write(b"data: [DONE]\n\n")

            def event(self, data):
                self.wfile.write(f"data: {json.dumps(data, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()

        self.server, self.url = serve(Handler)

    def complete(self, content):
        if isinstance(content, str):
            return "验收 acceptance criteria", "stop"
        part = content[0]
        if part["type"] == "file":
            raw = base64.b64decode(part["file"]["file_data"].split(",")[1])
            width = int(re.search(rb"/MediaBox\s*\[\s*0(?:\.0)?\s+0(?:\.0)?\s+(\d+)", raw)[1])
            time.sleep(self.page_delay.get(width, 0))
            return (None, None) if width in self.bad_pages else (f"扫描内容编号{width}", "stop")
        if part["type"] == "image_url":
            return "照片里的菜单：牛肉面 28 元", "stop"
        self.transcribe_gate.wait(20)
        with self.lock:
            return self.transcripts.pop(0) if self.transcripts else ("现在开始开会了。项目周五之前交付。", "stop")

    def answers(self):
        return [chat for chat in self.chats if chat["stream"]]
