import asyncio
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap

from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
from starlette.requests import ClientDisconnect

from lavender.db import Repository
from lavender.model import ChatRequest, ChatResponse, FakeModelClient, ToolCall
from lavender.model.openai_compat import build_messages, render_event
from lavender.models import Attachment, Brief, Message, Run, Task, Ticket
from lavender.models.common import utcnow
from lavender.router.workspace import _ws_write, ensure_workspace, read_file as ws_read_file, router_workspace
from lavender.server import MAX_ATTACHMENT_BYTES, _stream_multipart_attachment, create_app
from lavender.tasks import worker_runner
from lavender.tasks.worker_runner import WorkerRunner
from lavender.worker.loop import Worker


def _local_client(app) -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50401))


def test_attachment_upload_download_sanitization_and_local_guard(tmp_path):
    db_dir = tmp_path / "data"
    db_dir.mkdir()
    app = create_app(db_dir / "core.db", workspace=tmp_path)

    with _local_client(app) as client:
        png_bytes = b"\x89PNG\r\n\x1a\nfake-png-payload"
        up_img = client.post(
            "/attachments",
            files={"file": ("../../预览图.png", png_bytes, "image/png")},
        )
        assert up_img.status_code == 201
        img_meta = up_img.json()
        assert img_meta["filename"] == "预览图.png"
        assert img_meta["mime"] == "image/png"
        assert img_meta["size"] == len(png_bytes)
        assert img_meta["sha256"] == hashlib.sha256(png_bytes).hexdigest()
        assert img_meta["url"] == f"/attachments/{img_meta['id']}"

        stored_img = db_dir / "attachments" / img_meta["id"] / "预览图.png"
        assert stored_img.is_file()
        assert stored_img.read_bytes() == png_bytes

        dl_img = client.get(img_meta["url"])
        assert dl_img.status_code == 200
        assert dl_img.content == png_bytes
        assert dl_img.headers["content-type"].startswith("image/png")
        assert dl_img.headers["content-disposition"].startswith("inline;")
        assert dl_img.headers["content-security-policy"] == "sandbox; default-src 'none'"
        assert dl_img.headers["x-content-type-options"] == "nosniff"

        for ext, magic, expected_mime in (
            ("a.jpg", b"\xff\xd8\xff\xe0rest", "image/jpeg"),
            ("b.gif", b"GIF89a...", "image/gif"),
            ("c.webp", b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
            ("d.bmp", b"BM\x00\x00payload", "image/bmp"),
            ("e.avif", b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00", "image/avif"),
        ):
            r = client.post("/attachments", files={"file": (ext, magic, "application/octet-stream")})
            assert r.status_code == 201
            assert r.json()["mime"] == expected_mime
            g = client.get(r.json()["url"])
            assert g.status_code == 200
            assert g.headers["content-disposition"].startswith("inline;")
            assert g.headers["content-security-policy"] == "sandbox; default-src 'none'"

        pdf_bytes = b"%PDF-1.4\nhello"
        up_pdf = client.post(
            "/attachments",
            files={"file": ("Q4报告.pdf", pdf_bytes, "application/pdf")},
        )
        assert up_pdf.status_code == 201
        pdf_meta = up_pdf.json()
        assert pdf_meta["mime"] == "application/pdf"
        dl_pdf = client.get(pdf_meta["url"])
        assert dl_pdf.status_code == 200
        assert dl_pdf.content == pdf_bytes
        assert dl_pdf.headers["content-type"].startswith("application/pdf")
        assert dl_pdf.headers["content-disposition"].startswith("attachment;")
        assert dl_pdf.headers["content-security-policy"] == "sandbox; default-src 'none'"

        assert client.get("/attachments/missing-id").status_code == 404
        assert client.get("/attachments/..%2Fsecret").status_code == 404

        remote = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.55", 50402))
        assert remote.post("/attachments", files={"file": ("a.txt", b"hi", "text/plain")}).status_code == 403
        assert remote.get(img_meta["url"]).status_code == 403

        foreign_origin = TestClient(
            app,
            base_url="http://127.0.0.1",
            client=("127.0.0.1", 50403),
            headers={"Origin": "https://evil.example"},
        )
        assert foreign_origin.get(img_meta["url"]).status_code == 403


def test_attachment_svg_xss_html_and_spoofed_image_mime_blocked(tmp_path):
    db_path = tmp_path / "core.db"
    app = create_app(db_path, workspace=tmp_path)

    with _local_client(app) as client:
        # Blocked executable/active-document extensions must be rejected with 415 and clear detail
        for bad_name, payload, mime in (
            ("dropper.exe", b"MZ\x90\x00\x03\x00\x00\x00", "application/octet-stream"),
            ("lib.dll", b"MZ\x90\x00\x03\x00\x00\x00", "application/octet-stream"),
            ("setup.msi", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "application/octet-stream"),
            ("saver.scr", b"MZ\x90\x00\x03\x00\x00\x00", "application/octet-stream"),
            ("legacy.com", b"\xeb\xfe", "application/octet-stream"),
            ("page.html", b"<!doctype html><html><script>alert(1)</script></html>", "text/html"),
            ("page.htm", b"<html><body>hi</body></html>", "text/html"),
            ("vector.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "image/svg+xml"),
            ("doc.xhtml", b'<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"/>', "application/xhtml+xml"),
        ):
            res = client.post("/attachments", files={"file": (bad_name, payload, mime)})
            assert res.status_code == 415, f"{bad_name} should be rejected with 415"
            assert res.json().get("detail")

        # Only blocked extensions, PE/ELF/Mach-O executable binaries, and spoofed raster images /
        # PDF / Office / zip files must be rejected with 415.
        for spoof_name, payload, mime in (
            ("evil.png", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "image/png"),
            ("fake.png", b"not actually a png file", "image/png"),
            ("fake.pdf", b"not actually a pdf file", "application/pdf"),
            ("fake.zip", b"not actually a zip archive", "application/zip"),
            ("fake.docx", b"not actually an office document", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            ("pe.txt", b"MZ\x90\x00\x03\x00\x00\x00PE-stub", "text/plain"),
            ("pe.dwg", b"MZ\x90\x00\x03\x00\x00\x00PE-stub", "application/octet-stream"),
            ("pe_noext", b"MZ\x90\x00\x03\x00\x00\x00PE-stub", "application/octet-stream"),
            ("macho.py", b"\xcf\xfa\xed\xfe\x07\x00\x00\x01\x03\x00\x00\x00", "text/x-python"),
            ("macho_noext", b"\xfe\xed\xfa\xcf\x00\x00\x00\x07", "application/octet-stream"),
            ("elf.txt", b"\x7fELF\x02\x01\x01\x00", "text/plain"),
            ("elf_noext", b"\x7fELF\x02\x01\x01\x00", "application/octet-stream"),
        ):
            res = client.post("/attachments", files={"file": (spoof_name, payload, mime)})
            assert res.status_code == 415, f"{spoof_name} should be rejected with 415"
            assert res.json().get("detail")

        # All non-blocked extensions (known text/source, unknown text like .eml/.vtt/.srt, unknown binary
        # like .dwg, and non-executable extensionless binaries) must be accepted with 201 and served as
        # sandboxed attachment downloads.
        long_utf8 = ("中文记录,内容\n" * 4500).encode("utf-8")
        assert len(long_utf8) > 72 * 1024
        long_utf16 = ("hello café 你好\r\n" * 2600).encode("utf-16")
        assert len(long_utf16) > 72 * 1024
        for ok_name, payload, expected_mime in (
            ("tracks.csv", b"ID3,title,artist\n1,Track One,Alice\n", "text/csv"),
            ("mz_notes.csv", b"MZ,title\n1,Ticker Note\n", "text/csv"),
            (
                "icons.csv",
                b'name,markup\ncircle,"<svg xmlns=""http://www.w3.org/2000/svg""><circle r=""4""/></svg>"\n',
                "text/csv",
            ),
            (
                "README.md",
                b"# UI Guide\n\n```html\n<!doctype html><html><body><svg><rect width='10'/></svg></body></html>\n```\n",
                "text/markdown",
            ),
            ("example.py", b"def greet(name: str) -> str:\n    return f'hello {name}'\n", "text/x-python"),
            ("settings.ts", b"export const settings = { theme: 'light' } as const;\n", "text/plain"),
            ("README", b"Lavender Workspace\n==================\nRun pnpm dev.\n", "text/plain"),
            ("Makefile", b"test:\n\tpython -m pytest\n", "text/plain"),
            ("script.ps1", b"Write-Output 'hello from powershell'\r\n", "text/plain"),
            ("build.bat", b"@echo off\r\necho building\r\n", "text/plain"),
            ("app.js", b"console.log('hello');\n", "text/javascript"),
            ("config.xml", b'<?xml version="1.0" encoding="UTF-8"?><config><enabled>true</enabled></config>\n', "application/xml"),
            (".gitignore", b"node_modules/\n.venv/\n", "text/plain"),
            ("message.eml", b"From: a@example.com\r\nTo: b@example.com\r\nSubject: Hi\r\n\r\nHello!\r\n", "text/plain"),
            ("captions.vtt", b"WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nHello world\n", "text/plain"),
            ("subtitles.srt", b"1\n00:00:01,000 --> 00:00:03,000\nHello world\n", "text/plain"),
            ("drawing.dwg", b"AC1032\x00\x00\x00\x00\x00\x05\x00\x00\x01\x02\x03\x04", "application/octet-stream"),
            ("raw_blob", b"\x00\x01\x02\x03non-executable-binary-payload\xff", "application/octet-stream"),
            ("bin_notes.txt", b"hello\x00world", "application/octet-stream"),
            ("tail_nul.txt", b"a" * (70 * 1024) + b"\x00BINARY", "application/octet-stream"),
            ("bad_utf16.txt", b"\xff\xfe\x00\x00", "application/octet-stream"),
            ("cafe_cp1252.csv", "id,item\n1,café\n".encode("cp1252"), "text/csv"),
            ("ansi_notes.txt", b"Caf\xe9 \x93ANSI\x94 \x80100\r\n", "text/plain"),
            ("sjis_menu.csv", "ID3,名前\n1,カフェ\n".encode("shift_jis"), "text/csv"),
            ("gbk_table.csv", "ID3,标题\n1,中文示例\n".encode("gbk"), "text/csv"),
            ("utf16_notes.txt", "hello café 你好\r\n".encode("utf-16"), "text/plain"),
            ("long_utf8.csv", long_utf8, "text/csv"),
            ("long_utf16.txt", long_utf16, "text/plain"),
        ):
            up_text = client.post("/attachments", files={"file": (ok_name, payload, "application/octet-stream")})
            assert up_text.status_code == 201, f"{ok_name} should be accepted: {up_text.text}"
            meta = up_text.json()
            assert meta["mime"] == expected_mime
            dl_text = client.get(meta["url"])
            assert dl_text.status_code == 200
            assert dl_text.content == payload
            assert dl_text.headers["content-disposition"].startswith("attachment;")
            assert dl_text.headers["content-security-policy"] == "sandbox; default-src 'none'"
            assert dl_text.headers["x-content-type-options"] == "nosniff"

        att_dir = tmp_path / "attachments"
        leftover_tmp = list(att_dir.glob(".tmp-*")) if att_dir.exists() else []
        assert leftover_tmp == []

        # Valid PNG still uploads cleanly; test defense-in-depth GET re-sniffing if file is later tampered on disk
        valid_png = b"\x89PNG\r\n\x1a\nvalid-png-payload"
        up_ok = client.post("/attachments", files={"file": ("ok.png", valid_png, "image/png")})
        assert up_ok.status_code == 201
        ok_meta = up_ok.json()
        assert ok_meta["mime"] == "image/png"

    # Even if file on disk were tampered into SVG while DB still says image/png, GET re-sniffs disk bytes
    stored = tmp_path / "attachments" / ok_meta["id"] / "ok.png"
    stored.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')

    app2 = create_app(db_path, workspace=tmp_path)
    with _local_client(app2) as client2:
        dl_tampered = client2.get(ok_meta["url"])
        assert dl_tampered.status_code == 200
        assert dl_tampered.headers["content-disposition"].startswith("attachment;")
        assert dl_tampered.headers["content-type"].startswith("application/octet-stream")
        assert dl_tampered.headers["content-security-policy"] == "sandbox; default-src 'none'"
        assert dl_tampered.headers["x-content-type-options"] == "nosniff"


def test_delete_attachment_lifecycle_guards_and_referenced_conflict(tmp_path):
    """DELETE /attachments/{id} deletes unreferenced files and rejects message-referenced attachments with 409."""
    db_dir = tmp_path / "data"
    db_dir.mkdir()
    db_path = db_dir / "core.db"
    app = create_app(db_path, workspace=tmp_path)

    with _local_client(app) as client:
        # 1. Unreferenced attachment: DELETE succeeds with 204, disk removed, subsequent GET/touch/DELETE return 404
        up = client.post("/attachments", files={"file": ("draft-note.txt", b"temporary draft", "text/plain")})
        assert up.status_code == 201
        att_id = up.json()["id"]
        att_dir = db_dir / "attachments" / att_id
        assert (att_dir / "draft-note.txt").is_file()

        # Local-only / Origin guards on DELETE
        remote = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.55", 50430))
        assert remote.delete(f"/attachments/{att_id}").status_code == 403
        foreign = TestClient(
            app,
            base_url="http://127.0.0.1",
            client=("127.0.0.1", 50431),
            headers={"Origin": "https://evil.example"},
        )
        assert foreign.delete(f"/attachments/{att_id}").status_code == 403
        assert (att_dir / "draft-note.txt").is_file()

        # Invalid / missing IDs return 404
        assert client.delete("/attachments/missing-id").status_code == 404
        assert client.delete("/attachments/..%2Fsecret").status_code == 404

        del_res = client.delete(f"/attachments/{att_id}")
        assert del_res.status_code == 204
        assert del_res.content == b""
        assert not att_dir.exists()
        assert client.get(f"/attachments/{att_id}").status_code == 404
        assert client.post(f"/attachments/{att_id}/touch").status_code == 404
        assert client.delete(f"/attachments/{att_id}").status_code == 404

        # 2. Message-referenced attachment: DELETE rejected with 409 to preserve immutable message history
        up_ref = client.post("/attachments", files={"file": ("referenced.txt", b"keep forever", "text/plain")})
        assert up_ref.status_code == 201
        ref_id = up_ref.json()["id"]
        msg_res = client.post("/messages", json={"content": "see attachment", "attachments": [ref_id]})
        assert msg_res.status_code == 202

        ref_del = client.delete(f"/attachments/{ref_id}")
        assert ref_del.status_code == 409
        assert "referenced" in ref_del.json()["detail"].lower()
        assert client.get(f"/attachments/{ref_id}").status_code == 200

        # 3. Tampered storage_path escaping attachments/{id} is rejected with 400 and never deletes outside files
        outside_file = db_dir / "outside-secret.txt"
        outside_file.write_text("do-not-delete", encoding="utf-8")
        up_tamper = client.post("/attachments", files={"file": ("legit.txt", b"ok", "text/plain")})
        assert up_tamper.status_code == 201
        tamper_id = up_tamper.json()["id"]

        repo = Repository(db_path)
        try:
            with repo.connection:
                repo.connection.execute(
                    "UPDATE attachments SET storage_path = ? WHERE id = ?",
                    ("../outside-secret.txt", tamper_id),
                )
        finally:
            repo.close()

        tamper_del = client.delete(f"/attachments/{tamper_id}")
        assert tamper_del.status_code == 400
        assert outside_file.read_text(encoding="utf-8") == "do-not-delete"


def test_delete_attachment_disk_error_returns_500_and_preserves_db_row(tmp_path, monkeypatch):
    """If deleting the attachment file on disk fails, DELETE returns 500 and keeps the DB row intact."""
    db_dir = tmp_path / "data"
    db_dir.mkdir()
    app = create_app(db_dir / "core.db", workspace=tmp_path)

    with _local_client(app) as client:
        up = client.post("/attachments", files={"file": ("locked.txt", b"busy file", "text/plain")})
        assert up.status_code == 201
        att_id = up.json()["id"]
        target_file = (db_dir / "attachments" / att_id / "locked.txt").resolve()
        assert target_file.is_file()

        orig_unlink = Path.unlink

        def _fail_locked_unlink(self, *args, **kwargs):
            if self.resolve() == target_file:
                raise PermissionError("file is locked")
            return orig_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", _fail_locked_unlink)

        del_res = client.delete(f"/attachments/{att_id}")
        assert del_res.status_code == 500
        assert "locked" in del_res.json()["detail"].lower()

        # File and DB record must remain intact after failed disk deletion
        assert target_file.is_file()
        get_res = client.get(f"/attachments/{att_id}")
        assert get_res.status_code == 200
        assert get_res.content == b"busy file"


def test_delete_attachment_dir_cleanup_failure_returns_204_and_logs(tmp_path, monkeypatch, caplog):
    """If the file is unlinked and only removing the enclosing directory fails, DELETE deletes DB row, logs, and returns 204."""
    db_dir = tmp_path / "data"
    db_dir.mkdir()
    app = create_app(db_dir / "core.db", workspace=tmp_path)

    with _local_client(app) as client:
        up = client.post("/attachments", files={"file": ("clean-me.txt", b"bye", "text/plain")})
        assert up.status_code == 201
        att_id = up.json()["id"]
        att_dir = (db_dir / "attachments" / att_id).resolve()
        target_file = att_dir / "clean-me.txt"
        assert target_file.is_file()

        def _fail_rmtree(path, *args, **kwargs):
            raise OSError("directory busy")

        monkeypatch.setattr("lavender.server.shutil.rmtree", _fail_rmtree)

        with caplog.at_level("WARNING", logger="lavender.server"):
            del_res = client.delete(f"/attachments/{att_id}")

        assert del_res.status_code == 204
        assert del_res.content == b""
        assert not target_file.exists()
        assert client.get(f"/attachments/{att_id}").status_code == 404
        assert any("directory busy" in rec.message for rec in caplog.records)



def test_attachment_streaming_limit_partial_cleanup_and_field_order(tmp_path):
    db_dir = tmp_path / "data"
    db_dir.mkdir()
    app = create_app(db_dir / "core.db", workspace=tmp_path)

    with _local_client(app) as client:
        oversized = b"a" * (MAX_ATTACHMENT_BYTES + 1)
        res = client.post(
            "/attachments",
            files={"file": ("huge.bin", oversized, "application/octet-stream")},
        )
        assert res.status_code == 413

        att_dir = db_dir / "attachments"
        leftover_tmp = list(att_dir.glob(".tmp-*")) if att_dir.exists() else []
        assert leftover_tmp == []

        # conversation_id placed AFTER the file part still applies
        boundary = "----LavenderTestBoundary"
        body_after = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="ordered.txt"\r\n'
            f"Content-Type: text/plain\r\n\r\n"
            f"hello-after\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="conversation_id"\r\n\r\n'
            f"conv-after\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        res_after = client.post(
            "/attachments",
            content=body_after,
            headers={"content-type": f"multipart/form-data; boundary={boundary}"},
        )
        assert res_after.status_code == 201
        assert res_after.json()["conversation_id"] == "conv-after"

        # Incomplete multipart (missing closing boundary) returns 400 and cleans temp file
        truncated = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="broken.txt"\r\n'
            f"Content-Type: text/plain\r\n\r\n"
            f"partial-content"
        ).encode("utf-8")
        res_trunc = client.post(
            "/attachments",
            content=truncated,
            headers={"content-type": f"multipart/form-data; boundary={boundary}"},
        )
        assert res_trunc.status_code == 400
        assert list(att_dir.glob(".tmp-*")) == []


async def test_streaming_parser_aborts_immediately_and_cleans_on_disconnect(tmp_path):
    boundary = "----StreamBoundary"
    att_root = tmp_path / "attachments"

    class _FakeRequest:
        def __init__(self, headers, chunks):
            self.headers = headers
            self._chunks = chunks
            self.consumed = 0

        async def stream(self):
            for ch in self._chunks:
                self.consumed += 1
                if isinstance(ch, BaseException):
                    raise ch
                yield ch

    # Exceed small max_bytes on chunk 2 without consuming later chunks
    header = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="big.bin"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    chunks = [header + b"A" * 600, b"B" * 600, b"C" * 600, tail]
    req_over = _FakeRequest({"content-type": f"multipart/form-data; boundary={boundary}"}, chunks)

    with pytest.raises(Exception) as exc_info:
        await _stream_multipart_attachment(req_over, att_root, "att-over", max_bytes=1024)
    assert getattr(exc_info.value, "status_code", None) == 413
    assert req_over.consumed == 2
    assert list(att_root.glob(".tmp-*")) == []

    # ClientDisconnect mid-upload cleans up partial file
    req_disc = _FakeRequest(
        {"content-type": f"multipart/form-data; boundary={boundary}"},
        [header + b"partial-bytes", ClientDisconnect()],
    )
    with pytest.raises(Exception) as disc_info:
        await _stream_multipart_attachment(req_disc, att_root, "att-disc", max_bytes=1024 * 1024)
    assert getattr(disc_info.value, "status_code", None) == 400
    assert list(att_root.glob(".tmp-*")) == []


def test_post_message_with_attachments_no_abs_paths_and_local_guard(tmp_path):
    model = FakeModelClient([ChatResponse(text="已收到并查看附件。")])
    app = create_app(tmp_path / "core.db", model=model, workspace=tmp_path)

    with _local_client(app) as client:
        up = client.post(
            "/attachments",
            files={"file": ("需求说明.txt", b"spec body", "text/plain")},
        )
        assert up.status_code == 201
        att_id = up.json()["id"]

        other_up = client.post(
            "/attachments",
            data={"conversation_id": "other"},
            files={"file": ("other.txt", b"x", "text/plain")},
        )
        assert other_up.status_code == 201
        other_id = other_up.json()["id"]

        # Remote peer or foreign origin cannot reference attachments in POST /messages
        remote = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.55", 50410))
        assert remote.post("/messages", json={"content": "hi", "attachments": [att_id]}).status_code == 403
        foreign = TestClient(
            app,
            base_url="http://127.0.0.1",
            client=("127.0.0.1", 50411),
            headers={"Origin": "https://evil.example"},
        )
        assert foreign.post("/messages", json={"content": "hi", "attachments": [att_id]}).status_code == 403

        assert client.post("/messages", json={"content": ""}).status_code == 422
        assert client.post("/messages", json={"content": "", "attachments": ["nonexistent"]}).status_code == 404
        assert client.post("/messages", json={"content": "", "attachments": [other_id]}).status_code == 422

        with client.websocket_connect("/ws?after=0") as ws:
            msg_res = client.post("/messages", json={"content": "", "attachments": [att_id]})
            assert msg_res.status_code == 202
            posted = msg_res.json()
            assert posted["message"]["content"] == ""
            assert len(posted["message"]["attachments"]) == 1
            meta = posted["message"]["attachments"][0]
            assert set(meta.keys()) == {"id", "filename", "mime", "size"}
            assert meta["id"] == att_id
            assert meta["filename"] == "需求说明.txt"
            assert meta["mime"] == "text/plain"
            assert meta["size"] == len(b"spec body")

            ws_events = []
            while True:
                frame = ws.receive_json()
                if frame["type"] != "event":
                    continue
                ev = frame["event"]
                ws_events.append(ev)
                if ev["kind"] == "turn.finished":
                    break

        ws_msg_ev = next(ev for ev in ws_events if ev["kind"] == "message.received")
        assert set(ws_msg_ev["payload"]["message"]["attachments"][0].keys()) == {"id", "filename", "mime", "size"}

        events = client.get("/events?after=0").json()["events"]
        received = [ev for ev in events if ev["kind"] == "message.received"]
        assert len(received) == 1
        assert set(received[0]["payload"]["message"]["attachments"][0].keys()) == {"id", "filename", "mime", "size"}
        assert str(tmp_path) not in json.dumps(received[0], ensure_ascii=False)

    # Router act turn staged attachment read-only in router workspace and only exposed relative path
    assert model.requests, "Router should have received model request"
    act_req = [r for r in model.requests if r.phase == "act"][-1]
    built = build_messages(act_req)
    user_prompt = built[1]["content"]
    rel_router_att = f"attachments/{att_id}/需求说明.txt"
    assert "需求说明.txt" in user_prompt
    assert "text/plain" in user_prompt
    assert rel_router_att in user_prompt
    assert str(tmp_path) not in user_prompt

    router_ws = router_workspace(tmp_path)
    ensure_workspace(router_ws)
    assert ws_read_file(router_ws, rel_router_att)["content"] == "spec body"
    with pytest.raises(ValueError, match="read-only"):
        asyncio.run(_ws_write(SimpleNamespace(router=SimpleNamespace(router_workspace=router_ws)), {
            "path": rel_router_att,
            "content": "tamper",
        }))

    # Event rendering omits disk paths; absolute paths never pass format_message_attachments
    ev_model = Repository(tmp_path / "core.db").events(conversation_id="default")[0]
    ev_line = render_event(ev_model)
    assert ev_line is not None and "需求说明.txt" in ev_line
    assert str(tmp_path) not in ev_line

    abs_poison = {**meta, "path": str(tmp_path / "attachments" / att_id / "需求说明.txt")}
    worker_msgs = build_messages(ChatRequest(
        conversation_id="default",
        role="worker",
        phase="act",
        messages=[Message(conversation_id="default", content="请处理", attachments=[abs_poison])],
    ))
    assert "需求说明.txt" in worker_msgs[1]["content"]
    assert str(tmp_path) not in worker_msgs[1]["content"]


async def test_worker_reads_staged_attachments_readonly_with_relative_paths(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    repo = Repository(tmp_path / "core.db")

    att_root = repo.attachments_root(workspace)
    att_id = "att-worker-1"
    src_dir = att_root / att_id
    src_dir.mkdir(parents=True)
    src_file = src_dir / "notes.md"
    payload_text = "Confidential spec: build module X"
    src_file.write_text(payload_text, encoding="utf-8")

    repo.save_attachment(Attachment(
        id=att_id,
        conversation_id="default",
        filename="notes.md",
        mime="text/markdown",
        size=len(payload_text.encode("utf-8")),
        sha256=hashlib.sha256(payload_text.encode("utf-8")).hexdigest(),
        storage_path=f"{att_id}/notes.md",
    ))
    msg, _ = repo.receive_message(
        "default",
        "看附件并整理结果",
        attachments=[{"id": att_id, "filename": "notes.md", "mime": "text/markdown", "size": len(payload_text)}],
    )

    task = Task(conversation_id="default", goal="读取附件并生成摘要", kind="single_step", one_shot=True)
    brief = Brief(task_id=task.id, version=1, goal=task.goal, context={"source_message_ids": [msg.id]})
    run = Run(task_id=task.id, brief_id=brief.id, status="pending")
    repo.create_worker_dossier(
        task, brief, run, source_message_ids=[msg.id], proposed_write_paths=[], require_mandate=True,
    )

    # 1. External runner script reads staged attachment via relative path and produces deliverable
    script = tmp_path / "att_worker.py"
    script.write_text(textwrap.dedent("""\
        import json, pathlib, sys
        ticket = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
        atts = ticket["context"]["attachments"]
        assert len(atts) == 1
        assert atts[0]["read_only"] is True
        assert atts[0]["path"] == "attachments/att-worker-1/notes.md"
        assert "attachments/" in ticket["permissions"]["read_paths"]
        content = pathlib.Path(atts[0]["path"]).read_text(encoding="utf-8")
        pathlib.Path("summary.txt").write_text("read:" + content, encoding="utf-8")
        print(json.dumps({"type": "report", "status": "delivered", "summary": "done", "artifacts": ["summary.txt"]}), flush=True)
    """), encoding="utf-8")

    runner = WorkerRunner(repo, workspace=workspace, worker_argv=[sys.executable, str(script)])
    finished = await asyncio.wait_for(runner.run(run), 15)
    assert finished.status == "delivered"

    ticket_path = workspace / ".lavender" / "runs" / run.id / "ticket.json"
    ticket_raw = ticket_path.read_text(encoding="utf-8")
    assert str(tmp_path) not in ticket_raw
    assert str(att_root) not in ticket_raw
    assert (workspace / "tasks" / task.id / "shared" / "summary.txt").read_text(encoding="utf-8") == "read:" + payload_text

    # 2. Built-in Worker tool loop can read attachments/ and is blocked from modifying it
    ticket_obj = Ticket.model_validate_json(ticket_raw)
    workdir = workspace / "tasks" / task.id / "drafts" / run.id
    client = FakeModelClient([
        ChatResponse(tool_calls=[ToolCall(name="list_dir", arguments={"path": "attachments"})]),
        ChatResponse(tool_calls=[ToolCall(name="read_file", arguments={"path": f"attachments/{att_id}/notes.md"})]),
        ChatResponse(tool_calls=[ToolCall(name="write_file", arguments={"path": f"attachments/{att_id}/notes.md", "content": "hacked"})]),
        ChatResponse(tool_calls=[ToolCall(name="finish", arguments={"status": "delivered", "summary": "verified"})]),
    ])
    worker = Worker(ticket_obj, workdir, client, lambda _: None)
    report = await worker.run()
    assert report.status == "delivered"
    tool_turns = [req.tool_results for req in client.requests[1:]]
    assert f"{att_id}/" in tool_turns[0][0].value
    assert tool_turns[1][0].value == payload_text
    assert "read-only" in (tool_turns[2][0].error or "")
    assert src_file.read_text(encoding="utf-8") == payload_text

    # 3. Attempting to deliver staged attachment path as an artifact is rejected
    bad_script = tmp_path / "bad_att_worker.py"
    bad_script.write_text(textwrap.dedent(f"""\
        import json
        print(json.dumps({{"type": "report", "status": "delivered", "summary": "bad", "artifacts": ["attachments/{att_id}/notes.md"]}}), flush=True)
    """), encoding="utf-8")
    task2 = Task(conversation_id="default", goal="非法交付附件", kind="single_step", one_shot=True)
    brief2 = Brief(task_id=task2.id, version=1, goal=task2.goal, context={"source_message_ids": [msg.id]})
    run2 = Run(task_id=task2.id, brief_id=brief2.id, status="pending")
    repo.create_worker_dossier(
        task2, brief2, run2, source_message_ids=[msg.id], proposed_write_paths=[], require_mandate=True,
    )
    runner2 = WorkerRunner(repo, workspace=workspace, worker_argv=[sys.executable, str(bad_script)])
    failed = await asyncio.wait_for(runner2.run(run2), 15)
    assert failed.status == "failed"
    evs = [e for e in repo.events(conversation_id="default") if e.kind == "run.failed" and e.payload.get("run_id") == run2.id]
    assert evs and "invalid delivered artifact" in evs[-1].payload["reason"]
    repo.close()


async def test_coding_worktree_stages_attachments_outside_git_tree(tmp_path, repo, monkeypatch):
    repo_dir = tmp_path / "code_repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)

    workspace = tmp_path / "ws"
    workspace.mkdir()

    att_root = repo.attachments_root(workspace)
    att_id = "att-code-1"
    (att_root / att_id).mkdir(parents=True)
    (att_root / att_id / "patch.txt").write_text("add line 2", encoding="utf-8")
    repo.save_attachment(Attachment(
        id=att_id,
        conversation_id="default",
        filename="patch.txt",
        mime="text/plain",
        size=10,
        sha256=hashlib.sha256(b"add line 2").hexdigest(),
        storage_path=f"{att_id}/patch.txt",
    ))
    msg, _ = repo.receive_message(
        "default",
        "按照附件改动",
        attachments=[{"id": att_id, "filename": "patch.txt", "mime": "text/plain", "size": 10}],
    )
    task = Task(conversation_id="default", goal="代码任务读附件", kind="single_step", one_shot=True)
    brief = Brief(
        task_id=task.id,
        version=1,
        goal=task.goal,
        context={
            "source_message_ids": [msg.id],
            "coding": {"repo_path": str(repo_dir), "base_branch": "main"},
        },
    )
    run = Run(task_id=task.id, brief_id=brief.id, status="pending")
    repo.create_worker_dossier(
        task, brief, run, source_message_ids=[msg.id], proposed_write_paths=[], require_mandate=True,
    )

    run_dir = workspace / ".lavender" / "runs" / run.id
    staged = run_dir / "attachments"

    # Check the worker's inputs at spawn without depending on a second Python startup.
    async def spawn(*argv, cwd, **options):
        assert Path(argv[-1]) == run_dir / "ticket.json"
        ticket = Ticket.model_validate_json(Path(argv[-1]).read_bytes())
        mount = ticket.context["attachments_mount"]
        assert mount["read_only"] is True
        assert mount["task_path"] == "attachments/"
        assert (cwd / ".git").is_file() and cwd != repo_dir
        assert not (cwd / "attachments").exists(), "git worktree must not have untracked attachments/"
        assert not Path(mount["path"]).is_absolute()
        resolved = (cwd / mount["path"]).resolve()
        assert resolved == staged.resolve() and not resolved.is_relative_to(cwd.resolve())
        content = (resolved / att_id / "patch.txt").read_text(encoding="utf-8")
        assert content == "add line 2"
        (cwd / "out.txt").write_text(content, encoding="utf-8")
        stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
        stdout.feed_data(b'{"type":"report","status":"delivered","summary":"coded","artifacts":["out.txt"]}\n')
        stdout.feed_eof()
        stderr.feed_eof()
        return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=0, _lavender_reaped=True)

    monkeypatch.setattr(worker_runner, "spawn_process", spawn)
    runner = WorkerRunner(repo, workspace=workspace, worker_argv=[sys.executable])
    # Outer hang guard covering real git worktree creation and file I/O (not a perf assertion).
    finished = await asyncio.wait_for(runner.run(run), 60)
    failures = [event.payload["reason"] for event in repo.events() if event.kind == "run.failed"]
    assert finished.status == "delivered", failures
    assert not staged.exists()
    shared = workspace / "tasks" / task.id / "shared" / "out.txt"
    assert shared.read_text(encoding="utf-8") == "add line 2"
    assert not (repo_dir / "out.txt").exists()


def test_orphan_attachment_gc_on_startup(tmp_path):
    db_path = tmp_path / "core.db"
    att_root = tmp_path / "attachments"
    repo = Repository(db_path)

    now = utcnow()
    old_ts = (now - timedelta(hours=25)).isoformat()
    recent_ts = (now - timedelta(hours=1)).isoformat()

    # 1. Old orphan (>24h, unreferenced) -> should be removed from DB and disk
    (att_root / "orphan-old").mkdir(parents=True)
    (att_root / "orphan-old" / "old.txt").write_text("stale", encoding="utf-8")
    repo.save_attachment(Attachment(
        id="orphan-old",
        conversation_id="default",
        filename="old.txt",
        mime="text/plain",
        size=5,
        sha256=hashlib.sha256(b"stale").hexdigest(),
        storage_path="orphan-old/old.txt",
    ))
    with repo.connection:
        repo.connection.execute(
            "UPDATE attachments SET created_at = ?, last_touched = ? WHERE id = ?",
            (old_ts, old_ts, "orphan-old"),
        )

    # 2. Old referenced (>24h, referenced by message) -> must be kept
    (att_root / "kept-old").mkdir(parents=True)
    (att_root / "kept-old" / "keep.txt").write_text("keep", encoding="utf-8")
    repo.save_attachment(Attachment(
        id="kept-old",
        conversation_id="default",
        filename="keep.txt",
        mime="text/plain",
        size=4,
        sha256=hashlib.sha256(b"keep").hexdigest(),
        storage_path="kept-old/keep.txt",
    ))
    with repo.connection:
        repo.connection.execute(
            "UPDATE attachments SET created_at = ?, last_touched = ? WHERE id = ?",
            (old_ts, old_ts, "kept-old"),
        )
    repo.receive_message(
        "default",
        "keep this",
        attachments=[{"id": "kept-old", "filename": "keep.txt", "mime": "text/plain", "size": 4}],
    )

    # 3. Recent orphan (<24h) -> must be kept
    (att_root / "orphan-recent").mkdir(parents=True)
    (att_root / "orphan-recent" / "new.txt").write_text("new", encoding="utf-8")
    repo.save_attachment(Attachment(
        id="orphan-recent",
        conversation_id="default",
        filename="new.txt",
        mime="text/plain",
        size=3,
        sha256=hashlib.sha256(b"new").hexdigest(),
        storage_path="orphan-recent/new.txt",
    ))
    with repo.connection:
        repo.connection.execute(
            "UPDATE attachments SET created_at = ?, last_touched = ? WHERE id = ?",
            (recent_ts, recent_ts, "orphan-recent"),
        )

    # 3b. Old orphan (>24h since upload) renewed within 24h via last_touched -> must be kept
    (att_root / "orphan-renewed").mkdir(parents=True)
    (att_root / "orphan-renewed" / "draft.txt").write_text("draft", encoding="utf-8")
    repo.save_attachment(Attachment(
        id="orphan-renewed",
        conversation_id="default",
        filename="draft.txt",
        mime="text/plain",
        size=5,
        sha256=hashlib.sha256(b"draft").hexdigest(),
        storage_path="orphan-renewed/draft.txt",
    ))
    with repo.connection:
        repo.connection.execute(
            "UPDATE attachments SET created_at = ?, last_touched = ? WHERE id = ?",
            (old_ts, recent_ts, "orphan-renewed"),
        )
    repo.close()

    # 4. Stale temp file older than 24h -> must be removed
    stale_tmp = att_root / ".tmp-abandoned.part"
    stale_tmp.write_bytes(b"half")
    old_epoch = (now - timedelta(hours=25)).timestamp()
    os.utime(stale_tmp, (old_epoch, old_epoch))

    app = create_app(db_path, workspace=tmp_path)
    with _local_client(app):
        pass

    assert not (att_root / "orphan-old").exists()
    assert not stale_tmp.exists()
    assert (att_root / "kept-old" / "keep.txt").is_file()
    assert (att_root / "orphan-recent" / "new.txt").is_file()
    assert (att_root / "orphan-renewed" / "draft.txt").is_file()

    repo_after = Repository(db_path)
    with pytest.raises(KeyError):
        repo_after.get_attachment("orphan-old")
    assert repo_after.get_attachment("kept-old").id == "kept-old"
    assert repo_after.get_attachment("orphan-recent").id == "orphan-recent"
    assert repo_after.get_attachment("orphan-renewed").id == "orphan-renewed"
    repo_after.close()


def test_attachment_touch_endpoint_renews_lease_and_guards_origin(tmp_path):
    db_path = tmp_path / "core.db"
    app = create_app(db_path, workspace=tmp_path)

    with _local_client(app) as client:
        up = client.post(
            "/attachments",
            files={"file": ("draft.txt", b"hold-my-draft", "text/plain")},
        )
        assert up.status_code == 201
        att_id = up.json()["id"]

        old_ts = (utcnow() - timedelta(hours=25)).isoformat()
        tmp_repo = Repository(db_path)
        try:
            with tmp_repo.connection:
                tmp_repo.connection.execute(
                    "UPDATE attachments SET created_at = ?, last_touched = ? WHERE id = ?",
                    (old_ts, old_ts, att_id),
                )
        finally:
            tmp_repo.close()

        res_touch = client.post(f"/attachments/{att_id}/touch")
        assert res_touch.status_code == 200
        touched_body = res_touch.json()
        assert touched_body["id"] == att_id
        assert touched_body["last_touched"] > old_ts

        # Running GC immediately must keep the renewed attachment even though created_at > 24h ago
        tmp_repo2 = Repository(db_path)
        try:
            removed = tmp_repo2.cleanup_orphan_attachments(tmp_path / "attachments")
            assert removed == 0
            assert tmp_repo2.get_attachment(att_id).id == att_id
        finally:
            tmp_repo2.close()

        assert client.post("/attachments/nonexistent/touch").status_code == 404
        assert client.post("/attachments/..%2Fbad/touch").status_code == 404

        remote = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.55", 50420))
        assert remote.post(f"/attachments/{att_id}/touch").status_code == 403
        foreign = TestClient(
            app,
            base_url="http://127.0.0.1",
            client=("127.0.0.1", 50421),
            headers={"Origin": "https://evil.example"},
        )
        assert foreign.post(f"/attachments/{att_id}/touch").status_code == 403


def test_events_and_ws_strip_paths_from_historical_attachment_events(tmp_path):
    db_path = tmp_path / "core.db"
    repo = Repository(db_path)
    secret_abs = str((tmp_path / "attachments" / "att-legacy" / "legacy.txt").resolve())
    legacy_att = {
        "id": "att-legacy",
        "filename": "legacy.txt",
        "mime": "text/plain",
        "size": 12,
        "path": secret_abs,
        "storage_path": "att-legacy/legacy.txt",
        "sha256": "deadbeef",
        "url": "/attachments/att-legacy",
        "read_only": True,
    }
    ev = repo.append_event(
        "default",
        "message.received",
        {
            "message": {
                "id": "msg-legacy",
                "conversation_id": "default",
                "content": "legacy attachment",
                "attachments": [legacy_att],
                "state": "open",
            },
            "context": {"attachments": [legacy_att]},
        },
        "user_typed",
    )
    repo.close()

    app = create_app(db_path, workspace=tmp_path)
    with _local_client(app) as client:
        http_res = client.get("/events?after=0")
        assert http_res.status_code == 200
        http_payload = http_res.json()
        assert secret_abs not in json.dumps(http_payload, ensure_ascii=False)
        http_ev = next(item for item in http_payload["events"] if item["id"] == ev.id)
        http_att = http_ev["payload"]["message"]["attachments"][0]
        assert http_att == {"id": "att-legacy", "filename": "legacy.txt", "mime": "text/plain", "size": 12}
        assert http_ev["payload"]["context"]["attachments"][0] == http_att

        with client.websocket_connect("/ws?after=0") as ws:
            ws_msg = ws.receive_json()["event"]
        assert ws_msg["id"] == ev.id
        assert secret_abs not in json.dumps(ws_msg, ensure_ascii=False)
        ws_att = ws_msg["payload"]["message"]["attachments"][0]
        assert ws_att == {"id": "att-legacy", "filename": "legacy.txt", "mime": "text/plain", "size": 12}
        assert ws_msg["payload"]["context"]["attachments"][0] == ws_att


async def test_multipart_closing_boundary_strictness_and_upload_failure_cleanup(tmp_path, monkeypatch):
    boundary = "----StrictBoundary"
    att_root = tmp_path / "attachments"

    class _FakeRequest:
        def __init__(self, headers, chunks):
            self.headers = headers
            self._chunks = chunks

        async def stream(self):
            for ch in self._chunks:
                yield ch

    part_head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="doc.txt"\r\n'
        f"Content-Type: text/plain\r\n\r\n"
        f"hello-body\r\n"
    ).encode("utf-8")

    # Malformed closing endings must all fail with 400 and clean up temp files
    for bad_closing in (
        f"--{boundary}--\n".encode("utf-8"),
        f"--{boundary}--extra\r\n".encode("utf-8"),
        f"--{boundary}--\r".encode("utf-8"),
    ):
        req = _FakeRequest(
            {"content-type": f"multipart/form-data; boundary={boundary}"},
            [part_head, bad_closing],
        )
        with pytest.raises(Exception) as exc_info:
            await _stream_multipart_attachment(req, att_root, "att-bad-close")
        assert getattr(exc_info.value, "status_code", None) == 400
        assert list(att_root.glob(".tmp-*")) == []

    # Chunk-split CRLF, direct EOF, and optional horizontal whitespace after --boundary-- must succeed
    for idx, good_chunks in enumerate((
        [part_head + f"--{boundary}--".encode("utf-8"), b"\r", b"\n"],
        [part_head + f"--{boundary}--".encode("utf-8")],
        [part_head + f"--{boundary}-- \t\r\n".encode("utf-8")],
        [part_head + f"--{boundary}--".encode("utf-8"), b" \t", b"\r", b"\n"],
        [part_head + f"--{boundary}--   \t".encode("utf-8")],
    )):
        req = _FakeRequest(
            {"content-type": f"multipart/form-data; boundary={boundary}"},
            good_chunks,
        )
        name, tmp_file, size, _, _, _ = await _stream_multipart_attachment(req, att_root, f"att-good-{idx}")
        assert name == "doc.txt"
        assert size == len(b"hello-body")
        assert tmp_file.read_bytes() == b"hello-body"
        tmp_file.unlink()

    # Post-stream failures (mkdir / os.replace) must clean up temp files and target dirs
    db_dir = tmp_path / "server_data"
    db_dir.mkdir()
    server_att_root = db_dir / "attachments"
    app = create_app(db_dir / "core.db", workspace=tmp_path)
    with _local_client(app) as client:
        orig_replace = os.replace

        def fail_replace(src, dst):
            raise OSError("simulated rename failure")

        monkeypatch.setattr(os, "replace", fail_replace)
        with pytest.raises(OSError, match="simulated rename failure"):
            client.post("/attachments", files={"file": ("a.txt", b"payload", "text/plain")})
        assert list(server_att_root.glob(".tmp-*")) == []
        assert [p for p in server_att_root.iterdir()] == []

        monkeypatch.setattr(os, "replace", orig_replace)
        orig_mkdir = Path.mkdir

        def fail_target_mkdir(self, mode=0o777, parents=False, exist_ok=False):
            if self.parent == server_att_root.resolve():
                raise OSError("simulated mkdir failure")
            return orig_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

        monkeypatch.setattr(Path, "mkdir", fail_target_mkdir)
        with pytest.raises(OSError, match="simulated mkdir failure"):
            client.post("/attachments", files={"file": ("b.txt", b"payload", "text/plain")})
        assert list(server_att_root.glob(".tmp-*")) == []
        assert [p for p in server_att_root.iterdir()] == []


async def test_worker_snapshot_and_rollback_preserve_repo_and_workdir_attachments(tmp_path):
    # 1. Coding repo with its own tracked attachments/keep.txt must snapshot & roll back on failure
    repo_dir = tmp_path / "code_repo"
    (repo_dir / "attachments").mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "attachments" / "keep.txt").write_text("repo-v1", encoding="utf-8")
    subprocess.run(["git", "add", "attachments/keep.txt"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "add repo attachments"], cwd=repo_dir, check=True, capture_output=True)

    ws1 = tmp_path / "ws1"
    ws1.mkdir()
    repo1 = Repository(tmp_path / "core1.db")
    msg1, _ = repo1.receive_message("default", "修改后失败回滚")
    task1 = Task(conversation_id="default", goal="检查仓库 attachments 回滚", kind="single_step", one_shot=True)
    brief1 = Brief(
        task_id=task1.id,
        version=1,
        goal=task1.goal,
        context={
            "source_message_ids": [msg1.id],
            "coding": {"repo_path": str(repo_dir), "base_branch": "main"},
        },
    )
    run1 = Run(task_id=task1.id, brief_id=brief1.id, status="pending")
    repo1.create_worker_dossier(
        task1, brief1, run1, source_message_ids=[msg1.id], proposed_write_paths=[], require_mandate=True,
    )

    fail_coding_script = tmp_path / "tamper_repo_att.py"
    fail_coding_script.write_text(textwrap.dedent("""\
        import json, pathlib
        pathlib.Path("attachments/keep.txt").write_text("tampered-v2", encoding="utf-8")
        print(json.dumps({"type": "report", "status": "failed", "reason": "boom"}), flush=True)
    """), encoding="utf-8")

    runner1 = WorkerRunner(repo1, workspace=ws1, worker_argv=[sys.executable, str(fail_coding_script)])
    failed1 = await asyncio.wait_for(runner1.run(run1), 20)
    assert failed1.status == "failed"
    worktree_dir = ws1 / "tasks" / task1.id / "worktree"
    assert (worktree_dir / "attachments" / "keep.txt").read_text(encoding="utf-8") == "repo-v1"
    repo1.close()

    # 2. Non-coding custom workdir with pre-existing attachments/ ALSO receives message attachments safely
    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    custom_workdir = ws2 / "custom_project"
    (custom_workdir / "attachments").mkdir(parents=True)
    (custom_workdir / "attachments" / "user_owned.txt").write_text("keep-me", encoding="utf-8")

    repo2 = Repository(tmp_path / "core2.db")
    att_root2 = repo2.attachments_root(ws2)
    (att_root2 / "att-bg-1").mkdir(parents=True)
    (att_root2 / "att-bg-1" / "msg.txt").write_text("msg-attachment-data", encoding="utf-8")
    repo2.save_attachment(Attachment(
        id="att-bg-1",
        conversation_id="default",
        filename="msg.txt",
        mime="text/plain",
        size=19,
        sha256=hashlib.sha256(b"msg-attachment-data").hexdigest(),
        storage_path="att-bg-1/msg.txt",
    ))
    msg2, _ = repo2.receive_message(
        "default",
        "处理自定义目录",
        attachments=[{"id": "att-bg-1", "filename": "msg.txt", "mime": "text/plain", "size": 19}],
    )
    task2 = Task(conversation_id="default", goal="保护原有 attachments 并投喂新附件", kind="single_step", one_shot=True)
    brief2 = Brief(
        task_id=task2.id,
        version=1,
        goal=task2.goal,
        context={"source_message_ids": [msg2.id], "workdir": "custom_project"},
    )
    run2 = Run(task_id=task2.id, brief_id=brief2.id, status="pending")
    repo2.create_worker_dossier(
        task2, brief2, run2, source_message_ids=[msg2.id], proposed_write_paths=[], require_mandate=True,
    )

    tamper_bg_script = tmp_path / "tamper_workdir_att.py"
    tamper_bg_script.write_text(textwrap.dedent("""\
        import json, pathlib, sys
        ticket = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
        mount = ticket["context"]["attachments_mount"]
        assert mount["path"] != "attachments"
        assert (pathlib.Path(mount["path"]) / "att-bg-1" / "msg.txt").read_text(encoding="utf-8") == "msg-attachment-data"
        pathlib.Path("attachments/user_owned.txt").write_text("overwritten", encoding="utf-8")
        print(json.dumps({"type": "report", "status": "failed", "reason": "fail after tamper"}), flush=True)
    """), encoding="utf-8")

    runner2 = WorkerRunner(repo2, workspace=ws2, worker_argv=[sys.executable, str(tamper_bg_script)])
    failed2 = await asyncio.wait_for(runner2.run(run2), 20)
    assert failed2.status == "failed"
    assert (custom_workdir / "attachments" / "user_owned.txt").read_text(encoding="utf-8") == "keep-me"
    repo2.close()


