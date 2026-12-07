# Copyright 2021 - 2026 Universität Tübingen, DKFZ, EMBL, and Universität zu Köln
# for the German Human Genome-Phenome Archive (GHGA)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tests for the metrics helpers."""

import asyncio
import logging
from collections.abc import Callable, Iterable, Iterator
from typing import Any, cast

import pytest
from opentelemetry.metrics import CallbackOptions, Meter, Observation

from ghga_service_commons import metrics
from ghga_service_commons.metrics import GaugeReading, create_counter, refresh_gauge

pytestmark = pytest.mark.asyncio

INTERVAL = 0.01


class FakeMeter:
    """Keeps the callback of the one observable gauge created with it."""

    def __init__(self):
        self.created: dict[str, Any] = {}
        self._callback: Callable | None = None

    def create_observable_gauge(
        self, name: str, callbacks=None, unit: str = "", description: str = ""
    ):
        """Remember how the gauge was created and its callback."""
        self.created = {"name": name, "unit": unit, "description": description}
        (self._callback,) = callbacks

    def observe(self) -> list[float]:
        """Collect like the exporter thread does and return the reported values."""
        return [o.value for o in self.observations()]

    def observations(self) -> list[Observation]:
        """Collect like the exporter thread does and return the observations."""
        assert self._callback is not None
        return list(self._callback(CallbackOptions()))


def new_meter() -> tuple[FakeMeter, Meter]:
    """Return a fake meter, both as itself and typed as a Meter for the helper."""
    meter = FakeMeter()
    return meter, cast(Meter, meter)


def counting_read() -> Callable:
    """Return an async read that yields 0, 1, 2, ... on successive calls."""
    counter = iter(range(1000))

    async def read() -> list[GaugeReading]:
        return [GaugeReading(value=next(counter))]

    return read


async def test_reports_last_value_read():
    """The callback reports the latest value, which follows the refresh interval."""
    fake, meter = new_meter()

    async with refresh_gauge(
        name="test.items",
        description="Items.",
        unit="{item}",
        read=counting_read(),
        interval=INTERVAL,
        meter=meter,
    ):
        await asyncio.sleep(0)
        assert fake.observe() == [0]
        await asyncio.sleep(INTERVAL * 5)
        (later,) = fake.observe()

    assert later > 0
    assert fake.created == {
        "name": "ghga.test.items",
        "unit": "{item}",
        "description": "Items.",
    }


async def test_nothing_before_first_read():
    """Until a read has succeeded, the callback reports nothing."""
    fake, meter = new_meter()
    started = asyncio.Event()

    async def read() -> list[GaugeReading]:
        started.set()
        await asyncio.sleep(60)
        return [GaugeReading(value=1)]

    async with refresh_gauge(
        name="test.items", description="Items.", read=read, meter=meter
    ):
        await started.wait()
        assert fake.observe() == []


async def test_failing_read_keeps_previous_value(caplog: pytest.LogCaptureFixture):
    """A failing call is logged, keeps the last value and does not stop the task."""
    fake, meter = new_meter()
    results: list[float | Exception] = [1, RuntimeError("database down")]

    async def read() -> list[GaugeReading]:
        result = results.pop(0) if results else 3
        if isinstance(result, Exception):
            raise result
        return [GaugeReading(value=result)]

    with caplog.at_level(logging.WARNING):
        async with refresh_gauge(
            name="test.items",
            description="Items.",
            read=read,
            interval=INTERVAL,
            meter=meter,
        ):
            await asyncio.sleep(0)
            assert fake.observe() == [1]
            await asyncio.sleep(INTERVAL * 5)
            assert fake.observe() == [3]

    assert "database down" in caplog.text


async def test_slow_read_times_out():
    """A call that exceeds the timeout is abandoned instead of stalling the task."""
    fake, meter = new_meter()
    calls = 0

    async def read() -> list[GaugeReading]:
        nonlocal calls
        calls += 1
        if calls == 1:
            await asyncio.sleep(60)
        return [GaugeReading(value=calls)]

    async with refresh_gauge(
        name="test.items",
        description="Items.",
        read=read,
        interval=INTERVAL,
        timeout=INTERVAL,
        meter=meter,
    ):
        await asyncio.sleep(INTERVAL * 6)
        (value,) = fake.observe()

    assert value > 1


