import json
import tempfile
import threading
import time
import unittest

import httpx
import uvicorn

from docqa_api.config import Settings
from docqa_api.server import create_app

from .fixtures import FakeArk, FakeWeb

KEY_A, KEY_B = "a" * 20, "b" * 20


class ApiCase(unittest.TestCase):
    options = {}

    @classmethod
    def setUpClass(cls):
        cls.ark, cls.web = FakeArk(), FakeWeb()
        cls.folder = tempfile.TemporaryDirectory()
        cls.start()

    @classmethod
    def start(cls):
        cls.settings = Settings(ark_api_key="ark-test", ark_base_url=cls.ark.url, api_keys={KEY_A: "a", KEY_B: "b"},
                                data_dir=cls.folder.name, **{"allow_private_urls": True, **cls.options})
        from pathlib import Path
        cls.settings.data_dir = Path(cls.folder.name)
        cls.app = create_app(cls.settings)
        cls.uvicorn = uvicorn.Server(uvicorn.Config(cls.app, port=0, log_level="error"))
        cls.thread = threading.Thread(target=cls.uvicorn.run, daemon=True)
        cls.thread.start()
        while not cls.uvicorn.started:
            time.sleep(0.02)
        port = cls.uvicorn.servers[0].sockets[0].getsockname()[1]
        cls.http = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {KEY_A}"},
                                timeout=30, trust_env=False)

    @classmethod
    def stop(cls):
        cls.http.close()
        cls.uvicorn.should_exit = True
        cls.thread.join(10)

    @classmethod
    def tearDownClass(cls):
        cls.stop()
        cls.folder.cleanup()

    def upload(self, name, body, status=202):
        response = self.http.post("/v1/files/upload", content=body, headers={"X-File-Name": httpx.URL("http://x/", params={"n": name}).query.decode()[2:]})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def settled(self, file_id):
        deadline = time.time() + 20
        while time.time() < deadline:
            data = self.http.get(f"/v1/files/{file_id}").json()
            if data["status"] in ("ready", "failed"):
                return data
            time.sleep(0.05)
        self.fail(f"not settled: {data}")

    def ask(self, question="说了什么", files=(), status=200, **options):
        response = self.http.post("/v1/chat", json={"messages": [{"role": "user", "content": question}],
                                                   "files": list(files), **options})
        if status:
            self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def stream(self, body):
        events = []
        with self.http.stream("POST", "/v1/chat", json={**body, "stream": True}) as response:
            self.assertEqual(response.status_code, 200, response.read() if response.status_code != 200 else "")
            name = None
            for line in response.iter_lines():
                if line.startswith("event: "):
                    name = line[7:]
                elif line.startswith("data: "):
                    events.append((name, json.loads(line[6:]), time.monotonic()))
        return events

    def evidence(self):
        """Text of the sources in the latest answer request."""
        content = self.ark.answers()[-1]["messages"][1]["content"]
        return content if isinstance(content, str) else content[-1]["text"]
