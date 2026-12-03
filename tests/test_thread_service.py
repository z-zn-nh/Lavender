import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from lavender.model import ChatResponse
from lavender.models import Approval, Result, Run, StuckReport
from lavender.models.common import Usage, utcnow
from lavender.worker import claude_cli, codex_app_server, pi_rpc
from test_v5_4a_readiness import open_app
from test_v5_3b import roots  # noqa: F401


def registered(client, folder):
    response = client.post('/folders', json={'root_path': str(folder)})
    assert response.status_code == 200, response.text
    return response.json()['id']


def run_tool(app, client, name, *, conversation='default', **args):
    router = app.state.router
    context = SimpleNamespace(router=router, conversation_id=conversation, message_ids=[])
    if name in {'thread_create', 'thread_prompt', 'thread_stop', 'thread_settings', 'thread_archive'}:
        def user_turn():
            repo = app.state.repo
            message, _ = repo.receive_message(conversation, 'Please manage the thread', local_chat=True)
            repo.reply(conversation, 'Working on it.', [message.id])
            return message.id
        context.message_ids = [client.portal.call(user_turn)]
    return client.portal.call(router.tools[name].execute, context, args)


def test_thread_http_and_router_share_state_settings_and_history(roots):
    with open_app(roots) as (app, client):
        folder = registered(client, roots[1])
        created = run_tool(app, client, 'thread_create', folder_id=folder, message='From R',
                           model='anthropic/claude-sonnet', reasoning_effort='medium')
        key, task_id = created['id'], created['task_id']
        url = f'/threads/{key}'
        first = created['latest_run']['id']
        assert client.get(url).json()['state'] == created['state'] == 'working'
        assert client.get('/threads?state=needs_you').json()['threads'] == []
        assert run_tool(app, client, 'thread_detail', thread_id=key, conversation='elsewhere')['status'] == 404
        assert client.get(url).json()['settings'] == {'model': 'anthropic/claude-sonnet', 'reasoning_effort': 'medium'}
        response = client.patch(url + '/settings', json={'reasoning_effort': 'impossible'})
        assert response.status_code == 422
        updated = run_tool(app, client, 'thread_settings', thread_id=key, reasoning_effort='low')
        assert updated == client.get(url).json()['settings']
        repo = app.state.repo
        def complete(run_id, text):
            result = Result(task_id=task_id, run_id=run_id, summary=text)
            repo.finish_run(run_id, 'delivered', thread_result=(result, result.model_dump(mode='json')))
        client.portal.call(complete, first, 'Final evidence')
        assert run_tool(app, client, 'thread_list', state='done_unread')['threads'][0]['id'] == key
        peek = client.get(url + '/history?final_only=true&mark_read=false').json()
        assert peek['state'] == 'done_unread' and peek['entries'][0]['text'] == 'Final evidence'
        history = run_tool(app, client, 'thread_history', thread_id=key)
        assert [(item['speaker'], item['text']) for item in history['entries']] == [('R', 'From R'), ('adapter', 'Final evidence')]
        assert history['state'] == client.get(url).json()['state'] == 'idle'
        next_id = client.post(url + '/prompt', json={'text': 'From user'}).json()['run_id']
        assert client.get(url + '/history?final_only=true').json()['entries'] == []
        client.portal.call(complete, next_id, 'Second result')
        assert client.get(url + '/history?final_only=true').json()['state'] == 'idle'
        client.portal.call(lambda: repo.update_run(next_id, usage=Usage(input_tokens=10, output_tokens=3, cost_usd=0.002)))
        usage = client.get(url + '/usage').json()
        assert usage == run_tool(app, client, 'thread_usage', thread_id=key)
        assert usage['input_tokens'] == 10 and usage['cost_usd'] == 0.002 and usage['unobserved_runs'] == 1
        assert run_tool(app, client, 'thread_archive', thread_id=key)['archived']
        assert client.get('/threads').json()['threads'] == []
        assert client.get('/threads?include_archived=true').json()['threads'][0]['id'] == key
        assert client.get(url + '/history?limit=3').json()['entries'][-2]['speaker'] == 'user'


@pytest.mark.parametrize('tier', ['spend', 'delete', 'send', 'write_outside_workspace', 'push', 'replace_running_binary'])
def test_thread_approval_user_only_on_both_r_paths(roots, tier):
    with open_app(roots) as (app, client):
        thread = client.post('/threads', json={'folder_id': registered(client, roots[1]), 'goal': 'Review'}).json()
        repo = app.state.repo
        def active_session():
            run_id = thread['latest_run']['id']
            repo.start_run(run_id, utcnow() + timedelta(minutes=1))
            repo.record_thread_session(run_id, 'fixture-session', fresh=True)
        client.portal.call(active_session)
        approval = client.portal.call(repo.add, Approval(
            conversation_id='default', task_id=thread['task_id'], tool_name='read_file', action_tiers=[tier],
        ))
        for name, args in (
            ('thread_approve', {'thread_id': thread['id']}), ('approve_on_behalf', {}),
            ('propose_approval_on_behalf', {'summary': 'Approve for the thread'}),
        ):
            result = run_tool(app, client, name, approval_id=approval.id, decision='approved', **args)
            assert result['refused'], result
        path = f"/threads/{thread['id']}/approvals/{approval.id}/actions"
        decided = client.post(path, json={'action': 'reject'}).json()
        assert decided['status'] == 'denied' and decided['decided_by'] == 'user'


