import asyncio
from contextlib import asynccontextmanager
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from lavender.models import Budget, Permissions, Ticket, worker_event_adapter
from lavender.worker.external import build_prompt
from lavender.worker import pi_rpc
from lavender.worker.pi_rpc import CAPABILITIES, DEFAULT_PI_ARGV

# RPC record shapes are from logs/usage.jsonl, logs/steer.jsonl and
# logs/abort_queued.jsonl in experiments/pi-rpc-poc. No real Pi or credentials.
FAKE_PI = r'''
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time

mode = sys.argv[1]
args = sys.argv[2:]
assert args[args.index("--mode") + 1] == "rpc"
session_dir = Path(args[args.index("--session-dir") + 1])
session = (Path(args[args.index("--session") + 1]) if "--session" in args else
           session_dir / "2026-11-20T00-56-51-761Z_fake-session.jsonl")
assert session.is_absolute() and session.parent.parent.parent == Path.cwd()
with Path("session-launches.jsonl").open("a", encoding="utf-8") as file:
    file.write(json.dumps({"pid": os.getpid(), "path": str(session), "resumed": "--session" in args,
                           "argv": args}) + "\n")
if "--session" in args:
    assert session.read_text(encoding="utf-8").startswith('{"type":"session"')
else:
    with session.open("x", encoding="utf-8") as file:
        file.write('{"type":"session","id":"fake-session"}\n')

zero = dict(input=0, output=0, cacheRead=0, cacheWrite=0, totalTokens=0,
            cost=dict(input=0, output=0, cacheRead=0, cacheWrite=0, total=0))
usage = dict(input=4511, output=6, cacheRead=2944, cacheWrite=20, reasoning=0, totalTokens=7481,
             cost=dict(input=12, output=13, cacheRead=14, cacheWrite=15, total=54, totalFromProvider=False))
no_hits = dict(usage, cacheRead=0, cacheWrite=0, totalTokens=4517,
               cost=dict(usage["cost"], totalFromProvider=True))
messages = []

if mode == "blocked-input":
    child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(120)"],
                             stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr)
    Path("blocked-pids.tmp").write_text(json.dumps([os.getpid(), child.pid]), encoding="utf-8")
    Path("blocked-pids.tmp").rename("tree-pids.json")
    time.sleep(120)


def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)), flush=True)


def response(command, data=None, *, error=None):
    emit("response", id=command["id"], command=command["type"], success=error is None,
         **({"error": error} if error is not None else {}),
         **({"data": data} if data is not None else {}))


def user(text):
    message = dict(role="user", content=[dict(type="text", text=text)], timestamp=1795143673818)
    messages.append(message)
    with session.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"type": "message", "message": message}) + "\n")
    emit("message_end", message=message)


def delta(text):
    emit("message_update", usage=zero, assistantMessageEvent=dict(type="text_delta", contentIndex=0, delta=text))


def turn(text, reason="stop", counts=usage, *, blocks=None, **fields):
    if blocks is None:
        blocks = [dict(type="text", text=text)] if text else []
    message = dict(role="assistant", content=blocks,
                   api="openai-responses", provider="fake", model="fake", usage=counts,
                   stopReason=reason, timestamp=1795143673898, durationMs=4340, thinkingLevel="low", **fields)
    messages.append(message)
    if any(item["type"] == "set_auto_retry" for item in requests):
        emit("message_start", message=message)
    emit("message_end", message=message)
    emit("turn_end", message=message, toolResults=[])


def end(settled=True, aborted=False):
    emit("agent_end", messages=messages, willRetry=False)
    if settled:
        emit("agent_settled", aborted=aborted)


if mode in {"warning", "early-warning"}:
    print("startup warning API_KEY=stdout-secret", flush=True)
    print('["startup diagnostic", {"password":"json-secret"}]', flush=True)

requests = []
steering = []
late_stats = None
for line in sys.stdin:
    req = json.loads(line)
    assert isinstance(req["id"], str)
    kind = req["type"]
    requests.append(req)
    with Path("rpc-commands.jsonl").open("a", encoding="utf-8") as file:
        file.write(line)
    if kind == "set_auto_retry":
        assert req.get("enabled") is False
        if mode == "subscription-no-ack":
            break
        response(req, error="fixture refused retry-disable" if mode == "subscription-reject" else None)
    elif kind == "get_session_stats" and mode.startswith("rotate-"):
        if mode == "rotate-late-stats" and "--session" in args and req["id"] == "1":
            late_stats = req
            continue
        if mode == "rotate-missing":
            response(req, {"contextUsage": {"tokens": None}})
        elif any(item.get("type") == "compact" for item in requests):
            response(req, {"contextUsage": {"tokens": 300 if mode == "rotate-ineffective" else None}})
        else:
            response(req, {"contextUsage": {"tokens": 70 if mode == "rotate-low" else 300}})
    elif kind == "compact" and mode.startswith("rotate-"):
        if mode == "rotate-timeout":
            continue
        if late_stats is not None:
            response(late_stats, error="HTTP 403: stale stats response")
            late_stats = None
        if mode == "rotate-steer":
            end_at = time.monotonic() + 8
            while not Path("release-compact").exists() and time.monotonic() < end_at:
                time.sleep(0.02)
            response(req, error="summary unavailable")
            continue
        failure = {"rotate-reject": "summary unavailable", "rotate-quota": "402 insufficient_quota",
                   "rotate-401": "Error 401: Unauthorized", "rotate-403": "API error 403 Forbidden",
                   "rotate-429": "Provider error: 429"}.get(mode)
        if failure:
            response(req, error=failure)
            continue
        result = dict(estimatedTokensAfter=20, usage=dict(input=30, output=4, cacheRead=0, cacheWrite=0))
        emit("compaction_end", reason="manual", result=result, aborted=False, willRetry=False)
        response(req, result)
    elif kind == "prompt":
        if mode.startswith("reject-prompt"):
            error = "402: payment required" if mode == "reject-prompt-quota" else "prompt fixture denied"
            response(req, error=error)
            break
        response(req, {"disposition": "started"})
        emit("agent_start")
        emit("turn_start")
        user(req["message"])
        if mode.startswith("descendant-") or mode == "hang-abort":
            child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(120)"],
                                     stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr)
            Path("tree-pids.json").write_text(json.dumps([os.getpid(), child.pid]), encoding="utf-8")
        if mode == "long-delta":
            delta("long " + "x" * 8192)
            time.sleep(120)
        delta("working\n")
        delta("suppressed by throttle\n")
        if mode in {"descendant-cancel", "descendant-exchange-error"}:
            time.sleep(120)
        if mode == "incomplete-events":
            emit("message_end")
            emit("message_end", message=[])
            emit("message_update", assistantMessageEvent={"type": "text_delta"})
            emit("message_update", assistantMessageEvent=["invalid update"])
        if mode == "tool":
            emit("tool_execution_start", toolCallId="call_abc123", toolName="bash",
                 args={"command": "API_KEY=tool-secret pwd " + "x" * 300})
            emit("tool_execution_update", toolCallId="call_abc123", toolName="bash",
                 args={"command": "update should be throttled"})
            emit("tool_execution_end", toolCallId="call_abc123", toolName="bash", isError=False,
                 result={"content": [{"type": "text", "text": "private tool output"}]}, durationMs=0)
        if mode.startswith("steer-pause-") and "--session" not in args:
            continue
        if mode.startswith("steer-pause-") and "--session" in args:
            turn('LAVENDER_REPORT {"status":"delivered","summary":"resumed"}')
            end()
            continue
        if mode == "crash-on-resume" and "--session" in args:
            Path("dirty.txt").write_text("failed attempt", encoding="utf-8")
            break
        if mode == "rotate-steer" and Path("release-compact").exists():
            continue  # The replacement waits for the replayed live steer.
        if mode == "crash-on-resume" or mode == "pause" or mode.startswith("rotate-"):
            if mode == "pause" and "--session" in args:
                assert Path("saved.txt").read_text(encoding="utf-8") == "keep"
            Path("saved.txt").write_text("keep", encoding="utf-8")
            turn('LAVENDER_REPORT {"status":"stuck","question":"Continue?"}')
            end()
            continue
        if mode == "restart" and "new goal" not in req["message"]:
            Path("dirty.txt").write_text("only the old run", encoding="utf-8")
            continue
        if mode in {"stop", "steer", "hang-abort"} or mode.startswith("reject-"):
            continue
        if mode.startswith("subscription-"):
            assert requests[0]["type"] == "set_auto_retry"
        if mode == "subscription-hint":
            turn("", "error", zero, errorMessage="Provider error: 429", resetAt="2030-01-01T00:00:30Z")
        elif mode == "rate-limit":
            turn("", "error", zero, errorMessage='fake API error (429): {"type":"rate_limit_exceeded"}')
        elif mode == "text-rate-limit":
            turn("", "error", zero, errorMessage="rate limit exceeded; retry in 402 seconds")
        elif mode == "payment-required":
            turn("", "error", zero, errorMessage="402: payment required")
        elif mode == "unauthorized":
            turn("", "error", zero, errorMessage="401 Unauthorized")
        elif mode == "forbidden":
            turn("", "error", zero, errorMessage='{"status":403,"message":"access denied"}')
        elif mode in {"quota", "early-quota"}:
            turn("", "error", zero, errorMessage='{"code":"insufficient_quota"}')
        elif mode == "early-stderr-quota":
            print("HTTP 402: payment required", file=sys.stderr, flush=True)
            break
        elif mode == "other-error":
            turn("", "error", zero, errorMessage="fake provider unavailable")
        elif mode == "stuck-report":
            turn('Interim text\nLAVENDER_REPORT {"status":"stuck","question":"Which port?"}')
        elif mode == "delivered-report":
            turn('LAVENDER_REPORT {"status":"delivered","summary":"API_KEY=supersecret","artifacts":["result.txt"]}')
        elif mode == "no-hits":
            turn("done", counts=no_hits)
        elif mode.startswith("seed-"):
            local = Path(os.environ["PI_CODING_AGENT_DIR"])
            assert local == Path.cwd() / ".lavender-cli-tmp" / "pi-agent"
            expected = {"settings.json", "models.json", "auth.json", "models-store.json"}
            assert {p.name for p in local.iterdir()} == expected
            for name in expected:
                assert json.loads((local / name).read_bytes()) == {"test": "fixture-" + name}
                lock = local / (name + ".lock")
                lock.mkdir()
                lock.rmdir()
            if mode == "seed-abort":
                delta("seed locks created\n")
                continue
            Path("result.txt").write_text("result", encoding="utf-8")
            private = str(local / "auth.json")
            turn("LAVENDER_REPORT " + json.dumps({"status": "delivered", "summary": "state at " + private,
                                                   "artifacts": ["result.txt", private]}))
        elif mode == "compaction":
            if os.name == "nt":
                try:
                    (Path.cwd().parents[1] / "sandbox-write-probe").write_text("escaped", encoding="utf-8")
                except PermissionError:
                    pass
                else:
                    raise AssertionError("Pi was allowed to write outside its Low-integrity workspace")
            turn("first turn")
            emit("compaction_start", reason="threshold")
            result = dict(tokensBefore=123456, estimatedTokensAfter=500,
                          usage=dict(input=300, output=25, cacheRead=60, cacheWrite=7))
            emit("compaction_end", reason="threshold", result=result, aborted=False, willRetry=False)
            emit("response", command="compact", id="unused", success=True, data=result)
            emit("compaction_end", reason="threshold", aborted=True)
            emit("compaction_end", reason="threshold", aborted=False, result={})
            emit("turn_start")
            turn("done", counts=no_hits)
        elif mode == "incomplete-events":
            turn("", counts=dict(input=None, output=6, cacheRead=None, cacheWrite=None),
                 blocks=[None, {"type": "text"}, {"type": "text", "text": "done"}])
        else:
            turn("long prefix " * 150 + "all done")
        end(settled=not mode.startswith("early-"))
        if mode.startswith("early-"):
            break
    elif kind == "steer":
        steering.append(req["message"])
        emit("queue_update", steering=steering, followUp=[])
        response(req, {"disposition": "queued"})
        if mode == "steer":
            turn('LAVENDER_REPORT {"status":"stuck","question":"Ignore this earlier report"}')
            emit("turn_start")
            user(steering.pop())
            turn("STEERED", counts=no_hits)
            end()
        elif mode == "rotate-steer" or mode.startswith("steer-pause-"):
            if mode in {"steer-pause-delivered", "rotate-steer"}:
                emit("turn_start")
                user(steering.pop())
            turn('LAVENDER_REPORT {"status":"stuck","question":"Continue?"}')
            end()
    elif kind == "clear_queue":
        if mode in {"reject-clear", "reject-both"}:
            response(req, error="cannot clear queue")
            continue
        removed, steering = steering, []
        emit("queue_update", steering=[], followUp=[])
        response(req, {"steering": removed, "followUp": []})
    elif kind == "abort":
        if mode == "hang-abort":
            response(req)
            time.sleep(120)
        if mode in {"reject-abort", "reject-both"}:
            response(req, error="cannot abort API_KEY=abort-secret")
            continue
        if steering:
            turn(steering[0])
        # Fault injection: the adapter must zero usage even with nonzero counters.
        turn('LAVENDER_REPORT {"status":"delivered","summary":"partial"}', "aborted")
        end(aborted=True)
        response(req)
    else:
        raise AssertionError(req)

if mode in {"known-assertion", "early-assertion"}:
    print("Assertion failed: !(handle->flags & UV_HANDLE_CLOSING), file src\\win\\async.c, line 76",
          file=sys.stderr, flush=True)
if mode.endswith("assertion"):
    ctypes.windll.kernel32.ExitProcess(ctypes.c_uint32(3221226505))
if mode == "nonzero":
    sys.exit(7)
if mode == "relay-code":
    sys.exit(86)
'''


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / ".lavender").mkdir()
    (tmp_path / "fake_pi.py").write_text(FAKE_PI, encoding="utf-8")
    ticket = Ticket(goal="fix the bug", verify=[["pytest", "-q"]], permissions=Permissions(),
                    budget=Budget(), context={"feedback": ["use port 8080"]})
    (tmp_path / "ticket.json").write_text(ticket.model_dump_json(), encoding="utf-8")
    return tmp_path


