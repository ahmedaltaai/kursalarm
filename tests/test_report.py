import time
from pathlib import Path

from kursalarm.report import ExchangeStats, Stats, collect, render, suggestions
from kursalarm.store import Store


def _stats(**kw: object) -> Stats:
    base: dict[str, object] = dict(
        days=7,
        exchanges=[],
        events={},
        useful=0,
        noise=0,
        last_heartbeat_age_h=2.0,
        stale_alarms=[],
    )
    base.update(kw)
    return Stats(**base)  # type: ignore[arg-type]


def test_quiet_week_has_nothing_to_suggest() -> None:
    assert suggestions(_stats()) == ["Nothing to improve right now."]


def test_high_error_rate_is_flagged() -> None:
    s = _stats(exchanges=[ExchangeStats("bybit", 100, 10, 300, "NetworkError: x")])
    assert any("bybit: 10% of rounds had errors" in x for x in suggestions(s))


def test_missing_heartbeat_is_flagged() -> None:
    assert any("heartbeat" in x for x in suggestions(_stats(last_heartbeat_age_h=None)))


def test_noise_labels_suggest_minimum_distance() -> None:
    assert any("minimum distance" in x for x in suggestions(_stats(noise=4, useful=1)))


def test_collect_reads_real_tables(tmp_path: Path) -> None:
    store = Store(str(tmp_path / "r.db"))
    store.record_check("bybit", 2, 2, 0, 120, None)
    store.record_check("bybit", 2, 0, 2, 9000, "NetworkError: down")
    store.event("heartbeat")
    store.event("crash", "boom")
    store.add_feedback(1, 1, "useful")
    s = collect(store.db, 7, time.time())
    assert s.exchanges[0].rounds == 2 and s.exchanges[0].bad_rounds == 1
    assert s.exchanges[0].top_error == "NetworkError: down"
    assert s.events["crash"] == 1 and s.useful == 1
    out = render(s)
    assert "bybit: 2 rounds, 1 with errors" in out and "1 crashes recorded" in out
