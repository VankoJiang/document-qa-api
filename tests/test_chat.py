import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import httpx

from docqa_api.ark import Ark
from docqa_api.config import ApiError, Settings
from docqa_api.ingest import parse_transcript
from docqa_api.retrieval import select
from docqa_api.service import Citations

from .base import KEY_A, KEY_B, ApiCase
from .fixtures import FakeArk, pdf


class Chat(ApiCase):
    def setUp(self):
        self.ark.finish, self.ark.cut, self.ark.fail = "stop", False, []

    def test_stream_order_citations_and_usage(self):
        file_id = self.upload("a.txt", "验收指标是 95%".encode())["id"]
        events = self.stream({"messages": [{"role": "user", "content": "指标？", "files": [{"id": file_id}]}]})
        names = [name for name, *_ in events]
        self.assertEqual(sorted(set(names), key=names.index), ["status", "delta", "citations", "done"])
        answer = "".join(data["text"] for name, data, _ in events if name == "delta")
        self.assertEqual(answer, "根据资料，结论如下 [1]，见 [2026] 年。")
        moments = [moment for name, _, moment in events if name == "delta"]
        self.assertGreater(moments[-1] - moments[0], 0.08, "text must arrive progressively")
        (citation,) = events[-2][1]["citations"]
        self.assertEqual((citation["index"], citation["file_name"], citation["text"]), (1, "a.txt", "验收指标是 95%"))
        self.assertEqual(events[-1][1]["usage"], {"input_tokens": 100, "output_tokens": 20})
        self.assertTrue(events[-1][1]["coverage"]["complete"])

    def test_json_answer_and_truncation(self):
        self.ark.finish = "length"
        result = self.ask(files=[{"id": self.upload("b.txt", b"some words")["id"]}])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["citations"][0]["location"]["type"], "section")

    def test_many_files_over_several_turns(self):
        one, two = self.upload("one.txt", b"first file")["id"], self.upload("two.txt", b"second file")["id"]
        response = self.http.post("/v1/chat", json={"messages": [
            {"role": "user", "content": "你好"}, {"role": "assistant", "content": "你好！"},
            {"role": "user", "content": "看这个", "files": [{"id": one}]}, {"role": "assistant", "content": "好的 [1]"},
            {"role": "user", "content": "再对比这个", "files": [{"id": two}, {"id": one}]}]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["files"]), 2)
        self.assertRegex(self.evidence(), r"(?s)《one.txt》.*\[1\].*first file.*《two.txt》.*\[2\].*second file")
        roles = [item["role"] for item in self.ark.answers()[-1]["messages"]]
        self.assertEqual(roles, ["system", "user", "assistant"] + ["user", "assistant"] * 2 + ["user"])

    def test_without_files(self):
        self.assertEqual(self.ask("你好")["files"], [])
        self.assertEqual(len(self.ark.answers()[-1]["messages"]), 2)

    def test_partial_answer_while_pages_are_read(self):
        self.ark.page_delay = {402: 3}
        file_id = self.upload("slow.pdf", pdf(["Readable first page of the file.", 402]))["id"]
        started = time.monotonic()
        result = self.ask(files=[{"id": file_id}], wait_seconds=1)
        self.assertLess(time.monotonic() - started, 2.8)
        self.assertFalse(result["coverage"]["complete"])
        self.assertEqual(result["coverage"]["unfinished_files"], [file_id])
        self.assertIn("只是部分内容", self.evidence())
        self.settled(file_id)
        self.assertTrue(self.ask(files=[{"id": file_id}])["coverage"]["complete"])
        self.assertIn("扫描内容编号402", self.evidence())

    def test_not_ready_and_mixed_failure(self):
        self.ark.page_delay = {403: 2}
        slow = self.upload("s.pdf", pdf([403]))["id"]
        self.assertEqual(self.ask(files=[{"id": slow}], wait_seconds=0, status=409)["error"]["code"], "files_not_ready")
        bad, good = self.upload("bad.pdf", b"nope")["id"], self.upload("good.txt", b"fine")["id"]
        result = self.ask(files=[{"id": bad}, {"id": good}])
        self.assertEqual([item["id"] for item in result["coverage"]["skipped_files"]], [bad])

    def test_model_failures(self):
        file_id = self.upload("c.txt", b"content")["id"]
        self.settled(file_id)
        self.ark.fail = [429, 503]
        self.ask(files=[{"id": file_id}])  # recovers by retrying
        self.ark.fail = [400, 400]
        error = self.ask(files=[{"id": file_id}], status=502)
        self.assertNotIn("secret", str(error))
        self.ark.cut = True
        events = self.stream({"messages": [{"role": "user", "content": "?", "files": [{"id": file_id}]}]})
        self.assertEqual((events[-1][0], events[-1][1]["code"]), ("error", "model_interrupted"))

    def test_tenants_are_isolated(self):
        file_id = self.upload("private.txt", b"tenant a only")["id"]
        other = httpx.Client(base_url=self.http.base_url, headers={"Authorization": f"Bearer {KEY_B}"}, trust_env=False)
        self.assertEqual(other.get(f"/v1/files/{file_id}").status_code, 404)
        self.assertEqual(other.delete(f"/v1/files/{file_id}").status_code, 404)
        self.assertEqual(other.post("/v1/chat", json={"messages": [{"role": "user", "content": "?"}], "files": [{"id": file_id}]}).status_code, 404)
        same = other.post("/v1/files/upload", content=b"tenant a only", headers={"X-File-Name": "private.txt"}).json()
        self.assertNotEqual(same["id"], file_id)
        for header in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Bearer \u00e9".encode("latin-1")}):
            self.assertEqual(httpx.get(f"{self.http.base_url}/v1/files/{file_id}", headers=header, trust_env=False).status_code, 401)

    def test_delete(self):
        file_id = self.upload("d.txt", b"to be deleted zebra")["id"]
        self.settled(file_id)
        self.assertEqual(self.http.delete(f"/v1/files/{file_id}").json()["deleted"], True)
        self.assertEqual(self.http.get(f"/v1/files/{file_id}").status_code, 404)
        store = self.app.state.service.store
        self.assertEqual(store.query("SELECT COUNT(*) FROM segments WHERE file_id = ?", file_id)[0][0], 0)

    def test_delete_while_processing(self):
        self.ark.page_delay = {404: 1}
        file_id = self.upload("busy.pdf", pdf([404]))["id"]
        time.sleep(0.6)
        self.http.delete(f"/v1/files/{file_id}")
        time.sleep(1.2)
        self.assertFalse((self.settings.data_dir / "raw" / file_id).exists())
        self.assertEqual(list(self.settings.data_dir.glob("docqa-*")), [])

    def test_bad_requests(self):
        for body in ({}, {"messages": []}, {"messages": [{"role": "assistant", "content": "x"}]}, {"messages": [{"role": "user", "content": "  "}]},
                     {"messages": [{"role": "user", "content": "x"}], "files": [{"url": "http://x/a.pdf"}]},
                     {"messages": [{"role": "user", "content": "x"}], "files": [{"type": "doc", "url": 123}]},
                     {"messages": [{"role": "user", "content": "x"}], "files": [{"type": "link", "url": "file:///etc/passwd"}]}):
            response = self.http.post("/v1/chat", json=body)
            self.assertEqual((response.status_code, "message" in response.json()["error"]), (400, True), response.text)
        self.assertEqual(self.http.post("/v1/chat", content=b"{").status_code, 400)
        self.assertEqual(self.http.post("/v1/chat", content=b"x" * (3 << 20)).status_code, 413)
        many = [{"id": self.upload(f"{i}.txt", f"file {i}".encode())["id"]} for i in range(21)]
        self.assertEqual(self.ask(files=many, status=400)["error"]["code"], "too_many_files")