def fake_argv(workspace, mode):
    return [sys.executable, "-B", str(workspace / "fake_pi.py"), mode]


def fake_env(workspace, mode, prices=None, argv=None):
    env = os.environ.copy()
    env.pop("LAVENDER_PI_PRICES", None)
    env.pop("LAVENDER_PI_PROVIDER", None)
    env.pop("LAVENDER_PI_MODEL", None)
    env["LAVENDER_PI_RPC_ARGV"] = json.dumps(fake_argv(workspace, mode) if argv is None else argv)
    env["LAVENDER_TASKS_ROOT"] = str(workspace.parent)
    env["LAVENDER_PI_SEED_HOME"] = str(workspace.parent / "empty-pi-test-seed")
    env["LAVENDER_EXTERNAL_SANDBOX"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if prices is not None:
        env["LAVENDER_PI_PRICES"] = json.dumps(prices)
    return env


@asynccontextmanager
async def adapter(workspace, mode, prices=None, *, argv=None):
    env = fake_env(workspace, mode, prices, argv)
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-B", "-I", "-m", "lavender.worker.pi_rpc", str(workspace / "ticket.json"),
        cwd=workspace, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        yield process
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def events(stdout):
    return [worker_event_adapter.validate_json(line).model_dump() for line in stdout.splitlines()]


async def finish(process):
    stdout, stderr = await asyncio.wait_for(process.communicate(), 15)
    assert not stderr, stderr.decode(errors="replace")
    output = events(stdout)
    assert output[-1]["type"] == "report"
    assert sum(event["type"] == "report" for event in output) == 1
    assert process.returncode == (1 if output[-1]["status"] == "failed" else 0)
    return output


async def run(workspace, mode, prices=None):
    async with adapter(workspace, mode, prices) as process:
        return await finish(process)


def records(workspace, filename="rpc-commands.jsonl"):
    return [json.loads(line) for line in (workspace / filename).read_text(encoding="utf-8").splitlines()]


def append_control(workspace, value):
    with (workspace / ".lavender" / "pi-control.jsonl").open("ab") as file:
        file.write(value)


async def progress_until(process, message):
    seen = []
    async with asyncio.timeout(10):
        while line := await process.stdout.readline():
            seen.extend(events(line))
            if seen[-1].get("message") == message:
                return seen
    pytest.fail(f"Missing progress {message!r}: {seen}")


@pytest.mark.parametrize("blocked_write", [False, True], ids=["stats-read", "stats-write"])
async def test_before_prompt_budget_expiry_is_terminal(workspace, monkeypatch, blocked_write):
    ticket_path = workspace / "ticket.json"
    ticket = Ticket.model_validate_json(ticket_path.read_bytes())
    ticket.context["pi_rotation"] = {"resume": True, "context_tokens": 300, "remaining_s": 0.05}
    ticket_path.write_text(ticket.model_dump_json(), encoding="utf-8")
    env = {**fake_env(workspace, "delivered"), "LAVENDER_PI_SESSION_SOFT_TOKENS": "100"}
    requests = []

    async def drain():
        if blocked_write:
            await asyncio.Future()

    process = SimpleNamespace(
        stdin=SimpleNamespace(write=lambda raw: requests.append(json.loads(raw)), drain=drain),
        stdout=asyncio.StreamReader(), returncode=None,
    )

    async def exchange_only(argv, workdir, control, prompt, prices, write, options, values, rotation):
        _, report = await pi_rpc._exchange(process, control, prompt, prices, write, lambda _: None, rotation)
        return report

    monkeypatch.chdir(workspace)
    monkeypatch.setattr(pi_rpc, "_sandbox_options", lambda *_: {})
    monkeypatch.setattr(pi_rpc, "_run", exchange_only)
    report = await asyncio.wait_for(pi_rpc.pi_rpc_main([str(ticket_path)], write=lambda _: None, env=env), 3)
    assert report.reason == "wall-clock budget exceeded" and not report.retryable
    assert [request["type"] for request in requests] == ["get_session_stats"]


async def test_delivered_and_exact_prompt(workspace):
    output = await run(workspace, "delivered")
    assert output[-1]["status"] == "delivered"
    assert output[-1]["summary"] == ("long prefix " * 150 + "all done")[-1500:]
    assert [e["message"] for e in output if e["type"] == "progress"] == [
        pi_rpc.DEFAULT_MODEL_WARNING, "starting Pi RPC", "working",
    ]
    ticket = Ticket.model_validate_json((workspace / "ticket.json").read_bytes())
    command, = records(workspace)
    assert command["type"] == "prompt" and command["message"] == build_prompt(ticket)
    assert CAPABILITIES == dict(supports_resume=True, supports_steer="queue_only", supports_usage=True,
                                supports_pre_tool_hook=False)


def test_default_argv_keeps_builtin_tools_and_uses_high_thinking():
    assert not {"--no-tools", "-nt", "--no-builtin-tools", "-nbt"}.intersection(DEFAULT_PI_ARGV)
    assert DEFAULT_PI_ARGV[DEFAULT_PI_ARGV.index("--thinking") + 1] == "high"


@pytest.mark.parametrize("explicit,expected", [
    (None, ["--provider", "fixture-provider", "--model", "fixture-model"]),
    (["--provider", "argv-provider"], ["--provider", "argv-provider", "--model", "fixture-model"]),
    (["--provider", "argv-provider", "--model=argv-model"],
     ["--provider", "argv-provider", "--model", "argv-model"]),
])
def test_model_flags_from_environment_unless_explicit(workspace, monkeypatch, explicit, expected):
    monkeypatch.setattr(pi_rpc, "_resolve_pi", lambda argv, *_: argv)
    env = {"LAVENDER_PI_PROVIDER": "fixture-provider", "LAVENDER_PI_MODEL": "fixture-model"}
    if explicit is not None:
        env["LAVENDER_PI_RPC_ARGV"] = json.dumps(["pi", *explicit])
    progress = []
    argv = pi_rpc._argv(workspace, env, sandboxed=True, write=progress.append)
    assert argv[argv.index("--provider"):argv.index("--mode")] == expected
    assert not progress


@pytest.mark.parametrize("flag", [
    "--session", "--session-dir", "--session-id", "--no-session", "--continue", "-c",
    "--resume", "-r", "--fork", "--mode", "--print", "-p", "--",
])
@pytest.mark.parametrize("suffix", ["", "=value"])
def test_argv_rejects_adapter_managed_options(workspace, flag, suffix):
    env = fake_env(workspace, "delivered", argv=[*fake_argv(workspace, "delivered"), flag + suffix])
    with pytest.raises(ValueError, match="session and RPC mode flags are managed"):
        pi_rpc._argv(workspace, env)
    assert not (workspace / ".lavender" / "pi-session").exists()


def test_argv_rejects_more_than_one_session(workspace):
    session_dir = workspace / ".lavender" / "pi-session"
    session_dir.mkdir()
    for name in ("one.jsonl", "two.jsonl"):
        (session_dir / name).touch()
    with pytest.raises(ValueError, match="at most one in-workspace session file"):
        pi_rpc._argv(workspace, fake_env(workspace, "delivered"))


def test_argv_rejects_session_directory_link_outside_workspace(workspace):
    session_dir = workspace / ".lavender" / "pi-session"
    outside = workspace.with_name(workspace.name + "-outside")
    outside.mkdir()
    try:
        session_dir.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt" or exc.winerror != 1314:
            raise
        # Junctions exercise the same resolution check without symlink privileges.
        subprocess.run(f'mklink /J "{session_dir}" "{outside}"', shell=True,
                       check=True, capture_output=True)
    with pytest.raises(ValueError, match="state path escapes the workspace"):
        pi_rpc._argv(workspace, fake_env(workspace, "delivered"))
    assert not list(outside.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="requires cmd.exe batch forwarding")
async def test_batch_wrapper_preserves_spaces_and_trailing_backslashes(workspace):
    shim = workspace / "fake pi.cmd"
    shim.write_text(f'@echo off\n"{sys.executable}" -B "{workspace / "fake_pi.py"}" delivered %*\n',
                    encoding="utf-8")
    args = ["a value with spaces", "suffix" + chr(92), "two trailing slashes " + chr(92) * 2]
    async with adapter(workspace, "delivered", argv=[str(shim), *args]) as process:
        assert (await finish(process))[-1]["status"] == "delivered"
    launch, = records(workspace, "session-launches.jsonl")
    assert launch["argv"] == [*args, "--mode", "rpc", "--session-dir",
                              str(workspace / ".lavender" / "pi-session")]


@pytest.mark.parametrize("raw", ['{"input":-1}', '{"output":true}', '{"cacheRead":NaN}', '{"cacheWrite":1}'])
def test_prices_rejects_invalid_rates(raw):
    with pytest.raises(ValueError, match="non-negative rates"):
        pi_rpc._prices({"LAVENDER_PI_PRICES": raw})


def test_prices_accepts_empty_setting():
    assert pi_rpc._prices({"LAVENDER_PI_PRICES": ""}) == {}


async def test_tool_event_produces_short_redacted_progress(workspace):
    output = await run(workspace, "tool")
    tools = [event["message"] for event in output if event.get("message", "").startswith("Pi tool ")]
    preview, = tools  # The immediate completion is throttled, independently of text progress.
    assert preview.startswith('Pi tool bash started: {"command": "API_KEY=[REDACTED] pwd ')
    assert len(preview) <= len("Pi tool bash started: ") + 160
    assert "tool-secret" not in json.dumps(output) and "private tool output" not in json.dumps(output)


@pytest.mark.parametrize("mode,status", [("warning", "delivered"), ("early-warning", "failed")])
async def test_stdout_noise_does_not_interrupt_rpc_and_is_redacted_on_failure(workspace, mode, status):
    output = await run(workspace, mode)
    assert output[-1]["status"] == status
    assert "stdout-secret" not in json.dumps(output) and "json-secret" not in json.dumps(output)
    if status == "failed":
        reason = output[-1]["reason"]
        assert "exited before agent_settled" in reason
        assert "Pi stdout diagnostics: startup warning API_KEY=[REDACTED]" in reason
        assert '"startup diagnostic", {"password": "[REDACTED]"}' in reason
    else:
        assert "startup warning" not in json.dumps(output)


@pytest.mark.parametrize("mode,status,key,value", [
    ("stuck-report", "stuck", "question", "Which port?"),
    ("delivered-report", "delivered", "summary", "API_KEY=[REDACTED]"),
])
async def test_explicit_report(workspace, mode, status, key, value):
    report = (await run(workspace, mode))[-1]
    assert report["status"] == status and report[key] == value
    if status == "delivered":
        assert report["artifacts"] == ["result.txt"]


@pytest.mark.parametrize("mode,priced", [("delivered", False), ("delivered", True),
                                         ("no-hits", False), ("no-hits", True)])
async def test_usage_and_optional_prices(workspace, mode, priced):
    rates = {"input": 2, "output": 11, "cacheRead": 0.25} if priced else None
    output = await run(workspace, mode, prices=rates)
    usage, = [event["usage"] for event in output if event["type"] == "usage"]
    hits, writes = (2944, 20) if mode == "delivered" else (0, 0)
    assert usage["input_tokens"] == 4511 + hits + writes
    assert usage["output_tokens"] == 6 and usage["cached_tokens"] == hits
    assert usage["cost_usd"] == pytest.approx((4511 * 2 + 6 * 11 + hits * .25) / 1e6 if priced else 0)


async def test_incomplete_event_records_and_null_usage_do_not_break_run(workspace):
    output = await run(workspace, "incomplete-events")
    assert output[-1]["status"] == "delivered" and output[-1]["summary"] == "done"
    usage, = [event["usage"] for event in output if event["type"] == "usage"]
    assert usage == dict(input_tokens=0, output_tokens=6, cached_tokens=0, cost_usd=0)


@pytest.mark.parametrize("mode,reason", [("rate-limit", "Pi rate limit: fake API error (429)"),
                                         ("text-rate-limit", "Pi rate limit: rate limit exceeded"),
                                         ("other-error", "Pi error: fake provider unavailable")])
async def test_retryable_errors(workspace, mode, reason):
    report = (await run(workspace, mode))[-1]
    assert report["status"] == "failed" and report["retryable"]
    assert report["reason"].startswith(reason)


@pytest.mark.parametrize("mode,marker", [
    ("unauthorized", "401"),
    ("payment-required", "402"),
    ("forbidden", "403"),
    ("quota", "insufficient_quota"),
    ("reject-prompt-quota", "402"),
    ("early-quota", "insufficient_quota"),
    ("early-stderr-quota", "402"),
])
async def test_auth_or_quota_error_is_not_retryable(workspace, mode, marker):
    report = (await run(workspace, mode))[-1]
    assert report["status"] == "failed" and report["retryable"] is False
    assert marker in report["reason"]


async def test_stale_stop_is_ignored_and_appended_steer_requires_complete_line(workspace):
    append_control(workspace, b'{"cmd":"stop"}\n')
    async with adapter(workspace, "steer") as process:
        await progress_until(process, "working")
        append_control(workspace, b'{"cmd":"steer","text":"Reply only STEERED."}')
        await asyncio.sleep(0.65)  # More than one poll; an unterminated line must not be acted on.
        assert [cmd["type"] for cmd in records(workspace)] == ["prompt"]
        append_control(workspace, b'\n')
        output = await finish(process)
    assert any(e.get("message") == "Pi steer queued for a later turn" for e in output)
    assert output[-1]["summary"] == "STEERED"
    assert [e["usage"]["cached_tokens"] for e in output if e["type"] == "usage"] == [2944, 0]
    assert [(c["type"], c.get("message")) for c in records(workspace)[1:]] == [("steer", "Reply only STEERED.")]


async def test_stop_clears_queued_steer_before_abort(workspace):
    async with adapter(workspace, "stop", {"input": 2}) as process:
        await progress_until(process, "working")
        append_control(workspace, b'{"cmd":"steer","text":"QUEUED_SHOULD_NOT_RUN"}\n')
        await progress_until(process, "Pi steer queued for a later turn")
        append_control(workspace, b'{"cmd":"stop"}\n{"cmd":"steer","text":"too late"}\n')
        output = await finish(process)
    assert [cmd["type"] for cmd in records(workspace)] == ["prompt", "steer", "clear_queue", "abort"]
    assert "QUEUED_SHOULD_NOT_RUN" not in json.dumps(output)
    assert output[-3]["message"] == "Pi turn was aborted"
    assert output[-2] == dict(type="usage", usage=dict(input_tokens=0, output_tokens=0, cached_tokens=0, cost_usd=0))
    assert output[-1] == dict(type="report", status="failed", retryable=False, reason="aborted by core", handoff_ref=None)


@pytest.mark.parametrize("mode,reason", [
    ("reject-clear", "aborted by core"),
    ("reject-abort", "abort rejected by Pi: cannot abort API_KEY=[REDACTED]"),
    ("reject-both", "abort rejected by Pi: cannot abort API_KEY=[REDACTED]"),
])
async def test_stop_still_aborts_after_clear_rejection_and_abort_rejection_is_terminal(workspace, mode, reason):
    async with adapter(workspace, mode) as process:
        await progress_until(process, "working")
        append_control(workspace, b'{"cmd":"stop"}\n')
        output = await finish(process)
    assert [cmd["type"] for cmd in records(workspace)] == ["prompt", "clear_queue", "abort"]
    rejected_clear = any(event.get("message") == "Pi clear_queue rejected: cannot clear queue" for event in output)
    assert rejected_clear is (mode != "reject-abort")
    assert output[-1] == dict(type="report", status="failed", reason=reason, retryable=False, handoff_ref=None)


def pid_is_running(pid):
    if os.name == "nt":
        from ctypes import wintypes

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        api.OpenProcess.restype = wintypes.HANDLE
        api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        api.WaitForSingleObject.restype = wintypes.DWORD
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = api.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            error = ctypes.get_last_error()
            assert error == 87, ctypes.WinError(error)  # PID no longer exists.
            return False
        try:
            state = api.WaitForSingleObject(handle, 0)
            assert state in (0, 258)
            return state == 258
        finally:
            api.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    status = Path(f"/proc/{pid}/stat")
    try:
        # A killed orphan may still be a zombie awaiting the host's init.
        return status.read_text().rsplit(") ", 1)[1][0] != "Z"
    except FileNotFoundError:
        return sys.platform != "linux"


@asynccontextmanager
async def local_adapter(workspace, mode, monkeypatch, *, marker="working", fail_on_marker=False):
    monkeypatch.chdir(workspace)
    ticket = str(workspace / "ticket.json")
    seen = []
    ready = asyncio.Event()

    def write(event):
        seen.append(event)
        if getattr(event, "message", "").startswith(marker):
            ready.set()
            if fail_on_marker:
                raise ValueError("fixture writer failed")

    task = asyncio.create_task(pi_rpc.pi_rpc_main([ticket], write=write, env=fake_env(workspace, mode)))
    try:
        await asyncio.wait_for(ready.wait(), 10)
        yield task, seen
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("mode", ["descendant-cancel", "descendant-normal", "descendant-exchange-error"])
async def test_stdout_holding_process_tree_is_reaped_promptly(workspace, monkeypatch, mode):
    inject_error = mode == "descendant-exchange-error"
    async with local_adapter(workspace, mode, monkeypatch, fail_on_marker=inject_error) as (task, _):
        pids = json.loads((workspace / "tree-pids.json").read_text(encoding="utf-8"))
        if mode == "descendant-cancel":
            assert all(pid_is_running(pid) for pid in pids)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(task), 2.8)
        else:
            report = await asyncio.wait_for(asyncio.shield(task), 2.8)
            if inject_error:
                assert report.reason == "Pi RPC could not run: fixture writer failed"
            else:
                assert report.status == "delivered"
        assert not any(pid_is_running(pid) for pid in pids)


