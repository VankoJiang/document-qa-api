"""Splits a recording at quiet moments, so that the pieces can be transcribed at the same time
and every sentence gets a time that does not depend on the model. Needs the ffmpeg program."""
import re
import shutil
import subprocess
import wave
from array import array

from .config import ApiError

RATE = 16000
LONGEST = 120 * 60
SHORT, LONG = 25, 40  # seconds per piece


def split(path, folder, timeout=300):
    """Returns [(start, length, file)] in seconds."""
    if not shutil.which("ffmpeg"):
        raise ApiError("audio_unavailable", "服务器没有安装 ffmpeg，暂时不能处理录音。", 503)
    sound = folder / "sound.wav"
    # The format list keeps a playlist disguised as a recording from opening other files.
    ffmpeg(["-format_whitelist", "mp3,wav,aac,mov", "-protocol_whitelist", "file", "-i", str(path), "-t", str(LONGEST + 5),
            "-map", "0:a:0", "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le", str(sound)], timeout)
    with wave.open(str(sound)) as source:
        total = source.getnframes() / RATE
        if total > LONGEST:
            raise ApiError("audio_too_long", f"录音不能超过 {LONGEST // 60} 分钟。", 413)
        if total < 0.2:
            raise ApiError("file_empty", "录音没有内容。")
        cuts = [0.0]
        while total - cuts[-1] > LONG:
            cuts.append(quietest(source, cuts[-1] + SHORT, cuts[-1] + LONG))
    times = ["-f", "segment", "-segment_times", ",".join(f"{cut:.2f}" for cut in cuts[1:])] if len(cuts) > 1 else []
    ffmpeg(["-i", str(sound), "-c:a", "libmp3lame", "-b:a", "64k", *times,
            str(folder / ("piece-%04d.mp3" if times else "piece-0000.mp3"))], timeout)
    sound.unlink()
    return [(start, end - start, folder / f"piece-{number:04d}.mp3")
            for number, (start, end) in enumerate(zip(cuts, [*cuts[1:], total]))]


def ffmpeg(options, timeout):
    try:
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *options], check=True, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ApiError("extract_timeout", "处理录音超时。") from None
    except subprocess.CalledProcessError:
        raise ApiError("file_corrupted", "无法读取录音，文件可能已损坏或格式不符。") from None


def quietest(source, start, end):
    """The middle of the quietest half second between two moments."""
    source.setpos(int(start * RATE))
    sound = array("h", source.readframes(int((end - start) * RATE)))
    step = RATE // 10
    loud = [sum(map(abs, sound[i:i + step:8])) for i in range(0, len(sound) - step + 1, step)]
    best = min(range(2, len(loud) - 2), key=lambda i: sum(loud[i - 2:i + 3]))
    return start + (best + 0.5) / 10


def sentences(text, start, length, least=40):
    """Splits a transcript into (second, passage), placing each by its share of the characters.

    Short sentences stay together, because models lose track of many tiny passages."""
    parts = [part.strip() for part in re.findall(r"[^。！？!?\n]+(?:[。！？!?]+|\n|$)", re.sub(r"(?<=[a-z]\.) ", "\n", text))]
    result, before, total = [], 0, sum(map(len, parts)) or 1
    for part in filter(None, parts):
        if result and len(result[-1][1]) < least:
            result[-1] = (result[-1][0], result[-1][1] + part)
        else:
            result.append((int(start + length * before / total), part))
        before += len(part)
    return result
