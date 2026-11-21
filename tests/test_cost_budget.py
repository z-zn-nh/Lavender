import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Barrier

import pytest

from lavender.db import Repository, schema
from lavender.model.budget import BudgetBlocked, UsageLedger, UsageRequest, UsdLimits, UsdUpperBound
from lavender.models.common import RequestUsage


MONDAY = datetime(2026, 11, 22, 16, tzinfo=UTC)  # Shanghai Monday 00:00.


def metered(request_id):
    return UsageRequest(request_id=request_id, provider="chatflowsai", model="M", billing="metered")


def bound(usd):
    return UsdUpperBound(amount_usd=usd, evidence="fake tariff + hard input/output caps")


def test_aggregates_across_attribution_and_by_provider_model(repo):
    ledger = UsageLedger(repo, clock=lambda: MONDAY)
    foreground = UsageRequest(request_id="a", provider=" ChatFlowsAI ", model=" M ", billing="metered",
                              conversation_id="chat-1", task_id="task-1", run_id="run-1", session_id="session-1",
                              background=False)
    background = UsageRequest(request_id="b", provider="chatflowsai", model="M", billing="metered",
                              conversation_id="chat-2", task_id="task-2", run_id="run-2", session_id="session-2",
                              background=True)
    ledger.record(foreground, source="model.usage", usage=RequestUsage(input_tokens=100, cached_tokens=60,
                  output_tokens=10, cost_usd="0.000000001"))
    ledger.record(background, source="worker.usage", usage=RequestUsage(input_tokens=50, cached_tokens=20,
                  output_tokens=5, price_version="v1", prices={"input": "0.08"}))
    for request_id, provider, model in [("c", "chatflowsai", "Other"), ("d", "other", "M")]:
        ledger.record(UsageRequest(request_id=request_id, provider=provider, model=model), source="pi")

    totals = {(row.provider, row.model): row for row in ledger.totals("day")}
    assert set(totals) == {("chatflowsai", "M"), ("chatflowsai", "Other"), ("other", "M")}
    group = totals["chatflowsai", "M"]
    assert (group.requests, group.input_tokens, group.cached_tokens, group.output_tokens) == (2, 150, 80, 15)
    assert group.observed_tokens == 165  # Cache hits are already included in input.
    assert (group.cost_usd, group.unknown_cost_requests) == (Decimal("0.000000001"), 1)
    assert [(r.provider, r.requests) for r in ledger.totals("week", group_by="provider")] == [
        ("chatflowsai", 3), ("other", 1),
    ]
    global_row, = ledger.totals("day", group_by="global")
    assert (global_row.requests, global_row.unknown_input_requests) == (4, 2)
    for request in (foreground, background):
        persisted = repo.model_usage_request(request.request_id)
        for field in ("conversation_id", "task_id", "run_id", "session_id", "background"):
            assert persisted[field] == getattr(request, field)
    persisted = repo.model_usage_request("b")
    assert persisted["cost_nanos"] is None and persisted["price_version"] == "v1"
    assert '"input": "0.080000000"' in persisted["prices"]


def test_merges_receipts_and_pi_replay_but_counts_transport_retry(repo):
    ledger = UsageLedger(repo, clock=lambda: MONDAY)
    request = metered("attempt-1")
    ledger.record(request, source="transport")  # Failed transport reported no token data yet.
    for source in ("model.usage", "worker.usage", "pi", "pi"):
        ledger.record(request, source=source, usage=RequestUsage(input_tokens=20, output_tokens=0))
    ledger.record(request, source="worker.usage", usage=RequestUsage(cached_tokens=7))
    ledger.record(metered("attempt-2"), source="transport")  # A real, distinct retry.

    group, = ledger.totals("day")
    assert (group.requests, group.input_tokens, group.output_tokens, group.cached_tokens) == (2, 20, 0, 7)
    assert (group.unknown_input_requests, group.unknown_output_requests, group.unknown_cache_requests) == (1, 1, 1)
    assert (group.cost_usd, group.unknown_cost_requests) == (None, 2)
    assert repo.connection.execute("SELECT COUNT(*) FROM model_usage_audit WHERE source = 'pi'").fetchone()[0] == 1
    with pytest.raises(ValueError, match="Conflicting input_tokens"):
        ledger.record(request, source="pi", usage=RequestUsage(input_tokens=300))
    with pytest.raises(ValueError, match="Conflicting started_at"):
        ledger.record(request, source="pi", started_at=MONDAY + timedelta(seconds=1))
    assert ledger.totals("day") == [group]