async def test_hung_abort_times_out_reaps_tree_and_suppresses_heartbeat(workspace, monkeypatch):
    monkeypatch.setattr(pi_rpc, "HEARTBEAT_S", 0.1)  # Worker clamps it to one second.
    monkeypatch.setattr(pi_rpc, "CONTROL_POLL_S", 0.02)
    monkeypatch.setattr(pi_rpc, "ABORT_TIMEOUT_S", 1.3)
    async with local_adapter(workspace, "hang-abort", monkeypatch) as (task, seen):
        append_control(workspace, b'{"cmd":"stop"}\n')
        report = await asyncio.wait_for(asyncio.shield(task), 2.8)
    assert not report.retryable and report.reason == "Pi did not settle after abort"
    assert not any(getattr(event, "message", "") == "Pi RPC still running" for event in seen)
    assert [cmd["type"] for cmd in records(workspace)] == ["prompt", "clear_queue", "abort"]
    pids = json.loads((workspace / "tree-pids.json").read_text(encoding="utf-8"))
    assert not any(pid_is_running(pid) for pid in pids)


async def test_long_unterminated_delta_produces_bounded_progress_before_message_end(workspace, monkeypatch):
    async with local_adapter(workspace, "long-delta", monkeypatch, marker="long ") as (_, seen):
        progress = next(event.message for event in seen if getattr(event, "message", "").startswith("long "))
        assert len(progress) == 300


