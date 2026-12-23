"""Check a running service against the real model. Costs a few small model calls.

DOCQA_KEY=<one of DOCQA_API_KEYS> python scripts/live_check.py [--server http://127.0.0.1:8780]
"""
import argparse
import json
import os
import time

import httpx

NOTE = "试点方案：第一期覆盖客服与运营两个团队，为期四周。验收指标是回答准确率不低于 95%。"
CASES = [
    ("文字文档（中文）", {"text": NOTE}, "验收指标是多少？", "95"),
    ("文字文档（英文提问）", {"text": NOTE}, "How long does the pilot last?", "four|4"),
    ("资料没有的内容", {"text": NOTE}, "项目预算是多少？", "没有|未提"),
    ("网页", {"type": "link", "url": "https://docs.python.org/zh-cn/3/library/venv.html"}, "怎么创建虚拟环境？", "venv"),
    ("PDF", {"type": "doc", "name": "demo.pdf", "url": "https://asset.ark-doc-resources.cn/files/resources/demo.pdf"}, "用两句话概括这份文档。", "扩散"),
    ("录音", {"type": "audio", "name": "demo.mp3",
             "url": "https://asset.ark-doc-resources.cn/audio/advanced-usage/ark_demo_audio.mp3"}, "录音里说了什么？", "入口即化"),
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", default="http://127.0.0.1:8780")
    server = parser.parse_args().server
    client = httpx.Client(base_url=server, headers={"Authorization": f"Bearer {os.environ['DOCQA_KEY']}"}, timeout=300, trust_env=False)
    failed = 0
    for title, source, question, expected in CASES:
        started = time.monotonic()
        if "text" in source:
            response = client.post("/v1/files/upload", content=source["text"].encode(), headers={"X-File-Name": "note.txt"})
            response.raise_for_status()
            source = {"id": response.json()["id"]}
        answer, first, last, error, name = "", None, {}, None, None
        with client.stream("POST", "/v1/chat", json={"stream": True, "files": [source], "wait_seconds": 180,
                                                     "messages": [{"role": "user", "content": question}]}) as response:
            if response.status_code != 200:
                error = response.read().decode()
            for line in response.iter_lines() if not error else ():
                if line.startswith("event: "):
                    name = line[7:]
                elif line.startswith("data: "):
                    data = json.loads(line[6:])
                    if name == "delta":
                        first = first or time.monotonic() - started
                        answer += data["text"]
                    elif name == "error":
                        error = data["message"]
                    else:
                        last.update(data)
        ok = bool(answer) and not error and any(word in answer for word in expected.split("|"))
        ok = ok and bool(last.get("citations")) == (title != "资料没有的内容")
        failed += not ok
        print(f"\n[{'通过' if ok else '需检查'}] {title}：{question}\n{error or answer}")
        if first:
            print(f"首字 {first:.1f} 秒，共 {time.monotonic() - started:.1f} 秒；"
                  f"引用 {[item['location']['label'] for item in last.get('citations', [])]}；用量 {last.get('usage')}")
    print(f"\n{len(CASES) - failed}/{len(CASES)} 通过")
    raise SystemExit(bool(failed))


if __name__ == "__main__":
    main()