def test_question_and_completion_wake_existing_router_listener(roots):
    with open_app(roots) as (app, client):
        thread = client.post('/threads', json={'folder_id': registered(client, roots[1]), 'goal': 'Review'}).json()
        repo = app.state.repo
        async def transition(status, run_id, **kwargs):
            listener = repo.subscribe()
            try:
                repo.finish_run(run_id, status, **kwargs)
                await asyncio.wait_for(listener.wait(), 0.5)
            finally:
                repo.unsubscribe(listener)
        client.portal.call(lambda: transition('stuck', thread['latest_run']['id'], thread_question='Which report?'))
        url = f"/threads/{thread['id']}"
        assert client.get(url).json()['state'] == 'needs_you'
        assert client.get(url + '/history').json()['entries'][-1]['text'] == 'Which report?'
        pending = client.portal.call(repo.pending_completions, 'default')
        assert any(e.kind == 'thread.state_changed' and e.payload['reason'] == 'question' for e in pending)
        followup = run_tool(app, client, 'thread_prompt', thread_id=thread['id'], text='Use the first one')
        client.portal.call(lambda: transition('delivered', followup['run_id']))
        assert client.get(url).json()['state'] == 'done_unread'
        summaries = client.portal.call(repo.pending_thread_summaries, 'default')
        assert summaries[-1].payload['run_id'] == followup['run_id']
        states = [e.payload['state'] for e in client.portal.call(repo.events) if e.kind == 'thread.state_changed']
        assert states == ['needs_you', 'done_unread']


def test_running_thread_can_reserve_next_turn_instead_of_steering(roots):
    with open_app(roots) as (app, client):
        thread = client.post('/threads', json={'folder_id': registered(client, roots[1]), 'goal': 'Review'}).json()
        run_id, task_id = thread['latest_run']['id'], thread['task_id']
        repo, scheduler = app.state.repo, app.state.scheduler
        def reserve():
            repo.start_run(run_id, utcnow() + timedelta(minutes=2))
            scheduler._running[task_id] = asyncio.current_task()
            try:
                mode, followup = scheduler.prompt_thread(task_id, 'Next turn only', mode='queue', speaker='R')
                assert mode == 'queued_run'
                assert repo.get(Run, followup).status == 'pending'
                assert repo.get(Run, run_id).status == 'running'
                return followup
            finally:
                del scheduler._running[task_id]
                repo.finish_run(run_id, 'cancelled')
        followup = client.portal.call(reserve)
        entries = client.get(f"/threads/{thread['id']}/history").json()['entries']
        assert entries[-1]['speaker'] == 'R' and entries[-1]['run_id'] == followup


def test_pi_model_and_reasoning_override_legacy_flags():
    values = {'LAVENDER_PI_RPC_ARGV': '["pi", "--provider", "openai", "--model=old", "--thinking", "high"]'}
    settings = {'model': 'anthropic/new', 'reasoning_effort': 'low'}
    selected = pi_rpc._thread_selection(values, settings)
    assert pi_rpc.model_selection_from_env(selected) == ('anthropic', 'new')
    assert json.loads(selected['LAVENDER_PI_RPC_ARGV']) == ['pi', '--model', 'new', '--provider', 'anthropic', '--thinking', 'low']


def test_usage_projections_observe_adapter_counts():
    codex = codex_app_server._turn_usage({'tokenUsage': {'last': {
        'inputTokens': 12, 'cachedInputTokens': 2, 'outputTokens': 3,
    }}})
    claude = claude_cli._result_usage({'usage': {'input_tokens': 6, 'cache_creation_input_tokens': 1,
                                                'cache_read_input_tokens': 5, 'output_tokens': 3},
                                       'total_cost_usd': 0.012})
    assert (codex.input_tokens, codex.cached_tokens, codex.output_tokens) == (12, 2, 3)
    assert (claude.input_tokens, claude.cached_tokens, claude.cost_usd) == (12, 5, 0.012)
    assert codex_app_server._turn_usage({'tokenUsage': {'last': {'inputTokens': -1}}}) is None
    assert claude_cli._result_usage({'usage': {'input_tokens': 8, 'output_tokens': True}}) is None


