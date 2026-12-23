import os
from dataclasses import dataclass, field
from pathlib import Path


class ApiError(Exception):
    """An error that is safe to show to the caller."""

    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status

    def body(self):
        return {"error": {"code": self.code, "message": self.message}}


def parse_api_keys(raw):
    """"vendor-a:key1,vendor-b:key2" -> {key: tenant}."""
    keys = {}
    for item in filter(None, (part.strip() for part in raw.split(","))):
        tenant, separator, key = item.partition(":")
        if not separator or not tenant.strip() or len(key.strip()) < 16:
            raise SystemExit("DOCQA_API_KEYS 格式应为 租户名:密钥，密钥至少 16 位，多个用逗号分隔。")
        if key.strip() in keys:
            raise SystemExit("DOCQA_API_KEYS 中有重复的密钥。")
        keys[key.strip()] = tenant.strip()
    return keys


@dataclass
class Settings:
    ark_api_key: str = ""
    ark_base_url: str = "https://ark.cn-beijing.volces.com/api/v3"
    model: str = "doubao-seed-2-0-mini-260428"  # answers questions
    fallback_model: str = "deepseek-v4-1-flash-261214"  # answers when the first model is busy or slow
    recognize_model: str = "doubao-seed-2-0-mini-260428"  # reads scans and images, listens to audio
    api_keys: dict = field(default_factory=dict)
    data_dir: Path = Path("data")
    max_file_bytes: int = 200 * 1024 * 1024
    max_files: int = 20
    max_total_chars: int = 2_000_000
    context_chars: int = 200_000
    retention_hours: float = 72
    listen_after_seconds: float = 8  # wait this long for a transcript, then answer by listening
    url_reuse_seconds: int = 3600
    allow_private_urls: bool = False
    recognize_workers: int = 6
    ingest_workers: int = 4
    extract_timeout: int = 180

    @classmethod
    def from_env(cls):
        env = os.environ.get
        keys = parse_api_keys(env("DOCQA_API_KEYS", ""))
        if not keys:
            raise SystemExit("请设置 DOCQA_API_KEYS，例如 vendor-a:一段至少16位的随机密钥")
        if not env("ARK_API_KEY"):
            raise SystemExit("请设置 ARK_API_KEY（火山方舟 API Key）。")
        return cls(
            ark_api_key=env("ARK_API_KEY").strip(),
            ark_base_url=env("ARK_BASE_URL", cls.ark_base_url).rstrip("/"),
            model=env("DOCQA_MODEL", cls.model),
            fallback_model=env("DOCQA_FALLBACK_MODEL", cls.fallback_model),
            recognize_model=env("DOCQA_RECOGNIZE_MODEL", cls.recognize_model),
            api_keys=keys,
            data_dir=Path(env("DOCQA_DATA_DIR", "data")),
            max_file_bytes=int(env("DOCQA_MAX_FILE_MB", "200")) * 1024 * 1024,
            max_files=int(env("DOCQA_MAX_FILES", "20")),
            context_chars=int(env("DOCQA_CONTEXT_CHARS", "200000")),
            retention_hours=float(env("DOCQA_RETENTION_HOURS", "72")),
            recognize_workers=int(env("DOCQA_RECOGNIZE_WORKERS", "6")),
            ingest_workers=int(env("DOCQA_INGEST_WORKERS", "4")),
        )
