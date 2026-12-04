---
paths:
  - "libs/ghga-event-schemas/**"
---

# Rules for `ghga-event-schemas`

An event schema is a contract two services agree on, so changing `ghga-event-schemas` changes a wire format.
Read [docs/architecture/ac-0008-metadata-and-file-journeys.md](../../docs/architecture/ac-0008-metadata-and-file-journeys.md) first: it is how metadata and files flow across the platform, and it says which services a schema sits between.
A day without a time is a `UTCDatetime`, never a `date`, as [the services' rule](../../services/AGENTS.md#service-patterns) says.
