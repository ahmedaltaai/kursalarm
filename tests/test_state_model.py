"""Model check of the alarm state machine (rules.py header), run against the real Service.

Python stand-in for ~/.claude/templates/property-checker.mjs: many random sequences of live ticks
and minute rounds, invariants checked after every step. Seeded, so a failure is reproducible.

States: armed → (beyond) fire → one-shot: fired (final) | repeat: cooling → (back by margin) armed.
Invariants:
  I1  a one-shot alarm sends at most one message, and is inactive afterwards;
  I2  every message is sent at a moment the price was at or past the mark;
  I3  a repeat alarm never sends twice without the price having moved back by the margin
      (0.5 %, so to 99.5 or lower for a mark of 100) in between;
  I4  an alarm that was deleted sends nothing afterwards.
"""

import asyncio
import random

from kursalarm.rules import PRICE_MARGIN
from kursalarm.service import Service
from kursalarm.store import Store

from .fakes import ADMIN, FakeSource, Outbox

PAIR = ("bybit", "BTC/USDT")
MARK = 100.0
PRICES = [97.0, 99.4, 99.6, 99.9, 100.0, 100.4, 102.0]
SEQUENCES = 400
STEPS = 25


def _service() -> tuple[Service, FakeSource, Outbox]:
    source = FakeSource({PAIR: 95.0})
    outbox = Outbox()
    store = Store(":memory:")
    store.ensure_admin(ADMIN)
    svc = Service(store, source, ("bybit",), "bybit", outbox)
    svc.cooldown_s = 0
    return svc, source, outbox


async def _one_sequence(rng: random.Random, repeat: bool) -> None:
    svc, source, outbox = _service()
    words = ["BTC/USDT", "ueber", "100"] + (["wiederholen"] if repeat else [])
    assert (await svc.cmd_alarm(ADMIN, words)).startswith("Alarm 1 steht")
    sent_before = 0
    moved_back = True  # created below the mark, so the first crossing is allowed
    deleted = False
    for _ in range(STEPS):
        price = rng.choice(PRICES)
        action = rng.random()
        if action < 0.05 and not deleted and svc.store.active_alarms():
            svc.store.delete(1)
            deleted = True
            continue
        if action < 0.6:
            await svc.on_tick(*PAIR, price)
        else:
            source.prices[PAIR] = price
            await svc.check_round()
        new = len(outbox.sent) - sent_before
        sent_before = len(outbox.sent)
        if price <= MARK * (1 - PRICE_MARGIN):
            moved_back = True
        if new:
            assert not deleted, "I4: deleted alarm sent a message"
            assert new == 1
            assert price >= MARK, f"I2: message at {price}"
            assert moved_back, "I3: repeat alarm fired again without moving back"
            moved_back = False
            if not repeat:
                assert svc.store.active_alarms() == [], "I1: one-shot still active"
        if not repeat:
            assert len(outbox.sent) <= 1, "I1: one-shot sent twice"


def test_state_machine_invariants_hold_for_random_sequences() -> None:
    rng = random.Random(20261211)

    async def all_sequences() -> None:
        for i in range(SEQUENCES):
            await _one_sequence(rng, repeat=i % 2 == 1)

    asyncio.run(all_sequences())
