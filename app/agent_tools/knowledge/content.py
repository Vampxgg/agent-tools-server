"""Evidence shaping, QA continuation and bilingual lexical candidate ranking."""
from __future__ import annotations
import math
import re
from collections import Counter
from urllib.parse import urlsplit
from pydantic import JsonValue
from .models import Chunk, DocumentItem, Evidence, KnowledgeError
from .cursor import digest

def document_version(doc: DocumentItem) -> str:
    return digest(doc.model_dump(mode="json"))

def check_scope(chunk: Chunk, document_id: str) -> None:
    if chunk.document_id != document_id:
        raise KnowledgeError("SCOPE_MISMATCH", "上游切片不属于请求的文档，已拒绝返回。")

def available(chunk: Chunk) -> bool:
    return chunk.enabled is True and chunk.status == "completed"

def document_ready(doc: DocumentItem) -> bool:
    return doc.enabled is True and not doc.archived and doc.indexing_status == "completed"

def text_length(chunk: Chunk) -> int:
    return len(chunk.content) + len(chunk.answer or "")

VIDEO_FIELDS = {
    "视频链接": "video_url", "视频URL": "video_url", "视频名称": "video_name",
    "视频时长": "video_duration", "视频片段ID": "clip_id", "视频片段名称": "clip_name",
    "视频片段分段URL": "clip_url", "视频片段帧图片URL": "frame_url",
    "开始时间": "start_time", "结束时间": "end_time", "视频片段时长": "duration",
    "视频片段描述": "description", "视频字幕内容": "screen_text",
}
_HEADERS = "|".join((*VIDEO_FIELDS, "序号", "原始文件名", "视频描述", "日志信息", "提取时间"))
_FIELD = re.compile(r'(?:\A|[;；\r\n])\s*(?:"(?P<quoted>' + _HEADERS
                    + r')"|(?P<plain>' + _HEADERS + r'))\s*[:：]\s*')
_QUOTED_VALUE = re.compile(r'"((?:\\"|[^"])*?)"(?=\s*(?:[;；\r\n]|\Z))', re.DOTALL)


def video_rows(text: str) -> list[dict[str, str]]:
    """Read Dify's quoted Excel fields and legacy unquoted rows without splitting URLs."""
    rows: list[dict[str, str]] = []
    current: dict[str, str] = {}
    match = _FIELD.search(text)
    while match:
        label = match["quoted"] or match["plain"]
        key = VIDEO_FIELDS.get(label)
        if label == "序号" or (key and key in current):
            if current:
                rows.append(current)
            current = {}
        pos = match.end()
        if text[pos:pos + 1] == '"':
            quoted = _QUOTED_VALUE.match(text, pos)
            if not quoted:
                break  # An incomplete quoted value cannot identify a playable URL.
            value = quoted[1].replace(r'\"', '"')
            match = _FIELD.search(text, quoted.end())
        else:
            match = _FIELD.search(text, pos)
            value = text[pos:match.start() if match else len(text)].strip()
        if key and value:
            current[key] = value
    if current:
        rows.append(current)
    return [row for row in rows if any(k in row for k in
            ("clip_id", "clip_url", "video_url", "frame_url", "clip_name", "video_name"))]


def _web_url(value: str) -> str:
    try:
        parts = urlsplit(value)
        if parts.scheme in ("http", "https") and parts.hostname and not parts.username and not parts.password:
            return value if not any(char.isspace() for char in value) else ""
    except ValueError:
        pass
    return ""


def playback(clip: dict[str, str]) -> dict[str, str]:
    """Keep signatures intact. A stored Dify tool URL is temporary even when its row is permanent."""
    direct = _web_url(clip.get("clip_url", ""))
    original = _web_url(clip.get("video_url", ""))
    if direct:
        parts = urlsplit(direct)
        temporary = "/files/tools/" in parts.path and "timestamp=" in parts.query and "sign=" in parts.query
        if not temporary:
            return {"playback_url": direct, "playback_kind": "clip"}
    if original:
        start, end = clip.get("start_time", ""), clip.get("end_time", "")
        numeric = r"[0-9]{1,9}(?:\.[0-9]{1,9})?"
        if (not urlsplit(original).fragment and re.fullmatch(numeric, start)
                and re.fullmatch(numeric, end) and float(start) < float(end)):
            return {"playback_url": f"{original}#t={start},{end}", "playback_kind": "original_interval"}
    if direct:
        return {"playback_url": direct, "playback_kind": "temporary_clip"}
    if original:
        return {"playback_url": original, "playback_kind": "full_video"}
    return {}

def is_video(doc: DocumentItem, chunk: Chunk) -> bool:
    return doc.metadata.get("source_type") == "video" or bool(video_rows(chunk.content))

def evidence(
    dataset_id: str, doc: DocumentItem, chunk: Chunk, *,
    start: int = 0, budget: int = 3000, score: float | None = None, score_type: str | None = None,
) -> Evidence:
    check_scope(chunk, doc.id)
    total = text_length(chunk)
    if start > total:
        raise KnowledgeError("DOCUMENT_CHANGED", "切片长度变化，请重新读取。")
    end = min(total, start + budget)
    boundary = len(chunk.content)
    content = chunk.content[min(start, boundary):min(end, boundary)]
    answer = (chunk.answer or "")[max(0, start - boundary):max(0, end - boundary)]
    clips = video_rows(chunk.content)
    for clip in clips:
        clip.update(playback(clip))
        for field in ("screen_text", "description"):
            if field in clip and len(clip[field]) > 1200:
                clip[field] = clip[field][:1200] + "…"
    return Evidence(
        dataset_id=dataset_id, document_id=doc.id, document_name=doc.name,
        chunk_id=chunk.id, position=chunk.position, content=content,
        answer=answer if chunk.answer is not None else None,
        score=score, score_type=score_type, truncated=start > 0 or end < total,
        original_characters=total, char_start=start, char_end=end, doc_form=doc.doc_form,
        metadata=doc.metadata, child_chunks=chunk.child_chunks, attachments=chunk.attachments,
        media=clips[0] if len(clips) == 1 else {}, video_clips=clips,
    )

def tokens(text: str) -> list[str]:
    return re.findall(r"[\u3400-\u9fff]|[a-z0-9_]+", text.casefold())

def bm25(query: str, chunks: list[Chunk]) -> list[tuple[int, float]]:
    query_tokens = set(tokens(query))
    counts = [Counter(tokens(c.content + "\n" + (c.answer or ""))) for c in chunks]
    lengths = [sum(c.values()) for c in counts]
    average = sum(lengths) / max(1, len(lengths)) or 1
    frequencies = {term: sum(term in c for c in counts) for term in query_tokens}
    scores: list[tuple[int, float]] = []
    for index, count in enumerate(counts):
        score = 0.0
        for term in query_tokens:
            frequency = count[term]
            if frequency:
                idf = math.log(1 + (len(chunks) - frequencies[term] + 0.5) / (frequencies[term] + 0.5))
                score += idf * frequency * 2.5 / (frequency + 1.5 * (0.25 + 0.75 * lengths[index] / average))
        if score > 0:
            scores.append((index, score))
    return sorted(scores, key=lambda item: (-item[1], chunks[item[0]].position, chunks[item[0]].id))[:50]

