"""Single-process HTTP/WebSocket entry point. Run with one uvicorn worker."""

import asyncio
import codecs
import hashlib
import logging
import mimetypes
import re
import sqlite3
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
from ipaddress import IPv6Address, ip_address
import os
from pathlib import Path
import shutil
from typing import Annotated
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError
from starlette.requests import ClientDisconnect

from lavender.browser_plugin import Browser
from lavender.automations import (
    _conversation_id, build_automation, derive_action_kind, derive_trigger_kind, legacy_entries,
    parse_time_trigger, set_rss_watch as set_rss_watch_config, validate_action, validate_event_trigger,
)
from lavender.db import Repository
from lavender.events.judge import FlashJudge, judge_from_env
from lavender.events.models import GitHubBindingRequest, RssBindingRequest, SourceEvent, SourceEventRecord, canonical_rss_feed
from lavender.events.pipeline import ingest
from lavender.events.sources.email import MailboxSource
from lavender.events.sources.github import TOKEN_ENV as GITHUB_TOKEN_ENV, GitHubNotificationsSource
from lavender.events.sources.gmail import GmailProvider
from lavender.events.sources.gmail_oauth import GmailOAuth, OAuthUnavailable
from lavender.events.sources.local_dir import LocalDirectoryWatch
from lavender.events.sources.rss import poll as poll_rss_feed
from lavender.external_fetch import parse_url as parse_fetch_url
from lavender.folder_registry import validate_folder_root
from lavender.memory import MemoryStore
from lavender.memory.dreaming import Dreamer, DreamError
from lavender.memory.tools import memory_tools
from lavender.model import ChatRequest, ChatResponse, Classification, ModelClient
from lavender.model.budget import BudgetBlocked, UsdLimits
from lavender.model.openai_compat import OpenAICompatClient
from lavender.remote_listener import TOKEN_ENV, RequireBearer, listener_config
from lavender.model.rate_limit import ProviderRateLimiter, ProviderWaitCancelled, TaskUsagePaused
from lavender.model.usage_guard import PAUSED, TaskUsageGuard, UsageGuardLimits
from lavender.models import (
    Approval, Attachment, AttachmentResponse, Automation, Brief, Event, EventsResponse, Feedback,
    InboxActionRequest, InboxActionResponse, InboxDetail, InboxItem, InboxResponse, PostMessageRequest,
    PostMessageResponse, Result, Run, Schedule, SideEffect, Task, TasksResponse, TaskView, WebSocketEvent,
)
from lavender.models.api import (
    AutomationPatch, AutomationReanchorRequest, AutomationRequest, CreateTaskRequest, EventScreeningSettings,
    ExternalInboxItem, FolderRegistrationRequest, FoldersResponse, FolderView, PanelsResponse, ProfileRevertRequest,
    RssPanelResponse, RssWatchRequest, ThreadApprovalActionRequest, ThreadApprovalsResponse, ThreadApprovalView,
    ThreadCancelRequest, ThreadCancelResponse, ThreadCreateRequest, ThreadDetail, ThreadDiffResponse,
    ThreadPromptRequest, ThreadPromptResponse, ThreadRuntimesResponse, ThreadsResponse, ThreadView,
    LocalDirectoryWatchRequest, VersionRestoreRequest, WorkersResponse, WorkerStatusView,
)
from lavender.models.common import new_id, utcnow
from lavender.persona import SOUL_LIMIT, persona_tools
from lavender.router import Router, Tool
from lavender.router.approvals import approval_tools
from lavender.router.security import (
    list_trash, list_versions, load_policy, restore_trash, restore_version,
)
from lavender.router.tools import ToolContext, TurnState
from lavender.router.watchdog import LoopHeartbeat
from lavender.router.workspace import (
    ensure_workspace, list_directory, read_file, relative_path, safe_workspace_path,
    router_workspace as resolve_router_workspace, workspace_tools,
)
from lavender.tasks import Scheduler, worker_capabilities
from lavender.constants import WORKSPACE_DELIVERY_TOOL
from lavender.tasks.cooldown_actions import CARD, CHOSEN, SPEND_TOOL, approve_spend, choose
from lavender.tasks.delegate import OUTLINE_TOOL, OUTSOURCE_TOOL
from lavender.tasks.dossier import dossier_state
from lavender.tasks.lifecycle import stage as dossier_stage
from lavender.tasks.pi_lifecycle import pi_brief
from lavender.tasks.schedule import next_fire
from lavender.tasks.tools import (
    _answer_task, _cancel_task, _give_feedback, _retry_task, background_task_tools,
    script_task_tools, worker_task_tools,
)

HANDLED_CARD_EVENTS = {"task.retried", "task.answer", "task.cancelled", "runs.created"}
DEFAULT_CORS_ORIGINS = (
    "http://localhost:1420",
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
)


def _cors_origins() -> list[str]:
    value = os.environ.get("LAVENDER_CORS_ORIGINS")
    if value is None:
        return list(DEFAULT_CORS_ORIGINS)
    origins = [origin.strip() for origin in value.split(",") if origin.strip()]
    return origins or list(DEFAULT_CORS_ORIGINS)


def _is_loopback(host: str | None) -> bool:
    try:
        if host is None:
            return False
        address = ip_address(host)
        if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
            return address.ipv4_mapped.is_loopback
        return address.is_loopback
    except ValueError:
        return False


def _is_local_user(request: Request) -> bool:
    # The desktop API has no remotely authenticated user. Check Host as well as
    # the peer and Origin so browser requests cannot rely on DNS rebinding or CORS alone.
    origin = request.headers.get("origin")
    host = request.url.hostname
    return (request.client is not None and _is_loopback(request.client.host)
            and (host == "localhost" or _is_loopback(host))
            and (origin is None or origin in _cors_origins()))


def _require_local_user(request: Request, *, detail: str) -> None:
    if not _is_local_user(request):
        raise HTTPException(status_code=403, detail=detail)


MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
_MULTIPART_OVERHEAD_BYTES = 1024 * 1024
_BOUNDARY_RE = re.compile(r'boundary=(?:"([^"]+)"|([^;\s]+))', re.IGNORECASE)
_DISP_PARAM_RE = re.compile(r';\s*([a-zA-Z0-9_*-]+)\s*=\s*(?:"((?:\\.|[^"])*)"|([^;\s]*))')
_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _sanitize_attachment_filename(raw_name: str | None) -> str:
    leaf = (raw_name or "").replace("\\", "/").split("/")[-1].strip()
    leaf = _UNSAFE_FILENAME_RE.sub("_", leaf).strip(". ")
    if not leaf or leaf in {".", ".."}:
        return "attachment.bin"
    if len(leaf) > 180:
        stem, dot, ext = leaf.rpartition(".")
        if dot and ext and len(ext) <= 16:
            return f"{stem[:180 - len(ext) - 1]}.{ext}"
        return leaf[:180]
    return leaf


def _decode_rfc5987(value: str) -> str:
    if "''" in value:
        charset, _, encoded = value.partition("''")
        try:
            return unquote(encoded, encoding=charset or "utf-8", errors="replace")
        except LookupError:
            return unquote(encoded, encoding="utf-8", errors="replace")
    return unquote(value, encoding="utf-8", errors="replace")


def _parse_content_disposition(header_value: str) -> tuple[str | None, str | None]:
    field_name: str | None = None
    filename: str | None = None
    filename_ext: str | None = None
    for match in _DISP_PARAM_RE.finditer(header_value):
        key = match.group(1).lower()
        raw_val = match.group(2) if match.group(2) is not None else (match.group(3) or "")
        if match.group(2) is not None:
            raw_val = raw_val.replace('\\"', '"').replace("\\\\", "\\")
        if key == "name":
            field_name = raw_val
        elif key == "filename":
            filename = raw_val
        elif key == "filename*":
            filename_ext = _decode_rfc5987(raw_val)
    return field_name, filename_ext if filename_ext is not None else filename


_INLINE_IMAGE_MIMES = frozenset({
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/bmp",
    "image/avif",
})
_ATTACHMENT_CSP = "sandbox; default-src 'none'"
_HTML_SNIFF_RE = re.compile(
    rb"^\s*(?:<!doctype\s+html\b|<html\b|<script\b|<head\b|<body\b|<iframe\b|<object\b|<embed\b|<meta\b|<svg\b)",
    re.IGNORECASE,
)
_PUBLIC_ATTACHMENT_KEYS = ("id", "filename", "mime", "size")
_THREAD_PRIVATE_EVENT_KEYS = frozenset({
    "checkpoint", "session_id", "session_ref", "pi_session_ref", "snapshot_ref", "params_digest",
    "handoff_ref", "stderr",
})


def _sanitize_payload_value(value, private_keys: frozenset[str] = frozenset()):
    if isinstance(value, list):
        return [_sanitize_payload_value(item, private_keys) for item in value]
    if isinstance(value, dict):
        sanitized: dict = {}
        for key, item in value.items():
            if key in private_keys:
                continue
            if key == "attachments" and isinstance(item, list):
                sanitized[key] = [
                    {pub_key: entry[pub_key] for pub_key in _PUBLIC_ATTACHMENT_KEYS if pub_key in entry}
                    if isinstance(entry, dict)
                    else _sanitize_payload_value(entry, private_keys)
                    for entry in item
                ]
            else:
                sanitized[key] = _sanitize_payload_value(item, private_keys)
        return sanitized
    return value


def _public_event(event: Event, *, thread_scoped: bool = False) -> Event:
    sanitized = _sanitize_payload_value(event.payload, _THREAD_PRIVATE_EVENT_KEYS if thread_scoped else frozenset())
    if sanitized == event.payload:
        return event
    return event.model_copy(update={"payload": sanitized})


