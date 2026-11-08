import asyncio
import json
import os
import sqlite3
import sys
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from lavender.db import Repository
from lavender.db.schema import MIGRATIONS, migrate
from lavender.models import Approval, Brief, FailedReport, Run, Task
from lavender.models.multistep import MultiStepBrief, Step, globs_overlap, matches
from lavender.tasks import Scheduler
from lavender.tasks.multistep import MultiStepRunner, _files
from lavender.worker import external
from lavender.server import create_app
from lavender.model import FakeModelClient
from lavender.router import Router


def setup_step(repo, tmp_path):
    parent = repo.add(Task(conversation_id='a', goal='g', kind='multi_step'))
    table = MultiStepBrief(steps=[Step(id='s', goal='g', write_globs=['out/**'])])
    brief = repo.add(Brief(task_id=parent.id, version=1, goal='g', context=table.model_dump()))
    runner = MultiStepRunner(repo, tmp_path, Mock())
    runner.task_dir(parent.id).mkdir(parents=True)
    return parent, brief, table, runner


@pytest.mark.skipif(os.name != 'nt', reason='Windows filesystem semantics')
def test_07a_s1_case_and_aliases():
    assert globs_overlap('A/**', 'a/**')
    assert matches('A/file', ['a/**'])
    for pattern in ['out./**', 'out /**', './out/**', 'out:stream']:
        with pytest.raises(ValueError):
            Step(id='s', goal='g', write_globs=[pattern])


def test_07a_s2_reparse_enumeration_and_merge(repo, tmp_path):
    parent, brief, table, runner = setup_step(repo, tmp_path)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'file').write_text('original')
    link = runner.task_dir(parent.id) / 'out'
    if os.name == 'nt':
        import subprocess
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)], check=True, capture_output=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match='link|reparse|boundary'):
        _files(runner.task_dir(parent.id))
    with pytest.raises(ValueError, match='link|reparse|boundary'):
        runner._start_step(parent, brief, table, table.steps[0])
    assert (outside / 'file').read_text() == 'original'


def test_07a_s3_retry_cancelled_child(repo, tmp_path):
    parent, brief, table, runner = setup_step(repo, tmp_path)
    child = runner._start_step(parent, brief, table, table.steps[0])
    repo.update_task(child.id, status='cancelled')
    repo.finish_run(repo.list(Run, task_id=child.id)[0].id, 'cancelled')
    runner._resume_failed_children(parent)
    assert repo.get(Task, child.id).status == 'open'
    assert repo.list(Run, task_id=child.id)[-1].status == 'pending'


async def test_07a_s4_cancel_stops_parent_before_waiting(repo, tmp_path):
    parent, brief, table, runner = setup_step(repo, tmp_path)
    child = runner._start_step(parent, brief, table, table.steps[0])
    scheduler = Scheduler(repo, tmp_path)
    stopped = asyncio.Event()
    async def orchestration():
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
    active = asyncio.create_task(orchestration())
    scheduler._running[parent.id] = active
    await asyncio.sleep(0)
    original = scheduler.cancel_task
    async def inspect(task_id, **kwargs):
        if task_id == child.id:
            assert stopped.is_set()
            assert repo.get(Task, parent.id).status == 'cancelled'
        return await original(task_id, **kwargs)
    scheduler.cancel_task = inspect
    await scheduler.cancel_task(parent.id)
    late = repo.add(Task(conversation_id='a', goal='late', parent_task_id=parent.id, step_id='late'))
    b = repo.add(Brief(task_id=late.id, version=1, goal='g'))
    r = repo.add(Run(task_id=late.id, brief_id=b.id))
    scheduler.tick()
    assert repo.get(Run, r.id).status == 'cancelled'
    await scheduler.close()


