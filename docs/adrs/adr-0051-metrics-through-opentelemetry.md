---
status: accepted
date: 2026-12-15
tags: [backend, deploy]
---

# ADR-0051 — Services export metrics through OpenTelemetry

## Summary

In the context of **services that need metrics, starting with the number of events in the DLQ**

facing **counters that are recorded inline, and gauges whose value lives in a database the exporter cannot await**

we decided for **pushing metrics via OTLP through hexkit's OpenTelemetry setup, and reading async gauge sources in a background task whose cached value an observable gauge reports (`refresh_gauge`)**

and neglected **a Prometheus endpoint per service with `prometheus_client`, and querying the database from the gauge callback**

to achieve **one setup, one collector and one resource for traces and metrics, without an extra port or thread per service**

accepting that **the collector needs a metrics pipeline, aggregation moves to query time, the instrumented libraries' metrics come along, and a gauge reports a value up to one interval old**.

## Details

### Context

The first request was a gauge for the events stored in the DLQ.
A pull request (#220) added a Prometheus endpoint to the DLQ service with `prometheus_client`.
Its collector ran on the scrape thread and had to block on the event loop for the MongoDB count, which deadlocked once a scrape ran on the loop's own thread.
Other services will want metrics too, so the choice belongs in the libraries, not in one service.

hexkit already sets up OpenTelemetry for tracing, configured through the standard `OTEL_*` variables and sending OTLP to a collector.

### Decision

Metrics go through the same OpenTelemetry setup as traces.
`configure_opentelemetry` sets up a `MeterProvider` with the tracing resource when `enable_otel_metrics` is on next to `enable_opentelemetry`; it is off by default.
The provider pushes via OTLP every `OTEL_METRIC_EXPORT_INTERVAL`, 60 seconds unless set.
Services record metrics through the OpenTelemetry API, which hands out no-op instruments while metrics are off.

Every process gets its own `service.instance.id`, which Prometheus sees as the `instance` label, so replicas and workers never share a series.
The common chart adds `k8s.pod.name` to the resource through `OTEL_RESOURCE_ATTRIBUTES`.

Metric names start with `ghga.`, which Prometheus shows as `ghga_`; `refresh_gauge` adds it, while counters and histograms name it themselves.
Attributes follow OpenTelemetry's semantic conventions where one fits, such as `messaging.destination.name` for a topic, and start with `ghga.` otherwise.

Counters and histograms are recorded inline where things happen.
A value read from an async source, such as a database, is reported through `refresh_gauge` from ghga-service-commons (its `metrics` extra).
It is an async context manager that a service keeps open for its lifetime: a task on the event loop awaits the read every interval, 30 seconds by default, and caches the result with its read time, and an observable gauge's callback, which runs on the exporter thread, only reports that cached result.
A read returns `GaugeReading`s, one without attributes for a single value or one per set of attributes, such as one per topic, and each set becomes its own series.
A read that fails or exceeds its timeout, 10 seconds by default, is logged and keeps the previous result.
The gauge reports nothing before the first read and once the result is older than three intervals, so the series goes absent instead of going stale.
A service implements the read as an outbound adapter, typically one MongoDB aggregation that counts the documents of a collection per attribute set, and opens the gauge in its `inject` module.

```mermaid
sequenceDiagram
    participant DB as database
    box Event loop thread
        participant R as refresh()
    end
    participant C as cache (latest)
    box Exporter thread
        participant O as observe()
        participant M as metric reader
    end
    participant X as OTel collector

    loop every 30 s
        R->>DB: await read
        DB-->>R: 5
        R->>C: latest = 5
    end
    loop every 60 s
        M->>O: collect
        O->>C: read latest
        O-->>M: Observation(5)
        M->>X: OTLP push
    end
```

HTTP requests are recorded by contrib's `FastAPIInstrumentor`, which hexkit runs like the other instrumentors.
FastAPI 0.162 brings its own telemetry, on by default, and steps back only when contrib's middleware is in the app.
The instrumentor gets its middleware there by replacing `fastapi.FastAPI`, so a service builds its app from `fastapi.FastAPI` looked up at build time, not from a `FastAPI` it imported earlier.
Otherwise FastAPI's telemetry records that app under other metric names and ignores `OTEL_PYTHON_EXCLUDED_URLS`, which the common chart sets to keep the health probes out.

### Consequences

- The collector needs a metrics pipeline, for example the `prometheus` exporter that a Prometheus server scrapes.
- Every replica reports its own series, so queries aggregate: `sum(rate())` for counters and histograms, `max()` for a gauge every replica reads from the same source.
- Turning metrics on also exports what the instrumented libraries record, such as FastAPI's and httpx's HTTP metrics.
- A gauge lags its source by up to one interval, 30 seconds by default, and each replica runs the read.
- A gauge name can be used once per meter and process, since OpenTelemetry cannot remove a gauge; `refresh_gauge` raises on a second one.
- A series that a read no longer returns goes absent rather than to 0, e.g. a topic whose last dead letter is gone; a read that should show 0 returns it explicitly.
- HTTP metrics keep contrib's older names, such as `http.server.duration`, unless a deployment sets `OTEL_SEMCONV_STABILITY_OPT_IN=http`.
- A service whose app misses the instrumentor still exports HTTP metrics, under FastAPI's names and with the health probes, so the mistake shows on dashboards rather than as an error; a test that checks the instrumentation scope of a request span catches it.
- The endpoint approach of #220 is not taken up again.

### Alternatives

- **`prometheus_client` with an endpoint per service.**
  Every service would need a port, an HTTP server thread and a chart change, next to a second telemetry setup.
  Its collectors are synchronous too, so the database problem stays.
- **Querying the database in the observable gauge callback.**
  The callback runs on the exporter thread and cannot await; bridging into the event loop blocks the exporter and deadlocks when a collection runs on the loop's thread.
- **A synchronous gauge set by the background task.**
  It keeps the last value forever, so a failing read would show an outdated number as current.
- **FastAPI's built-in telemetry instead of `FastAPIInstrumentor`.**
  It records the stable names, with the mount prefix in `http.route`, and needs no class replacement, so no import order can bypass it.
  But it ignores `OTEL_PYTHON_EXCLUDED_URLS` and takes its exclusion only as a callable on the app, which ghga-service-commons would have to set through FastAPI's private config.
  It is the likely next step once that exclusion has a public way in.
