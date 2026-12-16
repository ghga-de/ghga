# Dependency updates

How the repo's dependencies are kept current, and which ones we deliberately keep behind their latest version.

## How dependencies are updated

- **Lockfiles:** the daily `security-scan.yaml` workflow updates `uv.lock` and `pnpm-lock.yaml` within the ranges the members declare.
  The docs toolchain's own lock, `scripts/docs-toolchain/uv.lock`, is outside that scan: `just audit` checks it, and `uv lock --upgrade --project scripts/docs-toolchain` updates it by hand.
- **Base images:** Renovate bumps only the DHI base-image tags, as configured in [renovate.json5](../renovate.json5).
- **Declared ranges** (`pyproject.toml`, `package.json`) and the tool versions in CI, Dockerfiles and the devcontainer are raised by hand, in a pull request.
- **Front-end overrides** of transitive dependencies follow the rules in the [data-portal README](../frontend/data-portal/README.md#dependency-overrides).

## Held-back versions

Pins that can take a comment point here; `package.json` cannot, which is why the front-end holds are only recorded in this file.
Review the table when you look at the weekly Renovate dashboard issue.

| Dependency | Held at | Latest | Why | Lift when | Expected | Checked |
|---|---|---|---|---|---|---|
| `typescript` | ~6.0 | 7.0.2 | `@angular/compiler-cli` and `@angular/build` require `>=6.0 <6.1`, `typescript-eslint` requires `<6.1.0` | All three accept 7 in a stable release | Not announced; stable 22.3 still requires 6.0, `typescript-eslint` 8.74 `<6.1.0` | 2026-12-04 |
| `@ngneat/cashew` | 5.3.0, exact | 5.3.0 | Unmaintained, and its source repository was removed in June 2026, so nobody could review a new release that the daily scan would pick up from a range | The portal no longer uses it | Replacement planned ([#600](https://github.com/ghga-de/ghga/issues/600)) | 2026-12-15 |
| Python | 3.14 | 3.15 | The platform baseline ([ADR-0026](adrs/adr-0026-uv-workspace-source-coupled-libs.md)); every suite and release image runs on it, and `renovate.json5` bounds the base image to it | The team moves the baseline: `.python-version`, `uv.lock`, the members' `requires-python`, and the test bed's `pyproject.toml` and `.ruff.toml` in one change | Team decision | 2026-10-15 |
| Python floor, PyPI lane | `>=3.11` | `>=3.12` | The published libraries and CLIs share one floor, set for external consumers rather than for this workspace ([ADR-0026](adrs/adr-0026-uv-workspace-source-coupled-libs.md)) | Python 3.11 reaches EOL. Raise `requires-python` and the classifiers on every lane member, and drop 3.11 from `TEST_PYTHONS` in `scripts/pypi_members.py` | Python 3.11 EOL: 2027-10 | 2026-10-15 |
| `crypt4gh` | 1.8.6 | 1.8.6 | Bundles libsodium and ships one wheel per Python version, stopping at cp314, so `ghga-service-commons` and `ghga-connector` cannot install on 3.15 — their matrix cells are dropped by `BLOCKED_CELLS` in `scripts/pypi_members.py` | `crypt4gh` ships a cp315 wheel. `just lint` will not catch this; `pypi_members.py --check-blocked-cells` fails on the next CI run and names the three places to edit | Not announced; no release since 2026-05-02 | 2026-10-15 |
| `click`, workspace | 8.1.8 | 8.5.1 | linkml 1.10 (`metldata`, `ghga-validator`) requires `<8.2`; linkml 1.11 changes metldata's validation results, and linkml 1.12 needs `curies>=0.14.6`, which metldata's `curies==0.13.0` pin excludes. So great-docs 0.18, which needs `>=8.2`, is locked apart in `scripts/docs-toolchain/` | metldata runs on linkml 1.11 or later, or drops linkml. Then move great-docs back into a `docs` group in the root `pyproject.toml`, delete `scripts/docs-toolchain/`, revert the `docs-install`, `lock` and `audit` recipes, and drop `ghga-transpiler`'s `click ~= 8.1.0` pin | linkml port planned | 2026-12-14 |

Dates come from the [Angular release schedule](https://angular.dev/reference/releases), the [Node.js release schedule](https://github.com/nodejs/Release#release-schedule) and the [Python release cycle](https://devguide.python.org/versions/).
They are the projects' own estimates and can slip.

### Checking a hold

Most holds are peer-dependency ranges, which a query answers:

```sh
cd frontend/data-portal
pnpm outdated
pnpm view @angular/build@latest peerDependencies
pnpm view @angular/compiler-cli@latest peerDependencies
pnpm view typescript-eslint@latest peerDependencies
```

When a signal has fired, lift the hold in its own change and remove the row.
When it has not, update the `Latest`, `Expected` and `Checked` columns.
Add a row whenever a review decides not to take a version.
