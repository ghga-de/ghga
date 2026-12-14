---
status: current
date: 2026-06-30
amended: 2026-10-19
tags: [build, release, deploy, testing]
related: [ADR-0025, ADR-0026, ADR-0027, ADR-0028, ADR-0031]
---

# AC-0000 — Monorepo architecture overview

> Status: **Implemented**, and kept as the reference for the architecture it describes — the consolidation of GHGA's ~28 actively-maintained repositories into one polyglot monorepo.
> The load-bearing decisions are captured as ADRs under [docs/adrs/](../adrs/), whose [index](../README.md#decisions-adrs) carries their current status, and the step-by-step migration is in [docs/migration/runbook.md](../migration/runbook.md).
> Where a section still reads as a plan, the ADRs are the current answer.
>
> This document describes the repository and its build.
> For how the deployed services behave, read the two current-state references beside it: [ac-0008-metadata-and-file-journeys.md](ac-0008-metadata-and-file-journeys.md) for the metadata and file flows, and [ac-0009-kafka-cascade-map.md](ac-0009-kafka-cascade-map.md) for the event cascades, which the interactive [kafka-cascade-map.html](kafka-cascade-map.html) draws.

## 1. Goals & non-goals

### Goals

- **One repo for all GHGA applications** — Python services, libraries, CLIs, and the Angular front end — with a single, harmonised toolchain built around **`uv`**.
- **Retire the `microservice-repository-template`** and its cross-repo `.template/` file-sync mechanism.
  One toolchain, defined once at the repo root, replaces N synchronised copies.
- **HEAD of the integration branch is always fully integrated.**
  A single `uv.lock` and source-level coupling of internal libraries make this true by construction (see §3.2).
  That branch is `dev` since [ADR-0038](../adrs/adr-0038-branching-strategy.md); `main` carries the latest release.
- **Helm charts are a product of this repo.**
  `helm install ghga` yields a working GHGA, including a local AAI (Life Science Login replacement).
- **Integration testing on Kubernetes** (kind, in CI and inside the devcontainer — ADR-0028) using the same charts, replacing the docker-compose test bed.
- **CI/CD keeps `dev` green** by running the integration tests on proposed changes ([ADR-0038](../adrs/adr-0038-branching-strategy.md); `main` moves only at release time).
- **Independent component lifecycle** preserved *in versioning*: tagging `name/version` releases just that component, and nothing else.
  Not in *timing* — the tag is cut on `main`, so a component's release rides the platform cadence rather than running ahead of it ([ADR-0027](../adrs/adr-0027-versioning-and-release-by-tag.md), decided 2026-09-08).

### Non-goals

- Replacing the application architecture itself (hexagonal services, Kafka event bus, MongoDB/S3/Vault) — that stays.
- Re-platforming production.
  Production keeps its "bells and whistles" (Istio mesh + ingress, Strimzi-managed Kafka, Loki/Prometheus/Grafana).
  This repo produces the **app layer** (incl. app-coupled CRDs); the platform/GitOps layer owns the cluster edge + auth + per-env config (the *hybrid* boundary, see [ADR-0031](../adrs/adr-0031-helm-chart-boundary-hybrid.md)).
- Importing `datahub-test-bed` (different audience) or the retired template.

## 2. Current state (summary)

- ~30 repos under `github.com/ghga-de`, ~25 generated from `microservice-repository-template` and kept in sync via `.template/` + per-repo CI checks.
- `file-services-backend` is already a working Python monorepo (6 services) and is the closest blueprint: it already uses `uv pip compile`, a **single global lock**, near-empty per-service `pyproject.toml`s, per-service versions, one shared `Dockerfile` (ENTRYPOINT swapped per service), and a `get_affected_services` CI matrix.
- Dependency layering: `hexkit` → `ghga-service-commons` / `ghga-event-schemas` → `metldata` → `ghga-datasteward-kit`; `schemapack` → `ghga-transpiler`.
- **Live version skew** today (the problem this repo fixes): services pin `ghga-event-schemas` at `~=12` *and* `~=13` simultaneously; `ghga-datasteward-kit` pins `ghga-transpiler >=2.1.2,<3` while transpiler is already `3.0.0` (unsatisfiable against HEAD).
- Integration today: docker-compose stands up ~20 services (most as a **rest** + **consumer** pair), Kafka+ZooKeeper, MongoDB, 2× LocalStack (S3), Vault, MailHog, an Envoy gateway, OTel collector, a **test OIDC provider**, and a **state-management-service** that resets Kafka/Mongo/S3/Vault between BDD scenarios.

## 3. Target architecture

### 3.1 Repository layout

```text
ghga-monorepo/
  pyproject.toml              # [tool.uv.workspace] members = libs/*, services/*, tools/*
  uv.lock                     # ONE lockfile — the integration contract
  ruff.toml / mypy config     # one toolchain config, repo-wide
  libs/                       # source-coupled internal libraries
    hexkit/  ghga-service-commons/  ghga-event-schemas/  schemapack/  metldata/
    ghga-arcticfreeze/        # deep-freeze helpers, used by schemapack
    ghga-jsonsubschema/       # GHGA fork of IBM/jsonsubschema, used by schemapack
  services/                   # deployable services (FSB's 6 flattened in)
    auth-service/  access-request-service/  dataset-information-service/  mass/
    notification-service/  notification-orchestration-service/  work-package-service/
    well-known-value-service/  dlq-service/  state-management-service/  ghga-registry-service/
    reverse-transpiler-service/  datahub-file-service/
    dcs/ ekss/ fis/ ifrs/ pcs/ ucs/
  tools/                      # CLIs / jobs
    ghga-connector/  ghga-datasteward-kit/  ghga-transpiler/  ghga-validator/  auth-km-jobs/
  frontend/
    data-portal/              # pnpm workspace, its own lockfile (JS toolchain)
  deploy/
    charts/
      ghga-common/            # adopted library chart (Bitnami-common based) + generator
      <per-service charts>/   # generated from ghga-common + workspace metadata
      ghga-demo/              # self-contained umbrella: app + Envoy Gateway + lightweight infra + AAI
  testbed/                    # ex-archive-test-bed: BDD + Playwright, runs vs kind+helm
  docker/                     # shared Dockerfile(s) (+ DHI hardened variant)
  scripts/                    # codegen, lock, affected-targets, migration tooling
  .github/workflows/          # one CI definition for everything
```

Repo→destination mapping for the import is the source of truth in [scripts/migration/repos.tsv](../../scripts/migration/repos.tsv).

### 3.2 Python: uv workspace & dependency model — [ADR-0026](../adrs/adr-0026-uv-workspace-source-coupled-libs.md)

- The repo is **one `uv` workspace**.
  Each lib/service/tool is a workspace **member** with its own `pyproject.toml`.
  A PyPI-lane member carries **its own version**; a platform-lane member declares `0.0.0` and takes the platform version at build ([ADR-0046](../adrs/adr-0046-platform-version-from-tags.md)).
- Internal libraries are consumed **from source**: a consuming member declares `[tool.uv.sources]` with `hexkit = { workspace = true }` (etc.).
  There is **one `uv.lock`**, so exactly one resolved version of every package exists across the whole repo.
  That is what makes "HEAD always integrated" literally true.
- **Consequence (accepted):** a breaking change to a shared lib must be fixed for *all* consumers in the same PR.
  "Independent lifecycle" of a lib means "we can cut a `hexkit` release whenever", **not** "service X may lag on an old `hexkit`".
- **Workspace Python baseline = 3.14** (the services' target).
  The workspace lock resolves for one interpreter.
- **Published libraries keep broad support** (3.11–3.15 today, a floor now uniform across the lane — [ADR-0026](../adrs/adr-0026-uv-workspace-source-coupled-libs.md), amended 2026-10-15).
  Their declared dependency *ranges* stay broad in their own `pyproject.toml`; a **per-package standalone matrix** job (`TEST_PYTHONS` in `scripts/pypi_members.py`) validates the *published* combination.
  So: the workspace lock tests "the integrated combo"; the matrix tests "the published combo".
  Both are required.

### 3.3 Versioning & release — [ADR-0027](../adrs/adr-0027-versioning-and-release-by-tag.md)

The release process in detail is in [releases.md](../releases.md).

- Every component keeps a semver in its `pyproject.toml` (or `Chart.yaml` / `package.json`).
- A push of a git tag **`name/x.y.z`** (e.g. `hexkit/8.4.0`) releases that one PyPI-lane member.
  The version in the tag must match the version that member declares at HEAD (CI validates, as `file-services-backend` already does).
- A push of **`packages/x.y.z`** instead releases every PyPI-lane member whose declared version is ahead of the index, dependencies first.
  The name is reserved and names no component, so the version is a label — nothing checks it against a declared version.
- A push of **`ghga/X.Y.Z`** is the platform lane: *every* image is built from the tagged commit and stamped with that one version (lockstep), internal libs embedded from source rather than resolved from PyPI.
  Services have no release tag of their own.
- Because HEAD is integrated, tagging releases **the integrated HEAD's** version of the component — not an isolated branch.
- Artifact per component kind: libs/CLIs → wheel to PyPI; services → image to the registry; charts → OCI package.
  The umbrella `ghga/<version>` pins a tested set of component versions.

### 3.4 Build & containerisation

- Keep `file-services-backend`'s proven pattern: **one shared multi-stage `Dockerfile`** (plus the DHI hardened variant) under `docker/`, building any service from the workspace; ENTRYPOINT selected per service.
  Images are multi-arch (amd64/arm64) and Trivy-scanned, as today.
- `get_affected_services` generalises to **affected targets** (libs, services, frontend, charts) so CI only builds/tests what a change touches.

### 3.5 Helm — adopt `ghga-common`; app charts + demo umbrella

The charts come from GHGA's `ghga-common` chart system ([ADR-0031](../adrs/adr-0031-helm-chart-boundary-hybrid.md)): the Bitnami-`common`-based library chart and the per-service generator live in `deploy/`, and the generator derives each chart from workspace metadata ([ADR-0033](../adrs/adr-0033-capability-markers-and-placement.md)) plus the member's `chart-values.yaml`.
Routing is Gateway API `HTTPRoute` only; the Emissary paths and the `istio-ext-authz-sync` Job were not carried over.
`devops-kubernetes-hub`, outside this repo, is the GitOps/platform layer. [deploy/README.md](../../deploy/README.md) covers how the charts are generated and tested.

- **App charts (`ghga-common`)** — emit Deployments / Services / ConfigMaps + a **rest/consumer role abstraction** (N Deployments sharing config with distinct `service_instance_id`s) **and the app-coupled CRDs** they already own: `HTTPRoute` (Gateway API), `DestinationRule` (toggle), `NetworkPolicy`, `KafkaUser`/`KafkaTopic` (toggle), plus the secret-consumption shape.
  The GitOps/platform layer owns the **edge** (`Gateway`), the **edge-auth** object, and **per-env** config — the *hybrid* boundary ([ADR-0031](../adrs/adr-0031-helm-chart-boundary-hybrid.md)).
- **`deploy/charts/ghga-demo`** — a self-contained **single-command** umbrella ([ADR-0028](../adrs/adr-0028-self-contained-demo-lightweight-infra.md)) that bundles the **edge** (Envoy Gateway with real ext_authz against the auth adapter, gateway Service on a NodePort — [ADR-0032](../adrs/adr-0032-self-contained-edge-envoy-gateway.md)) and **lightweight infra** as plain in-chart templates: Kafka in KRaft mode (`KafkaUser`/`KafkaTopic` toggled off) and MongoDB on official images, MinIO on Chainguard's build, Vault in dev mode, MailHog and a wiremock SMS gateway.
  The **local AAI** is `mock-oauth2-server` through the `aai` chart ([ADR-0029](../adrs/adr-0029-local-aai-generic-oidc.md)).
  A pre-install **secret-gen Job** writes plain K8s Secrets ([ADR-0035](../adrs/adr-0035-secrets-and-tls.md)), and the data steward is seeded through `auth-service` config.
  This same umbrella **is** the test bed.

**Profiles** are values files layered on the umbrella, in this order:

| File | Adds |
|---|---|
| `values.yaml` | The self-contained demo, pulling released images |
| `values-local.yaml` | Locally built images (tag `local`), demo-sized resources for one kind node |
| `values-artifacts.yaml` | The metldata artifact model, which metldata needs to start; generated by `just testbed-artifacts`, installed by `just up` and `just testbed-up` |
| `values-testbed.yaml` | Test bed: enables `state-management-service` ([ADR-0030](../adrs/adr-0030-state-management-service-testbed-only.md)) and swaps the `aai` chart for GHGA's test OIDC provider |
| `values-mono.yaml` | Optional, last: every Python member on one image, for faster builds (see the [README](../../README.md#image-profiles)) |

**App-chart binding contract** (already met by `ghga-common`; kept as hard requirements):

- pod/service **label + annotation passthrough**;
- **named ports with `http-`/`grpc-` prefixes** and stable Service names;
- **per-workload ServiceAccounts** (Strimzi `KafkaUser` principals / mesh identity bind to the SA);
- the workload `AuthorizationPolicy` binds to the chart's own Service for the ambient waypoint, or selects the pods by the Deployment's labels when it denies all; the chart lists the in-mesh callers and what each may do, the platform layer sets their identities and adds the gateway;
- injectable OTLP / Kafka / Mongo / S3 / Vault / OIDC config; customisable probes;
- secret consumption toggle: Vault Agent (prod) vs env-from-Secret (demo);
- seed/secret-gen **Jobs default to `sidecar.istio.io/inject: "false"`**.

### 3.6 Integration test bed — [ADR-0028](../adrs/adr-0028-self-contained-demo-lightweight-infra.md)

- The BDD + Playwright suite in `testbed/` runs against **the same `ghga-demo` umbrella** a user installs, with the test-bed profiles on top.
  "What you install == what CI tests."
- **Cluster:** kind, created by `just cluster` from `deploy/kind-config.yaml`.
  In CI it runs on the runner; locally it runs inside the devcontainer's own Docker daemon (the docker-in-docker feature), and images reach the node through `kind load`, with no registry.
  The gateway NodePort is published on port 80 and reaches the browser on the host computer through the devcontainer's host networking; what each container runtime needs for that is in `.devcontainer/devcontainer.json`.
- Because the demo edge is **Envoy Gateway**, the gate exercises the **real** Gateway-API routing + Envoy ext_authz path against the real auth-adapter — not a stand-in.
- **`state-management-service`** resets Kafka, MongoDB, S3 and Vault between scenarios.
  It is enabled only by `values-testbed.yaml`, **never** in demo or production ([ADR-0030](../adrs/adr-0030-state-management-service-testbed-only.md)).
- Logins: the suite's auth fixtures create tokens through the test OIDC provider's `POST /login` ([ADR-0029](../adrs/adr-0029-local-aai-generic-oidc.md)).
- Still **not** per-PR: the prod Istio edge-auth CRs, mesh mTLS, and Strimzi specifics — covered in **staging** against the real platform.

### 3.7 CI/CD

- **PR gate**: affected-target lint/type/unit, then a **kind-based integration gate** (`helm install ghga-demo` + the BDD suite).
  This is what keeps HEAD integrated.
- **The long pole** is building ~20 images per relevant change; mitigated by building only *affected* images and pulling last-released tags for the rest, then `kind load`.
- **Release**: tag `name/x.y.z` → publish only that component; `packages/x.y.z` → publish every PyPI-lane member the index is behind on (§3.3).

## 4. Sandbox phase & migration

The monorepo was developed **separately from mainline (`ghga-de`) until cutover** ([ADR-0025](../adrs/adr-0025-consolidate-into-monorepo.md)); what remains of the cutover is listed in the [runbook §7](../migration/runbook.md#7-cutover-checklist):

- Hosted at **`github.com/ghga-de/ghga`** (a new repo, separate from the per-component repos).
  Publish targets are decided and both lanes are live — images and charts to Docker Hub, wheels to PyPI after a TestPyPI rehearsal ([ADR-0027](../adrs/adr-0027-versioning-and-release-by-tag.md)).
- **History-preserving import** via `git filter-repo` (subdir move + boilerplate drop), then a **one-way incremental sync** from mainline until cutover.
  See the [runbook](../migration/runbook.md).

## 5. Key tensions & resolutions

| Tension | Resolution |
|---|---|
| "HEAD always integrated" vs "independent lifecycle" | Source-coupled libs (one `uv.lock`) → integration is structural; *independent lifecycle* applies to **release cadence** (per-component tags), not to consumers lagging on lib versions. |
| Services need 3.14, libs need a broad range | Workspace baseline 3.14; libs keep broad ranges + a standalone per-Python **matrix** job. |
| Self-reliant `helm install ghga` vs prod-faithful tests | One self-contained umbrella with an **Envoy Gateway** edge ([ADR-0032](../adrs/adr-0032-self-contained-edge-envoy-gateway.md)) is **both** the install and the test bed: real Gateway-API routing + real Envoy ext_authz against the real auth-adapter, no external ops. Residual prod-only bits (Istio edge-auth CRs, mesh mTLS, Strimzi) → periodic staging check. |
| App chart portability (Istio prod vs Envoy Gateway demo) | *Hybrid* boundary ([ADR-0031](../adrs/adr-0031-helm-chart-boundary-hybrid.md)): app charts own app-coupled CRDs (HTTPRoute, etc.) with toggles; the edge + edge-auth object live in the GitOps/demo layer and differ per environment. |
| `state-management-service` power | Test-only, values-gated, never in demo/prod. |
| Migrate without disrupting live repos | One-way incremental, history-preserving sync; harmonise only at the root; keep service `src/` aligned with mainline. |

## 6. Open items (tracked, not blocking)

- Envoy Gateway `SecurityPolicy.extAuth` field mapping vs the prod `envoyExtAuthzHttp` header contract (confirm 1:1 on `includeRequestHeadersInCheck`/`headersToBackend`).
- Whether the optional **full-Istio** umbrella profile is worth maintaining for an opt-in higher-fidelity gate, or staging-only is sufficient.
- Observability in the demo (OTLP endpoint target) vs prod Loki/Prometheus/Grafana.

> Resolved since first draft: edge ([ADR-0032](../adrs/adr-0032-self-contained-edge-envoy-gateway.md)), chart boundary and adopting `ghga-common` ([ADR-0031](../adrs/adr-0031-helm-chart-boundary-hybrid.md)), member placement ([ADR-0033](../adrs/adr-0033-capability-markers-and-placement.md)), task runner ([ADR-0034](../adrs/adr-0034-task-runner.md)), secrets ([ADR-0035](../adrs/adr-0035-secrets-and-tls.md)).