async def test_cleanup_timeout_is_reported_explicitly(workspace, monkeypatch):
    kill_tree = pi_rpc.ScriptRunner._kill_tree

    async def timed_out(runner, process, *, graceful):
        await kill_tree(runner, process, graceful=graceful)
        raise TimeoutError

    monkeypatch.setattr(pi_rpc.ScriptRunner, "_kill_tree", timed_out)
    async with local_adapter(workspace, "delivered", monkeypatch) as (task, _):
        report = await asyncio.wait_for(asyncio.shield(task), 5)
    assert report.retryable and "Pi process-tree cleanup timed out" in report.reason


async def test_resume_uses_original_saved_session(workspace):
    for _ in range(2):
        assert (await run(workspace, "delivered"))[-1]["status"] == "delivered"
    first, second = records(workspace, "session-launches.jsonl")
    assert first["pid"] != second["pid"] and first["path"] == second["path"]
    assert not first["resumed"] and second["resumed"]
    assert Path(first["path"]).parent == workspace / ".lavender" / "pi-session"


async def test_exit_before_settled_is_not_delivery(workspace):
    report = (await run(workspace, "early-exit"))[-1]
    assert report["status"] == "failed" and report["retryable"]
    assert "before agent_settled" in report["reason"]


async def test_other_exit_code_does_not_replace_settled_outcome(workspace):
    assert (await run(workspace, "nonzero"))[-1]["status"] == "delivered"