async def test_stale_value_is_not_reported(monkeypatch: pytest.MonkeyPatch):
    """Once the last successful read is older than max_age, nothing is reported."""
    fake, meter = new_meter()
    now = 1000.0
    monkeypatch.setattr(metrics.time, "monotonic", lambda: now)

    async with refresh_gauge(
        name="test.items",
        description="Items.",
        read=counting_read(),
        interval=60,
        max_age=90,
        meter=meter,
    ):
        await asyncio.sleep(0)
        assert fake.observe() == [0]

        now += 90
        assert fake.observe() == [0]

        now += 1
        assert fake.observe() == []


async def test_silent_and_stopped_after_exit():
    """Leaving the context stops the task and silences the callback."""
    fake, meter = new_meter()

    async with refresh_gauge(
        name="test.items",
        description="Items.",
        read=counting_read(),
        interval=INTERVAL,
        meter=meter,
    ):
        await asyncio.sleep(0)
        assert fake.observe() == [0]

    assert fake.observe() == []
    names = [task.get_name() for task in asyncio.all_tasks()]
    assert "refresh_gauge:test.items" not in names


def items_gauge(meter: Meter):
    """Return a gauge named `test.items` on the given meter."""
    return refresh_gauge(
        name="test.items",
        description="Items.",
        read=counting_read(),
        interval=INTERVAL,
        meter=meter,
    )


async def test_same_name_twice_raises():
    """A second gauge with the same name on the same meter raises, even after exit."""
    _, meter = new_meter()

    async with items_gauge(meter):
        with pytest.raises(ValueError, match=r"test\.items"):
            async with items_gauge(meter):
                pass
    with pytest.raises(ValueError, match=r"test\.items"):
        async with items_gauge(meter):
            pass

    _, other_meter = new_meter()
    async with items_gauge(other_meter):
        pass


async def test_same_name_in_other_case_raises():
    """Names are compared like the SDK compares them, ignoring case."""
    _, meter = new_meter()

    async with items_gauge(meter):
        with pytest.raises(ValueError, match=r"Test\.Items"):
            async with refresh_gauge(
                name="Test.Items",
                description="Items.",
                read=counting_read(),
                meter=meter,
            ):
                pass


PREFIXED_NAMES = [
    "ghga.test.items",
    "GHGA.test.items",
    "ghga_test.items",
    "ghga-test.items",
    "ghga/test.items",
    "ghga",
]


@pytest.mark.parametrize("name", PREFIXED_NAMES)
async def test_prefixed_name_raises(name: str):
    """A name that already carries the prefix is refused, in any case."""
    fake, meter = new_meter()

    with pytest.raises(ValueError, match="must not start with"):
        async with refresh_gauge(
            name=name, description="Items.", read=counting_read(), meter=meter
        ):
            pass
    assert fake.created == {}


async def test_default_meter_shares_names(monkeypatch: pytest.MonkeyPatch):
    """Calls without a meter share one set of names, though each gets a new proxy."""
    monkeypatch.setattr(metrics, "_names_by_meter", metrics.WeakKeyDictionary())
    monkeypatch.setattr(metrics, "get_meter", lambda _name: new_meter()[1])

    async with refresh_gauge(
        name="test.items", description="Items.", read=counting_read()
    ):
        pass
    with pytest.raises(ValueError, match=r"test\.items"):
        async with refresh_gauge(
            name="test.items", description="Items.", read=counting_read()
        ):
            pass


def series(fake: FakeMeter) -> list[tuple[tuple, float]]:
    """Return the reported (attributes, value) pairs, sorted, duplicates kept."""
    return sorted(
        (tuple(sorted((o.attributes or {}).items())), o.value)
        for o in fake.observations()
    )


