"""索引增量同步的确定性 Hash 工具。"""
import hashlib
import json
import uuid as _uuid
from typing import Any


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(text: str) -> str:
    return sha256_hex(text)


def payload_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    return sha256_hex(canonical)


def default_embedding_model_version(model_name: str, dimensions: int) -> str:
    return f"{model_name}@{dimensions}"


async def embed_in_batches(embedding_client, texts: list[str], batch_size: int = 32) -> list[list[float]]:
    """分批向量化，避免超过服务端单次输入上限（智谱 embedding-3 上限 64 条）。"""
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start:start + batch_size]
        vectors.extend(await embedding_client.aembed_documents(batch))
    return vectors


def normalize_point_id(value: Any) -> str:
    """把 32 位 hex 或 UUID 统一成带横杠的小写 UUID 字符串，保证 Qdrant 往返一致。"""
    if isinstance(value, _uuid.UUID):
        return str(value)
    text = str(value).strip().lower()
    if len(text) == 32 and all(ch in "0123456789abcdef" for ch in text):
        try:
            return str(_uuid.UUID(text))
        except ValueError:
            return text
    return text