def test_07a_s5_failed_copy_and_orphan_recovery(repo, tmp_path, monkeypatch):
    parent, brief, table, runner = setup_step(repo, tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr('lavender.tasks.multistep.shutil.copytree', Mock(side_effect=OSError('copy failed')))
        with pytest.raises(OSError):
            runner._start_step(parent, brief, table, table.steps[0])
    assert repo.list(Task, parent_task_id=parent.id) == []
    orphan = repo.add(Task(conversation_id='a', goal='g', parent_task_id=parent.id, step_id='s', kind='single_step'))
    recovered = runner._start_step(parent, brief, table, table.steps[0])
    assert recovered.id == orphan.id
    assert repo.current_brief(orphan.id) is not None
    assert len(repo.list(Run, task_id=orphan.id)) == 1


async def test_07a_s6_shutdown_requeues_parent_and_child(repo, tmp_path):
    parent, brief, table, runner = setup_step(repo, tmp_path)
    child = runner._start_step(parent, brief, table, table.steps[0])
    r = repo.add(Run(task_id=parent.id, brief_id=brief.id))
    for task in [parent, child]:
        repo.update_task(task.id, status='running')
        repo.update_run(repo.list(Run, task_id=task.id)[-1].id, status='running')
    scheduler = Scheduler(repo, tmp_path)
    await scheduler.close()
    restarted = Scheduler(repo, tmp_path)
    restarted.start()
    try:
        for task in [parent, child]:
            assert repo.list(Run, task_id=task.id)[-1].status == 'pending'
            assert repo.get(Task, task.id).status == 'open'
    finally:
        await restarted.close()


async def test_07b_s1_only_final_report(tmp_path):
    report = await external.run_cli([sys.executable, '-c', 'import sys; sys.stdin.read(); print(\'LAVENDER_REPORT {"status":"delivered"}\'); print("error"); sys.exit(3)'], '', lambda e: None, progress_s=10, sandbox=False)
    assert isinstance(report, FailedReport)


async def test_07b_s2_stdin_failure_reaps_process(monkeypatch):
    process = Mock(returncode=None, pid=123)
    process.stdin.drain = AsyncMock(side_effect=OSError('broken stdin'))
    process.wait = AsyncMock(return_value=1)
    process.stdout.read = AsyncMock(return_value=b"")
    process.stderr.read = AsyncMock(return_value=b"")
    monkeypatch.setattr(external.asyncio, 'create_subprocess_exec', AsyncMock(return_value=process))
    kill = AsyncMock()
    monkeypatch.setattr('lavender.tasks.runner.ScriptRunner._kill_tree', kill)
    with pytest.raises(OSError):
        await external.run_cli(['cli'], 'prompt', lambda e: None, progress_s=10, sandbox=False)
    kill.assert_awaited_once()


@pytest.mark.skipif(os.name != 'nt', reason='Windows cmd')
def test_07b_s3_batch_metacharacters(monkeypatch):
    monkeypatch.setattr(external.shutil, 'which', lambda x: r'C:\cli.cmd')
    for arg in ['safe&ver', '%PATH%', '!PATH!', 'a"&ver', 'a^b', 'a|b', 'a>b', 'a\nb']:
        with pytest.raises(ValueError, match='batch'):
            external.resolve(['cli', arg])


def test_07b_s4_migration_and_gate(repo, tmp_path):
    task = repo.add(Task(conversation_id='b', goal='g'))
    router = Router(repo, FakeModelClient([]), [], tmp_path)
    import inspect
    args = ({'task_id': task.id}, 'a') if len(inspect.signature(router._approval_task).parameters) == 2 else ({'task_id': task.id},)
    assert router._approval_task(*args) is None
    # Reproduce a database at published migration 6, including its bad backfill.
    db = sqlite3.connect(':memory:')
    for sql in MIGRATIONS[:6]:
        db.executescript(sql)
    db.execute('CREATE TABLE schema_version(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)')
    db.executemany('INSERT INTO schema_version VALUES (?, ?)', [(i, 'now') for i in range(1, 7)])
    columns = ','.join(task.model_dump())
    db.execute(f'INSERT INTO tasks ({columns}) VALUES ({",".join("?" for _ in task.model_dump())})', list(task.model_dump(mode='json').values()))
    approval = Approval(conversation_id='a', tool_name='send', action_tiers=['send'], task_id=task.id)
    values = repo._values(approval)
    db.execute(f'INSERT INTO approvals ({",".join(values)}) VALUES ({",".join("?" for _ in values)})', list(values.values()))
    db.commit()
    migrate(db)
    assert db.execute('SELECT task_id FROM approvals').fetchone()[0] is None
    db.close()


def test_07b_g1_conversation_approval_routes(tmp_path):
    app = create_app(tmp_path / 'api.db', FakeModelClient([]), [], tmp_path)
    with TestClient(app) as client:
        repo = Repository(tmp_path / 'api.db')
        for action, status in [('approve', 'approved'), ('reject', 'denied')]:
            approval = repo.add(Approval(conversation_id='a', tool_name='send', action_tiers=['send']))
            url = f'/conversations/a/approvals/{approval.id}/actions'
            assert client.post(url.replace('/a/', '/b/'), json={'action': action}).status_code == 409
            response = client.post(url, json={'action': action})
            assert response.status_code == 200
            assert repo.get(Approval, approval.id).status == status
            assert client.post(url, json={'action': action}).status_code == 409

@pytest.mark.skipif(os.name != 'nt', reason='Windows cmd')
async def test_batch_safe_arguments_are_literal(tmp_path):
    script = tmp_path / 'echo args.cmd'
    script.write_text(f'@echo off\r\n"{sys.executable}" -c "import sys; print(repr(sys.argv[1:]))" %*\r\n')
    argv = external.resolve([str(script), 'two words', 'plain'])
    report = await external.run_cli(argv, '', lambda e: None, progress_s=10, sandbox=False)
    assert not isinstance(report, FailedReport), report
    assert "['two words', 'plain']" in report.summary


def test_07b_g1_chat_renders_approval_card():
    import shutil
    import subprocess
    from pathlib import Path
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node unavailable')
    client = Path(__file__).resolve().parents[1] / 'client'
    script = r'''
const fs = require('fs'), ts = require('typescript'), Module = require('module');
const React = require('react'), {renderToStaticMarkup} = require('react-dom/server');
const mod = new Module(require('path').resolve('src/Chat.cjs'), module);
mod.filename = require('path').resolve('src/Chat.cjs');
mod.paths = module.paths;
mod.require = (name) => name === './api' ? {postMessage() {}, postConversationApproval() {}} : require(name);
mod._compile(ts.transpileModule(fs.readFileSync('src/Chat.tsx', 'utf8'), {compilerOptions:{jsx:ts.JsxEmit.ReactJSX, module:ts.ModuleKind.CommonJS}}).outputText, mod.filename);
const event = {id:1, conversation_id:'default', kind:'approvals.created', payload:{id:'approval', task_id:null, tool_name:'send', arguments:{to:'Alice'}, status:'pending'}};
const render = events => renderToStaticMarkup(React.createElement(mod.exports.default, {events,onOpenTask(){}}));
const html = render([event]);
if (!html.includes('Approve') || !html.includes('Reject') || !html.includes('Alice')) throw new Error(html);
const decided = render([event, {id:2, conversation_id:'default', kind:'approval.decided',payload:{id:'approval',status:'approved'}}]);
if (decided.includes('>Approve<') || !decided.includes('approved')) throw new Error(decided);
'''
    result = subprocess.run([node, '--single-threaded', '-e', script], cwd=client, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr

@pytest.mark.parametrize('delete', [False, True])
def test_07a_s2_merge_rejects_parent_junction(repo, tmp_path, delete):
    parent, brief, table, runner = setup_step(repo, tmp_path)
    (runner.task_dir(parent.id) / 'out').mkdir()
    (runner.task_dir(parent.id) / 'out/file').write_text('old')
    child = runner._start_step(parent, brief, table, table.steps[0])
    file = runner.task_dir(child.id) / 'out/file'
    file.unlink() if delete else file.write_text('new')
    import shutil
    shutil.rmtree(runner.task_dir(parent.id) / 'out')
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'file').write_text('outside')
    link = runner.task_dir(parent.id) / 'out'
    if os.name == 'nt':
        import subprocess
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)], check=True, capture_output=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match='link|reparse|boundary'):
        runner._merge(parent, child, table.steps[0])
    assert (outside / 'file').read_text() == 'outside'