def test_unknown_receipts_can_be_enriched_without_guessing_attribution(repo):
    ledger = UsageLedger(repo, clock=lambda: MONDAY)
    ledger.record(UsageRequest(request_id="partial"), source="transport", usage=RequestUsage(cached_tokens=10))
    group, = ledger.totals("day")
    assert (group.provider, group.model, group.input_tokens, group.observed_tokens) == (None, None, None, None)
    request = metered("partial")
    with pytest.raises(ValueError, match="subset"):
        ledger.record(request, source="model.usage", usage=RequestUsage(input_tokens=9))
    assert ledger.totals("day") == [group]
    ledger.record(request, source="model.usage", usage=RequestUsage(input_tokens=10, cost_usd=0))
    group, = ledger.totals("day")
    assert (group.provider, group.input_tokens, group.cost_usd, group.unknown_cost_requests) == (
        "chatflowsai", 10, Decimal(0), 0,
    )


def test_shanghai_day_and_week_boundaries_late_receipts_and_restart(tmp_path):
    db = tmp_path / "usage.db"
    repo = Repository(db)
    try:
        ledger = UsageLedger(repo, clock=lambda: MONDAY + timedelta(days=2))
        for request_id, at in [
            ("sunday", MONDAY - timedelta(microseconds=1)),
            ("monday", MONDAY),
            ("tuesday", MONDAY + timedelta(days=1)),
        ]:
            ledger.record(metered(request_id), source="transport", started_at=at)
    finally:
        repo.close()

    repo = Repository(db)
    try:
        ledger = UsageLedger(repo, clock=lambda: MONDAY + timedelta(days=1))
        assert ledger.totals("day")[0].requests == 1
        assert ledger.totals("week")[0].requests == 2
        sunday = MONDAY - timedelta(microseconds=1)
        assert ledger.totals("week", at=sunday)[0].requests == 1
        assert ledger.totals("day", at=sunday)[0].requests == 1
        empty_week = MONDAY + timedelta(days=7)
        assert ledger.totals("week", at=empty_week) == []
        empty, = ledger.totals("week", at=empty_week, group_by="global")
        assert empty.model_dump() == {
            "provider": None, "model": None, "requests": 0,
            "input_tokens": None, "cached_tokens": None, "output_tokens": None,
            "unknown_input_requests": 0, "unknown_cache_requests": 0, "unknown_output_requests": 0,
            "cost_usd": None, "unknown_cost_requests": 0,
        }
        ledger.record(metered("sunday"), source="pi", usage=RequestUsage(output_tokens=12))
        assert ledger.totals("day", at=sunday)[0].output_tokens == 12
        assert ledger.totals("week")[0].output_tokens is None
    finally:
        repo.close()


def test_default_admission_needs_no_price_and_subscription_bypasses_limits(repo):
    ledger = UsageLedger(repo, clock=lambda: MONDAY)
    assert ledger.limits == UsdLimits(daily_usd=None, weekly_usd=None)
    for request_id in ("unknown", "another"):
        request = metered(request_id)
        at = ledger.reserve(request)
        assert repo.model_usage_request(request_id) is None  # Default admission writes no hold.
        ledger.record(request, source="transport", started_at=at)
    assert ledger.totals("day")[0].unknown_cost_requests == 2

    capped = UsageLedger(repo, UsdLimits(daily_usd=0, weekly_usd=0), clock=lambda: MONDAY)
    with pytest.raises(ValueError, match="known billing mode"):
        capped.reserve(UsageRequest(request_id="unclassified"))
    for billing in ("subscription", "free"):
        request = UsageRequest(request_id=billing, billing=billing, provider="plan", model="M")
        capped.record(request, source="pi", started_at=capped.reserve(request),
                      usage=RequestUsage(input_tokens=90, output_tokens=10, cost_usd=2))
    group = next(row for row in capped.totals("day") if row.provider == "plan")
    assert (group.requests, group.observed_tokens, group.cost_usd, group.unknown_cost_requests) == (2, 200, None, 0)
    assert repo.subscription_events() == []


