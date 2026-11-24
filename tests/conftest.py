import asyncio
import json

import pytest

from lavender.db import Repository
from lavender.model import ChatResponse, Classification, FakeModelClient
from lavender.router import Router


@pytest.fixture(autouse=True)
def _memory_dir(tmp_path, monkeypatch):
    """Keep every test's memory directory out of the repository."""
    monkeypatch.setenv("LAVENDER_MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.delenv("LAVENDER_MODEL_API_KEY", raising=False)
    monkeypatch.delenv("LAVENDER_MODEL_API", raising=False)
    monkeypatch.delenv("LAVENDER_MODEL_BASE_URL", raising=False)
    monkeypatch.delenv("LAVENDER_MODEL", raising=False)
    monkeypatch.delenv("LAVENDER_MODEL_USER_AGENT", raising=False)
    monkeypatch.delenv("LAVENDER_WORKER_MODEL", raising=False)
    monkeypatch.delenv("LAVENDER_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("LAVENDER_GITHUB_PARTICIPATING", raising=False)
    monkeypatch.delenv("LAVENDER_GMAIL_CLIENT_ID", raising=False)
    monkeypatch.delenv("LAVENDER_GMAIL_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("LAVENDER_LOCAL_DIR_WATCH", raising=False)
    monkeypatch.delenv("LAVENDER_LOCAL_DIR_INTERVAL_S", raising=False)
    monkeypatch.delenv("LAVENDER_LOCAL_DIR_IGNORE", raising=False)


@pytest.fixture
def repo(tmp_path):
    repository = Repository(tmp_path / "core.db")
    yield repository
    repository.close()


def external_cli_config(name, *argv):
    return json.dumps({name: {
        "argv": argv, "supports_resume": False, "supports_steer": False,
        "supports_usage": False, "supports_pre_tool_hook": False,
    }})


@pytest.fixture
async def core(repo, tmp_path):
    routers = []

    def make(script, tools=()):
        router = Router(repo, FakeModelClient(script), tools, tmp_path / "workspace")
        routers.append(router)
        return router

    yield make
    for router in routers:
        await router.close()


def classify(kind="new_work", **kwargs):
    def step(request):
        assert request.phase == "classify"
        return ChatResponse(classifications=[
            Classification(message_id=message.id, kind=kind, **kwargs)
            for message in request.messages
        ])
    return step


async def until(repo, predicate):
    """Wait on committed changes, with a timeout that turns deadlocks into failures."""
    changed = repo.subscribe()
    try:
        async with asyncio.timeout(15):
            while True:
                changed.clear()
                if predicate():
                    return
                await changed.wait()
    finally:
        repo.unsubscribe(changed)