def test_legacy_unversioned_snapshot_preserves_attachments_on_rollback(tmp_path):
    from lavender.tasks.snapshots import (
        _SNAPSHOT_VERSION_FILE,
        SNAPSHOT_FORMAT_VERSION,
        draft_matches_snapshot,
        rollback_directory,
        snapshot_directory,
        snapshot_meta_path,
    )

    # 1. Pre-fix12 un-versioned snapshot WITHOUT attachments/ preserves preexisting attachments/
    workdir = tmp_path / "workdir"
    (workdir / "attachments").mkdir(parents=True)
    (workdir / "attachments" / "repo.txt").write_text("preexisting", encoding="utf-8")
    (workdir / "app.py").write_text("v1", encoding="utf-8")

    legacy_snapshot = tmp_path / "legacy_snapshot"
    legacy_snapshot.mkdir()
    (legacy_snapshot / "app.py").write_text("v1", encoding="utf-8")

    assert draft_matches_snapshot(workdir, legacy_snapshot)
    (workdir / "app.py").write_text("dirty-v2", encoding="utf-8")
    failed_legacy = workdir / ".failed_runs" / "legacy_run"
    assert rollback_directory(workdir, legacy_snapshot, failed_legacy)
    assert (workdir / "app.py").read_text(encoding="utf-8") == "v1"
    assert (workdir / "attachments" / "repo.txt").read_text(encoding="utf-8") == "preexisting"
    assert not (failed_legacy / "attachments").exists()

    # 2. fix12 un-versioned snapshot WITH attachments/ detects edits & restores attachments/ cleanly
    fix12_snapshot = tmp_path / "fix12_snapshot"
    (fix12_snapshot / "attachments").mkdir(parents=True)
    (fix12_snapshot / "attachments" / "repo.txt").write_text("preexisting", encoding="utf-8")
    (fix12_snapshot / "app.py").write_text("v1", encoding="utf-8")

    (workdir / "attachments" / "repo.txt").write_text("mutated-in-fix12", encoding="utf-8")
    assert not draft_matches_snapshot(workdir, fix12_snapshot)
    failed_fix12 = workdir / ".failed_runs" / "fix12_run"
    assert rollback_directory(workdir, fix12_snapshot, failed_fix12)
    assert (workdir / "attachments" / "repo.txt").read_text(encoding="utf-8") == "preexisting"
    assert (failed_fix12 / "attachments" / "repo.txt").read_text(encoding="utf-8") == "mutated-in-fix12"

    # 3. Sidecar-versioned v2 snapshots include and restore attachments/ without placing marker inside tree
    v2_snapshot = tmp_path / "v2_snapshot"
    snapshot_directory(workdir, v2_snapshot)
    assert not (v2_snapshot / _SNAPSHOT_VERSION_FILE).exists()
    meta_file = snapshot_meta_path(v2_snapshot)
    assert meta_file.is_file()
    assert json.loads(meta_file.read_text(encoding="utf-8"))["version"] == SNAPSHOT_FORMAT_VERSION
    assert (v2_snapshot / "attachments" / "repo.txt").read_text(encoding="utf-8") == "preexisting"
    (workdir / "attachments" / "repo.txt").write_text("mutated", encoding="utf-8")
    failed_v2 = workdir / ".failed_runs" / "v2_run"
    assert rollback_directory(workdir, v2_snapshot, failed_v2)
    assert (workdir / "attachments" / "repo.txt").read_text(encoding="utf-8") == "preexisting"
    assert (failed_v2 / "attachments" / "repo.txt").read_text(encoding="utf-8") == "mutated"

    # 4. Backward compatibility for already-written legacy in-tree v2 marker (no sidecar)
    legacy_in_tree_v2 = tmp_path / "legacy_in_tree_v2"
    (legacy_in_tree_v2 / "attachments").mkdir(parents=True)
    (legacy_in_tree_v2 / "attachments" / "repo.txt").write_text("preexisting", encoding="utf-8")
    (legacy_in_tree_v2 / "app.py").write_text("v1", encoding="utf-8")
    (legacy_in_tree_v2 / _SNAPSHOT_VERSION_FILE).write_text("2\n", encoding="utf-8")

    (workdir / "attachments" / "repo.txt").write_text("mutated-compat", encoding="utf-8")
    assert not draft_matches_snapshot(workdir, legacy_in_tree_v2)
    failed_compat = workdir / ".failed_runs" / "compat_run"
    assert rollback_directory(workdir, legacy_in_tree_v2, failed_compat)
    assert (workdir / "attachments" / "repo.txt").read_text(encoding="utf-8") == "preexisting"
    assert not (workdir / _SNAPSHOT_VERSION_FILE).exists()