def test_concurrent_reservations_share_the_same_headroom(tmp_path, repo):
    gate = Barrier(2, timeout=10)

    def reserve(attempt):
        # Separate connections exercise SQLite's write lock as well as the balance check.
        writer = Repository(tmp_path / "core.db")
        try:
            ledger = UsageLedger(writer, UsdLimits(daily_usd="0.1"), clock=lambda: MONDAY)
            gate.wait()
            try:
                ledger.reserve(metered(attempt), bound=bound("0.1"))
            except BudgetBlocked as exc:
                assert exc.periods == ("day",) and not exc.retryable and exc.code == "budget_blocked"
                return "blocked"
            return "allowed"
        finally:
            writer.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(reserve, ["a", "b"])) == ["allowed", "blocked"]
    ledger = UsageLedger(repo, clock=lambda: MONDAY)
    assert ledger.totals("day") == []  # No hold counts as a sent request.
    assert repo.connection.execute("SELECT COUNT(*) FROM model_usage_audit WHERE kind = 'reserved'").fetchone()[0] == 1


def test_unknown_settlement_keeps_hold_after_restart_then_actual_releases_difference(tmp_path):
    db = tmp_path / "usage.db"
    limits = UsdLimits(daily_usd="0.10")
    request = metered("in-flight")
    repo = Repository(db)
    try:
        ledger = UsageLedger(repo, limits, clock=lambda: MONDAY)
        ledger.reserve(request, bound=bound("0.10"))
        with pytest.raises(ValueError, match="already used"):
            ledger.reserve(request, bound=bound("0.10"))
        ledger.record(request, source="transport")  # Timeout with no final cost.
        with pytest.raises(ValueError, match="Cannot release sent request"):
            ledger.release_unsent(request.request_id)
        row, = ledger.totals("day")
        assert (row.requests, row.cost_usd, row.unknown_cost_requests) == (1, None, 1)
    finally:
        repo.close()

    repo = Repository(db)
    try:
        ledger = UsageLedger(repo, limits, clock=lambda: MONDAY + timedelta(minutes=1))
        with pytest.raises(BudgetBlocked, match="USD hard limit"):
            ledger.reserve(metered("next"), bound=bound("0.01"))
        ledger.record(request, source="pi", usage=RequestUsage(cost_usd="0.03"))
        ledger.reserve(metered("next"), bound=bound("0.07"))  # Equality is allowed; exact decimal arithmetic.
        row, = ledger.totals("day")
        assert (row.cost_usd, row.unknown_cost_requests) == (Decimal("0.03"), 0)
        assert repo.model_usage_request(request.request_id)["reserved_nanos"] == 100_000_000
        assert [r[0] for r in repo.connection.execute(
            "SELECT kind FROM model_usage_audit WHERE request_id = ? ORDER BY id", (request.request_id,)
        )] == ["reserved", "receipt", "receipt"]
    finally:
        repo.close()