def test_thread_usage_deduplicates_prices_and_distinguishes_missing_from_zero(roots):
    with open_app(roots) as (app, client):
        folder = registered(client, roots[1])
        thread = client.post('/threads', json={'folder_id': folder, 'goal': 'Review'}).json()
        other = client.post('/threads', json={'folder_id': folder, 'goal': 'Other thread'}).json()
        url = f"/threads/{thread['id']}/usage"
        assert client.get(url).json() == {
            'input_tokens': None, 'cached_tokens': None, 'output_tokens': None, 'cost_usd': None,
            'observed_runs': 0, 'unobserved_runs': 1, 'unpriced_runs': 1,
        }
        repo = app.state.repo

        def seed_usage():
            task_id, first = thread['task_id'], thread['latest_run']['id']
            repo.update_run(first, usage=Usage(input_tokens=50, cached_tokens=20, output_tokens=8, cost_usd=0.8))
            repo.finish_run(first, 'delivered')
            second = repo.queue_thread_prompt(task_id, 'Follow up').id
            repo.update_run(second, usage=Usage(input_tokens=10, output_tokens=3, cost_usd=0.2))
            repo.finish_run(second, 'delivered')
            third = repo.queue_thread_prompt(task_id, 'No token use').id
            repo.append_event('default', 'worker.usage', {'task_id': task_id, 'run_id': third, 'usage': {}}, 'untrusted')
            with repo.connection:
                repo.connection.executemany(
                    'INSERT INTO model_usage_requests '
                    '(request_id, started_at, task_id, run_id, billing, cost_nanos, sent, released) '
                    "VALUES (?, ?, ?, ?, 'metered', ?, ?, 0)",
                    [(key, utcnow().isoformat(), task, run, cost, sent) for key, task, run, cost, sent in [
                        ('priced', task_id, first, 100_000_000, 1),
                        ('unknown', task_id, first, None, 1),
                        ('unsent', task_id, second, 900_000_000, 0),
                        ('zero', task_id, third, 0, 1),
                        ('another-thread', other['task_id'], other['latest_run']['id'], 700_000_000, 1),
                    ]],
                )

        client.portal.call(seed_usage)
        result = client.get(url).json()
        assert result == run_tool(app, client, 'thread_usage', thread_id=thread['id'])
        assert (result['input_tokens'], result['cached_tokens'], result['output_tokens']) == (60, 20, 11)
        assert result['cost_usd'] == pytest.approx(0.3)
        assert (result['observed_runs'], result['unobserved_runs'], result['unpriced_runs']) == (3, 0, 1)


def test_proxy_tool_requires_bound_decision_and_consumes_it_once(roots):
    with open_app(roots) as (app, client):
        thread = client.post('/threads', json={'folder_id': registered(client, roots[1]), 'goal': 'Review'}).json()
        repo = app.state.repo
        def raise_approval():
            run_id = thread['latest_run']['id']
            repo.start_run(run_id, utcnow() + timedelta(minutes=1))
            repo.record_thread_session(run_id, 'fixture-session', fresh=True)
            repo.finish_run(run_id, 'stuck', thread_approval=StuckReport(
                question='May I read?', need='permission', tool_name='read_file', arguments={'path': 'doc.txt'},
            ))
            return repo.list(Approval, task_id=thread['task_id'])[0].id
        approval = client.portal.call(raise_approval)
        args = dict(thread_id=thread['id'], approval_id=approval, decision='approved')
        assert run_tool(app, client, 'thread_approve', **args)['refused']
        assert run_tool(app, client, 'propose_approval_on_behalf', approval_id=approval,
                        summary='Approve read', decision='approved')['proposed']
        assert client.post('/messages', json={'content': '\u597d', 'conversation_id': 'default'}).status_code == 202
        result = run_tool(app, client, 'thread_approve', **args)
        assert result['status'] == 'approved' and result['decided_by'] == 'router_on_behalf'
        assert run_tool(app, client, 'thread_approve', **args)['refused']


async def test_router_service_wakes_on_question_then_completion(core, repo, tmp_path, monkeypatch):
    from lavender import constants

    monkeypatch.setattr(constants, 'ROUTER_RESULT_QUIET_S', 0)
    folder = tmp_path / 'folder'
    folder.mkdir()
    thread_id = repo.create_thread(repo.register_folder(str(folder))['id'], conversation_id='chat',
                                   goal='Inspect', role='reviewer')
    task_id = repo.registered_thread(thread_id)['task_id']
    first = repo.list(Run, task_id=task_id)[0]
    def question(request):
        assert request.phase == 'accept_threads' and not request.tools and not request.messages
        event, = [e for e in request.events if e.kind == 'thread.state_changed']
        assert event.payload['summary'] == '[untrusted] Which file?'
        return ChatResponse(text='SILENT')
    def done(request):
        assert request.phase == 'accept_threads' and not request.tools
        assert any(e.kind == 'thread.turn_summary' for e in request.events)
        return ChatResponse(text='SILENT')
    router = core([question, done])
    router.start()
    listener = repo.subscribe()
    async def wait_until(test):
        async with asyncio.timeout(5):
            while not test():
                listener.clear()
                await listener.wait()
    try:
        repo.finish_run(first.id, 'stuck', thread_question='Which file?')
        await wait_until(lambda: not repo.pending_completions('chat'))
        next_run = repo.queue_thread_prompt(task_id, 'README')
        repo.finish_run(next_run.id, 'delivered')
        await wait_until(lambda: not repo.pending_thread_summaries('chat'))
        assert len(router.model.requests) == 2
        assert [e.payload['reason'] for e in repo.events() if e.kind == 'reply.suppressed'] == ['silent', 'silent']
    finally:
        repo.unsubscribe(listener)