class Audio(ApiCase):
    options = {"listen_after_seconds": 0.3}

    def test_question_before_and_after_transcription(self):
        self.ark.transcribe_gate.clear()
        file_id = self.upload("会议.m4a", b"0" * 5000)["id"]
        first = self.ask("什么时候交付？", files=[{"id": file_id}])
        self.assertEqual(first["coverage"]["audio_heard_directly"], [file_id])
        content = self.ark.answers()[-1]["messages"][-1]["content"]
        self.assertIn("什么时候交付？", content[1]["text"])
        self.assertEqual((content[0]["type"], content[0]["input_audio"]["format"]), ("input_audio", "m4a"))
        self.ark.transcribe_gate.set()
        self.assertEqual(self.settled(file_id)["status"], "ready")
        second = self.ask("什么时候交付？", files=[{"id": file_id}])
        self.assertEqual(second["coverage"]["audio_heard_directly"], [])
        text = self.evidence()
        self.assertIsInstance(self.ark.answers()[-1]["messages"][1]["content"], str)
        for line in ("[1] （00:05）\n说话人1：开始开会。", "[2] （00:40）\n说话人1：周五之前交付。", "[3] （75:08）\n说话人2：好的，散会。"):
            self.assertEqual(text.count(line), 1, line)
        self.assertEqual(second["citations"][0]["location"], {"type": "time", "value": 5, "label": "00:05"})

    def test_short_audio_waits_for_the_transcript(self):
        self.app.state.service.settings.listen_after_seconds = 8
        file_id = self.upload("短.m4a", b"0" * 5001)["id"]
        self.assertEqual(self.ask("什么时候交付？", files=[{"id": file_id}])["coverage"]["audio_heard_directly"], [])

    def test_large_audio_is_uploaded_and_cleaned_up(self):
        file_id = self.upload("long.mp3", b"0" * (11 << 20))["id"]
        self.assertEqual(self.settled(file_id)["status"], "ready")
        sent = [chat for chat in self.ark.chats if isinstance(chat["messages"][-1]["content"], list)][-1]
        self.assertEqual(sent["messages"][-1]["content"][0]["input_audio"], {"file_id": "remote-1"})
        self.http.delete(f"/v1/files/{file_id}")
        self.assertEqual(self.ark.deleted, ["remote-1"])


