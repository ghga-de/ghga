<!-- rumdl-disable MD013 -->
[![PyPI version shields.io](https://img.shields.io/pypi/v/ghga-service-commons.svg)](https://pypi.org/project/ghga-service-commons/)
[![PyPI pyversions](https://img.shields.io/pypi/pyversions/ghga-service-commons.svg)](https://pypi.org/project/ghga-service-commons/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://www.mypy-lang.org/static/mypy_badge.svg)](https://mypy-lang.org/)
<!-- rumdl-enable MD013 -->

# ghga-service-commons

This Python library serves as a collection of common utilities used by the microservices developed at German Human Genome-Phenome Archive (GHGA).

It collects boilerplate code for common functionalities such as API server setup, authentication and authorization.

This library is primarily intended for internal use at GHGA and should not be seen as a general-purpose microservice chassis.
However, if this library matches your specific needs as well, please feel free to use it.
It is open source.

## Installation

This package is available at PyPI:
<https://pypi.org/project/ghga_service_commons>

You can install it from there using:

```text
pip install ghga_service_commons
```

Thereby, you may specify following extra(s):

- `api`: dependencies needed to use the API server functionalities
- `auth`: dependencies needed for dealing with authentication and authorization
- `metrics`: dependencies needed for `refresh_gauge`, which reports an async source such as a database count as an OpenTelemetry gauge, and `create_counter`, which adds up events inline

`refresh_gauge` reads the source in a background task on the event loop and reports the last value from the gauge's callback, which the OpenTelemetry exporter calls on its own thread.
Open it once, where the service wires up its dependencies:

```python
from ghga_service_commons.metrics import GaugeReading, refresh_gauge


async def read_dead_letters() -> list[GaugeReading]:
    """Count the stored events per topic."""
    by_topic = [{"$group": {"_id": "$topic", "n": {"$sum": 1}}}]
    return [
        GaugeReading(
            value=group["n"], attributes={"messaging.destination.name": group["_id"]}
        )
        async for group in await collection.aggregate(by_topic)
    ]


async with refresh_gauge(
    name="dlqs.dead_letters",
    description="Events stored in the dead letter queue.",
    unit="{event}",
    read=read_dead_letters,
):
    await run_server(app=app, config=config)
```

`read` returns the gauge's current values as `GaugeReading`s: one reading without attributes for a single value, or one per topic as above, with the attributes that tell them apart.
A value missing from the latest read is no longer reported, so it goes absent rather than to 0.
To keep it visible, return an explicit 0 for it.

`create_counter` returns an OpenTelemetry counter for events the service sees, such as the bytes a task processed.
A counter only grows, so add a non-negative amount per event; the amount per event comes back as the ratio of two counters' increases over a time window:

```python
from ghga_service_commons.metrics import create_counter

processed = create_counter(
    name="fis.interrogation.bytes", description="Bytes interrogated.", unit="By"
)
processed.add(file.encrypted_size, {"ghga.storage_alias": file.storage_alias})
```

Both helpers prefix the metric name with `METRIC_NAMESPACE`, e.g. `dlqs.dead_letters` becomes `ghga.dlqs.dead_letters`, which Prometheus shows as `ghga_dlqs_dead_letters`.
A name that already starts with it, followed by `.`, `_`, `-`, `/` or nothing, raises a `ValueError`, since Prometheus would show the prefix twice.

The values only leave the process once a `MeterProvider` is set, e.g. by hexkit's `configure_opentelemetry` with `enable_otel_metrics`.

### Development

This package is a member of the [GHGA monorepo](https://github.com/ghga-de/ghga) and is developed from the repository root rather than on its own.
The repository ships a devcontainer with the whole toolchain: open it in VS Code and run `Remote-Containers: Reopen in Container`, or set the environment up directly with `just sync`.

The usual tasks, run from the repository root (see [ADR-0034](https://github.com/ghga-de/ghga/blob/main/docs/adrs/adr-0034-task-runner.md) for the full recipe list):

```bash
just sync                            # install every member plus the shared dev toolchain
just test libs/ghga-service-commons  # this member's test suite
just lint                            # ruff check + format check across the workspace
```

### License

This repository is free to use and modify according to the [Apache 2.0 License](https://github.com/ghga-de/ghga/blob/main/libs/ghga-service-commons/LICENSE).