def _sniff_attachment_mime(head: bytes, filename: str) -> str:
    """Determine MIME from file content magic bytes, never trusting client Content-Type."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"BM"):
        return "image/bmp"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brands = {head[8:12], *(head[i:i + 4] for i in range(16, min(len(head), 64) - 3, 4))}
        if brands & {b"avif", b"avis"}:
            return "image/avif"
    if head.startswith(b"%PDF-"):
        return "application/pdf"

    ext = Path(filename).suffix.lower()
    if head.startswith(b"\x1f\x8b"):
        return "image/svg+xml" if ext == ".svgz" else "application/gzip"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        if ext in {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}:
            return mimetypes.guess_type(filename)[0] or "application/zip"
        return "application/zip"

    text_head = head
    if text_head.startswith(b"\xef\xbb\xbf"):
        text_head = text_head[3:]
    elif text_head.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text_head = text_head.decode("utf-16").encode("utf-8", errors="replace")
        except UnicodeDecodeError:
            text_head = b""
    sample = text_head[:1024].lstrip(b" \t\r\n\x0b\x0c")
    sample_lower = sample.lower()
    if b"<svg" in sample_lower or sample_lower.startswith(b"<!doctype svg"):
        return "image/svg+xml"
    if _HTML_SNIFF_RE.match(sample_lower) or (
        sample_lower.startswith(b"<?xml")
        and any(tok in sample_lower for tok in (b"<html", b"<!doctype html", b"<xhtml", b"<script"))
    ):
        return "text/html"
    if sample_lower.startswith(b"<?xml"):
        return "application/xml"

    if ext in {".svg", ".svgz"}:
        return "image/svg+xml"
    if ext in {".html", ".htm", ".xhtml"}:
        return "text/html"

    guessed = (mimetypes.guess_type(filename)[0] or "").lower()
    if guessed in _INLINE_IMAGE_MIMES:
        # Magic bytes did not match a raster image; refuse to classify as inline image.
        return "application/octet-stream"
    if guessed.startswith("text/") and b"\x00" in head:
        return "application/octet-stream"
    return guessed or "application/octet-stream"


_ATTACHMENT_IMAGE_EXT_MIMES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
}
_ATTACHMENT_ZIP_EXT_MIMES: dict[str, str] = {
    ".zip": "application/zip",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".odp": "application/vnd.oasis.opendocument.presentation",
}
_ATTACHMENT_AUDIO_VIDEO_EXT_MIMES: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".mp4": "video/mp4",
    ".m4a": "audio/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
}
_ATTACHMENT_BLOCKED_EXTS: frozenset[str] = frozenset({
    ".exe",
    ".dll",
    ".msi",
    ".scr",
    ".com",
    ".html",
    ".htm",
    ".svg",
    ".svgz",
    ".xhtml",
})
_ATTACHMENT_TEXT_EXT_MIMES: dict[str, str] = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".rst": "text/plain",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".json": "application/json",
    ".jsonl": "application/json",
    ".jsonc": "application/json",
    ".ipynb": "application/json",
    ".yaml": "text/yaml",
    ".yml": "text/yaml",
    ".toml": "application/toml",
    ".xml": "application/xml",
    ".ini": "text/plain",
    ".cfg": "text/plain",
    ".conf": "text/plain",
    ".env": "text/plain",
    ".log": "text/plain",
    ".sql": "text/plain",
    ".diff": "text/plain",
    ".patch": "text/plain",
    ".py": "text/x-python",
    ".ts": "text/plain",
    ".tsx": "text/plain",
    ".js": "text/javascript",
    ".jsx": "text/javascript",
    ".mjs": "text/javascript",
    ".cjs": "text/javascript",
    ".sh": "text/plain",
    ".bash": "text/plain",
    ".zsh": "text/plain",
    ".ps1": "text/plain",
    ".bat": "text/plain",
    ".cmd": "text/plain",
    ".c": "text/plain",
    ".h": "text/plain",
    ".cpp": "text/plain",
    ".hpp": "text/plain",
    ".cc": "text/plain",
    ".cs": "text/plain",
    ".java": "text/plain",
    ".kt": "text/plain",
    ".go": "text/plain",
    ".rs": "text/plain",
    ".rb": "text/plain",
    ".php": "text/plain",
    ".lua": "text/plain",
    ".r": "text/plain",
    ".m": "text/plain",
    ".swift": "text/plain",
    ".dart": "text/plain",
    ".vue": "text/plain",
    ".svelte": "text/plain",
    ".css": "text/css",
    ".scss": "text/plain",
    ".less": "text/plain",
    ".gradle": "text/plain",
    ".properties": "text/plain",
    ".dockerfile": "text/plain",
    ".makefile": "text/plain",
    ".gitignore": "text/plain",
    ".editorconfig": "text/plain",
    ".tex": "text/plain",
    ".bib": "text/plain",
}
_MACHO_MAGICS: tuple[bytes, ...] = (
    b"\xfe\xed\xfa\xce",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
)
_LOGGER = logging.getLogger(__name__)
_ALLOWED_C0_BYTES = frozenset((0x09, 0x0A, 0x0C, 0x0D, 0x1B))
_TEXT_HEAD_LIMIT = 64 * 1024
_TEXT_TAIL_LIMIT = 8 * 1024
_MAX_BINARY_CONTROL_RATIO = 0.01


def _is_executable_binary_magic(head: bytes) -> bool:
    """Detect PE (MZ/PE), ELF, and Mach-O executable binary headers."""
    if head.startswith(b"\x7fELF") or head.startswith(_MACHO_MAGICS):
        return True
    if head.startswith(b"MZ"):
        if len(head) >= 64:
            e_lfanew = int.from_bytes(head[60:64], "little")
            if 0 < e_lfanew <= len(head) - 4 and head[e_lfanew : e_lfanew + 4] == b"PE\x00\x00":
                return True
        if len(head) >= 4 and (head[2:4] == b"\x90\x00" or head[2] == 0x00 or b"\x00" in head[:64]):
            return True
    return False


def _matches_audio_video_magic(ext: str, head: bytes) -> bool:
    if ext == ".mp3":
        return head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
    if ext == ".wav":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    if ext == ".ogg":
        return head.startswith(b"OggS")
    if ext == ".flac":
        return head.startswith(b"fLaC")
    if ext in {".mp4", ".m4a", ".mov"}:
        return len(head) >= 12 and head[4:8] == b"ftyp"
    if ext in {".webm", ".mkv"}:
        return head.startswith(b"\x1a\x45\xdf\xa3")
    return False


def _is_binary_control_byte(byte: int) -> bool:
    return (byte < 0x20 and byte not in _ALLOWED_C0_BYTES) or byte == 0x7F


def _is_valid_utf16_text_attachment(head: bytes, tail: bytes) -> bool:
    is_le = head.startswith(b"\xff\xfe")
    encoding = "utf-16-le" if is_le else "utf-16-be"
    byteorder = "little" if is_le else "big"
    try:
        head_text = codecs.getincrementaldecoder("utf-16")("strict").decode(head, final=not tail)
        tail_text = ""
        if tail:
            aligned_tail = tail
            if len(aligned_tail) >= 2:
                first_unit = int.from_bytes(aligned_tail[:2], byteorder)
                if 0xDC00 <= first_unit <= 0xDFFF:
                    aligned_tail = aligned_tail[2:]
            tail_text = aligned_tail.decode(encoding)
    except UnicodeDecodeError:
        return False

    for chunk in (head_text, tail_text):
        if not chunk:
            continue
        if "\x00" in chunk:
            return False
        bad_controls = sum(1 for ch in chunk if _is_binary_control_byte(ord(ch)))
        if bad_controls / len(chunk) >= _MAX_BINARY_CONTROL_RATIO:
            return False
    return True


def _is_valid_text_attachment(head: bytes, *, tail: bytes = b"") -> bool:
    if not head and not tail:
        return True
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return _is_valid_utf16_text_attachment(head, tail)
    for chunk in (head, tail):
        if not chunk:
            continue
        if b"\x00" in chunk:
            return False
        bad_controls = sum(1 for b in chunk if _is_binary_control_byte(b))
        if bad_controls / len(chunk) >= _MAX_BINARY_CONTROL_RATIO:
            return False
    return True


def _validate_attachment_type(head: bytes, filename: str, *, tail: bytes = b"") -> str:
    """Validate uploaded attachment against blacklist + spoofed magic-byte rules."""
    ext = Path(filename).suffix.lower()
    if ext in _ATTACHMENT_BLOCKED_EXTS:
        raise HTTPException(status_code=415, detail=f"不支持的文件类型：{ext}")

    if _is_executable_binary_magic(head):
        raise HTTPException(status_code=415, detail="不支持可执行二进制文件")

    if ext in _ATTACHMENT_IMAGE_EXT_MIMES:
        expected_mime = _ATTACHMENT_IMAGE_EXT_MIMES[ext]
        sniffed = _sniff_attachment_mime(head[:1024], filename)
        if sniffed != expected_mime:
            raise HTTPException(status_code=415, detail=f"文件内容与扩展名 {ext} 不符")
        return expected_mime

    if ext == ".pdf":
        if not head.startswith(b"%PDF-"):
            raise HTTPException(status_code=415, detail="文件内容与扩展名 .pdf 不符")
        return "application/pdf"

    if ext in _ATTACHMENT_ZIP_EXT_MIMES:
        if not head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
            raise HTTPException(status_code=415, detail=f"文件内容与扩展名 {ext} 不符")
        return _ATTACHMENT_ZIP_EXT_MIMES[ext]

    if ext in {".gz", ".tgz"} and head.startswith(b"\x1f\x8b"):
        return "application/gzip"

    if ext == ".7z" and head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "application/x-7z-compressed"

    if ext == ".tar" and len(head) >= 262 and head[257:262] == b"ustar":
        return "application/x-tar"

    if ext == ".rtf" and head.startswith(b"{\\rtf"):
        return "application/rtf"

    if ext in _ATTACHMENT_AUDIO_VIDEO_EXT_MIMES and _matches_audio_video_magic(ext, head):
        return _ATTACHMENT_AUDIO_VIDEO_EXT_MIMES[ext]

    if _is_valid_text_attachment(head, tail=tail):
        return _ATTACHMENT_TEXT_EXT_MIMES.get(ext, "text/plain")

    return "application/octet-stream"


async def _stream_multipart_attachment(
    request: Request,
    root: Path,
    attachment_id: str,
    *,
    max_bytes: int = MAX_ATTACHMENT_BYTES,
) -> tuple[str, Path, int, str, str, str]:
    """Stream multipart/form-data upload to a temp file without buffering the whole payload."""
    content_type = request.headers.get("content-type") or ""
    if "multipart/form-data" not in content_type.lower():
        raise HTTPException(status_code=415, detail="Expected multipart/form-data")
    boundary_match = _BOUNDARY_RE.search(content_type)
    if not boundary_match:
        raise HTTPException(status_code=400, detail="Missing multipart boundary")
    boundary_str = boundary_match.group(1) or boundary_match.group(2)
    if not boundary_str:
        raise HTTPException(status_code=400, detail="Empty multipart boundary")

    hard_stream_limit = max_bytes + _MULTIPART_OVERHEAD_BYTES
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > hard_stream_limit:
                raise HTTPException(status_code=413, detail="Attachment exceeds 25 MB limit")
        except ValueError:
            pass

    root.mkdir(parents=True, exist_ok=True)
    tmp_path = (root / f".tmp-{attachment_id}.part").resolve()
    if not tmp_path.is_relative_to(root):
        raise HTTPException(status_code=400, detail="Invalid temporary attachment path")

    boundary_bytes = boundary_str.encode("latin-1")
    first_delim = b"--" + boundary_bytes
    part_needle = b"\n--" + boundary_bytes
    tail_guard = len(part_needle) + 1
    header_limit = 64 * 1024
    text_limit = 8 * 1024

    buf = bytearray()
    state = "PREAMBLE"
    closed = False
    conversation_id = "default"
    current_kind: str | None = None
    field_buf = bytearray()
    tmp_fh = None
    file_size = 0
    total_stream_bytes = 0
    head_buf = bytearray()
    digest = hashlib.sha256()
    safe_name: str | None = None
    seen_file = False

    def _reset_file() -> None:
        nonlocal tmp_fh, file_size, digest
        if tmp_fh is not None:
            tmp_fh.close()
            tmp_fh = None
        tmp_path.unlink(missing_ok=True)
        file_size = 0
        head_buf.clear()
        digest = hashlib.sha256()

    def _write_file_bytes(data: bytes | memoryview) -> None:
        nonlocal file_size
        n = len(data)
        if not n:
            return
        if file_size + n > max_bytes:
            raise HTTPException(status_code=413, detail="Attachment exceeds 25 MB limit")
        assert tmp_fh is not None
        tmp_fh.write(data)
        digest.update(data)
        if len(head_buf) < _TEXT_HEAD_LIMIT:
            take = min(_TEXT_HEAD_LIMIT - len(head_buf), n)
            head_buf.extend(data[:take])
        file_size += n

    def _drain_buf(eof: bool) -> bool:
        nonlocal state, current_kind, conversation_id, tmp_fh, safe_name, seen_file
        while True:
            if state == "PREAMBLE":
                search_pos = 0
                matched_at = -1
                while True:
                    idx = buf.find(first_delim, search_pos)
                    if idx == -1:
                        break
                    if idx == 0 or buf[idx - 1:idx] in (b"\n", b"\r"):
                        matched_at = idx
                        break
                    search_pos = idx + 1
                if matched_at == -1:
                    keep = len(first_delim) + 1
                    if len(buf) > keep:
                        del buf[:-keep]
                    return False
                del buf[:matched_at + len(first_delim)]
                state = "AFTER_BOUNDARY"
                continue

            if state == "AFTER_BOUNDARY":
                while buf[:1] in (b" ", b"\t"):
                    del buf[:1]
                if len(buf) < 2:
                    if eof:
                        raise HTTPException(status_code=400, detail="Malformed multipart boundary")
                    return False
                if buf.startswith(b"--"):
                    del buf[:2]
                    state = "AFTER_CLOSE"
                    continue
                if buf.startswith(b"\r\n"):
                    del buf[:2]
                    state = "PART_HEADERS"
                    continue
                if buf.startswith(b"\n"):
                    del buf[:1]
                    state = "PART_HEADERS"
                    continue
                raise HTTPException(status_code=400, detail="Malformed multipart boundary")

            if state == "AFTER_CLOSE":
                ws = 0
                while ws < len(buf) and buf[ws] in (32, 9):
                    ws += 1
                if ws:
                    del buf[:ws]
                if len(buf) == 0:
                    return eof
                if buf.startswith(b"\r\n"):
                    return True
                if buf == b"\r" and not eof:
                    return False
                raise HTTPException(status_code=400, detail="Malformed closing multipart boundary")

            if state == "PART_HEADERS":
                crlf = buf.find(b"\r\n\r\n")
                lf = buf.find(b"\n\n")
                if crlf != -1 and (lf == -1 or crlf <= lf):
                    sep_idx, sep_len = crlf, 4
                elif lf != -1:
                    sep_idx, sep_len = lf, 2
                else:
                    if len(buf) > header_limit:
                        raise HTTPException(status_code=400, detail="Multipart headers too large")
                    if eof:
                        raise HTTPException(status_code=400, detail="Incomplete multipart headers")
                    return False
                if sep_idx > header_limit:
                    raise HTTPException(status_code=400, detail="Multipart headers too large")
                header_bytes = bytes(buf[:sep_idx])
                del buf[:sep_idx + sep_len]

                headers: dict[str, str] = {}
                for line in header_bytes.decode("utf-8", errors="replace").splitlines():
                    if ":" in line:
                        k, _, v = line.partition(":")
                        headers[k.strip().lower()] = v.strip()

                disposition = headers.get("content-disposition", "")
                field_name, raw_filename = _parse_content_disposition(disposition)
                if field_name == "conversation_id" and raw_filename is None:
                    current_kind = "conversation_id"
                    field_buf.clear()
                elif raw_filename is not None or field_name == "file":
                    if seen_file and field_name != "file":
                        current_kind = "skip"
                    else:
                        if tmp_fh is not None:
                            _reset_file()
                        safe_name = _sanitize_attachment_filename(raw_filename)
                        tmp_fh = tmp_path.open("wb")
                        seen_file = True
                        current_kind = "file"
                else:
                    current_kind = "skip"
                state = "PART_BODY"
                continue

            if state == "PART_BODY":
                search_pos = 0
                found_idx = -1
                need_more = False
                while True:
                    idx = buf.find(part_needle, search_pos)
                    if idx == -1:
                        break
                    after_start = idx + len(part_needle)
                    if len(buf) < after_start + 2:
                        if not eof:
                            need_more = True
                            found_idx = idx
                            break
                        search_pos = idx + 1
                        continue
                    after = buf[after_start:after_start + 2]
                    if after == b"--" or after == b"\r\n" or after[:1] == b"\n" or after[:1] in (b" ", b"\t"):
                        found_idx = idx
                        break
                    search_pos = idx + 1

                if found_idx != -1 and not need_more:
                    body_end = found_idx - 1 if found_idx > 0 and buf[found_idx - 1:found_idx] == b"\r" else found_idx
                    part_tail = memoryview(buf)[:body_end]
                    try:
                        if current_kind == "file":
                            _write_file_bytes(part_tail)
                            if tmp_fh is not None:
                                tmp_fh.flush()
                                tmp_fh.close()
                                tmp_fh = None
                        elif current_kind == "conversation_id":
                            if len(field_buf) + len(part_tail) > text_limit:
                                raise HTTPException(status_code=400, detail="conversation_id field too large")
                            field_buf.extend(part_tail)
                            candidate_cid = field_buf.decode("utf-8", errors="replace").strip()
                            if candidate_cid:
                                conversation_id = candidate_cid[:200]
                    finally:
                        part_tail.release()
                    current_kind = None
                    del buf[:found_idx + len(part_needle)]
                    state = "AFTER_BOUNDARY"
                    continue

                if eof:
                    raise HTTPException(status_code=400, detail="Incomplete multipart upload")

                safe_len = max(0, found_idx - 1) if need_more else max(0, len(buf) - tail_guard)
                if safe_len > 0:
                    chunk_view = memoryview(buf)[:safe_len]
                    try:
                        if current_kind == "file":
                            _write_file_bytes(chunk_view)
                        elif current_kind == "conversation_id":
                            if len(field_buf) + len(chunk_view) > text_limit:
                                raise HTTPException(status_code=400, detail="conversation_id field too large")
                            field_buf.extend(chunk_view)
                    finally:
                        chunk_view.release()
                    del buf[:safe_len]
                return False

    returned = False
    try:
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total_stream_bytes += len(chunk)
                if total_stream_bytes > hard_stream_limit:
                    raise HTTPException(status_code=413, detail="Attachment exceeds 25 MB limit")
                buf.extend(chunk)
                if _drain_buf(eof=False):
                    closed = True
                    break
        except ClientDisconnect as exc:
            raise HTTPException(status_code=400, detail="Client disconnected during upload") from exc

        if not closed:
            if _drain_buf(eof=True):
                closed = True

        if not closed:
            raise HTTPException(status_code=400, detail="Incomplete multipart upload")
        if not seen_file or safe_name is None:
            raise HTTPException(status_code=422, detail="Missing uploaded file part")
        if tmp_fh is not None:
            tmp_fh.flush()
            tmp_fh.close()
            tmp_fh = None

        head_bytes = bytes(head_buf)
        tail_bytes = b""
        if file_size > len(head_bytes):
            tail_start = max(0, file_size - _TEXT_TAIL_LIMIT)
            if head_bytes.startswith((b"\xff\xfe", b"\xfe\xff")) and tail_start % 2 == 1:
                tail_start += 1
            with tmp_path.open("rb") as rf:
                rf.seek(tail_start)
                tail_bytes = rf.read(_TEXT_TAIL_LIMIT)

        validated_mime = _validate_attachment_type(head_bytes, safe_name, tail=tail_bytes)
        returned = True
        return safe_name, tmp_path, file_size, digest.hexdigest(), validated_mime, conversation_id
    finally:
        if not returned:
            if tmp_fh is not None:
                with suppress(OSError):
                    tmp_fh.close()
                tmp_fh = None
            with suppress(OSError):
                tmp_path.unlink(missing_ok=True)


def _admission_http_error(exc: BudgetBlocked | ProviderWaitCancelled | TaskUsagePaused) -> HTTPException:
    details = exc.details() if isinstance(exc, BudgetBlocked) else {"code": exc.code, "retryable": False}
    return HTTPException(status_code=409, detail=details)


def _attention_minutes() -> float:
    """Minutes a pending approval must wait before it shows up in /attention.

    Default 30 minutes; provisional — the threshold is to be tuned after the
    user tries it in real use (TASK-28 B).
    """
    raw = os.environ.get("LAVENDER_ATTENTION_MINUTES")
    if raw is not None:
        try:
            value = float(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return 30.0


class _OfflineModel:
    """Make the API usable without an API key; tool scenarios use FakeModelClient."""

    async def chat(self, request: ChatRequest) -> ChatResponse:
        if request.phase == "classify":
            return ChatResponse(classifications=[Classification(message_id=m.id, kind="question")
                                                 for m in request.messages])
        return ChatResponse(text="收到你的消息了。当前未连接模型，请先配置模型连接。")


def _task_view(
    repo: Repository,
    task: Task,
    *,
    events: list[Event] | None = None,
    subscription_events: list[Event] | None = None,
    pending_approvals: list[Approval] | None = None,
) -> TaskView:
    brief = repo.current_brief(task.id)
    all_runs = repo.list(Run, task_id=task.id)
    runs = all_runs[-10:]
    run_ids = {run.id for run in runs}
    all_results = repo.list(Result, task_id=task.id)
    results = [result for result in all_results if result.run_id in run_ids]
    try:
        schedule = repo.get_schedule(task.id)
    except KeyError:
        schedule = None
    cell = dossier_state(
        repo,
        task,
        events=events,
        subscription_events=subscription_events,
        runs=all_runs,
        results=all_results,
        schedule=schedule,
        pending_approvals=pending_approvals,
    )
    lifecycle = dossier_stage(repo, task, utcnow(), events=events, subscription_events=subscription_events,
                              runs=all_runs, results=all_results, pending_approvals=pending_approvals)
    return TaskView(task=task, brief=brief, schedule=schedule, runs=runs, results=results,
                    archived_at=task.archived_at, viewed_at=task.viewed_at,
                    unarchived_at=task.unarchived_at, dossier_state=cell, dossier_stage=lifecycle)


def _belongs(event, task_id: str, run_ids: set[str]) -> bool:
    payload = event.payload
    if payload.get("task_id") == task_id:
        return True
    if event.kind in {"tasks.created", "task.updated"} and payload.get("id") == task_id:
        return True
    if payload.get("run_id") in run_ids:
        return True
    return False


def _task_events(repo: Repository, task: Task) -> list:
    run_ids = {run.id for run in repo.list(Run, task_id=task.id)}
    return [event for event in repo.events(conversation_id=task.conversation_id)
            if _belongs(event, task.id, run_ids)]


def _pending_approvals(repo: Repository, task: Task) -> list[Approval]:
    if task.status == "cancelled":
        return []
    return repo.list(Approval, task_id=task.id, conversation_id=task.conversation_id, status="pending")


def _needs_user(repo: Repository, task: Task) -> bool:
    return task.status == "waiting_user" or bool(_pending_approvals(repo, task))


def _unhandled_cards(repo: Repository, task: Task) -> list:
    if task.status == "cancelled":
        return []
    events = _task_events(repo, task)
    guard = repo.task_usage_guard(task.id)
    decisions = {e.payload.get("episode") for e in events
                 if (e.kind == CHOSEN and e.trust == "user_typed")
                 or (e.kind in {"subscription.wait", "subscription.reset"} and e.trust == "core")}
    decisions.update(e.payload.get("previous_episode") for e in repo.subscription_events()
                     if e.kind == "subscription.cooldown")
    cards = [event for event in events if event.kind == "card.inserted"
             and event.payload.get("kind") != "task_result"]
    return [card for card in cards
            if not any(event.id > card.id and event.kind in HANDLED_CARD_EVENTS for event in events)] + [
        e for e in events if e.kind == CARD and e.trust == "core" and e.payload.get("episode") not in decisions
        and task.status != "cancelled"
    ] + [
        e for e in events if e.kind == PAUSED and e.trust == "core"
        and guard is not None and guard["state"] == "paused" and e.payload.get("episode") == guard["episode"]
        and task.status != "cancelled"
    ]


def create_app(db_path: str | Path = "core.db", model: ModelClient | None = None,
               tools: list[Tool] = (), workspace: str | Path = ".",
               scheduler: Scheduler | None = None) -> FastAPI:
    github_source: GitHubNotificationsSource | None = None

    def refresh_local_dir_watches() -> None:
        scheduler = app.state.scheduler
        environment = app.state.local_dir_environment_watches
        rows = [row for row in app.state.repo.local_dir_watches(enabled_only=True)
                if not any(watch.describes(row["root_path"], row["alias"]) for watch in environment)]
        existing = {(watch.watch_id, watch.generation): watch for watch in scheduler.local_dir_watches}
        managed = LocalDirectoryWatch.from_registered(
            rows, app.state.local_dir_db_path, app.state.local_dir_data_dirs, check_root=checked_folder_root,
        )
        active = [*environment, *(existing.get((watch.watch_id, watch.generation), watch) for watch in managed)]
        scheduler.local_dir_watches = [watch for watch in scheduler.local_dir_watches if watch in active]
        scheduler.local_dir_watches.extend(watch for watch in active if watch not in scheduler.local_dir_watches)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal github_source
        if github_source is None:
            github_source = GitHubNotificationsSource.from_env(fetch=getattr(app.state, "github_fetch", None))
            # Keep this core-only secret out of inherited shell/worker environments.
            os.environ.pop(GITHUB_TOKEN_ENV, None)
        mail_oauth = app.state.mail_oauth = GmailOAuth.from_env(Path(workspace) / ".lavender" / "gmail")
        # The same admission authority also serves the adapter integrations in W5u/v.
        guard_limits = UsageGuardLimits.from_env()
        usd_limits = UsdLimits.from_env()
        limiter = app.state.provider_rate_limiter = ProviderRateLimiter.from_env()
        repo = Repository(db_path)
        task_scheduler = scheduler or Scheduler(repo, workspace, rss_fetch=getattr(app.state, "rss_fetch", None))
        usage_guard = TaskUsageGuard(repo, limiter, guard_limits, usd_limits=usd_limits)
        task_scheduler.usage_guard = app.state.usage_guard = usage_guard
        app.state.usage_ledger = usage_guard.ledger
        memory = MemoryStore.from_env(workspace)
        memory.ensure()
        # TASK-22: create the security policy on first core start, never overwrite.
        load_policy(workspace)
        chosen = model if model is not None else (OpenAICompatClient.from_env() or _OfflineModel())
        if isinstance(chosen, OpenAICompatClient):
            chosen.usage_guard = usage_guard
        app.state.flash_judge = flash_judge = judge_from_env(usage_guard=usage_guard)
        flash_client = flash_judge.client if flash_judge is not None else None
        app.state.main_event_judge = (None if isinstance(chosen, _OfflineModel) else
                                      FlashJudge(chosen, getattr(chosen, "model", "main")))
        task_scheduler.github_source = github_source
        task_scheduler.mail_source = MailboxSource(GmailProvider(mail_oauth))
        task_scheduler.event_judge = flash_judge
        task_scheduler.main_event_judge = app.state.main_event_judge
        router_home = resolve_router_workspace(workspace)
        workspace_path = Path(workspace)
        local_dir_data_dirs = (memory.root, router_home, *(workspace_path / name for name in (
            ".lavender", ".lavender-cli-tmp", ".lavender-worktrees", ".failed_runs", "tasks", "memory",
        )))
        app.state.local_dir_data_dirs = local_dir_data_dirs
        app.state.local_dir_db_path = Path(db_path)
        app.state.local_dir_environment_watches = LocalDirectoryWatch.from_env(Path(db_path), local_dir_data_dirs)
        task_scheduler.local_dir_watches = list(app.state.local_dir_environment_watches)
        ensure_workspace(router_home)
        browser = Browser(workspace_path, router_workspace=router_home, repository=repo)
        app.state.browser = browser
        router = Router(repo, chosen,
                        [*tools, *script_task_tools(), *worker_task_tools(), *background_task_tools(),
                         *workspace_tools(), *memory_tools(), *persona_tools(),
                         *approval_tools()], workspace,
                        plugins=[browser.plugin()] if browser.status()["enabled"] else [],
                        scheduler=task_scheduler, memory=memory, router_workspace=router_home)
        app.state.repo = repo
        app.state.router = router
        app.state.scheduler = task_scheduler
        refresh_local_dir_watches()
        app.state.dreamer = Dreamer(repo, chosen, memory)
        heartbeat = app.state.heartbeat = LoopHeartbeat(asyncio.get_running_loop())
        attachment_root = (
            (Path(db_path).resolve().parent if str(db_path) != ":memory:" else Path(workspace).resolve())
            / "attachments"
        ).resolve()
        repo.cleanup_orphan_attachments(attachment_root)

        async def _reap_orphan_attachments() -> None:
            while True:
                await asyncio.sleep(24 * 60 * 60)
                try:
                    repo.cleanup_orphan_attachments(attachment_root)
                except Exception:
                    pass

        browser_reaper = asyncio.create_task(browser.reap_periodically(), name="browser-idle-reaper")
        attachment_reaper = asyncio.create_task(_reap_orphan_attachments(), name="attachment-orphan-reaper")
        try:
            await task_scheduler.recover_usage_stops()
            task_scheduler.start()
            router.start()
            app.state.dreamer.start()
            heartbeat.start()
            yield
        finally:
            heartbeat.close()
            router.stop_serving()
            attachment_reaper.cancel()
            with suppress(asyncio.CancelledError):
                await attachment_reaper
            browser_reaper.cancel()
            with suppress(asyncio.CancelledError):
                await browser_reaper
            try:
                try:
                    await app.state.dreamer.close()
                    await task_scheduler.close()
                finally:
                    try:
                        await mail_oauth.close()
                    finally:
                        await router.close()
            finally:
                try:
                    await browser.close()
                finally:
                    limiter.close()
                    try:
                        for client in (chosen, flash_client):
                            if isinstance(client, OpenAICompatClient):
                                await client.drain()
                    finally:
                        repo.close()

    app = FastAPI(title="Lavender core", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins(),
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["*"],
    )

    @app.get("/heartbeat")
    async def core_heartbeat() -> JSONResponse:
        # No DB, model, tool, or WebSocket catch-up work on the heartbeat path.
        ok = app.state.router.service_available
        return JSONResponse({"ok": ok, **app.state.heartbeat.snapshot()},
                            status_code=200 if ok else 503, headers={"Cache-Control": "no-store"})

    @app.get("/browser/status")
    async def browser_status(http_request: Request) -> dict:
        _require_local_user(http_request, detail="Browser status is local only")
        return app.state.browser.status()

    @app.get("/connectors/browser")
    async def browser_connectors(http_request: Request) -> list[dict]:
        _require_local_user(http_request, detail="Browser connectors are local only")
        return app.state.browser.connectors()

    @app.post("/connectors/browser/logout")
    async def logout_browser_connector(http_request: Request, site: Annotated[str, Query()]) -> dict:
        _require_local_user(http_request, detail="Browser logout is local only")
        try:
            return await app.state.browser.logout(site)
        except ValueError as exc:
            raise HTTPException(400, "Invalid browser connector site") from exc
        except (OSError, RuntimeError) as exc:
            raise HTTPException(503, "Browser connector unavailable") from exc

    @app.post("/model/rate-limit/waits/{wait_id}/cancel")
    async def cancel_provider_wait(wait_id: str) -> dict[str, bool]:
        # A click may race a grant. Never cancel or release an already claimed permit.
        return {"cancelled": app.state.provider_rate_limiter.cancel_wait(wait_id)}

    @app.post("/conversations/{conversation_id}/handles/{handle_id}/promote")
    async def promote_conversation_handle(conversation_id: str, handle_id: str,
                                          http_request: Request) -> dict:
        _require_local_user(http_request, detail="仅受信的本地用户可以升档后台操作。")
        try:
            result = await app.state.router.promote_handle(handle_id, conversation_id=conversation_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Handle not found") from None
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        task_id = result.get("task_id")
        if isinstance(task_id, str) and task_id:
            task = app.state.repo.get(Task, task_id)
            result = {**result, "task": task.model_dump(mode="json")}
        return result

    def _attachments_root() -> Path:
        data_root = Path(db_path).resolve().parent if str(db_path) != ":memory:" else Path(workspace).resolve()
        return (data_root / "attachments").resolve()

    def _resolve_attachment_file(attachment: Attachment) -> Path:
        root = _attachments_root()
        target = (root / attachment.storage_path).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise HTTPException(status_code=404, detail="Attachment file not found")
        return target

    @app.post("/attachments", response_model=AttachmentResponse, status_code=201)
    async def upload_attachment(http_request: Request) -> AttachmentResponse:
        _require_local_user(http_request, detail="Attachments are local only")
        attachment_id = new_id()
        root = _attachments_root()
        tmp_path: Path | None = None
        target_dir: Path | None = None
        committed = False
        try:
            filename, tmp_path, size, sha256, mime, conversation_id = await _stream_multipart_attachment(
                http_request, root, attachment_id,
            )
            target_dir = (root / attachment_id).resolve()
            if not target_dir.is_relative_to(root):
                raise HTTPException(status_code=400, detail="Invalid attachment storage path")
            target_dir.mkdir(parents=True, exist_ok=True)
            target_file = (target_dir / filename).resolve()
            if not target_file.is_relative_to(target_dir):
                raise HTTPException(status_code=400, detail="Invalid attachment filename")
            os.replace(tmp_path, target_file)
            record = Attachment(
                id=attachment_id,
                conversation_id=conversation_id,
                filename=filename,
                mime=mime,
                size=size,
                sha256=sha256,
                storage_path=f"{attachment_id}/{filename}",
            )
            record = app.state.repo.save_attachment(record)
            committed = True
            return AttachmentResponse(
                id=record.id,
                conversation_id=record.conversation_id,
                filename=record.filename,
                mime=record.mime,
                size=record.size,
                sha256=record.sha256,
                created_at=record.created_at,
                url=f"/attachments/{record.id}",
            )
        finally:
            if not committed:
                if tmp_path is not None:
                    with suppress(OSError):
                        tmp_path.unlink(missing_ok=True)
                if target_dir is not None and target_dir.is_relative_to(root):
                    shutil.rmtree(target_dir, ignore_errors=True)

    @app.post("/attachments/{attachment_id}/touch")
    async def touch_attachment(attachment_id: str, http_request: Request) -> dict[str, str]:
        _require_local_user(http_request, detail="Attachments are local only")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", attachment_id):
            raise HTTPException(status_code=404, detail="Attachment not found")
        try:
            record = app.state.repo.get_attachment(attachment_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Attachment not found") from None
        _resolve_attachment_file(record)
        updated = app.state.repo.touch_attachment(attachment_id)
        last_touched = updated.last_touched or updated.created_at
        return {"id": updated.id, "last_touched": last_touched.isoformat()}

    @app.get("/attachments/{attachment_id}")
    async def get_attachment(attachment_id: str, http_request: Request) -> FileResponse:
        _require_local_user(http_request, detail="Attachments are local only")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", attachment_id):
            raise HTTPException(status_code=404, detail="Attachment not found")
        try:
            record = app.state.repo.get_attachment(attachment_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Attachment not found") from None
        target = _resolve_attachment_file(record)
        app.state.repo.touch_attachment(attachment_id)
        with target.open("rb") as fh:
            head = fh.read(1024)
        sniffed = _sniff_attachment_mime(head, record.filename)
        is_verified_inline = (
            sniffed in _INLINE_IMAGE_MIMES
            and record.mime in _INLINE_IMAGE_MIMES
            and sniffed == record.mime
        )
        disposition = "inline" if is_verified_inline else "attachment"
        media_type = (
            sniffed
            if is_verified_inline
            else (
                "application/octet-stream"
                if record.mime in _INLINE_IMAGE_MIMES
                else (record.mime or "application/octet-stream")
            )
        )
        return FileResponse(
            target,
            media_type=media_type,
            filename=record.filename,
            content_disposition_type=disposition,
            headers={
                "Content-Security-Policy": _ATTACHMENT_CSP,
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.delete("/attachments/{attachment_id}", status_code=204)
    async def delete_attachment(attachment_id: str, http_request: Request) -> Response:
        _require_local_user(http_request, detail="Attachments are local only")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", attachment_id):
            raise HTTPException(status_code=404, detail="Attachment not found")
        try:
            record = app.state.repo.get_attachment(attachment_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Attachment not found") from None

        root = _attachments_root()
        raw_dir = root / attachment_id
        expected_dir = raw_dir.resolve()
        raw_target = root / record.storage_path
        resolved_target = raw_target.resolve()
        if (
            raw_dir.is_symlink()
            or raw_target.is_symlink()
            or not expected_dir.is_relative_to(root)
            or expected_dir == root
            or not resolved_target.is_relative_to(expected_dir)
            or resolved_target == expected_dir
        ):
            raise HTTPException(status_code=400, detail="Invalid attachment storage path")

        if app.state.repo.is_attachment_referenced(attachment_id):
            raise HTTPException(
                status_code=409,
                detail="Attachment is referenced by a message and cannot be deleted",
            )

        try:
            if resolved_target.exists():
                resolved_target.unlink()
        except OSError as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to delete attachment file: {exc}",
            ) from exc

        if expected_dir.is_dir() and not expected_dir.is_symlink():
            try:
                shutil.rmtree(expected_dir)
            except OSError as exc:
                _LOGGER.warning(
                    "Attachment file %s deleted, but failed to remove directory %s: %s",
                    attachment_id,
                    expected_dir,
                    exc,
                )

        try:
            app.state.repo.delete_attachment(attachment_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Attachment not found") from None
        except ValueError:
            raise HTTPException(
                status_code=409,
                detail="Attachment is referenced by a message and cannot be deleted",
            ) from None

        return Response(status_code=204)

    @app.post("/messages", response_model=PostMessageResponse, status_code=202)
    async def post_message(request: PostMessageRequest, http_request: Request) -> PostMessageResponse:
        attached_meta: list[dict] = []
        if request.attachments:
            _require_local_user(http_request, detail="Attachments are local only")
            repo = app.state.repo
            for attachment_id in dict.fromkeys(request.attachments):
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", attachment_id):
                    raise HTTPException(status_code=422, detail=f"Invalid attachment id: {attachment_id}")
                try:
                    record = repo.get_attachment(attachment_id)
                except KeyError:
                    raise HTTPException(status_code=404, detail=f"Attachment not found: {attachment_id}") from None
                if record.conversation_id != request.conversation_id:
                    raise HTTPException(status_code=422, detail="Attachment belongs to another conversation")
                _resolve_attachment_file(record)
                attached_meta.append({
                    "id": record.id,
                    "filename": record.filename,
                    "mime": record.mime,
                    "size": record.size,
                })
        message, event = app.state.repo.receive_message(
            request.conversation_id,
            request.content,
            attachments=attached_meta or None,
            local_chat=_is_local_user(http_request),
        )
        return PostMessageResponse(message=message, event_id=event.id)

    def decide_thread_approval(thread: dict, approval: Approval, action: str) -> ThreadApprovalView:
        if action not in {"approve", "reject"}:
            raise HTTPException(status_code=422, detail="Expected approve or reject")
        try:
            decided = app.state.scheduler.decide_thread_approval(
                approval, "approved" if action == "approve" else "denied",
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return ThreadApprovalView.model_validate(app.state.repo.thread_approval_view(thread, decided))

    @app.post("/conversations/{conversation_id}/approvals/{approval_id}/actions")
    async def conversation_approval(conversation_id: str, approval_id: str,
                                    request: InboxActionRequest, http_request: Request) -> dict:
        repo = app.state.repo
        try:
            approval = repo.get(Approval, approval_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Approval not found") from None
        thread = repo.thread_for_task(approval.task_id) if approval.task_id is not None else None
        if thread is not None:
            _require_local_user(http_request, detail="Thread approval decisions are local only")
            if approval.conversation_id == conversation_id:
                return decide_thread_approval(thread, approval, request.action).model_dump(mode="json")
        if approval.conversation_id != conversation_id or approval.task_id is not None:
            raise HTTPException(status_code=409, detail="Approval does not belong to this conversation")
        if approval.tool_name == "browser":
            _require_local_user(http_request, detail="Browser approval decisions are local only")
        if request.action not in {"approve", "reject"}:
            raise HTTPException(status_code=422, detail="Expected approve or reject")
        try:
            decided = repo.decide_approval(approval_id,
                "approved" if request.action == "approve" else "denied")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        await app.state.router.apply_approval(decided)
        return decided.model_dump(mode="json")

    @app.get("/attention")
    async def get_attention() -> dict:
        """Pending approvals waiting past the threshold (Router avatar badge, TASK-28 B)."""
        repo = app.state.repo
        minutes = _attention_minutes()
        now = utcnow()
        cutoff = now - timedelta(minutes=minutes)
        waiting = []
        for approval in repo.list(Approval, status="pending"):
            if approval.created_at > cutoff:
                continue
            thread = repo.thread_for_task(approval.task_id) if approval.task_id is not None else None
            waiting.append({
                "id": approval.id,
                "conversation_id": approval.conversation_id,
                "task_id": approval.task_id,
                "thread_id": thread["id"] if thread is not None else None,
                "tool_name": approval.tool_name,
                "action_tiers": list(approval.action_tiers),
                "created_at": approval.created_at.isoformat(),
                "waiting_minutes": round((now - approval.created_at).total_seconds() / 60, 3),
            })
        waiting.sort(key=lambda item: item["created_at"])
        return {"threshold_minutes": minutes, "approvals": waiting}

    @app.get("/persona")
    async def get_persona() -> dict:
        """Read-only view of the current persona for a future settings page."""
        content, source = app.state.router.soul.read()
        return {"content": content, "source": source, "cap": SOUL_LIMIT}

    @app.post("/memory/dream")
    async def post_dream() -> dict:
        try:
            return await app.state.dreamer.run("manual")
        except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused) as exc:
            raise _admission_http_error(exc) from None
        except DreamError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None

    @app.post("/memory/profile/revert")
    async def revert_profile(request: ProfileRevertRequest) -> dict:
        try:
            event = await app.state.dreamer.revert_profile(request.event_id)
            return event.model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except (DreamError, OSError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None

    @app.get("/workspace/list")
    async def get_workspace_list(path: str = ".") -> dict:
        try:
            return list_directory(app.state.router.router_workspace, path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.get("/workspace/files")
    async def get_workspace_file(path: str = "") -> dict:
        try:
            return read_file(app.state.router.router_workspace, path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.get("/workspace/raw")
    async def get_workspace_raw(path: str = "") -> FileResponse:
        """Serve one workspace file verbatim, for image / PDF previews (TASK-23 D)."""
        workspace = app.state.router.router_workspace
        try:
            target = safe_workspace_path(workspace, path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        return FileResponse(target)

    # -- TASK-22: security policy, trash and versions (read + explicit undo) --

    @app.get("/security/policy")
    async def get_security_policy() -> dict:
        """Read-only view of the loaded policy (defaults are written on first run)."""
        return app.state.router.security.policy

    def trash_entries_by_id() -> dict[str, tuple[Path, dict]]:
        router = app.state.router
        # Keep Router file deletes recoverable, but prefer W4i's core trash on an ID collision.
        core_workspace = router.scheduler.workspace if router.scheduler is not None else router.workspace
        roots = dict.fromkeys((router.router_workspace, core_workspace.resolve()))
        return {entry["id"]: (root, entry) for root in roots for entry in list_trash(root)}

    @app.get("/trash")
    async def get_trash() -> dict:
        return {"entries": [entry for _, entry in trash_entries_by_id().values()]}

    @app.post("/trash/{entry_id}/restore")
    async def post_trash_restore(entry_id: str) -> dict:
        target = trash_entries_by_id().get(entry_id)
        if target is None:
            raise HTTPException(status_code=404, detail="No such trash entry")
        try:
            return restore_trash(target[0], entry_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None

    @app.get("/workspace/versions")
    async def get_workspace_versions(path: str) -> dict:
        workspace = app.state.router.router_workspace
        try:
            rel = relative_path(workspace, safe_workspace_path(workspace, path))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"path": rel, "versions": list_versions(workspace, rel)}

    @app.post("/workspace/versions/restore")
    async def post_workspace_version_restore(request: VersionRestoreRequest) -> dict:
        workspace = app.state.router.router_workspace
        try:
            rel = relative_path(workspace, safe_workspace_path(workspace, request.path))
            return restore_version(workspace, rel, request.version)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.post("/security/undo/{event_id}")
    async def post_security_undo(event_id: int) -> dict:
        repo = app.state.repo
        workspace = app.state.router.router_workspace
        events = repo.events(after=max(0, event_id - 1), limit=1)
        if not events or events[0].id != event_id:
            raise HTTPException(status_code=404, detail="Event not found")
        event = events[0]
        if event.kind != "security.action":
            raise HTTPException(status_code=409, detail="Not an undoable security action")
        undo = event.payload.get("undo")
        if not isinstance(undo, dict):
            raise HTTPException(status_code=409, detail="Nothing to undo for this action")
        kind = undo.get("kind")
        try:
            if kind == "trash":
                result = restore_trash(workspace, undo.get("id"))
            elif kind == "version":
                result = restore_version(workspace, undo.get("path"), undo.get("version"))
            else:
                raise HTTPException(status_code=409, detail="Nothing to undo for this action")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        repo.append_event(event.conversation_id, "security.undo",
                          {"event_id": event_id, "kind": kind, "result": result}, "core")
        return {"event_id": event_id, "kind": kind, "result": result}

    @app.get("/events", response_model=EventsResponse)
    async def get_events(after: Annotated[int, Query(ge=0)] = 0,
                         limit: Annotated[int, Query(ge=1, le=1000)] = 1000) -> EventsResponse:
        events = [_public_event(event) for event in app.state.repo.events(after, limit=limit)]
        return EventsResponse(events=events, last_event_id=events[-1].id if events else after)

    @app.get("/activity")
    async def get_activity(after: Annotated[int, Query(ge=0)] = 0,
                           limit: Annotated[int, Query(ge=1, le=1000)] = 500) -> dict:
        """Transient live-activity frames from the in-memory ring buffer (TASK-20)."""
        bus = app.state.router.activity.bus
        activities = bus.snapshot(after, limit)
        return {"activities": activities, "last_seq": bus.last_seq}

    @app.get("/folders", response_model=FoldersResponse, responses={403: {"description": "Local user required"}})
    async def get_folders(request: Request) -> FoldersResponse:
        """List registered folders in root-path order without accessing their contents."""
        _require_local_user(request, detail="Only trusted local users can list folders")
        rows = app.state.repo.connection.execute("SELECT id, root_path FROM folders ORDER BY root_path")
        return FoldersResponse(folders=[FolderView.model_validate(dict(row)) for row in rows])

    def checked_folder_root(value: str) -> str:
        router = app.state.router
        database = Path(workspace) / "core.db" if str(db_path) == ":memory:" else Path(db_path)
        try:
            return validate_folder_root(
                value, workspace=Path(workspace), db_path=database, memory=router.memory.root,
                router_workspace=router.router_workspace, policy=load_policy(workspace, create=False),
            )
        except (OSError, RuntimeError):
            raise HTTPException(status_code=422, detail="Folder root is not an accessible directory") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.post("/folders", response_model=FolderView, responses={403: {"description": "Local user required"}})
    async def register_folder(body: FolderRegistrationRequest, request: Request) -> FolderView:
        """Register an existing local directory, returning the same ID for the same root."""
        _require_local_user(request, detail="Only trusted local users can register folders")
        return FolderView.model_validate(app.state.repo.register_folder(checked_folder_root(body.root_path)))

    @app.delete("/folders/{folder_id}", status_code=204,
                responses={403: {"description": "Local user required"}, 404: {"description": "Folder not found"},
                           409: {"description": "Folder still has threads"}})
    async def remove_folder(folder_id: str, request: Request) -> Response:
        """Remove the registration only; never delete files or cascade to threads."""
        _require_local_user(request, detail="Only trusted local users can remove folders")
        try:
            app.state.repo.remove_folder(folder_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Folder not found") from None
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        refresh_local_dir_watches()
        return Response(status_code=204)

    @app.get("/threads", response_model=ThreadsResponse, responses={403: {"description": "Local user required"}})
    async def get_threads(request: Request) -> ThreadsResponse:
        """List registered threads by folder ID and thread ID without exposing adapter session state."""
        _require_local_user(request, detail="Only trusted local users can list threads")
        return ThreadsResponse(threads=[ThreadView.model_validate(row) for row in app.state.repo.thread_statuses()])

    def require_thread(thread_id: str) -> dict:
        try:
            return app.state.repo.registered_thread(thread_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Thread not found") from None

    def thread_approvals(thread: dict, task: Task) -> list[ThreadApprovalView]:
        repo = app.state.repo
        return [ThreadApprovalView.model_validate(repo.thread_approval_view(thread, approval))
                for approval in repo.list(Approval, task_id=task.id, conversation_id=task.conversation_id)]

    def thread_detail(thread_id: str) -> ThreadDetail:
        entry = require_thread(thread_id)
        repo = app.state.repo
        task = repo.get(Task, entry["task_id"])
        caps = worker_capabilities(entry["adapter"])
        return ThreadDetail.model_validate({
            **repo.thread_statuses(thread_id)[0],
            "root_path": entry["root_path"], "has_session": entry["session_id"] is not None,
            "directory_mode": entry["directory_mode"],
            "capabilities": dict(caps) if caps is not None else None,
            "approvals": thread_approvals(entry, task),
        })

    @app.get("/thread-runtimes", response_model=ThreadRuntimesResponse)
    async def get_thread_runtimes(request: Request) -> ThreadRuntimesResponse:
        _require_local_user(request, detail="Thread runtime availability is local only")
        from lavender.tasks.runtime_probe import probe_runtimes
        return ThreadRuntimesResponse(runtimes=probe_runtimes())

    def worktree_sandbox_reason(adapter: str) -> str | None:
        if os.name != "nt":
            return None
        from lavender.worker.external import sandbox_enabled
        if sandbox_enabled(os.environ):
            return None
        if adapter == "pi_rpc" and os.environ.get("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED") == "1":
            return None
        return "Windows 沙箱配置不允许此运行时使用独立 worktree。"

    async def thread_worktree_base(root: str, adapter: str) -> str:
        if adapter not in {"pi_rpc", "codex_app_server"}:
            raise HTTPException(status_code=422, detail="此运行时不支持独立 worktree。")
        if reason := worktree_sandbox_reason(adapter):
            raise HTTPException(status_code=422, detail=reason)
        from subprocess import TimeoutExpired
        from lavender.tasks.worktree import capture_base_commit
        try:
            return await asyncio.to_thread(capture_base_commit, root, workspace=workspace)
        except (OSError, ValueError, RuntimeError, TimeoutExpired):
            raise HTTPException(status_code=422, detail="独立 worktree 需要有效的 Git 仓库根目录和至少一次提交。") from None

    @app.get("/folders/{folder_id}/thread-directory-options")
    async def get_thread_directory_options(folder_id: str, adapter: Annotated[str, Query(max_length=32)],
                                           request: Request, response: Response) -> dict[str, str | None]:
        _require_local_user(request, detail="Thread directory options are local only")
        try:
            folder = app.state.repo.registered_folder(folder_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Folder not found") from None
        root = checked_folder_root(folder["root_path"])
        shared_reason = worktree_reason = None
        if os.name == "nt" and adapter == "pi_rpc":
            from lavender.worker.external import sandbox_enabled
            if sandbox_enabled(os.environ) or os.environ.get("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED") != "1":
                shared_reason = "当前 Windows Pi 沙箱不支持共享目录。"
        try:
            await thread_worktree_base(root, adapter)
        except HTTPException as exc:
            worktree_reason = exc.detail
        response.headers["Cache-Control"] = "no-store"
        return {"shared_reason": shared_reason, "worktree_reason": worktree_reason}

    @app.post("/threads", response_model=ThreadDetail, status_code=201,
              responses={403: {"description": "Local user required"}, 404: {"description": "Folder not found"}})
    async def create_thread(body: ThreadCreateRequest, request: Request) -> ThreadDetail:
        _require_local_user(request, detail="Only trusted local users can create threads")
        if "adapter" in body.model_fields_set and body.adapter != "gemini_acp":
            from lavender.tasks.runtime_probe import runtime_available
            if not runtime_available(body.adapter):
                raise HTTPException(status_code=409, detail=f"{body.adapter} CLI is unavailable")
        repo = app.state.repo
        try:
            folder = repo.registered_folder(body.folder_id)
            root = checked_folder_root(folder["root_path"])
            directory_mode = body.directory_mode
            worktree_repo = worktree_base = None
            if directory_mode == "worktree":
                worktree_repo = str(Path(root).resolve())
                worktree_base = await thread_worktree_base(worktree_repo, body.adapter)
            thread_id = repo.create_thread(body.folder_id, goal=body.goal, role=body.role,
                                           conversation_id=body.conversation_id, adapter=body.adapter,
                                           directory_mode=directory_mode, worktree_repo=worktree_repo,
                                           worktree_base=worktree_base)
        except KeyError:
            raise HTTPException(status_code=404, detail="Folder not found") from None
        return thread_detail(thread_id)

    @app.get("/threads/{thread_id}", response_model=ThreadDetail,
             responses={403: {"description": "Local user required"}, 404: {"description": "Thread not found"}})
    async def get_thread(thread_id: str, request: Request) -> ThreadDetail:
        _require_local_user(request, detail="Only trusted local users can read threads")
        return thread_detail(thread_id)

    thread_diff_slots = asyncio.Semaphore(2)


    @app.get("/threads/{thread_id}/diff", response_model=ThreadDiffResponse)
    async def get_thread_diff(thread_id: str, request: Request, response: Response) -> ThreadDiffResponse:
        _require_local_user(request, detail="Thread diffs are local only")
        if request.query_params:
            raise HTTPException(status_code=422, detail="Thread diff does not accept query parameters")
        thread = require_thread(thread_id)
        registered = Path(checked_folder_root(thread["root_path"]))
        if registered != Path(thread["root_path"]):
            raise HTTPException(status_code=409, detail="Registered folder root has changed")
        if thread_diff_slots.locked():
            raise HTTPException(status_code=429, detail="Thread diff reader is busy")
        from lavender.tasks.thread_diff import read_thread_diff

        async with thread_diff_slots:
            try:
                diff = await asyncio.to_thread(read_thread_diff, thread, registered, Path(workspace).resolve(),
                                               load_policy(workspace, create=False))
            except (ValueError, OSError, RuntimeError):
                raise HTTPException(status_code=409, detail="Thread checkout could not be verified for diff") from None
        response.headers["Cache-Control"] = "no-store"
        return diff


    @app.get("/threads/{thread_id}/events", response_model=EventsResponse,
             responses={403: {"description": "Local user required"}, 404: {"description": "Thread not found"}})
    async def get_thread_events(thread_id: str, request: Request, after: Annotated[int, Query(ge=0)] = 0,
                                limit: Annotated[int, Query(ge=1, le=1000)] = 500) -> EventsResponse:
        _require_local_user(request, detail="Thread events are local only")
        repo = app.state.repo
        task = repo.get(Task, require_thread(thread_id)["task_id"])
        events = [_public_event(event, thread_scoped=True) for event in repo.thread_events(task, after=after, limit=limit)]
        return EventsResponse(events=events, last_event_id=events[-1].id if events else after)

    @app.get("/threads/{thread_id}/approvals", response_model=ThreadApprovalsResponse,
             responses={403: {"description": "Local user required"}, 404: {"description": "Thread not found"}})
    async def get_thread_approvals(thread_id: str, request: Request) -> ThreadApprovalsResponse:
        _require_local_user(request, detail="Thread approvals are local only")
        thread = require_thread(thread_id)
        return ThreadApprovalsResponse(approvals=thread_approvals(thread, app.state.repo.get(Task, thread["task_id"])))

    @app.post("/threads/{thread_id}/approvals/{approval_id}/actions", response_model=ThreadApprovalView,
              responses={403: {"description": "Local user required"}, 404: {"description": "Approval not found"},
                         409: {"description": "Approval is not pending"}})
    async def post_thread_approval(thread_id: str, approval_id: str, body: ThreadApprovalActionRequest,
                                   request: Request) -> ThreadApprovalView:
        _require_local_user(request, detail="Thread approval decisions are local only")
        thread = require_thread(thread_id)
        repo = app.state.repo
        try:
            approval = repo.get(Approval, approval_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Approval not found") from None
        if (approval.task_id != thread["task_id"]
                or approval.conversation_id != repo.get(Task, thread["task_id"]).conversation_id):
            raise HTTPException(status_code=404, detail="Approval not found")
        return decide_thread_approval(thread, approval, body.action)

    @app.post("/threads/{thread_id}/prompt", response_model=ThreadPromptResponse,
              responses={403: {"description": "Local user required"}, 404: {"description": "Thread not found"},
                         409: {"description": "Thread cannot accept a prompt"}})
    async def prompt_thread(thread_id: str, body: ThreadPromptRequest, request: Request) -> ThreadPromptResponse:
        _require_local_user(request, detail="Only trusted local users can prompt threads")
        thread = require_thread(thread_id)
        try:
            mode, run_id = app.state.scheduler.prompt_thread(thread["task_id"], body.text)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return ThreadPromptResponse(mode=mode, run_id=run_id)

    @app.post("/threads/{thread_id}/cancel", response_model=ThreadCancelResponse,
              responses={403: {"description": "Local user required"}, 404: {"description": "Thread not found"},
                         409: {"description": "Thread owner is unconfirmed"}})
    async def cancel_thread(thread_id: str, request: Request, body: ThreadCancelRequest | None = None
                            ) -> ThreadCancelResponse:
        _require_local_user(request, detail="Only trusted local users can cancel threads")
        task_id = require_thread(thread_id)["task_id"]
        whole = body is not None and body.cancel_thread
        scheduler = app.state.scheduler
        try:
            if whole:
                await scheduler.cancel_task(task_id, trust="user_typed")
                cancelled = True
            else:
                cancelled = await scheduler.cancel_run(task_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return ThreadCancelResponse(cancelled=cancelled, cancel_thread=whole)

    @app.get("/workers", response_model=WorkersResponse, responses={403: {"description": "Local user required"}})
    async def get_workers(request: Request) -> WorkersResponse:
        """List registered Workers and count those with pending or running work."""
        _require_local_user(request, detail="Only trusted local users can list workers")
        workers = [WorkerStatusView.model_validate(row) for row in app.state.repo.worker_statuses()]
        return WorkersResponse(workers=workers, active_count=sum(worker.active for worker in workers))

    def change_worker_status(worker_id: str, request: Request, *, paused: bool) -> WorkerStatusView:
        _require_local_user(request, detail="Only trusted local users can pause or resume workers")
        try:
            return WorkerStatusView.model_validate(app.state.repo.set_worker_paused(worker_id, paused=paused))
        except KeyError:
            raise HTTPException(status_code=404, detail="Worker not found") from None
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.post("/workers/{worker_id}/pause", response_model=WorkerStatusView,
              responses={403: {"description": "Local user required"}, 404: {"description": "Worker not found"}})
    async def pause_worker(worker_id: str, request: Request) -> WorkerStatusView:
        return change_worker_status(worker_id, request, paused=True)

    @app.post("/workers/{worker_id}/resume", response_model=WorkerStatusView,
              responses={403: {"description": "Local user required"}, 404: {"description": "Worker not found"},
                         409: {"description": "Worker cannot be resumed"}})
    async def resume_worker(worker_id: str, request: Request) -> WorkerStatusView:
        return change_worker_status(worker_id, request, paused=False)

    @app.get("/panels", response_model=PanelsResponse, responses={403: {"description": "Local user required"}})
    async def get_panels(request: Request) -> PanelsResponse:
        _require_local_user(request, detail="Only trusted local users can read panels")
        return PanelsResponse(panels=app.state.repo.rss_panels())

    @app.get("/panels/{panel_id}", response_model=RssPanelResponse,
             responses={403: {"description": "Local user required"}, 404: {"description": "Panel not found"}})
    async def get_panel(panel_id: str, request: Request) -> RssPanelResponse:
        """Read the latest committed items for an RSS subscription panel without polling."""
        _require_local_user(request, detail="Only trusted local users can read panels")
        panel = app.state.repo.rss_panel(panel_id)
        if panel is None:
            raise HTTPException(status_code=404, detail="Panel not found")
        return RssPanelResponse.model_validate(panel)

    def legacy_task(task_id: str) -> Task:
        repo = app.state.repo
        try:
            if repo.thread_for_task(task_id) is None and task_id not in repo.rss_panel_task_ids():
                return repo.get(Task, task_id)
        except KeyError:
            pass
        raise HTTPException(status_code=404, detail="Task not found")

    @app.get("/tasks", response_model=TasksResponse)
    async def get_tasks(archived: Annotated[bool, Query()] = False) -> TasksResponse:
        repo = app.state.repo
        excluded = repo.rss_panel_task_ids() | repo.thread_task_ids()
        tasks = [task for task in repo.list(Task)
                 if task.id not in excluded and (task.archived_at is not None) == archived]
        if not tasks:
            return TasksResponse(tasks=[])
        events_by_conversation: dict[str, list[Event]] = {}
        for conversation_id in dict.fromkeys(task.conversation_id for task in tasks):
            events_by_conversation[conversation_id] = repo.events(conversation_id=conversation_id)
        subscription_events = repo.subscription_events()
        approvals_by_task: dict[tuple[str, str], list[Approval]] = {}
        for approval in repo.list(Approval, status="pending"):
            if approval.task_id is not None:
                approvals_by_task.setdefault((approval.conversation_id, approval.task_id), []).append(approval)
        return TasksResponse(tasks=[
            _task_view(
                repo,
                task,
                events=events_by_conversation[task.conversation_id],
                subscription_events=subscription_events,
                pending_approvals=approvals_by_task.get((task.conversation_id, task.id), []),
            )
            for task in tasks
        ])

    @app.post("/tasks/{task_id}/viewed", response_model=TaskView)
    async def mark_task_viewed(task_id: str) -> TaskView:
        """Record that the user has seen a finished Task (TASK-28 A archive rule)."""
        legacy_task(task_id)
        repo = app.state.repo
        return _task_view(repo, repo.update_task(task_id, viewed_at=utcnow()))

    @app.post("/tasks/{task_id}/unarchive", response_model=TaskView)
    async def unarchive_task(task_id: str) -> TaskView:
        """Bring an archived Task back; archiving never deletes anything."""
        legacy_task(task_id)
        repo = app.state.repo
        return _task_view(repo, repo.update_task(task_id, archived_at=None, unarchived_at=utcnow()))

    @app.get("/tasks/{task_id}", response_model=TaskView)
    async def get_task(task_id: str) -> TaskView:
        return _task_view(app.state.repo, legacy_task(task_id))

    @app.post("/tasks", response_model=TaskView, status_code=201)
    async def create_task(request: CreateTaskRequest) -> TaskView:
        """Explicitly hand a task to a Worker (TASK-23 \"订阅\").

        Without a schedule the Run is queued immediately; with one a Schedule row
        is created and the Scheduler fires a fresh Run each time it is due.
        """
        if request.coordinator:
            raise HTTPException(status_code=409, detail="Legacy Coordinator is disabled; rebind this source manually")
        repo = app.state.repo
        goal = request.goal.strip()
        if not goal:
            raise HTTPException(status_code=422, detail="goal must not be blank")
        context: dict = {"source_message_ids": []}
        if request.instructions and request.instructions.strip():
            context["instructions"] = request.instructions.strip()
        one_shot = request.schedule is None
        if request.schedule is not None:
            # The Scheduler reads this back through ScriptBrief's fallback.
            context["subscription"] = {
                "schedule": request.schedule.model_dump(mode="json"),
                "misfire_policy": "run_once",
            }
        task = Task(conversation_id=request.conversation_id, goal=goal,
                    kind="single_step", one_shot=one_shot)
        brief = Brief(task_id=task.id, version=1, goal=goal, context=context)
        with repo.task_creation_transaction():
            repo._add_in_transaction(task)
            repo._add_in_transaction(brief)
            if one_shot:
                repo._add_in_transaction(Run(task_id=task.id, brief_id=brief.id, status="pending"))
            else:
                next_at = next_fire(request.schedule, utcnow())
                repo._add_schedule_in_transaction(Schedule(
                    task_id=task.id, next_fire_at=next_at, last_fire_at=None if next_at else utcnow(),
                    enabled=next_at is not None,
                ))
        return _task_view(repo, task)

    # -- TASK-28 C: automations (定时任务与订阅 merged) --------------------- #

    @app.get("/settings/event-screening", response_model=EventScreeningSettings)
    async def get_event_screening_settings() -> EventScreeningSettings:
        return EventScreeningSettings(allow_main_model=app.state.repo.allow_main_event_screening())

    @app.patch("/settings/event-screening", response_model=EventScreeningSettings)
    async def set_event_screening_settings(settings: EventScreeningSettings,
                                           http_request: Request) -> EventScreeningSettings:
        _require_local_user(http_request, detail="仅受信的本地用户可以更改事件初筛设置。")
        app.state.repo.set_main_event_screening(settings.allow_main_model)
        return settings

    @app.get("/automations")
    async def get_automations(archived: Annotated[bool, Query()] = False) -> dict:
        repo = app.state.repo
        items = []
        for automation in repo.automations():
            if (automation.archived_at is not None) != archived:
                continue
            item = {**automation.model_dump(mode="json"), "legacy": False}
            setting = repo.automation_setting(automation)
            source = repo.automation_mandate_source(automation, setting)
            reason = repo.automation_block_reason(automation)
            item["source_status"] = "not_required" if automation.action_kind != "router_work" else (
                "verified" if source is not None and reason is None else "blocked")
            item["blocked_reason"] = reason
            anchor = repo.latest_user_anchor(_conversation_id(automation)) if reason is not None else None
            item["reanchor_message_id"] = anchor[0] if anchor else None
            item["reanchor_quote"] = anchor[1] if anchor else None
            items.append(item)
        if not archived:
            # Legacy per-Task schedules keep running unchanged; listed read-only.
            items.extend(legacy_entries(repo))
        return {"automations": items}

    @app.post("/automations", status_code=201)
    async def create_automation(request: AutomationRequest, http_request: Request) -> dict:
        _require_local_user(http_request, detail="仅受信的本地用户可以配置自动化。")
        repo = app.state.repo
        try:
            automation = build_automation(
                request.name, request.trigger, request.action,
                trigger_kind=request.trigger_kind, action_kind=request.action_kind,
                output_kind=request.output, enabled=request.enabled)
        except (ValueError, ValidationError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        if automation.action_kind == "rss_watch":
            raise HTTPException(status_code=422, detail="RSS 监听须通过订阅设置配置")
        if automation.action_kind == "router_work" and repo.automation_user_source(
                automation, automation.action.get("source_message_ids")) is None:
            raise HTTPException(status_code=422, detail="router_work 必须绑定真实用户消息；可先发送用户设定，再配置自动化。")
        repo.add_automation(automation, user_configured=True)
        return automation.model_dump(mode="json")

    @app.patch("/automations/{automation_id}")
    async def patch_automation(automation_id: str, request: AutomationPatch, http_request: Request) -> dict:
        _require_local_user(http_request, detail="仅受信的本地用户可以配置自动化。")
        repo = app.state.repo
        try:
            automation = repo.get_automation(automation_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Automation not found") from None
        if automation.action_kind == "rss_watch":
            raise HTTPException(status_code=422, detail="RSS 监听须通过订阅设置配置")
        trigger = request.trigger if request.trigger is not None else automation.trigger
        action = request.action if request.action is not None else automation.action
        try:
            spec = None
            if request.trigger is not None:
                trigger_kind = derive_trigger_kind(trigger)
                spec = parse_time_trigger(trigger) if trigger_kind == "time" else None
                if spec is None:
                    validate_event_trigger(trigger)
            else:
                trigger_kind = automation.trigger_kind
                spec = parse_time_trigger(trigger) if trigger_kind == "time" else None
            action_kind = (derive_action_kind(action) if request.action is not None
                           else automation.action_kind)
            validate_action(action_kind, action)
            if action_kind == "router_work" and request.enabled is not False:
                candidate = automation.model_copy(update={"trigger_kind": trigger_kind,
                    "trigger": trigger, "action_kind": action_kind, "action": action})
                if repo.automation_user_source(candidate, action.get("source_message_ids")) is None:
                    raise HTTPException(status_code=422, detail="router_work 必须绑定真实用户消息；可重新锚定或改为纯提醒。")
        except (ValueError, ValidationError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        if request.name is not None and not request.name.strip():
            raise HTTPException(status_code=422, detail="name must not be blank")
        enabled = automation.enabled if request.enabled is None else request.enabled
        next_at = automation.next_fire_at
        if request.trigger is not None or request.enabled is not None:
            # Re-arm time rules when their trigger or the enabled flag changes.
            next_at = next_fire(spec, utcnow()) if enabled and spec is not None else None
        updated = Automation.model_validate({
            **automation.model_dump(),
            "name": request.name.strip() if request.name is not None else automation.name,
            "enabled": enabled,
            "trigger_kind": trigger_kind,
            "trigger": trigger,
            "action_kind": action_kind,
            "action": action,
            "output_kind": request.output if request.output is not None else automation.output_kind,
            "next_fire_at": next_at,
        })
        repo.save_automation(updated, user_configured=True)
        return updated.model_dump(mode="json")

    @app.post("/automations/{automation_id}/reanchor")
    async def reanchor_automation(automation_id: str, request: AutomationReanchorRequest,
                                  http_request: Request) -> dict:
        _require_local_user(http_request, detail="仅受信的本地用户可以重锚定自动化。")
        repo = app.state.repo
        try:
            automation = repo.get_automation(automation_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Automation not found") from None
        if automation.archived_at is not None:
            raise HTTPException(status_code=409, detail="已归档的自动化不能重锚定")
        if automation.action_kind != "router_work":
            raise HTTPException(status_code=422, detail="只有 router_work 需要用户来源")
        ids = [request.source_message_id]
        if repo.automation_user_source(automation, ids) is None:
            raise HTTPException(status_code=409, detail="所确认的用户消息无法验证，请刷新后重新选择")
        next_at = None
        if automation.trigger_kind == "time":
            next_at = (repo.blocked_automation_due(automation)
                       or next_fire(parse_time_trigger(automation.trigger), utcnow()))
            if next_at is None:
                raise HTTPException(status_code=409, detail="定时规则没有下一次触发，请先修改触发时间")
        updated = automation.model_copy(update={
            "action": {**automation.action, "source_message_ids": ids},
            "enabled": True, "next_fire_at": next_at,
        })
        repo.save_automation(updated, user_configured=True)
        return {**updated.model_dump(mode="json"), "legacy": False}

    @app.post("/automations/{automation_id}/archive")
    async def archive_automation(automation_id: str, http_request: Request) -> dict:
        _require_local_user(http_request, detail="仅受信的本地用户可以归档自动化。")
        repo = app.state.repo
        try:
            automation = repo.get_automation(automation_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Automation not found") from None
        if automation.action_kind == "rss_watch":
            raise HTTPException(status_code=422, detail="请通过订阅设置停用 RSS 监听")
        if automation.archived_at is None:
            automation = repo.save_automation(Automation.model_validate(
                {**automation.model_dump(), "archived_at": utcnow()}), user_configured=True)
        return automation.model_dump(mode="json")

    @app.get("/sources/mail/status")
    async def get_mail_status(http_request: Request) -> JSONResponse:
        _require_local_user(http_request, detail="Mail source management requires a local user.")
        status = app.state.scheduler.mail_source.status(app.state.repo, app.state.mail_oauth.status)
        return JSONResponse(status, headers={"Cache-Control": "no-store"})

    @app.post("/sources/mail/authorize")
    async def start_mail_authorization(http_request: Request) -> JSONResponse:
        _require_local_user(http_request, detail="Mail source management requires a local user.")
        try:
            url = await app.state.mail_oauth.start()
        except OAuthUnavailable:
            raise HTTPException(status_code=409, detail="Mail authorization is not available.") from None
        return JSONResponse({"authorization_url": url}, headers={"Cache-Control": "no-store"})

    @app.post("/sources/mail/revoke")
    async def revoke_mail_authorization(http_request: Request) -> JSONResponse:
        _require_local_user(http_request, detail="Mail source management requires a local user.")
        if not await app.state.mail_oauth.revoke():
            raise HTTPException(status_code=500, detail="Local mail credentials could not be removed.")
        return JSONResponse({"revoked": True}, headers={"Cache-Control": "no-store"})

    @app.get("/sources/github/status")
    async def get_github_status() -> dict:
        return app.state.scheduler.github_source.status(app.state.repo)

    @app.get("/sources/github/bindings")
    async def get_github_bindings() -> dict:
        return {"bindings": [binding.model_dump(mode="json") for binding in app.state.repo.github_bindings()]}

    @app.get("/sources/local-dir/watches")
    async def get_local_dir_watches(request: Request, response: Response) -> dict:
        _require_local_user(request, detail="Local directory watch management requires a local user")
        response.headers["Cache-Control"] = "no-store"
        watches = [{key: item[key] for key in ("id", "folder_id", "alias", "enabled", "interval_seconds", "generation")}
                   for item in app.state.repo.local_dir_watches()]
        environment = [{"alias": watch.alias, "enabled": True, "interval_seconds": watch.interval_seconds,
                        "read_only": True} for watch in app.state.local_dir_environment_watches]
        return {"watches": watches, "environment": environment}


    @app.post("/sources/local-dir/watches")
    async def set_local_dir_watch(body: LocalDirectoryWatchRequest, request: Request) -> dict:
        _require_local_user(request, detail="Local directory watch management requires a local user")
        try:
            folder = app.state.repo.registered_folder(body.folder_id)
            if body.enabled:
                root = checked_folder_root(folder["root_path"])
                LocalDirectoryWatch.validate_registered(root, app.state.local_dir_db_path, app.state.local_dir_data_dirs)
                env_watches = app.state.local_dir_environment_watches
                if any(watch.describes(root, body.alias) for watch in env_watches):
                    raise HTTPException(status_code=409, detail="Directory is already watched by read-only environment configuration")
            saved = app.state.repo.set_local_dir_watch(body.folder_id, body.alias, enabled=body.enabled,
                                                       interval_seconds=body.interval_seconds)
        except KeyError:
            raise HTTPException(status_code=404, detail="Folder not found") from None
        except (OSError, ValueError):
            raise HTTPException(status_code=422, detail="Registered directory is unavailable, protected, or conflicts") from None
        refresh_local_dir_watches()
        return {key: saved[key] for key in ("id", "folder_id", "alias", "enabled", "interval_seconds", "generation")}

    @app.post("/sources/github/bindings")
    async def set_github_binding(request: GitHubBindingRequest, http_request: Request) -> dict:
        _require_local_user(http_request, detail="仅受信的本地用户可以管理 GitHub 订阅绑定。")
        try:
            binding = app.state.repo.set_github_binding(request, now=utcnow())
        except KeyError:
            raise HTTPException(status_code=404, detail="目标卷宗不存在") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return binding.model_dump(mode="json")

    @app.get("/sources/rss/watches")
    async def get_rss_watches() -> dict:
        return {"watches": [{**item.model_dump(mode="json"), "legacy": False}
                            for item in app.state.repo.automations()
                            if item.action_kind == "rss_watch" and item.archived_at is None]}

    @app.post("/sources/rss/watches")
    async def set_rss_watch(request: RssWatchRequest, http_request: Request) -> dict:
        _require_local_user(http_request, detail="仅受信的本地用户可以管理 RSS 监听。")
        try:
            item = set_rss_watch_config(app.state.repo, request.feed_url, enabled=request.enabled,
                                       minutes=request.interval_minutes, now=utcnow())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return {**item.model_dump(mode="json"), "legacy": False}

    # -- W5p: manual and scheduled polls share the same baseline and receipt pipeline. -- #

    @app.get("/sources/legacy-bindings")
    async def get_legacy_bindings() -> dict:
        repo = app.state.repo
        bindings = []
        for owner in repo.event_owners():
            task = repo.connection.execute("SELECT * FROM tasks WHERE id = ?", (owner.task_id,)).fetchone()
            if task is None:
                reason = "目标卷宗不存在"
            elif task["status"] in {"cancelled", "failed"}:
                reason = "目标卷宗已取消" if task["status"] == "cancelled" else "目标卷宗已失败"
            else:
                target = repo.get(Task, owner.task_id)
                reason = ("目标卷宗已冷却" if dossier_stage(repo, target, utcnow()) == "cold"
                          else "旧绑定键无法验证为受支持来源的资源身份")
            rss_feed_url = None
            if owner.source == "rss":
                try:
                    rss_feed_url = canonical_rss_feed(owner.thread_key)
                except ValueError:
                    pass
            bindings.append({**owner.model_dump(mode="json"), "target": task["goal"] if task else None,
                             "reason": f"{reason}；需手动重绑", "disabled": True, "rss_feed_url": rss_feed_url})
        return {"bindings": bindings}

    @app.get("/sources/rss/bindings")
    async def get_rss_bindings() -> dict:
        return {"bindings": [binding.model_dump(mode="json") for binding in app.state.repo.rss_bindings()]}

    @app.post("/sources/rss/bindings")
    async def set_rss_binding(request: RssBindingRequest, http_request: Request) -> dict:
        _require_local_user(http_request, detail="仅受信的本地用户可以管理 RSS 订阅绑定。")
        try:
            binding = app.state.repo.set_rss_binding(request, now=utcnow())
        except KeyError:
            raise HTTPException(status_code=404, detail="目标卷宗不存在") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return binding.model_dump(mode="json")

    @app.post("/sources/rss/poll")
    async def poll_rss_source(url: str) -> dict:
        """Fetch and ingest an RSS/Atom feed once, on explicit request. Tests
        (and future connectors) inject the fetch via ``app.state.rss_fetch``."""
        try:
            parse_fetch_url(url)
        except ValueError:
            raise HTTPException(status_code=422,
                                detail="url must be a plain http(s) URL without credentials") from None
        try:
            records = await poll_rss_feed(app.state.repo, url,
                                          fetch=getattr(app.state, "rss_fetch", None),
                                          judge=app.state.flash_judge, main_judge=app.state.main_event_judge,
                                          now=utcnow())
        except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused) as exc:
            raise _admission_http_error(exc) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"fetch failed: {exc}") from None
        return {"polled": url,
                "events": [record.model_dump(mode="json") for record in records]}

    @app.get("/inbox", response_model=InboxResponse)
    async def get_inbox(all: Annotated[bool, Query(alias="all")] = False) -> InboxResponse:
        repo = app.state.repo
        excluded = repo.thread_task_ids() | repo.rss_panel_task_ids()
        items = []
        for task in repo.list(Task):
            if task.id in excluded:
                continue
            events = _task_events(repo, task)
            cooldown = any(event.kind == CARD and event.trust == "core" for event in events)
            paused = task.status != "cancelled" and app.state.usage_guard.active_episode(task.id) is not None
            if task.kind == "background" and not cooldown and not paused:
                continue
            needs_user = paused or _needs_user(repo, task) or (cooldown and bool(_unhandled_cards(repo, task)))
            if not all and not needs_user and not any(event.kind == "result.created" for event in events):
                continue
            items.append(InboxItem(
                task_id=task.id, name=task.goal[:60], kind=task.kind, status=task.status,
                conversation_id=task.conversation_id,
                last_step=events[-1] if events else None,
                needs_user=needs_user,
            ))
        items.sort(key=lambda item: (
            0 if item.needs_user else 1,
            -(item.last_step.created_at.timestamp() if item.last_step else 0),
        ))
        external_events = [ExternalInboxItem(
            source_event_id=record.id, source=record.source, received_at=record.received_at,
            title=record.payload.get("title", "")[:600], author=record.payload.get("author", "")[:300],
            body=record.payload.get("body", "")[:4000], retryable=retryable,
            url=record.payload.get("url", "") if record.source in {"github", "email"} else "",
            thread_key=record.payload.get("thread_key") if record.source == "github" else None,
        ) for record, retryable, _ in repo.external_inbox()]
        return InboxResponse(tasks=items, external_events=external_events)

    @app.post("/inbox/external/{source_event_id}/retry", response_model=SourceEventRecord)
    async def retry_external_screening(source_event_id: int, http_request: Request) -> SourceEventRecord:
        _require_local_user(http_request, detail="仅受信的本地用户可以重试事件初筛。")
        repo = app.state.repo
        pending = repo.external_inbox(source_event_id)
        if not pending or not pending[0][1]:
            raise HTTPException(status_code=409, detail="这条事件不再等待重试。")
        record, _, rss_feed = pending[0]
        owner_only = rss_feed is not None and (
            repo.rss_watch_automation(rss_feed) is not None
            or any(binding.feed_url == rss_feed for binding in repo.rss_bindings()))
        event = SourceEvent.model_validate(record.payload)
        try:
            return await ingest(repo, event, _rss_feed=rss_feed,
                                _github_thread=event.thread_key if event.source == "github" else None,
                                _rss_owner_only=owner_only, judge=app.state.flash_judge,
                                main_judge=app.state.main_event_judge, _retry_screening=True)
        except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused) as exc:
            raise _admission_http_error(exc) from None

    @app.get("/inbox/{task_id}", response_model=InboxDetail)
    async def get_inbox_detail(task_id: str,
                               before: Annotated[int | None, Query(ge=0)] = None) -> InboxDetail:
        repo = app.state.repo
        task = legacy_task(task_id)
        events = _task_events(repo, task)
        if before is not None:
            events = [event for event in events if event.id < before]
        events = sorted(events, key=lambda event: event.id, reverse=True)[:50]
        runs = repo.list(Run, task_id=task.id)
        run_ids = {run.id for run in runs}
        try:
            schedule = repo.get_schedule(task.id)
        except KeyError:
            schedule = None
        return InboxDetail(
            task=task,
            briefs=repo.list(Brief, task_id=task.id),
            schedule=schedule,
            events=events,
            runs=runs,
            results=repo.list(Result, task_id=task.id),
            feedback=repo.list(Feedback, task_id=task.id),
            cards=_unhandled_cards(repo, task),
            side_effects=[effect for effect in repo.list(SideEffect)
                          if effect.run_id in run_ids],
            approvals=_pending_approvals(repo, task),
        )

    @app.post("/inbox/{task_id}/actions", response_model=InboxActionResponse)
    async def post_inbox_action(task_id: str, request: InboxActionRequest,
                                http_request: Request) -> InboxActionResponse:
        task = legacy_task(task_id)
        if request.action in {"usage_continue", "usage_stop"}:
            _require_local_user(http_request, detail="仅受信的本地用户可以处理用量暂停。")
        repo = app.state.repo
        router = app.state.router
        try:
            if request.action in {"usage_continue", "usage_stop"}:
                if not request.episode:
                    raise ValueError("episode is required")
                applied = await app.state.scheduler.decide_usage_pause(
                    task, request.episode, "continue" if request.action == "usage_continue" else "stop",
                    trust="user_typed",
                )
                result = {"applied": applied}
            elif request.action in {"cooldown_wait", "cooldown_switch", "cooldown_api"}:
                result = choose(router.scheduler, task, request.episode, request.action.removeprefix("cooldown_"),
                                request.adapter, trust="user_typed")
            elif request.action == "retry":
                tool = router.tools["retry_task"]
                context = ToolContext(router, task.conversation_id, tool, {}, [], TurnState())
                result = await _retry_task(context, {"task_id": task.id}, "user_typed")
            elif request.action == "answer":
                tool = router.tools["answer_task"]
                context = ToolContext(router, task.conversation_id, tool, {}, [], TurnState())
                result = await _answer_task(
                    context, {"task_id": task.id, "answer": request.answer}, "user_typed")
            elif request.action == "cancel":
                tool = router.tools["cancel_task"]
                context = ToolContext(router, task.conversation_id, tool, {}, [], TurnState())
                result = await _cancel_task(context, {"task_id": task.id}, "user_typed")
            elif request.action == "feedback":
                tool = router.tools["give_feedback"]
                arguments = {
                    "task_id": task.id, "text": request.text, "mode": request.mode,
                }
                if request.goal is not None:
                    arguments["goal"] = request.goal
                if request.verify is not None:
                    arguments["verify"] = request.verify
                if request.budget is not None:
                    arguments["budget"] = request.budget.model_dump(mode="json")
                context = ToolContext(router, task.conversation_id, tool, arguments, [], TurnState())
                result = await _give_feedback(context, arguments, "user_typed")
            else:
                approval_id = request.approval_id
                if approval_id is None:
                    raise ValueError("approval_id is required")
                approval = repo.get(Approval, approval_id)
                if approval.task_id != task.id or approval.conversation_id != task.conversation_id:
                    raise ValueError("Approval belongs to another Task")
                if approval.tool_name == WORKSPACE_DELIVERY_TOOL:
                    _require_local_user(http_request, detail="仅受信的本地用户可以确认写入工作区。")
                    decision = "approved" if request.action == "approve" else "denied"
                    if approval.status == "pending":
                        if task.status == "cancelled":
                            raise ValueError("Task is cancelled")
                        approval = repo.decide_approval(approval_id, decision, trust="user_typed")
                    elif approval.status != decision:
                        raise ValueError("Approval already has a different decision")
                    delivery = await router.workspace_delivery.decide(approval)
                    return InboxActionResponse(task_id=task.id, action=request.action,
                                               result={**approval.model_dump(mode="json"), "delivery": delivery})
                if request.action == "approve" and approval.tool_name == SPEND_TOOL:
                    result = approve_spend(router.scheduler, task, approval, trust="user_typed")
                    return InboxActionResponse(task_id=task.id, action=request.action, result=result)
                approval = repo.decide_approval(
                    approval_id, "approved" if request.action == "approve" else "denied",
                    trust="user_typed",
                )
                if approval.status == "approved" and (
                    approval.tool_name in {OUTLINE_TOOL, OUTSOURCE_TOOL} or pi_brief(repo.current_brief(task.id))
                ):
                    await router.apply_approval(approval)
                result = approval.model_dump(mode="json")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Task or approval not found") from exc
        except (ValueError, sqlite3.IntegrityError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return InboxActionResponse(task_id=task.id, action=request.action, result=result)

    @app.websocket("/ws")
    async def websocket_events(websocket: WebSocket, after: Annotated[int, Query(ge=0)] = 0,
                               activity_after: Annotated[int, Query(ge=0)] = 0,
                               provider_waits: bool = False) -> None:
        # CORS does not cover WebSocket handshakes; browsers always send Origin, so check it here.
        origin = websocket.headers.get("origin")
        if origin is not None and origin not in _cors_origins():
            await websocket.close(code=1008)
            return
        repo = app.state.repo
        activity = app.state.router.activity.bus
        # Freeze both replay sources before accepting the connection. New entries
        # stay in the ledger/bus until the live loop reads them after the marker.
        replay_through = repo.latest_event_id()
        if activity_after > 0:
            replay_activity, activity_through = activity.snapshot_with_cursor(activity_after)
            activity_after = max(activity_after, activity_through)
        else:
            # A fresh connection starts at the current activity cursor, without history.
            replay_activity, activity_after = [], activity.last_seq
        await websocket.accept()
        listener = repo.subscribe()
        activity_listener = activity.subscribe()
        limiter = app.state.provider_rate_limiter
        wait_listener = limiter.subscribe() if provider_waits else None
        listeners = [listener, activity_listener]
        if wait_listener is not None:
            listeners.append(wait_listener)
        receive = asyncio.create_task(websocket.receive())
        changes: list[asyncio.Task] = []
        last_waits = None
        try:
            for frame in replay_activity:
                await websocket.send_json({"type": "activity", "activity": frame})
            replay_cursor = None
            replay_count = 0
            while after < replay_through:
                events = repo.events(after, limit=1000, through=replay_through)
                if not events:
                    break
                for event in events:
                    await websocket.send_json(WebSocketEvent(event=_public_event(event)).model_dump(mode="json"))
                    after = replay_cursor = event.id
                    replay_count += 1
                if receive.done() and receive.result()["type"] == "websocket.disconnect":
                    return
            await websocket.send_json({"type": "replay_complete", "cursor": replay_cursor, "count": replay_count})
            while True:
                for signal in listeners:
                    signal.clear()
                if wait_listener is not None:
                    waits = limiter.waits()
                    if waits != last_waits:
                        await websocket.send_json({"type": "provider_waits", "waits": [
                            wait.model_dump(mode="json") for wait in waits
                        ]})
                        last_waits = waits
                events = repo.events(after, limit=1000)
                for event in events:
                    await websocket.send_json(WebSocketEvent(event=_public_event(event)).model_dump(mode="json"))
                    after = event.id
                frames = activity.snapshot(activity_after)
                for frame in frames:
                    await websocket.send_json({"type": "activity", "activity": frame})
                    activity_after = frame["seq"]
                if events or frames:
                    if receive.done():
                        incoming = receive.result()
                        if incoming["type"] == "websocket.disconnect":
                            return
                        receive = asyncio.create_task(websocket.receive())
                    continue
                changes = [asyncio.create_task(signal.wait()) for signal in listeners]
                done, _ = await asyncio.wait([receive, *changes], return_when=asyncio.FIRST_COMPLETED)
                if receive in done:
                    incoming = receive.result()
                    if incoming["type"] == "websocket.disconnect":
                        return
                    receive = asyncio.create_task(websocket.receive())
                for change in changes:
                    change.cancel()
                    with suppress(asyncio.CancelledError):
                        await change
                changes.clear()
        except WebSocketDisconnect:
            pass
        finally:
            repo.unsubscribe(listener)
            activity.unsubscribe(activity_listener)
            if wait_listener is not None:
                limiter.unsubscribe(wait_listener)
            for pending in (receive, *changes):
                pending.cancel()
                with suppress(asyncio.CancelledError, WebSocketDisconnect):
                    await pending

    return app


app = create_app()


def main() -> None:
    import uvicorn

    try:
        host, token = listener_config(os.environ)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    # The listener token belongs to Core, not subprocesses launched by jobs.
    os.environ.pop(TOKEN_ENV, None)
    application = RequireBearer(app, token=token) if token else app
    uvicorn.run(application, host=host, port=int(os.environ.get("LAVENDER_PORT", "8000")),
                workers=1, proxy_headers=token is None)


if __name__ == "__main__":
    main()