class Long(ApiCase):
    options = {"context_chars": 6000}

    def test_long_document_finds_the_right_passage(self):
        filler = "\n".join(f"第{i}条 常规说明文字，用于填充篇幅，没有特别信息。" * 3 for i in range(400))
        body = filler[:20000] + "\nThe acceptance criteria require 95 percent accuracy.\n" + filler[20000:]
        file_id = self.upload("long.txt", body.encode())["id"]
        result = self.ask("验收标准是什么？", files=[{"id": file_id}])
        self.assertIn("95 percent accuracy", self.evidence())
        self.assertLess(result["coverage"]["passages_used"], result["coverage"]["passages_total"])
        self.assertFalse(result["coverage"]["complete"])
        self.assertEqual(result["usage"], {"input_tokens": 107, "output_tokens": 23})

    def test_overview_covers_every_file(self):
        passages = [{"file_id": name, "text": f"{name}{i} " + "字" * 100} for name in "abc" for i in range(100)]
        chosen = select(passages, "总结一下", 6000)
        for name in "abc":
            places = [int(item["text"].split()[0][1:]) for item in chosen if item["file_id"] == name]
            self.assertTrue(places and min(places) < 10 and max(places) > 85, (name, places))
        self.assertLessEqual(sum(len(item["text"]) for item in chosen), 6000)


class Expiry(ApiCase):
    def test_expired_files_are_removed(self):
        file_id = self.upload("e.txt", b"short lived")["id"]
        self.settled(file_id)
        service = self.app.state.service
        service.store.update(file_id, expires=time.time() - 1)
        self.assertEqual(self.http.get(f"/v1/files/{file_id}").status_code, 404)
        self.assertEqual(service.store.expired(), [file_id])


class Restart(unittest.TestCase):
    """Runs the real process, because stopping it must not wait for requests in flight."""

    def start(self):
        process = subprocess.Popen([sys.executable, "-m", "docqa_api.server", "--port", str(self.port)], env=self.env,
                                   cwd=Path(__file__).parent.parent, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        for _ in range(100):
            try:
                self.http.get("/healthz")
                return process
            except httpx.TransportError:
                time.sleep(0.1)
        self.fail("server did not start")

    def test_stops_at_once_and_resumes(self):
        ark = FakeArk()
        ark.page_delay = {500: 15}
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.env = {**os.environ, "ARK_API_KEY": "ark-test", "ARK_BASE_URL": ark.url, "DOCQA_API_KEYS": f"a:{KEY_A}",
                    "DOCQA_DATA_DIR": folder.name}
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{self.port}", headers={"Authorization": f"Bearer {KEY_A}"}, trust_env=False)
        self.addCleanup(self.http.close)
        process = self.start()
        url = "/v1/files/" + self.http.post("/v1/files/upload", content=pdf(["Text page kept only once, please.", 500]),
                                            headers={"X-File-Name": "r.pdf"}).json()["id"]
        deadline = time.time() + 10
        while self.http.get(url).json()["done"] < 1 and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.http.get(url).json()["status"], "processing")
        process.send_signal(signal.SIGINT)
        process.wait(5)
        ark.page_delay = {}
        self.start()
        while self.http.get(url).json()["status"] != "ready" and time.time() < deadline + 10:
            time.sleep(0.05)
        self.http.post("/v1/chat", json={"messages": [{"role": "user", "content": "?"}], "files": [{"id": url.split("/")[-1]}]})
        evidence = ark.answers()[-1]["messages"][1]["content"]
        self.assertEqual(evidence.count("kept only once"), 1)
        self.assertIn("扫描内容编号500", evidence)