def test_unsent_release_and_unverified_bound(repo):
    ledger = UsageLedger(repo, UsdLimits(weekly_usd="0.5"), clock=lambda: MONDAY)
    request = metered("not-sent")
    with pytest.raises(BudgetBlocked, match="No verified") as exc:
        ledger.reserve(request)
    assert exc.value.periods == ("week",) and exc.value.reset_at is None
    assert repo.model_usage_request(request.request_id) is None
    with pytest.raises(ValueError, match="at least 1 character"):
        UsdUpperBound(amount_usd=0, evidence="  ")

    ledger.reserve(request, bound=bound("0.5"))
    ledger.release_unsent(f" \t{request.request_id}\n ")
    assert repo.model_usage_request(request.request_id)["released"] == 1
    ledger.release_unsent(request.request_id)
    with pytest.raises(ValueError, match="released as unsent"):
        ledger.record(request, source="transport")
    ledger.reserve(metered("new"), bound=bound("0.5"))
    assert ledger.totals("week") == []
    assert repo.connection.execute(
        "SELECT COUNT(*) FROM model_usage_audit WHERE kind = 'released_unsent'"
    ).fetchone()[0] == 1


def test_each_enabled_period_must_fit_and_old_holds_remain_visible(repo):
    now = MONDAY
    ledger = UsageLedger(repo, UsdLimits(daily_usd=1, weekly_usd=1), clock=lambda: now)
    first = metered("first")
    ledger.reserve(first, bound=bound(1))
    with pytest.raises(BudgetBlocked) as exc:
        ledger.reserve(metered("blocked"), bound=bound("0.01"))
    assert exc.value.periods == ("day", "week")
    assert exc.value.reset_at == MONDAY + timedelta(days=7)
    assert repo.model_usage_request("blocked") is None
    now += timedelta(days=1)
    with pytest.raises(BudgetBlocked) as exc:
        ledger.reserve(metered("blocked"), bound=bound(1))
    assert exc.value.periods == ("week",)
    now += timedelta(days=6)
    ledger.reserve(metered("next-week"), bound=bound(1))
    ledger.record(first, source="pi", usage=RequestUsage(cost_usd=1))
    assert ledger.totals("week") == []  # Old receipt lands in the attempt's week, not arrival's week.
    assert ledger.totals("week", at=MONDAY)[0].cost_usd == Decimal(1)


def test_enabling_limits_with_in_period_unbounded_metered_usage_fails_closed(repo):
    request = metered("previously-unbounded")
    UsageLedger(repo, clock=lambda: MONDAY).record(request, source="transport")
    ledger = UsageLedger(repo, UsdLimits(daily_usd=1), clock=lambda: MONDAY)
    with pytest.raises(BudgetBlocked, match="Unbounded metered cost"):
        ledger.reserve(metered("next"), bound=bound(1))
    ledger.record(request, source="transport", usage=RequestUsage(cost_usd=0))
    ledger.reserve(metered("next"), bound=bound(1))


def test_usage_projection_and_append_only_evidence_are_atomic(repo):
    ledger = UsageLedger(repo, clock=lambda: MONDAY)
    ledger.record(metered("retained"), source="transport")
    for sql in ("UPDATE model_usage_audit SET source = 'pi'", "DELETE FROM model_usage_audit"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"), repo.connection:
            repo.connection.execute(sql)
    repo.connection.execute("""
        CREATE TEMP TRIGGER reject_test_receipt BEFORE INSERT ON model_usage_audit
        BEGIN SELECT RAISE(ABORT, 'test audit failure'); END;
    """)
    with pytest.raises(sqlite3.IntegrityError, match="test audit failure"):
        ledger.record(metered("rolled-back"), source="pi")
    assert repo.model_usage_request("rolled-back") is None
    assert ledger.totals("day")[0].requests == 1


def test_v16_upgrade_preserves_legacy_events_without_fabricating_receipts(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    with monkeypatch.context() as patch:
        patch.setattr(schema, "MIGRATIONS", schema.MIGRATIONS[:16])
        repo = Repository(path)
        try:
            legacy = repo.append_event("old", "model.usage", {"input_tokens": 123, "cost_usd": 0})
            wait = repo.append_event("old", "subscription.wait", {"key": "cooldown"})
        finally:
            repo.close()
    repo = Repository(path)
    try:
        assert repo.events() == [legacy, wait]
        assert repo.subscription_events() == [wait]
        assert UsageLedger(repo, clock=lambda: legacy.created_at).totals("day") == []
    finally:
        repo.close()