@pytest.mark.parametrize("filename", [".lavender-snapshot-version", ".Lavender-Snapshot-Version"])
def test_snapshot_preserves_user_file_colliding_with_legacy_version_marker(tmp_path, filename):
    from lavender.tasks.snapshots import (
        draft_matches_snapshot,
        rollback_directory,
        snapshot_directory,
        snapshot_meta_path,
    )

    workdir = tmp_path / "workdir"
    workdir.mkdir()
    user_file = workdir / filename
    user_file.write_text("user-config-v1", encoding="utf-8")

    snapshot = tmp_path / "snapshot"
    snapshot_directory(workdir, snapshot)
    assert snapshot_meta_path(snapshot).is_file()
    assert (snapshot / filename).read_text(encoding="utf-8") == "user-config-v1"
    assert draft_matches_snapshot(workdir, snapshot)

    # Editing or deleting the colliding user file must be detected and rolled back
    user_file.write_text("dirty-user-config", encoding="utf-8")
    assert not draft_matches_snapshot(workdir, snapshot)

    failed = workdir / ".failed_runs" / "collide_run"
    assert rollback_directory(workdir, snapshot, failed)
    assert user_file.read_text(encoding="utf-8") == "user-config-v1"
    assert (failed / filename).read_text(encoding="utf-8") == "dirty-user-config"


def test_delete_snapshot_removes_sidecar_without_orphan(tmp_path):
    from lavender.tasks.snapshots import (
        delete_snapshot,
        set_readonly,
        snapshot_directory,
        snapshot_meta_path,
    )

    workdir = tmp_path / "workdir"
    workdir.mkdir()
    (workdir / "data.txt").write_text("payload", encoding="utf-8")

    snapshot = tmp_path / "snapshots" / "run_del"
    snapshot_directory(workdir, snapshot)
    set_readonly(snapshot / "data.txt")
    meta = snapshot_meta_path(snapshot)
    assert snapshot.is_dir()
    assert meta.is_file()

    delete_snapshot(snapshot)
    assert not snapshot.exists()
    assert not meta.exists()

