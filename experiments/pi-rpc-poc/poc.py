"""Run the live Pi RPC checks using only the Python standard library."""

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
from queue import Empty, Queue
import secrets
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from time import monotonic, sleep

HERE = Path(__file__).resolve().parent
NODE = Path(r"E:\Nodejs\node-v24.5.0-win-x64\node.exe")
CLI = NODE.parent / "node_modules/@earendil-works/pi-coding-agent/dist/cli.js"
PROVIDER, MODEL = "chatflowsai", "gpt-6.2-sol"
KEY_ENV = "LAVENDER_POC_CHATFLOWSAI_KEY"
TOKEN_FIELDS = ("input", "output", "cacheRead", "cacheWrite", "totalTokens")
RATE_LIMIT_RETRIES = 3
RATE_LIMIT_DELAY = 65
CASE_DELAY = 20
WINDOWS_SHUTDOWN_ASSERTION = 3221226505
QUEUED_ABORT_MARKER = "QUEUED_SHOULD_NOT_RUN"


class RateLimited(RuntimeError):
    pass


def check_rate_limit(error):
    if "API error (429)" in (error or ""):
        raise RateLimited(error)


def wire(record):
    return json.dumps(record, separators=(",", ":"), ensure_ascii=True).encode() + b"\n"


def require(ok, detail):
    if not ok:
        raise RuntimeError(detail)


def configure(run_dir):
    source = Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi/agent").resolve()
    config = json.loads((source / "models.json").read_text(encoding="utf-8-sig"))
    provider = config["providers"][PROVIDER]
    model = next(model for model in provider["models"] if model["id"] == MODEL)
    key = os.environ.get(KEY_ENV) or provider.get("apiKey")
    require(isinstance(key, str) and key and not key.startswith("!") and "$" not in key,
            "Expected a literal key in the existing model config or the POC environment.")
    # The installed provider needs only these fields; never copy credentials into the checkout.
    isolated = {name: provider[name] for name in ("api", "baseUrl", "name")}
    isolated.update(apiKey="${" + KEY_ENV + "}", models=[{
        name: model[name] for name in ("id", "name", "reasoning", "contextWindow", "maxTokens")
    }])
    (run_dir / "models.json").write_bytes(wire({"providers": {PROVIDER: isolated}}))
    (run_dir / "settings.json").write_bytes(wire({
        "compaction": {"enabled": False, "keepRecentTokens": 0},
        "retry": {"enabled": False},
    }))
    scratch = run_dir / "tmp"
    scratch.mkdir(exist_ok=True)
    return dict(os.environ, **{
        KEY_ENV: key, "PI_CODING_AGENT_DIR": str(run_dir), "PI_SKIP_VERSION_CHECK": "1",
        "PI_TELEMETRY": "0", "NODE_DISABLE_COMPILE_CACHE": "1",
        "TEMP": str(scratch), "TMP": str(scratch), "TMPDIR": str(scratch),
    })