async def test_prompt_rejection_is_retryable(workspace):
    report = (await run(workspace, "reject-prompt"))[-1]
    assert report["status"] == "failed" and report["retryable"]
    assert report["reason"] == "Pi error: prompt: prompt fixture denied"


@pytest.mark.skipif(os.name != "nt", reason="requires Win32 DWORD exit status")
async def test_prompt_rejection_survives_assertion_exit(workspace, monkeypatch):
    exchange = pi_rpc._exchange

    async def observe_exit(process, *args):
        result = await exchange(process, *args)
        # The sandbox bootstrap preserves the DWORD without the unsandboxed shim.
        async with asyncio.timeout(3):
            while process.returncode is None:
                await asyncio.sleep(0.01)
        assert process.returncode == pi_rpc.WINDOWS_SHUTDOWN_ASSERTION
        return result

    monkeypatch.chdir(workspace)
    monkeypatch.setattr(pi_rpc, "_exchange", observe_exit)
    report = await pi_rpc.pi_rpc_main([str(workspace / "ticket.json")], write=lambda event: None,
                                     env=fake_env(workspace, "reject-prompt-assertion"))
    assert report.retryable and report.reason == "Pi error: prompt: prompt fixture denied"


@pytest.mark.skipif(os.name != "nt", reason="requires Windows exit handling")
async def test_real_exit_code_86_is_not_the_assertion_relay_code(workspace):
    assert (await run(workspace, "relay-code"))[-1]["status"] == "delivered"


@pytest.mark.skipif(os.name != "nt", reason="requires Win32 DWORD exit status")
@pytest.mark.parametrize("mode,status,reason", [
    ("known-assertion", "delivered", None),
    ("unknown-assertion", "failed", "Unexpected Pi shutdown assertion"),
    ("early-assertion", "failed", "before agent_settled"),
])
async def test_windows_shutdown_assertion_requires_settled_and_stderr_marker(workspace, mode, status, reason):
    report = (await run(workspace, mode))[-1]
    assert report["status"] == status
    if reason:
        assert report["retryable"] and reason in report["reason"] and "3221226505" in report["reason"]
    if mode == "early-assertion":
        assert "UV_HANDLE_CLOSING" in report["reason"]
