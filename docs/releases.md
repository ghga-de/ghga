# Releases

How a release is cut, built and published: the two lanes, their tags, how versions are stamped, how the PyPI lane decides what to upload, where artifacts go, and how release notes are made.
The decisions behind it are [ADR-0027](adrs/adr-0027-versioning-and-release-by-tag.md) (lanes and tags), [ADR-0033](adrs/adr-0033-capability-markers-and-placement.md) (markers), [ADR-0038](adrs/adr-0038-branching-strategy.md) (branches), [ADR-0037](adrs/adr-0037-image-signing-sbom-provenance.md) (signing) and [ADR-0043](adrs/adr-0043-release-notes.md) (release notes).
The workflows are `.github/workflows/release.yaml` and `pypi-publish.yaml`.

In short: `ghga/X.Y.Z` builds every deployable image and chart from one commit; `name/x.y.z` and `packages/x.y.z` publish PyPI-lane members.
A tag push verifies and builds; publishing is a deliberate step, and so is publishing the release notes.
Everything is tagged on `main`, except release candidates on `dev`.

## Lanes and members

Each member's `[tool.ghga]` markers put it in a lane ([conventions](conventions.md#toolghga-capability-markers)).
`scripts/image_members.py` and `scripts/pypi_members.py` enumerate the lanes from them.

| Lane | Members | Artifacts |
|---|---|---|
| platform | all services, `auth-km-jobs`, `metldata`, the front end, `ghga-datasteward-kit` | images and charts to Docker Hub; datasteward-kit is run from a clone of the tag |
| pypi | `hexkit`, `ghga-service-commons`, `schemapack`, `ghga-arcticfreeze`, `ghga-jsonsubschema`, `ghga-connector`, `ghga-validator`, `ghga-transpiler` | wheels to PyPI |
| none | `ghga-event-schemas` | embedded in the images from source, never published on its own |

## Tags and branches

| Tag | Lane | Cut on |
|---|---|---|
| `ghga/X.Y.Z` | platform release | `main` |
| `ghga/X.Y.Z-rc.N` | release candidate | `dev` |
| `name/x.y.z` | PyPI, that member only (targeted) | `main` |
| `packages/x.y.z` | PyPI, every member behind the index (sweep) | `main` |

`release.yaml` verifies rather than re-tests.
Its `resolve` job routes the tag to a lane from the tag name alone, then checks that the tagged commit is on that lane's branch and has a green CI run.
The branch check tests the branch's **first-parent chain**, not reachability: the release merge and hotfix back-merges make every commit reachable from both branches.
It runs before any code from the tagged tree executes.
For a targeted tag it also checks that the tag matches the member's declared version.

A PyPI version bump lands on `dev` and reaches `main` at the release merge, so component releases wait for the platform release.

## Platform lane

The platform version continues the 15.3 series the charts already carry; the first candidates are `ghga/15.3.1-rc.N`.

A `ghga/X.Y.Z` tag builds **all** images from the tagged commit, with no affected-only shortcut; layer caching keeps unchanged members cheap.
Charts are packaged in the same run and stamped with the same version.

The tag is the only place the platform version is kept: platform-lane members declare the placeholder `0.0.0`, and CI rejects any other ([ADR-0046](adrs/adr-0046-platform-version-from-tags.md)).
Images embed internal libraries from workspace source at that commit, never from PyPI.
`scripts/stamp_platform_version.py` stamps the version after dependencies are installed, so `uv.lock` and member `pyproject.toml` files stay untouched:

- Every workspace member in the image that declares `0.0.0` gets the platform version as its dist-info `Version:`, which services report through `importlib.metadata`.
  In a member's image that is the member and the platform-lane libraries it uses, such as `metldata`; in the mono image, every platform-lane member.
- PyPI-lane libraries in the image get a PEP 440 local suffix, `8.6.0+ghga.17.0.0`: constraints still match, SBOM metadata stays coherent, and PyPI rejects local versions.
- OCI labels `org.opencontainers.image.version` and `.revision`, and the `GHGA_PLATFORM_VERSION` environment variable, carry the version and commit.

### Versions outside a release

Anything not built from a `ghga/` tag derives the platform version from its checkout, by `git describe --tags --match 'ghga/*' --dirty --abbrev=7`:

| Checkout | Version |
|---|---|
| at a tag | `15.3.1`, `15.3.1-rc.8` |
| N commits after a tag | `15.3.1-rc.8+dev.71.44594f5` |
| with local changes | `.dirty` appended to the build part, or `15.3.1+dirty` at a tag |
| no git, no `.git` or no `ghga/` tag | `0.0.0+dev` |

The count and the SHA are build metadata, so the version still sorts as the tag it follows.
The SHA comes without git's `g` and pastes into `git show`; git lengthens it where 7 characters would be ambiguous.
`dev` is not merged back after a release, so until the next candidate it describes itself from the last one.

`just image` and `just image-mono` pass the derived version and commit as build arguments, so a local image is stamped like a release image.
`ghga-datasteward-kit` run from a clone sends the derived version in its User-Agent, and `run.js` shows it in the front end's ribbon under `just fe-dev`.
The CD builds of `dev-images.yaml` use a dev release after the highest `ghga/` tag the merge contains instead, numbered run number × 100 + attempt: `15.3.1-rc.8.dev.19401` for run 194, attempt 1, or `15.3.2-dev.19401` after a final tag (`scripts/platform_version.py --cd`, [ADR-0045](adrs/adr-0045-dev-charts-for-continuous-deployment.md)).

`ghga-datasteward-kit` is not published: stewards run `git clone -b ghga/X.Y.Z` and `uv run ghga-datasteward-kit`, and `uv.lock` at the tag gives the tested combination.

### Candidates and production

`ghga/X.Y.Z-rc.N` runs through the same workflow on `dev` and is deployed to staging.
The production release merges `dev` into `main`, tags `ghga/X.Y.Z` and rebuilds the images; the rebuilt images go to staging once more before production.
Promoting the candidate's digests instead is an open question in ADR-0038.

## PyPI lane

### What gets uploaded

`pypi-publish.yaml` plans the upload against the index, not a git diff: every member whose declared version is above the latest one PyPI serves, dependencies first.
So a bump made weeks ago still goes out, a missed release repairs itself on the next run, and a re-run uploads nothing twice.
A member *behind* the index is skipped, not an error.

The tag sets the scope, passed from `release.yaml` as a mode:

- **targeted** (`name/x.y.z`): that member alone.
  A tag naming a member with nothing to publish fails rather than succeeding as a no-op.
- **sweep** (`packages/x.y.z`): the whole gap.
  The version in the tag is only a label.

### Closure trains

A published tool must not reach the index before a version it needs.
When a member of a tool's internal closure (for `ghga-connector`: `ghga-service-commons`, `hexkit`) is itself a candidate, a sweep uploads it in the same run, dependencies first.
A targeted tag refuses instead and names both ways out: a `packages/` tag, or tagging the dependencies first.
The refusal does not look at pins: an exact pin would give an uninstallable wheel, a range an untested one, and the remedy is the same.

The lane adds no pins and relaxes none; a member's declared constraints are the contract.
A library that changed without a bump does not block a dependant, which resolves it from the index like any consumer.

### Drift gate

CI's `check-pypi-drift` (`scripts/pypi_drift.py`) fails when a member's shipped content changed while its declared version is already on PyPI, so one version never means two contents.
Shipped content is the member's packaged roots plus `pyproject.toml`, `README` and `LICENSE`; tests and internal docs do not count.
It does not reuse `affected_targets.py`, which expands to dependents and repo-wide paths — right for tests, wrong for spending versions.

The check reads the index when it runs.
If a tag publishes the same version between a pull request's run and its merge, the result is stale, and the post-merge run on `dev` fails; the fix is a second bump.

### Published-combo matrix

`check-published-combo` tests each member against PyPI-resolved dependencies across its supported Python range (`TEST_PYTHONS` in `scripts/pypi_members.py`).
An internal dependency is built from the repo only when it is a release candidate, so the tested combination is the one that ships.
It runs after the drift gate, which it depends on.

## Publish targets

- **Images:** `docker.io/ghga/<member>`, pushed with the org's `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`.
  A tag push builds only; publishing is a `workflow_dispatch` against the tag with `push` set.
  GHCR (`ghcr.io/ghga-de/ghga`) holds only the `:dev` and `:updated` scratch tags of `dev-images.yaml` and `security-scan.yaml`.