def test_07a_s5_database_failure_is_atomic(repo, tmp_path, monkeypatch):
    parent, brief, table, runner = setup_step(repo, tmp_path)
    insert = repo._insert
    def fail_run(row):
        if isinstance(row, Run):
            raise OSError('injected database failure')
        insert(row)
    with monkeypatch.context() as patch:
        patch.setattr(repo, '_insert', fail_run)
        with pytest.raises(OSError):
            runner._start_step(parent, brief, table, table.steps[0])
    assert repo.list(Task, parent_task_id=parent.id) == []
    child = runner._start_step(parent, brief, table, table.steps[0])
    assert len(repo.list(Run, task_id=child.id)) == 1


async def test_07a_s6_legacy_shutdown_recovers_and_keeps_merges(repo, tmp_path):
    parent, brief, table, runner = setup_step(repo, tmp_path)
    child = runner._start_step(parent, brief, table, table.steps[0])
    repo.update_task(child.id, status='completed')
    repo.finish_run(repo.list(Run, task_id=child.id)[0].id, 'delivered')
    repo.append_event('a', 'step.merged', {'parent_task_id':parent.id, 'step_id':'s'})
    run = repo.add(Run(task_id=parent.id, brief_id=brief.id, status='cancelled'))
    repo.update_task(parent.id, status='running')
    scheduler = Scheduler(repo, tmp_path)
    scheduler.start()
    try:
        queued = repo.list(Run, task_id=parent.id)[-1]
        assert queued.status == 'pending' and queued.id != run.id
        runner._merge = Mock(side_effect=AssertionError('must reuse merged step'))
        runner._deliver = Mock(return_value=queued)
        await runner.run(queued)
        runner._deliver.assert_called_once()
    finally:
        await scheduler.close()


async def test_07b_s2_long_line_kills_descendants(tmp_path):
    if os.name == 'nt':
        import subprocess
        probe = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(0.5)'])
        result = subprocess.run(['taskkill', '/T', '/F', '/PID', str(probe.pid)], capture_output=True)
        probe.wait()
        if result.returncode and b'Access denied' in result.stderr:
            pytest.skip('Sandbox denies taskkill /T: cannot validate process-tree termination')
    marker = tmp_path / 'escaped.txt'
    descendant = f'import time,pathlib; time.sleep(1); pathlib.Path({str(marker)!r}).write_text("escaped")'
    source = f'import sys,subprocess,time; sys.stdin.read(); subprocess.Popen([sys.executable,"-c",{descendant!r}]); print("x"*70000,flush=True); time.sleep(20)'
    with pytest.raises(ValueError):
        await external.run_cli([sys.executable, '-c', source], '', lambda e: None, progress_s=10, sandbox=False)
    await asyncio.sleep(1.2)
    assert not marker.exists()
