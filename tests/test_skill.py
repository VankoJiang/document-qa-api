"""Runs the skill's script the way an agent would."""
import json
import os
import subprocess
import sys
from pathlib import Path

from .base import KEY_A, ApiCase
from .fixtures import docx, pdf

SCRIPT = Path(__file__).parent.parent / "skills/document-qa-api/scripts/docqa_api.py"


class Skill(ApiCase):
    def run_script(self, *args, key=KEY_A, url=None, code=0):
        env = {**os.environ, "DOCQA_KEY": key, "DOCQA_API_URL": url or str(self.http.base_url)}
        done = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], env=env, capture_output=True, text=True, timeout=40)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        self.assertNotIn(KEY_A, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def test_status(self):
        self.assertEqual(self.run_script("status")["status"], "ok")
        self.assertEqual(self.run_script("status", key="", code=1)["error"]["code"], "missing_key")
        self.assertEqual(self.run_script("status", key="wrong" * 5, code=1)["error"]["code"], "unauthorized")
        self.assertEqual(self.run_script("status", url="http://127.0.0.1:9", code=1)["error"]["code"], "unreachable")

    def test_ask_about_path_link_and_id(self):
        path = Path(self.folder.name) / "合同 A+B.docx"
        path.write_bytes(docx(["付款条款：30 天。"], []))
        link = self.web.add("/page", ("<html><title>公告</title><body><p>" + "网页正文内容在这里。" * 20 + "</p></body></html>").encode(), "text/html")
        first = self.run_script("ask", "付款期限？", "--file", path, "--file", link)
        self.assertEqual(first["citations"][0]["index"], 1)
        self.assertTrue(first["coverage"]["complete"], first["coverage"])
        self.assertEqual([item["name"] for item in first["files"]], ["合同 A+B.docx", "公告"])
        for text in ("付款条款：30 天。", "网页正文内容在这里。"):
            self.assertIn(text, self.evidence())
        again = self.run_script("ask", "再问一次", "--file", first["files"][0]["id"])
        self.assertEqual(again["files"][0]["id"], first["files"][0]["id"])

    def test_add_get_delete(self):
        link = self.web.add("/download", pdf(["A page with plenty of real text."]), "application/octet-stream")
        file_id = self.run_script("add", link, "--type", "doc", "--name", "report.pdf")["files"][0]["id"]
        self.assertEqual(self.settled(file_id)["status"], "ready")
        self.assertEqual(self.run_script("get", file_id)["name"], "report.pdf")
        self.assertTrue(self.run_script("delete", file_id)["deleted"])
        self.assertEqual(self.run_script("get", file_id, code=1)["error"]["code"], "file_not_found")

    def test_errors(self):
        self.assertEqual(self.run_script("ask", "?", "--file", "/no/such.pdf", code=1)["error"]["code"], "not_found")
        self.ark.page_delay = {700: 3, 701: 3, 702: 3}
        path = Path(self.folder.name) / "scan.pdf"
        path.write_bytes(pdf([700, 701, 702]))
        try:
            result = self.run_script("ask", "?", "--file", path, "--wait", 0, code=1)
            self.assertEqual(result["error"]["code"], "files_not_ready")
            self.assertEqual(self.settled(result["files"][0]["id"])["status"], "ready")
        finally:
            self.ark.page_delay = {}
