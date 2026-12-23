import unittest
from unittest import mock

from docqa_api import fetch
from docqa_api.config import ApiError

from .base import ApiCase
from .fixtures import docx, pdf, pptx, xlsx


class Files(ApiCase):
    def text_of(self, name, body):
        data = self.settled(self.upload(name, body)["id"])
        self.assertEqual(data["status"], "ready", data)
        self.ask(files=[{"id": data["id"]}])
        return self.evidence()

    def test_office_and_text(self):
        word = self.text_of("合同 A.docx", docx(["付款条款：30 天。"], [["项目", "金额"], ["开发", "100"]]))
        self.assertIn("付款条款：30 天。", word)
        self.assertIn("开发 | 100", word)
        self.assertIn("《合同 A.docx》", word)
        slides = self.text_of("a.pptx", pptx(["第一张", "第二张", "第三张"]))
        self.assertLess(slides.index("第 1 张幻灯片）\n第一张"), slides.index("第 3 张幻灯片）\n第三张"))
        sheet = self.text_of("a.xlsx", xlsx())
        self.assertIn("A1: 交付日期 | B1: 2026-12-23", sheet)
        self.assertIn("A2: 总价 | B2: 1280.5", sheet)
        self.assertIn("工作表 报价", sheet)
        self.assertIn("中文内容", self.text_of("a.txt", "中文内容，GBK 编码".encode("gb18030")))

    def test_image(self):
        self.assertIn("牛肉面 28 元", self.text_of("menu.jpg", b"\xff\xd8\xff" + b"0" * 50))

    def test_mixed_pdf(self):
        self.ark.bad_pages = {305}
        try:
            data = self.settled(self.upload("mix.pdf", pdf(["This page has plenty of real text.", 302, "Another page with real text here.", 304, 305]))["id"])
        finally:
            self.ark.bad_pages = set()
        self.assertEqual((data["status"], data["total"], data["done"]), ("ready", 5, 5))
        self.assertIn("第 5 页", data["warning"])
        self.ask(files=[{"id": data["id"]}])
        text = self.evidence()
        for page, words in ((1, "This page has"), (2, "扫描内容编号302"), (3, "Another page"), (4, "扫描内容编号304")):
            self.assertIn(f"（第 {page} 页）\n{words}", text)

    def test_text_pdf_needs_no_model(self):
        before = len(self.ark.chats)
        data = self.settled(self.upload("text.pdf", pdf([f"Digital page number {i} with text." for i in range(30)]))["id"])
        self.assertEqual((data["status"], data["total"]), ("ready", 30))
        self.assertEqual(len(self.ark.chats), before)

    def test_original_is_removed_and_uploads_are_reused(self):
        first = self.upload("same.txt", b"identical content")
        self.settled(first["id"])
        self.assertFalse((self.settings.data_dir / "raw" / first["id"]).exists())
        self.assertEqual(self.upload("same.txt", b"identical content")["id"], first["id"])
        self.assertEqual(list((self.settings.data_dir / "raw").glob("upload-*")), [])

    def test_bad_files(self):
        for name, body, code in (("x.pdf", b"<html>login</html>", "file_corrupted"), ("y.pdf", b"%PDF-1.4 broken", "file_corrupted"),
                                 ("x.docx", b"PK\x03\x04broken", "file_corrupted"), ("blank.txt", b"  \n ", "no_text")):
            data = self.settled(self.upload(name, body)["id"])
            self.assertEqual((data["status"], data.get("error", {}).get("code")), ("failed", code), name)
        self.assertEqual(self.upload("old.doc", b"x", 415)["error"]["code"], "unsupported_type")
        self.assertEqual(self.upload("a.exe", b"x", 415)["error"]["code"], "unsupported_type")
        self.assertEqual(self.upload("empty.txt", b"", 400)["error"]["code"], "file_empty")

    def test_web_page(self):
        html = ("<html><head><title>新闻标题</title><script>var bad=1</script></head><body><nav>导航栏</nav><p>正文第一段，"
                "内容足够长，用来确认网页提取正常工作，可以回答问题。</p><p>第二段</p></body></html>").encode()
        self.web.add("/page", html, "text/html; charset=utf-8")
        self.web.files["/moved"] = "/page"
        result = self.ask(files=[{"type": "link", "url": self.web.url + "/moved"}])
        text = self.evidence()
        self.assertIn("正文第一段", text)
        self.assertNotIn("导航栏", text)
        self.assertNotIn("bad=1", text)
        self.assertEqual(result["files"][0]["name"], "新闻标题")
        self.web.add("/spa", b"<html><body><div id=app></div></body></html>", "text/html")
        error = self.ask(files=[{"type": "link", "url": self.web.url + "/spa"}], status=422)
        self.assertEqual(error["error"]["code"], "page_empty")

    def test_link_to_pdf_and_url_reuse(self):
        url = self.web.add("/doc?id=1", pdf(["A linked document with some text."]), "application/pdf")
        for _ in range(2):
            self.ask(files=[{"type": "link", "url": url}])
        self.assertIn("A linked document", self.evidence())
        self.assertEqual(self.web.hits.count("/doc?id=1"), 1)
        error = self.ask(files=[{"type": "doc", "name": "gone.pdf", "url": self.web.url + "/gone"}], status=422)
        self.assertIn("HTTP 404", error["error"]["message"])


class SmallLimit(ApiCase):
    options = {"max_file_bytes": 1000}

    def test_size_limit(self):
        self.assertEqual(self.upload("big.txt", b"x" * 1001, 413)["error"]["code"], "file_too_large")
        url = self.web.add("/big.txt", b"x" * 1001)
        self.assertEqual(self.ask(files=[{"type": "doc", "url": url}], status=422)["error"]["code"], "file_too_large")


class PrivateUrls(ApiCase):
    options = {"allow_private_urls": False}

    def test_internal_addresses_are_refused(self):
        self.web.add("/secret.txt", b"internal")
        for url in (self.web.url + "/secret.txt", "http://169.254.169.254/latest/a.txt", "http://[::1]/a.txt",
                    "http://[::ffff:127.0.0.1]/a.txt", "http://10.0.0.1/a.txt", "http://localhost/a.txt", "http://2130706433/a.txt"):
            error = self.ask(files=[{"type": "doc", "url": url}], status=422)
            self.assertEqual(error["error"]["code"], "url_forbidden", url)
        self.assertEqual(self.web.hits, [])

    def test_redirect_to_internal_address_is_refused(self):
        real = fetch.resolve
        self.web.files["/jump"] = "http://127.0.0.1:80/secret"

        def first_hop_allowed(url, allow_private):
            return real(url, allow_private or url.endswith("/jump"))

        with mock.patch.object(fetch, "resolve", first_hop_allowed), self.assertRaises(ApiError) as caught:
            fetch.download(self.web.url + "/jump", self.settings.data_dir / "raw" / "t", max_bytes=100)
        self.assertEqual(caught.exception.code, "url_forbidden")


if __name__ == "__main__":
    unittest.main()
