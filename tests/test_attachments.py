import hashlib
import json

from fastapi.testclient import TestClient

from lavender.db import Repository
from lavender.model import ChatRequest, ChatResponse, FakeModelClient
from lavender.model.openai_compat import build_messages, render_event
from lavender.models import Brief, Message, Run, Task
from lavender.server import MAX_ATTACHMENT_BYTES, create_app
from lavender.tasks.worker_runner import WorkerRunner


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

        pdf_bytes = b"%PDF-1.4\nhello"
        up_pdf = client.post(
            "/attachments",
            files={"file": ("Q4报告.pdf", pdf_bytes, "application/pdf")},
        )
        assert up_pdf.status_code == 201
        pdf_meta = up_pdf.json()
        dl_pdf = client.get(pdf_meta["url"])
        assert dl_pdf.status_code == 200
        assert dl_pdf.content == pdf_bytes
        assert dl_pdf.headers["content-type"].startswith("application/pdf")
        assert dl_pdf.headers["content-disposition"].startswith("attachment;")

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


def test_attachment_size_limit_25mb_enforced(tmp_path):
    app = create_app(tmp_path / "core.db", workspace=tmp_path)
    with _local_client(app) as client:
        oversized = b"a" * (MAX_ATTACHMENT_BYTES + 1)
        res = client.post(
            "/attachments",
            files={"file": ("huge.bin", oversized, "application/octet-stream")},
        )
        assert res.status_code == 413


def test_post_message_with_attachments_persists_history_and_model_context(tmp_path):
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
            assert meta["id"] == att_id
            assert meta["filename"] == "需求说明.txt"
            assert meta["url"] == f"/attachments/{att_id}"
            assert "path" in meta and "需求说明.txt" in meta["path"]

            while ws.receive_json()["event"]["kind"] != "turn.finished":
                pass

        events = client.get("/events?after=0").json()["events"]
        received = [ev for ev in events if ev["kind"] == "message.received"]
        assert len(received) == 1
        assert received[0]["payload"]["message"]["attachments"][0]["id"] == att_id

    # Model request formatting includes attachment filename, mime, size and local disk path
    assert model.requests, "Router should have received model request"
    act_req = [r for r in model.requests if r.phase == "act"][-1]
    built = build_messages(act_req)
    user_prompt = built[1]["content"]
    assert "需求说明.txt" in user_prompt
    assert "text/plain" in user_prompt
    assert meta["path"] in user_prompt

    # Event rendering & worker prompt rendering include attachment manifest too
    ev_model = Repository(tmp_path / "core.db").events(conversation_id="default")[0]
    ev_line = render_event(ev_model)
    assert ev_line is not None and "需求说明.txt" in ev_line and meta["path"] in ev_line

    worker_msgs = build_messages(ChatRequest(
        conversation_id="default",
        role="worker",
        phase="act",
        messages=[Message(conversation_id="default", content="请处理", attachments=[meta])],
    ))
    assert "需求说明.txt" in worker_msgs[1]["content"]
    assert meta["path"] in worker_msgs[1]["content"]


def test_worker_runner_context_includes_source_message_attachments(tmp_path):
    repo = Repository(tmp_path / "core.db")
    att_meta = {
        "id": "att123",
        "filename": "notes.md",
        "mime": "text/markdown",
        "size": 12,
        "sha256": "abc",
        "path": str(tmp_path / "attachments" / "att123" / "notes.md"),
        "url": "/attachments/att123",
    }
    msg, _ = repo.receive_message("default", "看附件", attachments=[att_meta])
    task = Task(conversation_id="default", goal="处理附件")
    brief = Brief(task_id=task.id, version=1, goal="处理附件", context={"source_message_ids": [msg.id]})
    run = Run(task_id=task.id, brief_id=brief.id)
    repo.create_worker_dossier(task, brief, run, source_message_ids=[msg.id], proposed_write_paths=[], require_mandate=True)

    runner = WorkerRunner(repo, workspace=tmp_path)
    ctx = runner._context(task, run, brief)
    assert ctx["attachments"] == [att_meta]
    repo.close()