A = (("topic", "a"),)
B = (("topic", "b"),)


async def test_reports_one_series_per_attribute_set():
    """A read returning observations reports each, and drops a series it omits."""
    fake, meter = new_meter()
    first = [
        GaugeReading(value=2, attributes={"topic": "a"}),
        GaugeReading(value=5, attributes={"topic": "b"}),
    ]
    later = [GaugeReading(value=3, attributes={"topic": "a"})]
    reads = iter([first])

    async def read():
        # a generator, as a caller may return one
        return (observation for observation in next(reads, later))

    async with refresh_gauge(
        name="test.items",
        description="Items.",
        read=read,
        interval=INTERVAL,
        meter=meter,
    ):
        await asyncio.sleep(0)
        assert series(fake) == [(A, 2), (B, 5)]
        assert series(fake) == [(A, 2), (B, 5)]  # collected again, not exhausted
        await asyncio.sleep(INTERVAL * 5)
        assert series(fake) == [(A, 3)]


async def test_read_failing_partway_keeps_previous_series(
    caplog: pytest.LogCaptureFixture,
):
    """An iterable that fails while it is read warns and keeps the old series."""
    fake, meter = new_meter()
    results = [
        [
            GaugeReading(value=2, attributes={"topic": "a"}),
            GaugeReading(value=5, attributes={"topic": "b"}),
        ]
    ]

    def failing_partway() -> Iterator[GaugeReading]:
        yield GaugeReading(value=1, attributes={"topic": "a"})
        raise RuntimeError("cursor lost")

    async def read() -> Iterable[GaugeReading]:
        return results.pop(0) if results else failing_partway()

    with caplog.at_level(logging.WARNING):
        async with refresh_gauge(
            name="test.items",
            description="Items.",
            read=read,
            interval=INTERVAL,
            max_age=60,
            meter=meter,
        ):
            await asyncio.sleep(0)
            assert series(fake) == [(A, 2), (B, 5)]
            await asyncio.sleep(INTERVAL * 5)
            assert series(fake) == [(A, 2), (B, 5)]

    assert "cursor lost" in caplog.text


async def test_attributes_changed_after_read_are_not_reported():
    """Changing a reading's attributes after `read` returned leaves the series as read.

    The model is frozen, but its attributes dict is not.
    """
    fake, meter = new_meter()
    reading = GaugeReading(value=2, attributes={"topic": "a"})

    async def read() -> list[GaugeReading]:
        return [reading]

    async with refresh_gauge(
        name="test.items", description="Items.", read=read, meter=meter
    ):
        await asyncio.sleep(0)
        reading.attributes["topic"] = "b"
        assert series(fake) == [(A, 2)]


class FakeCounterMeter:
    """Remembers how a counter was created."""

    def __init__(self):
        self.created: dict[str, Any] = {}

    def create_counter(self, name: str, unit: str = "", description: str = ""):
        """Remember the arguments and return a stand-in counter."""
        self.created = {"name": name, "unit": unit, "description": description}
        return object()


def test_counter_name_is_prefixed():
    """A counter is created with the namespace in front of its name."""
    fake = FakeCounterMeter()

    create_counter(
        name="test.items",
        description="Items.",
        unit="{item}",
        meter=cast(Meter, fake),
    )

    assert fake.created == {
        "name": "ghga.test.items",
        "unit": "{item}",
        "description": "Items.",
    }


@pytest.mark.parametrize("name", PREFIXED_NAMES)
def test_prefixed_counter_name_raises(name: str):
    """A counter name that already carries the prefix is refused, in any case."""
    fake = FakeCounterMeter()

    with pytest.raises(ValueError, match=r"counter name .* must not start with"):
        create_counter(name=name, description="Items.", meter=cast(Meter, fake))
    assert fake.created == {}


def test_counter_on_default_meter():
    """Without a meter, the counter comes from the global MeterProvider."""
    counter = create_counter(name="test.default_items", description="Items.")

    counter.add(1)