class Rpc:
    def __init__(self, log, env, *session_args):
        self.log = log
        self.lock = Lock()
        self.received = Queue()
        self.sequence = 0
        self.saw_uv_handle_closing = False
        self.forbidden_assistant_text = None
        self.saw_forbidden_assistant_text = False
        self.argv = [str(NODE), str(CLI), "--mode", "rpc", "--model", f"{PROVIDER}/{MODEL}",
                     "--thinking", "low", "--no-tools", "--no-extensions", "--no-mcp",
                     "--no-skills", "--no-prompt-templates", "--no-themes", "--no-context-files",
                     "--no-approve", "--offline", "--system-prompt", "Answer directly.", *session_args]
        self.env = env

    def _record(self, raw):
        self.log.write(raw if raw.endswith(b"\n") else raw + b"\n")
        self.log.flush()

    def note(self, event, **fields):
        with self.lock:
            self._record(wire({"type": "_poc", "event": event, **fields}))

    def __enter__(self):
        self.proc = subprocess.Popen(self.argv, cwd=HERE, env=self.env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.note("process_start", pid=self.proc.pid, cwd=str(HERE), argv=self.argv)
        self.readers = [Thread(target=self._read, args=(pipe, channel), daemon=True)
                        for pipe, channel in ((self.proc.stdout, "stdout"), (self.proc.stderr, "stderr"))]
        for reader in self.readers:
            reader.start()
        return self

    def _read(self, pipe, channel):
        with pipe:
            for raw in iter(pipe.readline, b""):
                if channel == "stderr":
                    self.saw_uv_handle_closing |= b"UV_HANDLE_CLOSING" in raw
                    self.note("stderr", text=raw.decode("utf-8", errors="replace").rstrip("\r\n"))
                    continue
                try:
                    message = json.loads(raw)
                    require(isinstance(message, dict), "RPC record is not an object")
                except (ValueError, RuntimeError) as exc:
                    self.note("invalid_stdout", text=raw.decode("utf-8", errors="replace"))
                    self.received.put(exc)
                else:
                    if self.forbidden_assistant_text and message.get("type") == "message_end":
                        finished = message["message"]
                        if finished["role"] == "assistant" and self.forbidden_assistant_text in text(finished):
                            self.saw_forbidden_assistant_text = True
                    with self.lock:
                        self._record(raw)
                    self.received.put(message)
        if channel == "stdout":
            self.received.put(EOFError("Pi closed stdout"))

    def __exit__(self, exc_type, _exc, _traceback):
        try:
            self.proc.stdin.close()
        except BrokenPipeError:
            pass
        killed = False
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            killed = True
            self.proc.kill()
            self.proc.wait(timeout=10)
        for reader in self.readers:
            reader.join()
        returncode = self.proc.returncode
        self.note("process_exit", pid=self.proc.pid, returncode=returncode, killed=killed)
        known_assertion = returncode == WINDOWS_SHUTDOWN_ASSERTION and self.saw_uv_handle_closing and not killed
        if known_assertion:
            self.note("known_windows_shutdown_assertion", pid=self.proc.pid, returncode=returncode)
        if exc_type is None:
            require(not killed, "Pi did not exit before the shutdown deadline")
            require(returncode == 0 or known_assertion, f"Unexpected Pi exit code: {returncode}")

    def send(self, kind, **fields):
        self.sequence += 1
        request_id = f"{self.proc.pid}-{self.sequence}"
        raw = wire({"id": request_id, "type": kind, **fields})
        with self.lock:
            self.proc.stdin.write(raw)
            self.proc.stdin.flush()
            self._record(raw)
        return request_id

    def next(self, deadline):
        try:
            record = self.received.get(timeout=max(0, deadline - monotonic()))
        except Empty:
            raise TimeoutError("Timed out waiting for Pi RPC") from None
        if isinstance(record, Exception):
            raise record
        return record

    def retry_429(self, operation, call):
        for retry in range(1, RATE_LIMIT_RETRIES + 2):
            try:
                return call()
            except RateLimited:
                if retry > RATE_LIMIT_RETRIES:
                    raise
                self.note("rate_limit_retry", operation=operation, retry=retry, delaySeconds=RATE_LIMIT_DELAY)
                print(f"{operation}: 429; waiting {RATE_LIMIT_DELAY}s (retry {retry}/{RATE_LIMIT_RETRIES})", flush=True)
                sleep(RATE_LIMIT_DELAY)

    def ask(self, kind, **fields):
        request = self.send(kind, **fields)
        deadline = monotonic() + (90 if kind in ("get_state", "compact") else 15)
        while monotonic() < deadline:
            event = self.next(deadline)
            if event.get("type") == "response" and event.get("id") == request:
                return response_data(event)
        raise TimeoutError(f"Timed out waiting for {kind}")

    def checked_state(self):
        state = self.ask("get_state")
        model = state.get("model") or {}
        require((model.get("provider"), model.get("id")) == (PROVIDER, MODEL), "Wrong Pi model selected")
        return state

    def prompt(self, text, steer_text=None):
        return self.retry_429("prompt", lambda: self._prompt_once(text, steer_text))

    def _prompt_once(self, text, steer_text):
        request = self.send("prompt", message=text)
        deadline = monotonic() + 90
        accepted = settled = first_turn_ended = received_during_turn = False
        steer_request = steer_disposition = None
        messages = []
        while not (accepted and settled and (steer_request is None or steer_disposition is not None)):
            require(monotonic() < deadline, "Prompt did not settle")
            event = self.next(deadline)
            kind = event.get("type")
            if kind == "response" and event.get("id") == request:
                require(response_data(event).get("disposition") == "started", "Prompt did not start a run")
                accepted = True
            elif kind == "response" and steer_request is not None and event.get("id") == steer_request:
                steer_disposition = response_data(event).get("disposition", "missing")
                received_during_turn = not first_turn_ended and not settled
            elif kind == "message_update" and steer_text and steer_request is None and not first_turn_ended:
                if event.get("assistantMessageEvent", {}).get("type") == "text_delta":
                    steer_request = self.send("steer", message=steer_text)
            elif kind == "message_end" and event["message"]["role"] == "assistant":
                messages.append(event["message"])
            elif kind == "turn_end":
                first_turn_ended = True
            elif kind == "agent_settled":
                require(not event.get("aborted"), "Run aborted")
                settled = True
        if messages and messages[-1]["stopReason"] == "error":
            check_rate_limit(messages[-1].get("errorMessage"))
        require(messages and messages[-1]["stopReason"] == "stop", "No successful final assistant message")
        return messages, steer_disposition, received_during_turn

    def abort_count(self, target, queued_steer=None):
        return self.retry_429("abort_count", lambda: self._abort_count_once(target, queued_steer))

    def _abort_count_once(self, target, queued_steer):
        prompt_id = self.send("prompt", message=f"Write out every integer from 1 to {target} explicitly, one per line, as plain digits. Do not use ranges, ellipses, code, or any shorthand; actually output each number.")
        deadline = monotonic() + 90
        steer_id = clear_id = abort_id = None
        accepted = settled = aborted = abort_ack = turn_ended = cleared_steer = False
        streamed = []
        final = None
        while not (accepted and settled and (steer_id is None and clear_id is None or abort_ack)):
            require(monotonic() < deadline, "Abort probe did not settle")
            event = self.next(deadline)
            kind = event.get("type")
            if kind == "response":
                request_id = event.get("id")
                if request_id == prompt_id:
                    require(response_data(event).get("disposition") == "started", "Count did not start")
                    accepted = True
                elif steer_id is not None and request_id == steer_id:
                    require(response_data(event).get("disposition") == "queued", "Steer was not queued")
                    require(not turn_ended and not settled, "Count ended before the steer queue could be cleared")
                    clear_id = self.send("clear_queue")
                elif clear_id is not None and request_id == clear_id:
                    cleared = response_data(event)
                    if queued_steer is not None:
                        cleared_steer = queued_steer in cleared.get("steering", [])
                    require(not turn_ended and not settled, "Count ended before abort could be sent")
                    abort_id = self.send("abort")
                elif abort_id is not None and request_id == abort_id:
                    response_data(event)
                    abort_ack = True
            elif kind == "message_update":
                update = event.get("assistantMessageEvent", {})
                if update.get("type") == "text_delta":
                    streamed.append(update["delta"])
                    if steer_id is None and clear_id is None and not turn_ended and not settled:
                        if consecutive_count("".join(streamed)) >= 3:
                            if queued_steer is None:
                                clear_id = self.send("clear_queue")
                            else:
                                steer_id = self.send("steer", message=queued_steer)
            elif kind == "message_end" and event["message"]["role"] == "assistant":
                final = event["message"]
            elif kind == "turn_end":
                turn_ended = True
            elif kind == "agent_settled":
                settled = True
                aborted = event.get("aborted") is True

        stop_reason = (final or {}).get("stopReason")
        if stop_reason == "error":
            check_rate_limit(final.get("errorMessage"))
        stopped_at = consecutive_count((text(final) if final else "") or "".join(streamed))
        self.note("abort_observed", target=target, stoppedAt=stopped_at, stopReason=stop_reason,
                  aborted=aborted, abortAcknowledged=abort_ack)
        require(abort_ack and 0 < stopped_at < target and (aborted or stop_reason == "aborted")
                and stop_reason not in ("stop", "length"), "Count did not demonstrably stop early via abort")
        if queued_steer is not None:
            require(stop_reason == "aborted", f"Expected stopReason=aborted, got {stop_reason!r}")
            require(cleared_steer, "clear_queue response did not contain the queued steer")
        return stopped_at


def response_data(event):
    if event.get("success") is not True:
        check_rate_limit(event.get("error"))
        raise RuntimeError(f"{event.get('command')} rejected; see raw RPC response")
    return event.get("data") or {}


def text(message):
    return "".join(block["text"] for block in message["content"] if block["type"] == "text")


def consecutive_count(output):
    count = 0
    for line in output.splitlines():
        if line.strip() != str(count + 1):
            break
        count += 1
    return count


def random_code():
    return f"LV-{secrets.randbelow(1_000_000):06d}"


def resume(make_rpc, run_dir):
    code = random_code()
    session_dir = run_dir / "sessions"
    with make_rpc("--session-dir", str(session_dir)) as first:
        first.checked_state()
        first.prompt(f"Remember passcode {code}. Reply OK.")
        state = first.checked_state()
        path = Path(state["sessionFile"]).resolve()
        require(path.is_relative_to(session_dir) and path.is_file(), "No saved session in the experiment")
    with make_rpc("--session-dir", str(session_dir), "--session", str(path)) as second:
        restored = second.checked_state()
        require(first.proc.pid != second.proc.pid and state["sessionId"] == restored["sessionId"]
                and state["sessionFile"] == restored["sessionFile"], "Different process/session not proven")
        messages, _, _ = second.prompt("What passcode did I ask you to remember? Reply only with it.")
        require(code in text(messages[-1]), "Passcode missing from the resumed answer")
    return "pass"


def steer(make_rpc, _):
    with make_rpc("--no-session") as rpc:
        rpc.checked_state()
        messages, disposition, during = rpc.prompt(
            "Count from 1 to 200. One number per line, nothing else.", "Stop counting; reply only STEERED.")
        require(during and disposition == "queued" and text(messages[-1]).strip() == "STEERED",
                "No pre-turn-end ACK and subsequent STEERED answer")
        # Multiple assistant messages mean the steer was acted on in a later turn,
        # even if the first one stopped counting short of 200 on its own.
        return "partial: queued only" if len(messages) > 1 else "pass"


def compact(make_rpc, run_dir):
    code = random_code()
    with make_rpc("--session-dir", str(run_dir / "compact-sessions")) as rpc:
        rpc.checked_state()
        rpc.prompt(f"The project code is {code}. Reply OK.")
        rpc.prompt("The project color is amber. Reply OK.")
        rpc.prompt("The project city is Lima. Reply OK.")
        before = rpc.ask("get_state")["messageCount"]
        result = rpc.retry_429("compact", lambda: rpc.ask("compact", customInstructions="Preserve the exact project code."))
        after = rpc.ask("get_state")["messageCount"]
        messages, _, _ = rpc.prompt("What was the project code? Reply only with it.")
        require(result.get("firstKeptEntryId") and after < before, "Active message count did not shrink")
        if code not in text(messages[-1]):
            return "partial: compacted, recall incorrect"
    return "pass"


def usage(make_rpc, _):
    with make_rpc("--no-session") as rpc:
        rpc.checked_state()
        results = []
        for prompt in ("Reply only ALPHA.", "Reply only BETA."):
            messages, _, _ = rpc.prompt(prompt)
            results.append(messages[-1]["usage"])
        for result in results:
            require(all(type(result.get(field)) in (int, float) for field in TOKEN_FIELDS)
                    and result["totalTokens"] > 0, "No numeric per-turn usage")
            print(json.dumps(result, separators=(",", ":")), flush=True)
    return "pass"


def abort(make_rpc, _):
    with make_rpc("--no-session") as rpc:
        session_id = rpc.checked_state()["sessionId"]
        stopped_at = rpc.abort_count(60)
        messages, _, _ = rpc.prompt("Reply only RECOVERED.")
        require(text(messages[-1]).strip() == "RECOVERED" and rpc.checked_state()["sessionId"] == session_id,
                "Session did not answer the follow-up normally after abort")
    return f"pass: stopped at {stopped_at}; same session answered RECOVERED"


def abort_queued(make_rpc, _):
    with make_rpc("--no-session") as rpc:
        rpc.forbidden_assistant_text = QUEUED_ABORT_MARKER
        session_id = rpc.checked_state()["sessionId"]
        stopped_at = rpc.abort_count(60, queued_steer=f"Reply only {QUEUED_ABORT_MARKER}.")
        deadline = monotonic() + 10
        while monotonic() < deadline:
            try:
                rpc.next(deadline)
            except TimeoutError:
                break
        require(not rpc.saw_forbidden_assistant_text, "Queued steer ran after clear_queue")
        messages, _, _ = rpc.prompt("Reply only RECOVERED.")
        require(text(messages[-1]).strip() == "RECOVERED" and rpc.checked_state()["sessionId"] == session_id,
                "Session did not answer the follow-up normally after abort")
    require(not rpc.saw_forbidden_assistant_text, "Queued steer appeared before the process exited")
    return f"pass: cleared steer; stopped at {stopped_at}; same session answered RECOVERED"


def cache(make_rpc, run_dir):
    # Six common words repeated 500 times: approximately 3,000 tokens, not tokenizer-measured.
    prefix_path = run_dir / "cache-prefix.txt"
    prefix_path.write_text("Fixed padding for a cache measurement. Ignore it when answering.\n"
                           + " cobalt amber silver violet copper ivory" * 500 + "\n", encoding="utf-8")
    with make_rpc("--no-session", "--append-system-prompt", str(prefix_path)) as rpc:
        session_id = rpc.checked_state()["sessionId"]
        cache_reads = []
        for turn, word in enumerate(("ALPHA", "BETA", "GAMMA"), 1):
            messages, _, _ = rpc.prompt(f"Reply only {word}.")
            usage_data = messages[-1]["usage"]
            counters = {key: usage_data.get(key) for key in ("cacheRead", "cacheWrite")}
            require(all(type(value) in (int, float) for value in counters.values()), "Missing numeric cache usage")
            rpc.note("cache_usage", turn=turn, sessionId=session_id, **counters)
            print(f"cache turn {turn}: {json.dumps(counters, separators=(',', ':'))}", flush=True)
            cache_reads.append(counters["cacheRead"])
        require(all(value > 0 for value in cache_reads[1:]),
                f"Expected cacheRead > 0 on turns 2 and 3; got turn 2={cache_reads[1]}, turn 3={cache_reads[2]}")
        require(rpc.checked_state()["sessionId"] == session_id, "Cache session changed between turns")
    return "pass"


def main():
    default_cases = (resume, steer, compact, usage)
    cases = {case.__name__: case for case in (*default_cases, abort, abort_queued, cache)}
    defaults = [case.__name__ for case in default_cases]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="*", metavar="CASE",
                        help=f"{', '.join(cases)} (default: {', '.join(defaults)})")
    selected = parser.parse_args().cases or defaults
    for name in selected:
        if name not in cases:
            parser.error(f"unknown case {name!r}; choose from {', '.join(cases)}")

    logs = HERE / "logs"
    logs.mkdir(exist_ok=True)
    failed = False
    with TemporaryDirectory(prefix=".rpc-run-", dir=HERE) as directory:
        run_dir = Path(directory)
        for index, name in enumerate(selected):
            if index:
                print(f"Waiting {CASE_DELAY}s before {name}", flush=True)
                sleep(CASE_DELAY)
            with (logs / f"{name}.jsonl").open("ab") as log:
                started_at = datetime.now(UTC).isoformat()
                log.write(wire({"type": "_poc", "event": "run_start", "timestamp": started_at,
                                "runId": run_dir.name, "case": name}))
                log.flush()
                try:
                    env = configure(run_dir)
                    result = cases[name](lambda *args: Rpc(log, env, *args), run_dir)
                except Exception as exc:
                    result = f"fail: {type(exc).__name__}: {exc}"
                    failed = True
                log.write(wire({"type": "_poc", "event": "result", "result": result}))
                print(f"{name}: {result}", flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