class Models(ApiCase):
    options = {"model": "answers", "recognize_model": "reads"}

    def test_each_job_uses_its_own_model(self):
        self.ark.transcribe_gate.clear()
        audio = self.upload("a.mp3", b"0" * 500)["id"]
        self.ask(files=[{"id": audio}])
        self.assertEqual(self.ark.answers()[-1]["model"], "reads")  # it has to listen
        self.ark.transcribe_gate.set()
        self.settled(audio)
        page = self.upload("p.pdf", pdf([300]))["id"]
        self.ask(files=[{"id": audio}, {"id": page}])
        self.assertEqual(self.ark.answers()[-1]["model"], "answers")
        self.assertEqual({chat["model"] for chat in self.ark.chats if not chat["stream"]}, {"reads"})

    def test_bad_key_is_reported_at_startup(self):
        for key, bad in (("wrong", True), ("ark-test", False)):
            ark = Ark(Settings(ark_api_key=key, ark_base_url=self.ark.url))
            if bad:
                with self.assertRaisesRegex(ApiError, "AuthenticationError"):
                    ark.check()
            else:
                ark.check()
            ark.close()


class Fallback(ApiCase):
    options = {"model": "first", "fallback_model": "second"}

    def test_busy_model_is_replaced_before_any_text(self):
        file_id = self.upload("f.txt", b"content")["id"]
        self.ark.fail = [429]
        self.assertTrue(self.ask(files=[{"id": file_id}])["answer"])
        self.assertEqual([chat["model"] for chat in self.ark.answers()[-2:]], ["first", "second"])

    def test_no_switch_after_text_was_sent(self):
        file_id = self.upload("f.txt", b"content")["id"]
        self.settled(file_id)
        self.ark.cut, before = True, len(self.ark.answers())
        self.ask(files=[{"id": file_id}], status=502)
        self.ark.cut = False
        self.assertEqual(len(self.ark.answers()), before + 1)


class Transcript(unittest.TestCase):
    def test_formats_seen_from_real_models(self):
        text = "好的，我会按照你要求的格式转写：\n\n[0.00] 说话人1：大家好。\n[2.67] 说话人1：第一件事。\n[62.5秒] 完。"
        self.assertEqual(parse_transcript(text), [(0, "说话人1：大家好。"), (2, "说话人1：第一件事。"), (62, "完。")])
        self.assertEqual(parse_transcript("[0.00-26.55] 说话人1：周会"), [(0, "说话人1：周会")])
        self.assertEqual(parse_transcript("[01:05-01:20] 甲\n接着说\n[1:00:02] 乙"), [(65, "甲\n接着说"), (3602, "乙")])
        self.assertEqual(parse_transcript("[无语音]"), [])
        self.assertEqual(parse_transcript("没有时间的文字"), [(0, "没有时间的文字")])


class CitationFilter(unittest.TestCase):
    def test_any_split_gives_the_same_text(self):
        text = "甲 [1, 9]，乙【2】，丙 [x]，丁 [12"
        for size in range(1, len(text) + 1):
            filtering = Citations(3)
            out = "".join(filtering.feed(text[i:i + size]) for i in range(0, len(text), size)) + filtering.feed("", final=True)
            self.assertEqual((out, filtering.used), ("甲 [1]，乙[2]，丙 [x]，丁 [12", [1, 2]))

    def test_unknown_numbers(self):
        self.assertEqual(Citations(3).feed("共 9 条 [25]。", final=True), "共 9 条。")
        only = Citations(1)  # a single source leaves no doubt about what was meant
        self.assertEqual((only.feed("提前到十五号 [2]。", final=True), only.used), ("提前到十五号 [1]。", [1]))


if __name__ == "__main__":
    unittest.main()
