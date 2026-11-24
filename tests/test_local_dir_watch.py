import asyncio
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
import errno
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from lavender.db import Repository, schema
from lavender.events.sources import local_dir
from lavender.tasks.scheduler import MAX_SOURCE_POLLS, Scheduler

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _watchers(tmp_path, roots, *, data_dirs=(), **settings):
    return local_dir.LocalDirectoryWatch.from_env(tmp_path / "core.db", data_dirs, {
        local_dir.WATCH_ENV: json.dumps({alias: str(path) for alias, path in roots.items()}),
        local_dir.INTERVAL_ENV: "1", **settings,
    })


def _watch(tmp_path, root, **settings):
    watch, = _watchers(tmp_path, {"notes": root}, **settings)
    return watch


async def _poll(watch, repo, step=0):
    return await watch.poll(repo, now=NOW + timedelta(seconds=10 * step))


def _body(record):
    assert record.source == "local_dir" and not record.payload["url"]
    return json.loads(record.payload["body"])


async def test_create_modify_rename_delete_use_metadata_and_external_inbox(repo, tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    watch = _watch(tmp_path, root)
    assert await _poll(watch, repo) == []
    original = root / "original.txt"
    original.write_text("do not include this content", encoding="utf-8")
    assert await _poll(watch, repo, 1) == []
    assert await watch.poll(repo, now=NOW + timedelta(seconds=19)) == []
    created, = await _poll(watch, repo, 2)
    assert _body(created) == {"directory_alias": "notes", "relative_path": original.name,
                              "event_type": "created", "size": original.stat().st_size,
                              "mtime_ns": original.stat().st_mtime_ns}
    assert str(root) not in str(created.payload) and "do not include" not in str(created.payload)
    assert repo.external_inbox(created.id)[0][0] == created

    original.write_text("changed", encoding="utf-8")
    assert await _poll(watch, repo, 3) == []
    modified, = await _poll(watch, repo, 4)
    assert _body(modified)["event_type"] == "modified" and _body(modified)["size"] == 7
    sub = root / "sub"
    sub.mkdir()
    moved = original.rename(sub / "new.txt")
    assert await _poll(watch, repo, 5) == []
    renamed, = await _poll(watch, repo, 6)
    assert _body(renamed) == {**_body(modified), "relative_path": "sub/new.txt",
                              "old_relative_path": "original.txt", "event_type": "renamed"}
    moved.unlink()
    deleted, = await _poll(watch, repo, 7)
    expected = _body(renamed)
    del expected["old_relative_path"]
    assert _body(deleted) == {**expected, "event_type": "deleted"}
    assert await _poll(watch, repo, 8) == []


async def test_unstable_writes_restart_debounce_and_transient_file_disappears(repo, tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    document = root / "steady.txt"
    document.write_bytes(b"old")
    watch = _watch(tmp_path, root)
    assert await _poll(watch, repo) == []
    transient = root / "transient.txt"
    transient.touch()
    document.write_bytes(b"incomplete")
    assert await _poll(watch, repo, 1) == []
    transient.unlink()
    document.write_bytes(b"complete later")
    assert await _poll(watch, repo, 2) == []
    modified, = await _poll(watch, repo, 3)
    assert _body(modified)["event_type"] == "modified"
    assert _body(modified)["size"] == len(b"complete later")
    new = root / "new.txt"
    new.write_bytes(b"writing")
    assert await _poll(watch, repo, 4) == []
    new.write_bytes(b"writing more")
    assert await _poll(watch, repo, 5) == []
    created, = await _poll(watch, repo, 6)
    assert _body(created)["event_type"] == "created" and _body(created)["relative_path"] == new.name


async def test_rename_reverted_before_confirmation_is_unchanged(repo, tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    original = root / "original.txt"
    original.touch()
    watch = _watch(tmp_path, root)
    assert await _poll(watch, repo) == []
    moved = original.rename(root / "new.txt")
    assert await _poll(watch, repo, 1) == []
    moved.rename(original)
    assert await _poll(watch, repo, 2) == await _poll(watch, repo, 3) == []
    assert repo.source_events() == []


async def test_rename_with_ambiguous_matches_does_not_guess(repo, tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    old = [root / name for name in ("one", "two")]
    for path in old:
        path.write_bytes(b"identical")
        os.utime(path, ns=(1_700_000_000_000_000_000,) * 2)
    watch = _watch(tmp_path, root)
    assert await _poll(watch, repo) == []
    for i, path in enumerate(old):
        path.rename(root / f"new{i}")
    assert [_body(r)["event_type"] for r in await _poll(watch, repo, 1)] == ["deleted", "deleted"]
    assert [_body(r)["event_type"] for r in await _poll(watch, repo, 2)] == ["created", "created"]


async def test_default_and_extra_ignore_patterns(repo, tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    watch = _watch(tmp_path, root, **{local_dir.IGNORE_ENV: '["*.bak", "drafts/*"]'})
    assert await _poll(watch, repo) == []
    for name in (".git", "node_modules", "__pycache__", "drafts", "published"):
        (root / name).mkdir()
        (root / name / "sample.txt").touch()
    for name in ("~$working.docx", "download.crdownload", "a.tmp", "a.part", "a.lock", "a.bak"):
        (root / name).touch()
    assert await _poll(watch, repo, 1) == []
    visible, = await _poll(watch, repo, 2)
    assert _body(visible)["relative_path"] == "published/sample.txt"


def test_rejects_roots_and_normalized_protected_paths(tmp_path, caplog):
    workspace = tmp_path / "workspace"
    protected = workspace / ".lavender"
    protected.mkdir(parents=True)
    custom_memory = tmp_path / "other" / "memory"
    system = Path(Path.home().anchor) / "Windows" if os.name == "nt" else Path("/etc")
    programs = Path(Path.home().anchor) / "Program Files" if os.name == "nt" else Path("/usr")
    assert _watchers(tmp_path, {"drive": Path(tmp_path.anchor), "home": Path.home(), "db": tmp_path,
                                "system": system, "programs": programs / "a",
                                "data": protected / "ignored" / "..", "contains_data": workspace,
                                "contains_custom_memory": custom_memory.parent,
                                "relative": Path("notes"), "ok": tmp_path / "notes"},
                     data_dirs=(protected, custom_memory,))[0].alias == "ok"
    assert sum("watch rejected" in r.message for r in caplog.records) == 9
    assert str(tmp_path) not in caplog.text and str(system) not in caplog.text
    caplog.clear()
    assert local_dir.LocalDirectoryWatch.from_env(tmp_path / "core.db", (), {}) == []
    assert not caplog.records


def _link(link, target):
    if os.name == "nt":
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
                                capture_output=True, check=False, timeout=10, cwd=target.parent)
        assert result.returncode == 0, result.stderr
    else:
        link.symlink_to(target, target_is_directory=True)


def _unlink(link):
    if os.name == "nt":
        link.rmdir()
    else:
        link.unlink()


async def test_symlink_or_junction_cannot_escape_from_root_or_child(repo, tmp_path, caplog):
    root, outside = tmp_path / "notes", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "private").mkdir()
    watched = _watch(tmp_path, root)
    assert await _poll(watched, repo) == []
    tear_down = []
    try:
        for link in (tmp_path / "root_alias", root / "escape"):
            _link(link, outside)
            tear_down.append(link)
        alias = _watch(tmp_path, tmp_path / "root_alias" / "private")
        assert await _poll(alias, repo) == []
        assert not alias.due(NOW + timedelta(seconds=10))
        (outside / "private" / "secret.txt").touch()
        (root / "visible.txt").touch()
        assert await _poll(watched, repo, 1) == []
        visible, = await _poll(watched, repo, 2)
        assert _body(visible)["relative_path"] == "visible.txt"
        assert "outside" not in caplog.text and str(tmp_path) not in caplog.text
        assert repo.connection.execute("SELECT count(*) FROM local_dir_poll_state").fetchone()[0] == 1
    finally:
        for link in tear_down:
            _unlink(link)


async def test_p3_migration_upgrades_v24_without_p4(tmp_path, monkeypatch):
    db_path = tmp_path / "core.db"
    root = tmp_path / "notes"
    root.mkdir()
    (root / "existing.txt").touch()
    migrations = schema.MIGRATIONS
    with monkeypatch.context() as scoped:
        scoped.setattr(schema, "MIGRATIONS", migrations[:24])
        with closing(Repository(db_path)) as repo:
            assert repo.connection.execute("SELECT max(version) FROM schema_version").fetchone()[0] == 24
            assert not repo.connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'local_dir_poll_state'").fetchone()

    monkeypatch.setattr(schema, "MIGRATIONS", migrations[:25])
    with closing(Repository(db_path)) as repo:
        versions = [row[0] for row in repo.connection.execute("SELECT version FROM schema_version ORDER BY version")]
        assert versions == list(range(1, 26))
        assert not repo.connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'browser_connectors'").fetchone()
        watch = _watch(tmp_path, root)
        assert await _poll(watch, repo) == []
        assert set(repo.local_dir_poll_state(watch._key).seen) == {"existing.txt"}


async def test_keeps_baseline_and_debounce_across_database_restart(tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    (root / "existing.txt").touch()
    path = tmp_path / "core.db"
    with closing(Repository(path)) as repo:
        assert await _poll(_watch(tmp_path, root), repo) == []
    with closing(Repository(path)) as repo:
        watch = _watch(tmp_path, root)
        assert await _poll(watch, repo) == []
        (root / "while-running.txt").touch()
        assert await _poll(watch, repo, 1) == []
    with closing(Repository(path)) as repo:
        created, = await _poll(_watch(tmp_path, root), repo, 2)
        assert _body(created)["relative_path"] == "while-running.txt"
        assert len(repo.source_events()) == 1
    with closing(Repository(path)) as repo:
        assert await _poll(_watch(tmp_path, root), repo, 3) == []
        assert len(repo.source_events()) == 1


async def test_outbox_recovers_after_receipt_already_delivered(tmp_path, monkeypatch):
    root = tmp_path / "notes"
    root.mkdir()
    path = tmp_path / "core.db"
    with closing(Repository(path)) as repo:
        watch = _watch(tmp_path, root)
        assert await _poll(watch, repo) == []
        (root / "first.txt").touch()
        (root / "second.txt").touch()
        assert await _poll(watch, repo, 1) == []
        real_ingest = local_dir.ingest
        with monkeypatch.context() as scoped:
            async def interrupt_after_receipt(*args, **kwargs):
                await real_ingest(*args, **kwargs)
                raise RuntimeError("after publishing first receipt")

            scoped.setattr(local_dir, "ingest", interrupt_after_receipt)
            assert await _poll(watch, repo, 2) == []
            first, = repo.source_events()
    with closing(Repository(path)) as repo:
        second, = await _poll(_watch(tmp_path, root), repo, 3)
        assert first.external_id != second.external_id
        assert {record.id for record in repo.source_events()} == {first.id, second.id}
        assert len(repo.external_inbox()) == 2


async def test_backoff_for_permission_failure_and_deleted_root_is_isolated(repo, tmp_path, monkeypatch, caplog):
    blocked, healthy = tmp_path / "blocked", tmp_path / "healthy"
    blocked.mkdir()
    healthy.mkdir()
    watch_bad, watch_good = _watchers(tmp_path, {"blocked": blocked, "healthy": healthy})
    assert await _poll(watch_bad, repo) == await _poll(watch_good, repo) == []
    real_scan = local_dir._scan
    attempts = 0

    def fail_once(root, *args):
        nonlocal attempts
        if root == blocked:
            attempts += 1
            if attempts == 1:
                raise PermissionError(str(tmp_path / "private-outside-path"))
        return real_scan(root, *args)

    monkeypatch.setattr(local_dir, "_scan", fail_once)
    blocked.rmdir()
    (healthy / "new.txt").touch()
    assert await _poll(watch_bad, repo, 1) == await _poll(watch_good, repo, 1) == []
    assert await _poll(watch_bad, repo, 2) == [] and attempts == 1
    created, = await _poll(watch_good, repo, 2)
    assert _body(created)["directory_alias"] == "healthy"
    assert await _poll(watch_bad, repo, 3) == [] and attempts == 2
    assert not watch_bad.due(NOW + timedelta(seconds=60))
    assert "private-outside-path" not in caplog.text and str(tmp_path) not in caplog.text
    assert caplog.text.count("retrying with backoff") == 1
    blocked.mkdir()
    assert await _poll(watch_bad, repo, 7) == [] and attempts == 3
    assert watch_bad.due(NOW + timedelta(seconds=80))


@pytest.mark.parametrize("limit", ["MAX_ENTRIES_PER_DIR", "MAX_ENTRIES_PER_SCAN"])
async def test_entry_cap_truncates_without_fabricating_deletion(repo, tmp_path, monkeypatch, caplog, limit):
    root = tmp_path / "notes"
    root.mkdir()
    for name in ("a", "b", "c"):
        (root / name).touch()
    watch = _watch(tmp_path, root)
    assert await _poll(watch, repo) == []
    with monkeypatch.context() as scoped:
        scoped.setattr(local_dir, limit, 2)
        assert await _poll(watch, repo, 1) == await _poll(watch, repo, 2) == []
        state, = (json.loads(row[0]) for row in repo.connection.execute("SELECT state FROM local_dir_poll_state"))
        assert len(state["seen"]) == 2 and state["incomplete"] == [""]
    assert await _poll(watch, repo, 3) == await _poll(watch, repo, 4) == []
    assert caplog.text.count("snapshot truncated") == 1


async def test_depth_cap_only_marks_unscanned_subtree(repo, tmp_path, monkeypatch, caplog):
    root = tmp_path / "notes"
    deep = root / "one" / "two"
    deep.mkdir(parents=True)
    (deep / "unseen.txt").touch()
    visible = root / "one" / "visible.txt"
    visible.touch()
    monkeypatch.setattr(local_dir, "MAX_DEPTH", 1)
    watch = _watch(tmp_path, root)
    assert await _poll(watch, repo) == []
    visible.unlink()
    deleted, = await _poll(watch, repo, 1)
    assert _body(deleted)["event_type"] == "deleted" and _body(deleted)["relative_path"] == "one/visible.txt"
    assert caplog.text.count("snapshot truncated") == 1


async def test_scheduler_shares_source_slots_and_admits_waiting_directories(repo, tmp_path):
    scheduler = Scheduler(repo, tmp_path)
    hold = asyncio.Event()

    class GitHub:
        def due(self, repo, now):
            return ("github", "notifications") not in scheduler._source_polls

        async def poll(self, *args, **kwargs):
            await hold.wait()

    scheduler.github_source = GitHub()
    assert scheduler._queue_source_poll(("rss", "https://example.test/"), hold.wait)
    roots = {f"directory{i}": tmp_path / f"dir{i}" for i in range(MAX_SOURCE_POLLS)}
    for root in roots.values():
        root.mkdir()
    scheduler.local_dir_watches = _watchers(tmp_path, roots)
    try:
        scheduler.tick(NOW)
        assert list(scheduler._source_polls) == [
            ("rss", "https://example.test/"), ("github", "notifications"),
            ("local_dir", "directory0"), ("local_dir", "directory1"),
        ]
        await asyncio.gather(*(task for key, task in scheduler._source_polls.items() if key[0] == "local_dir"))
        scheduler.tick(NOW + timedelta(seconds=1))
        assert list(scheduler._source_polls)[2:] == [("local_dir", "directory2"), ("local_dir", "directory3")]
        await asyncio.gather(*(task for key, task in scheduler._source_polls.items() if key[0] == "local_dir"))
        assert repo.connection.execute("SELECT count(*) FROM local_dir_poll_state").fetchone()[0] == 4
    finally:
        await scheduler.close()


def test_blank_optional_config_uses_defaults(tmp_path, caplog):
    root = tmp_path / "notes"
    watch = _watch(tmp_path, root, **{local_dir.INTERVAL_ENV: "", local_dir.IGNORE_ENV: " \t"})
    assert watch._interval == 30
    assert watch._patterns == _watch(tmp_path, root)._patterns
    assert not caplog.records


@pytest.mark.parametrize("fault", ["open_permission", "open_not_directory", "list_not_found", "list_name_too_long"])
async def test_unreadable_child_is_incomplete_without_losing_its_baseline(repo, tmp_path, monkeypatch, caplog, fault):
    root = tmp_path / "notes"
    blocked = root / "blocked"
    blocked.mkdir(parents=True)
    old = blocked / "before.txt"
    old.write_bytes(b"old")
    watch = _watch(tmp_path, root)
    assert await _poll(watch, repo) == []

    real_open, real_scandir = local_dir._open_dir, os.scandir
    blocked_identity = (blocked.stat().st_dev, blocked.stat().st_ino)
    detail = str(tmp_path / "outside-private-path")

    @contextmanager
    def failing_open(path, **kwargs):
        if path == blocked:
            error = PermissionError if fault == "open_permission" else NotADirectoryError
            raise error(detail)
        with real_open(path, **kwargs) as pinned:
            yield pinned

    def failing_scandir(pinned):
        if isinstance(pinned, int):
            info = os.fstat(pinned)
            is_blocked = (info.st_dev, info.st_ino) == blocked_identity
        else:
            is_blocked = Path(pinned).name == blocked.name
        if is_blocked:
            if fault == "list_not_found":
                if os.name == "nt":
                    raise OSError(0, detail, None, 3)  # ERROR_PATH_NOT_FOUND while the directory still exists.
                raise FileNotFoundError(errno.ENOENT, detail)
            if os.name == "nt":
                raise OSError(0, detail, None, 206)  # ERROR_FILENAME_EXCED_RANGE
            raise OSError(errno.ENAMETOOLONG, detail)
        return real_scandir(pinned)

    (root / "healthy.txt").touch()
    with monkeypatch.context() as scoped:
        if fault.startswith("open"):
            scoped.setattr(local_dir, "_open_dir", failing_open)
        else:
            scoped.setattr(os, "scandir", failing_scandir)
        assert await _poll(watch, repo, 1) == []
        created, = await _poll(watch, repo, 2)
        assert _body(created)["relative_path"] == "healthy.txt"
        state = repo.local_dir_poll_state(watch._key)
        assert state.incomplete == ["blocked"] and "blocked/before.txt" in state.stable
        assert watch.due(NOW + timedelta(seconds=30))

    old.write_bytes(b"changed while unreadable")
    assert await _poll(watch, repo, 3) == []
    modified, = await _poll(watch, repo, 4)
    assert _body(modified)["event_type"] == "modified" and _body(modified)["relative_path"] == "blocked/before.txt"
    assert caplog.text.count("snapshot skipped unreadable entries") == 1
    assert detail not in caplog.text and "retrying with backoff" not in caplog.text


async def test_child_confirmed_missing_during_open_emits_deletion(repo, tmp_path, monkeypatch, caplog):
    root = tmp_path / "notes"
    child = root / "vanishing"
    child.mkdir(parents=True)
    old = child / "before.txt"
    old.touch()
    watch = _watch(tmp_path, root)
    assert await _poll(watch, repo) == []
    old.unlink()
    real_open = local_dir._open_dir

    @contextmanager
    def vanish_on_open(path, **kwargs):
        if path == child:
            path.rmdir()
        with real_open(path, **kwargs) as pinned:
            yield pinned

    monkeypatch.setattr(local_dir, "_open_dir", vanish_on_open)
    deleted, = await _poll(watch, repo, 1)
    assert _body(deleted)["event_type"] == "deleted"
    assert _body(deleted)["relative_path"] == "vanishing/before.txt"
    assert repo.local_dir_poll_state(watch._key).incomplete == []
    assert not caplog.records


windows_only = pytest.mark.skipif(os.name != "nt", reason="requires Windows path semantics")


def _at_length(parent, length):
    component_len = length - len(str(parent)) - 1
    assert 0 < component_len <= 255
    path = parent / ("x" * component_len)
    assert len(str(path)) == length
    return path


def _extended(path):
    # Test setup must work independently of the watcher's path conversion.
    return Path("\\\\?\\" + str(path))


@windows_only
@pytest.mark.parametrize("length", [258, 259, 260, 320])
async def test_windows_long_child_create_modify_delete(repo, tmp_path, caplog, length):
    root = tmp_path / "notes" / "watch-contents"
    root.mkdir(parents=True)
    child = _at_length(root, length)
    io_child = _extended(child)
    io_child.mkdir()
    try:
        watch = _watch(tmp_path, root)
        assert await _poll(watch, repo) == []
        assert repo.local_dir_poll_state(watch._key).seen == {}
        file = io_child / "item.txt"
        file.write_bytes(b"new")
        assert await _poll(watch, repo, 1) == []
        created, = await _poll(watch, repo, 2)
        relative = f"{child.name}/item.txt"
        assert _body(created)["relative_path"] == relative and _body(created)["event_type"] == "created"
        file.write_bytes(b"modified")
        assert await _poll(watch, repo, 3) == []
        modified, = await _poll(watch, repo, 4)
        assert _body(modified)["relative_path"] == relative and _body(modified)["event_type"] == "modified"
        file.unlink()
        deleted, = await _poll(watch, repo, 5)
        assert _body(deleted)["relative_path"] == relative and _body(deleted)["event_type"] == "deleted"
        assert not caplog.records
    finally:
        shutil.rmtree(io_child)


@windows_only
async def test_windows_long_watch_root(repo, tmp_path, caplog):
    parent = tmp_path / "root-parent" / "long-root-test"
    parent.mkdir(parents=True)
    root = _at_length(parent, 320)
    io_root = _extended(root)
    io_root.mkdir()
    try:
        (io_root / "existing.txt").touch()
        watch = _watch(tmp_path, root)
        assert await _poll(watch, repo) == []
        assert set(repo.local_dir_poll_state(watch._key).seen) == {"existing.txt"}
        (io_root / "new.txt").touch()
        assert await _poll(watch, repo, 1) == []
        created, = await _poll(watch, repo, 2)
        assert _body(created)["relative_path"] == "new.txt" and not caplog.records
    finally:
        shutil.rmtree(io_root)


@windows_only
async def test_windows_directory_rename_crossing_max_path_does_not_delete(repo, tmp_path, caplog):
    root = tmp_path / "notes" / "watch-contents"
    root.mkdir(parents=True)
    before = _at_length(root, 240)
    after = _at_length(root, 320)
    dir_on_disk = _extended(before)
    dir_on_disk.mkdir()
    try:
        (dir_on_disk / "item.txt").touch()
        watch = _watch(tmp_path, root)
        assert await _poll(watch, repo) == []
        assert set(repo.local_dir_poll_state(watch._key).seen) == {f"{before.name}/item.txt"}
        dir_on_disk = dir_on_disk.rename(_extended(after))
        assert await _poll(watch, repo, 1) == []
        renamed, = await _poll(watch, repo, 2)
        assert _body(renamed)["event_type"] == "renamed"
        assert _body(renamed)["old_relative_path"] == f"{before.name}/item.txt"
        assert _body(renamed)["relative_path"] == f"{after.name}/item.txt"
        assert repo.source_events() == [renamed] and not caplog.records
    finally:
        shutil.rmtree(dir_on_disk)


@windows_only
async def test_windows_case_only_rename_ignore_and_watch_key(repo, tmp_path):
    root = tmp_path / "Notes"
    root.mkdir()
    original = root / "Readme.txt"
    original.touch()
    watch = _watch(tmp_path, root, **{local_dir.IGNORE_ENV: '["*.BAK", "Drafts/*"]'})
    assert await _poll(watch, repo) == []
    alternate = _watch(tmp_path, root.with_name("NOTES"), **{local_dir.IGNORE_ENV: '["*.bak", "drafts/*"]'})
    assert alternate._key == watch._key
    original.rename(root / "README.txt")
    (root / "Ignore.BaK").touch()
    (root / "DRAFTS").mkdir()
    (root / "DRAFTS" / "ignore.txt").touch()
    (root / ".GIT").mkdir()
    (root / ".GIT" / "ignore.txt").touch()
    assert await _poll(alternate, repo, 1) == []
    renamed, = await _poll(alternate, repo, 2)
    assert _body(renamed)["event_type"] == "renamed"
    assert _body(renamed)["old_relative_path"] == "Readme.txt"
    assert _body(renamed)["relative_path"] == "README.txt"


@windows_only
def test_windows_policy_matches_mixed_case_environment_keys(tmp_path):
    custom = tmp_path / "osdirs"
    custom.mkdir()
    system, programs = custom / "custom-system", custom / "custom-programs"
    watches = _watchers(tmp_path, {"system": system / "child", "programs": programs, "allowed": tmp_path / "notes"},
                        SYSTEMROOT=str(system), pRoGrAmFiLeS=str(programs))
    assert [watch.alias for watch in watches] == ["allowed"]


@windows_only
def test_windows_extended_unc_round_trip_preserves_ordinary_policy_paths():
    original = Path(r"\\server\share\directory")
    extended = local_dir._fs_path(original)
    assert extended == Path(r"\\?\UNC\server\share\directory")
    assert local_dir._ordinary_path(extended) == original
    with pytest.raises(ValueError, match="ordinary drive path"):
        local_dir._normalized(str(original))
