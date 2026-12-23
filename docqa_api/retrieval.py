"""Chooses which passages to show the model when the sources are too long."""
import math
import re
from collections import Counter

OVERVIEW = re.compile(r"总结|概括|概述|摘要|归纳|梳理|大意|主要内容|讲了什么|说了什么|整体|全文|纪要|"
                      r"summar|overview|outline|main point|key point|minutes", re.I)


def terms(text):
    text = text.lower()
    words = re.findall(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", text)
    for run in re.findall(r"[\u3400-\u9fff]+", text):
        words += [run[i:i + 2] for i in range(len(run) - 1)] or [run]
    return words


def select(passages, question, limit):
    """passages: dicts with "file_id" and "text". Returns a subset in original order."""
    if sum(len(item["text"]) for item in passages) <= limit:
        return passages
    chosen, used = set(), 0

    def take(index):
        nonlocal used
        size = len(passages[index]["text"])
        if index not in chosen and used + size <= limit:
            chosen.add(index)
            used += size

    files = {}
    for index, item in enumerate(passages):
        files.setdefault(item["file_id"], []).append(index)
    if OVERVIEW.search(question):
        # An overview needs even coverage of every file rather than keyword matches.
        budget = limit / len(files)
        for indexes in files.values():
            size = sum(len(passages[i]["text"]) for i in indexes)
            count = max(1, min(len(indexes), int(len(indexes) * budget / max(size, 1))))
            for step in range(count):
                take(indexes[step * len(indexes) // count])
    scores = rank(passages, question)
    order = sorted(range(len(passages)), key=lambda i: -scores[i])
    for indexes in files.values():
        take(max(indexes, key=lambda i: scores[i]))
    for index in order:
        if not scores[index] or used > limit * 0.95:
            break
        take(index)
        for near in (index - 1, index + 1):
            if 0 <= near < len(passages) and passages[near]["file_id"] == passages[index]["file_id"]:
                take(near)
    return [passages[index] for index in sorted(chosen)]


def rank(passages, question):
    """BM25 over Chinese bigrams and whole words."""
    query = set(terms(question))
    counts = [Counter(word for word in terms(item["text"]) if word in query) for item in passages]
    lengths = [len(item["text"]) for item in passages]
    average = sum(lengths) / len(lengths)
    spread = Counter(word for count in counts for word in count)
    weight = {word: math.log(1 + (len(passages) - n + 0.5) / (n + 0.5)) for word, n in spread.items()}
    return [sum(weight[word] * n * 2.2 / (n + 1.2 * (0.25 + 0.75 * length / average)) for word, n in count.items())
            for count, length in zip(counts, lengths)]