- **Charts:** OCI artifacts at `oci://registry-1.docker.io/ghga/<chart>-chart`, from the same run and commit as the images.
  The `-chart` suffix avoids colliding with the image of the same name, since Docker Hub paths have two segments.
  Login targets `docker.io`, because only that alias stores credentials where ORAS looks them up.
- **Wheels:** PyPI, rehearsed on TestPyPI in the same run with the same files, both by trusted publishing.
  The `publish` job runs in the `ghga-pypi` environment, whose required reviewers gate it.
  Each index has its own trusted-publisher entry, matched on owner, repository, workflow file and environment.
  Neither upload uses `--check-url`: a rebuilt wheel never matches the index byte for byte.
  `pypi-publish.yaml` has no dispatch trigger of its own, so every publish passes `resolve`.

## Release notes

Each final release of the platform, a library or a tool gets a draft GitHub release ([ADR-0043](adrs/adr-0043-release-notes.md)), generated by `scripts/release_notes.py`.
A release candidate gets none.
A tag that already has a release is left alone.

A release therefore starts with pushing its tag, from the command line or any other git client.
Do not create the release in the GitHub UI: GitHub creates the tag only when that release is published, and the workflow then finds a release it leaves untouched, so the notes are never generated.
Once the workflow has created the draft, edit it.

- `release.yaml` drafts one for a final `ghga/` tag once a dispatch with `push` has pushed its images and charts; the build-only run of the tag push drafts nothing.
  It also tags the companions, the platform-lane members with `notes = true`, now only `ghga-datasteward-kit`, as `name/X.Y.Z` with the platform version and drafts theirs, unless nothing they ship has changed.
  A companion's tag pushed by hand starts a run of its own, which only checks that it tags the commit of `ghga/X.Y.Z`.
- `pypi-publish.yaml` drafts one for each member it uploaded, except for a prerelease version.
  A sweep first tags each of them as `name/x.y.z`, prereleases included, so the next release has a tag to compare with.

The draft lists the pull requests since the previous release of the same name, grouped by commit type; a first release lists those since the first `ghga/` tag.
A final tag without a GitHub release counts as abandoned: deleting a draft abandons its release, and the next release lists its pull requests.
Keep the draft of a library or tool that was uploaded: PyPI keeps the version, and without the draft its pull requests move to the notes of the next one.
For the platform, those are the ones that touched `services/`, `frontend/`, `deploy/` or `uv.lock`; for a library or tool, those that changed its shipped files.
The platform's draft also names each library and tool that changed, with its version and a link to its release; a release tagged after the draft is not linked yet.
Under Database migrations, it lists each service whose `DB_VERSION` changed, with both versions and whether every migration in between can be unapplied.
It also calls out services with irreversible migrations, if applicable, where rolling back would involve a database restore instead of a backward migration.
The `Upgrade:` lines of those pull requests' descriptions ([names](conventions.md#names-branches-prs-commits)) are listed under Upgrade notes, above the lists; `Upgrade: none` is left out.
The script fetches the descriptions with `gh`, so drafting fails if GitHub cannot be reached, while printing the notes locally falls back to the commit messages with a warning; run `gh auth login` first.
A candidate's notes show the same section, so a deployment can be prepared before the final tag.
The summary headings above the lists are left for you to fill in:

1. Open the draft under the repository's releases.
2. Under New features, Changes and Bug fixes, write a few short sentences each for users: no pull request numbers, no minor changes or refactorings, and one item for a feature that spans several services.
   Delete a heading with nothing worth saying, and the hint comments.
   Check Upgrade notes against the charts, config and CLI; edit a line there rather than leave it vague.
3. Publish the draft.

To see the notes before pushing a tag, or to compare with a ref other than the previous tag:

```sh
git tag ghga/15.4.0    # the script needs the tag; delete it with `git tag -d` if you do not push it
uv run --script scripts/release_notes.py ghga/15.4.0 --previous ghga/15.3.1
```

The same command prints a candidate's notes, compared with the previous tag, candidate or not.

## Open at cutover

Listed with the other cutover leftovers in the [runbook §7](migration/runbook.md#7-cutover-checklist): `ghga-datasteward-kit` pins `requires-python` to the workspace baseline, and `auth-km-jobs` moves to `services/`.
