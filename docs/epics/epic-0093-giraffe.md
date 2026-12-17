# Early Data Lifecycle Rollout (Giraffe)

**Epic Type:** Implementation Epic

Epic planning and implementation follow the Epic Planning and Marathon SOP.

**Attention: Please do not put any confidential content here.**

## Scope

### Outline

GHGA so far has no notion of study identity, versioning or replacement.
A submission may in principle carry several studies — the loader silently keeps only the first — and a re-submission mints fresh random accessions with no link back to what it supersedes.
At the same time, file upload and file-to-metadata mapping are welded together by two separate guards in RS.
A Research Data Upload Box only archives once every one of its files carries an accession, and each mapping request must map every active file of the box exactly once.
Active means not cancelled or failed.
Neither the mapping request nor the box has to cover all files of the corresponding study though.
The portal warns about study files left unmapped, but that warning is overridable.
Independently of that, a mapping request against an archived box is refused outright.
Since mapping is the only way to bind an accession to a file and is always addressed to a specific box, that second guard is what makes reusing an already-archived file in a later study impossible: the file's box is by definition archived, so no further accession can ever be bound to anything in it.

The long-term plan solves this with schemapack and dedicated backend services (resource-registry, resource-search, em-transformation-service), where the study is the defining scope of a submission and receives a structured PID.
This epic delivers a smaller step first, on the existing LinkML plus offline `ghga-datasteward-kit` stack, so lifecycle PIDs and study versions are available before those services land.
The design is agreed; this document is its full write-up and fixes the scope and the per-component work.
Read [`docs/architecture/ac-0008-metadata-and-file-journeys.md`](../architecture/ac-0008-metadata-and-file-journeys.md) — the current-state reference for the submission, accession, upload and mapping paths this epic changes — before starting.

### Terminology

`Study PID`: The lifecycle identifier of a study, `GHGA.YY.XXX.V`, for example `GHGA.26.K7Q.2`.

`Block`: Three random base32 characters, drawn to be unique within a scope.
In `GHGA.26.K7Q.2`, the block is `K7Q`.

`Root block`: The block of a study PID (`XXX`), unique within its year.
It's minted with a new root and registered in the accession store under its year; a new version keeps it.

`Year`: The `YY`, the two-digit UTC year the root block was minted in.

`Root`: `GHGA.YY.XXX`, the part of a study PID shared by all versions in its lineage.

`Version`: The `V`, starting at 1 for a new root and raised by one each time the lineage is continued.

`Lineage`: All studies sharing one root, `R.1` … `R.n`.
It can be read from the PIDs alone and never branches, in either direction.
Going back from `R.n`, there is exactly one earlier version in the lineage, `R.(n-1)`, even if that study merged several predecessors.
A legacy accession has no lineage.

`Dataset PID`: The identifier of a dataset, `{study_pid}.DS.ZZZ`, for example `GHGA.26.K7Q.2.DS.M4X`.

`Dataset block`: The block of a dataset PID (`ZZZ`), unique within the lineage.
It only means something together with its root.

`Legacy accession`: An identifier minted under the current flat scheme (`GHGAS`/`GHGAD`/`GHGAF` + random digits).
Not parseable into a root and a version.

`Superseded study`: A study for which a successor has been declared.
Its datasets leave the search index but stay reachable by URL/PID.

`Successor chain`: The forward path from a study to its successor, its successor's successor, and so on.
Single-valued, so it terminates at a unique newest study.

`Merge`: One successor declared as the replacement of more than one predecessor.

`Predecessor`: A study named directly in `supersedes`, via `--replaces` or later `replace-study`.
It can have any root or be a legacy accession.

`Continued predecessor`: The one predecessor whose root the new study takes.

`Ancestry`: All predecessors, followed back transitively across roots and legacy accessions.
Going forward it never branches, because a study is superseded at most once.
Going back it branches at every merge, once for each predecessor.

`Reuse accession`: The prior GHGA file accession a submission puts on a file entity (`reused_accession`) to reuse that file rather than re-upload it.

`File set`: A dataset's files, each identified by its `reused_accession` chain rather than by its accession, since accessions change with every version.

`Ancestry collection`: The metldata collection holding the `predecessor PID -> successor PID` relation, written by the loader and read by the data portal.

`RDUB` / `FUB`: Research Data Upload Box (RS-owned) and File Upload Box (UCS-owned).

### Included/Required

- **One study per submission.** metldata must reject any submission whose metadata contains more than one study — before minting on the `submit` path, surfaced by dskit, and again in the loader rather than silently truncating.
  Every other item below would be ambiguous for a multi-study submission: child accessions derive from *the* study PID, replacement is declared per study, supersede is study-level.
  The test bed's example metadata is currently a single submission containing two studies and must be split as part of this work.
- **Lifecycle PID scheme.**
  Studies and their children must be accessioned as `GHGA.YY.XXX.V`, `{study_pid}.DS.ZZZ` for datasets and `{study_pid}.{alias}` for everything else, minted in metldata with dskit supplying the parameters.
  The root block (`XXX`) is unique within its year, the dataset block (`ZZZ`) within its lineage.
  A dataset whose file set matches a dataset of any version in the lineage must get that version's dataset block back, so within a lineage the same dataset block means the same file set.
  Aliases must be unique across all entities within a study.
- **Legacy accessions keep working, permanently.**
  The scheme is not applied retroactively and there is no re-accessioning migration.
  Both schemes coexist indefinitely in search results, artifact queries and portal URLs, and nothing may assume a predecessor PID is parseable.
- **Steward-declared replacement, two paths.**
  `dskit metadata submit --replaces <exact study PID>` (repeatable, to express a merge) and a new `dskit metadata replace-study <old PID> <new PID>` for two already-submitted studies.
  Both must fail when the named predecessor is already replaced, and when the predecessor's successor chain already reaches the successor.
- **Version derivation on submit.**
  The successor's version depends on what it replaces: with one new-scheme predecessor, that predecessor is the continued predecessor and the successor gets `V = predecessor version + 1` under its root; with no predecessor or a legacy one it gets a new root at `V = 1`; for a merge the steward chooses either one predecessor as the continued predecessor or a new root.
  A new root keeps no dataset blocks, also after a merge, because two predecessors can hold the same dataset block for different file sets, so picking one would be arbitrary.
  Continuity across roots is recorded in `supersedes` and `reused_accession` instead.
- **Three reuse warnings at submit.**
  Override-able confirmations, not errors, all decidable from the submission store without service calls: files reused with no declared predecessor; reused accessions absent from the ancestry; governance (`data_access_policy` and its nested `data_access_committee`) differing per file from what applied before.
  An auto-confirm option must exist, accepting all three warnings without prompting, so scripted submissions do not hang.
- **Supersede recorded and propagated.**
  The metldata loader must mark each named predecessor superseded, emit `searchable_resource_deleted` for the superseded studies' primary-dataset resources so they leave the search index while remaining queryable through the artifacts API, and write the relation into a new ancestry collection with a read endpoint.
  Re-application of the same declaration must be idempotent.
- **"Updated version available" hint in the portal.**
  A superseded study or dataset reached by URL must show a hint linking to the terminal study of its successor chain, resolved from metldata's successor endpoint.
- **Many-to-one accession-to-file relation.**
  RS must accept many accessions bound to one `file_id`, one per study reusing the file, while keeping `accession -> file` single-valued and immutable once bound.
- **Archival and mapping decoupled, dependency inverted.**
  Drop the "all files mapped" archival prerequisite; require instead that a box be archived before its files can be mapped.
- **Study-centric mapping surface in RS and the portal.**
  Mapping is driven by study rather than by a single box: entities carrying a reuse accession bind to the referenced file, and RS reports which other studies already use that file; entities without one are matched by alias/filename against a pool of archived boxes with manual corrections.
- **File admin panel.**
  A steward-only, paginated, filterable listing over every archived file in GHGA — including files archived but never mapped, a population that only comes into existence once archival stops requiring mapping.
- **DINS must key file information by file, not consume it.**
  Retain the per-file registration data instead of deleting it on first merge, serve it to any accession bound to that file however late it arrives, and clear all such accessions when the file is deleted.

### Optional

- **"This study replaced A, B and C" note.**
  The reverse direction of the portal's "updated version available" hint, as a line on `study/:id` rather than a screen of its own, listing direct predecessors only.
  Merges make it meaningful, but nothing depends on it and the forward hint is the user-visible outcome this epic promises.
  It would need the ancestry collection queryable by successor and a second endpoint, `GET /studies/{study_pid}/predecessors`, returning the direct predecessors as an array; `GET /studies/{study_pid}/successor` resolves only the forward direction.

### Not included

- **The schemapack services** — resource-registry, resource-search, em-transformation-service — and the schemapack migration itself.
  This epic is deliberately confined to the LinkML plus offline-dskit stack.
- **Re-accessioning existing studies.**
  Legacy identifiers are never rewritten.
- **Entity-level deprecation.**
  Deprecation is tracked study-level only.
- **Populating RS's `Study.superseded_by_id`.**
  This is a pre-existing, currently unused attribute on RS's `Study` model — it is not introduced by this epic.
  Nothing reads it in this rollout: the portal resolves the successor from metldata's ancestry collection, so propagating a supersede pointer through the events RS consumes would serve no reader.

  *Why RS could not populate it.*
  The only supersede-related signal RS receives is `searchable_resource_deleted`, whose `SearchableResourceInfo` payload carries a dataset accession and a class name — no study PID and no successor, so RS cannot tell which study was superseded, let alone by what.
  RS also writes a study exactly once and has no update path: `LegacyResourceManager.upsert_resource` inserts and swallows `ResourceAlreadyExistsError` deliberately, to avoid resetting `created` and churning the outbox for a study that is embedded in many resources — while a replacement may be declared long after load through `replace-study`.
  And a supersede pointer held in RS would be a second copy of a relation metldata owns, free to drift from ground truth with nothing to reconcile it.

  *When it does get populated.*
  At the handover where RS becomes the owner of study metadata.
  That step includes a backfill against metldata's submission store, and RS taking over the forward-resolving successor endpoint metldata serves today.
- **Changes to `libs/ghga-event-schemas`.**
  See the API section — the design avoids needing any.
- **Changes to `services/mass`.**
  Superseded datasets are hidden by the existing `searchable_resource_deleted` event, which MASS already consumes.
- **A steward search that can still see superseded datasets.**
  There is no retained "hidden" flag; direct URL through the artifacts API is the guaranteed route to a superseded dataset.

## User Journeys

This epic covers the following user journeys.

**Submitting a successor study (offline, dskit):**

1. The submitter prepares the spreadsheet as usual, with **exactly one study**.
   For any file being reused from an earlier study, they put its prior GHGA file accession in that file entity's `reused_accession` instead of providing a new upload.
2. `dskit metadata submit --replaces GHGA.24.ABC.1 …` — repeat the flag to merge several predecessors, omit it entirely for a brand-new study.
   `submit` rejects a multi-study submission or one naming an already-replaced predecessor, mints the study PID and the child accessions, gives a dataset back its dataset block where its file set matches one in the lineage, runs the three reuse warnings for the steward to confirm, carries reuse accessions through untouched, and records the declared replacement.
3. `dskit metadata transform` — unchanged.
4. `dskit load` — unchanged.

   *Or, for two studies already submitted:* `dskit metadata replace-study <old PID> <new PID>`.

**Serving:**

5. Service-side metldata records the declared replacement: each named predecessor is marked superseded, its datasets leave the search track while staying queryable by URL, and the relation lands in the ancestry collection.
6. MASS stops returning the superseded studies' datasets, as a consequence of the deletion events.
7. The portal shows the successor in search.
   Visiting a superseded dataset or study by URL shows an "updated version available" hint, resolved by following the successor chain to its terminal study.

**File mapping (study-centric, in the portal, after archival):**

8. Files are uploaded via the UCS box path and archived, with no mapping required.
   The steward opens the mapping view for a study and works against the archived box(es): entities carrying a reuse accession are bound to that same file and show every study the file already maps to; entities without one are matched by alias/filename against a pool of archived boxes, with manual corrections.

**Browsing archived files (portal, steward-only):**

9. The file admin panel lists every archived file in GHGA, including files archived but not yet mapped to any metadata.

## API Definitions

### RESTful/Synchronous

#### metldata — new

- `GET /studies/{study_pid}/successor`: Resolve the successor chain for a study PID to its terminal study, returning `null` when the study has no successor.
  Must answer for legacy `GHGAS…` predecessors that never had a lineage, and must resolve the whole chain rather than one hop — the response is the newest study, not the direct successor.
  This is the sole online reader of the supersede relation in this rollout.
- `POST /file-governance/query`: Return the governing `data_access_policy` and its nested `data_access_committee` for a batch of file accessions.
  POST rather than GET because a batch is one page of the file admin panel and can outgrow a URL; HTTP `QUERY` would fit but is not yet safe to rely on.
  Called by RS, not by the portal.

#### RS — new

- `GET /files`: Steward-only, paginated, filterable listing over all archived files.
  Each row carries the file UUID, its GHGA accession(s), whether it is mapped, the study/studies those accessions belong to, and the originating upload box.
  Filtering by mapped/unmapped state and by box is required.
  The governance columns are served here too, composed by RS from metldata (below).
  Legacy files that never came through an upload box have no box — that field is empty rather than omitted, and the response must not assume a box exists.
- `POST /studies/{study_id}/file-ids`: Submit an accession map for a whole study.
  This is a new, study-scoped endpoint that **fully replaces** `POST /upload-boxes/{box_id}/file-ids`; the per-box endpoint is removed, not kept alongside.
  One request carries all the file IDs being mapped for the study, whichever archived box each file was uploaded into, so mapping is no longer confined to a single box.
  It mirrors the existing `GET /studies/{study_id}/file-ids`, giving the mapping tool a read and a write on the same study-scoped path.
  For entities carrying a reuse accession the response must include the list of studies the referenced file already maps to.

  The validation rules move here from the endpoint it replaces:
  - Must no longer reject a map containing duplicate `file_id` values — that check is what enforces the current 1:1 relation and is exactly what relaxes.
  - Must no longer require the map to cover every active file in a box.
  - Must **invert** the archived-box guard: `store_accession_map` currently returns an `AccessionMapError` with `error_type="archived"` when the box is archived; the new endpoint must instead require every box it maps into to be archived and reject an unarchived one.
  - Must keep rejecting an accession already bound to a different `file_id` or study.

#### RS — unchanged

`GET /upload-boxes/{box_id}/uploads` stays box-scoped and is not replaced.
It serves the box detail page as well as mapping, and nothing about listing one box's uploads becomes wrong under the new model — the mapping tool simply calls it once per archived box it is working against.

#### RS — changed

**`PATCH /upload-boxes/{box_id}`** -> Update box state:

- The `locked -> archived` transition will no longer require every file to carry an accession.
  Archival will only require that no files are in `init` or `inbox` state at the UCS level.

#### dskit — CLI surface

- `dskit metadata submit --replaces <exact study PID>` — repeatable; names the exact PID, which may be a legacy accession, not a root.
- `dskit metadata submit --yes` (or equivalent) — auto-confirm option; accepts all three reuse warnings without prompting.
- `dskit metadata replace-study <old PID> <new PID>` — new command.

### Payload Schemas for Events

**No changes to `libs/ghga-event-schemas` are required.**

- *The declared replacement* stays inside metldata — recorded on the submission record and in the ancestry collection, read from there by the portal.
  No supersede pointer is added to `MetadataDatasetOverview` or `SearchableResource`.
  Hiding superseded datasets travels on the existing `searchable_resource_deleted` event.
- *The many-to-one file relation* already fits `FileAccessionMapping`, which is emitted per accession carrying its `file_id`.
  *N* accessions on one file simply produce *N* events.
  WPS stores and deletes by accession and is unaffected.

DINS is the exception, and its change is a service change rather than a schema change: its `PendingFileInfo` merge is keyed by `file_id` and **consumes** the record, so a second accession mapped later finds nothing to merge.

Should RS later need `superseded_by_id` populated, that is the point at which a field gets added.
Keep any such change additive, and mind that this monorepo is source-coupled to a single schema version — all consumers see the same one.

### Configuration

Proposed new config fields.
All must have safe defaults.

```python
# services/ghga-registry-service — file admin listing
max_file_listing_page_size: int = 1000     # matches the existing upload-listing cap
```

The parts of the PID scheme are constants in `ghga_service_commons.utils.accessions`, not config fields: the study PID prefix `GHGA`, the dataset marker `DS`, the block length of 3 for root and dataset blocks (32**3 = 32,768 roots per year and datasets per lineage) and the base32 alphabet.
They build persistent identifiers, and the services validate accessions against the same constants, so a deployment must not be able to change them.
The base32 alphabet is RFC 4648 (`[A-Z2-7]`, no `0/1/8/9`).
Extending it later is possible in principle — already-minted PIDs stay valid, since a longer alphabet only adds sequences that were never used.
Removing or reassigning characters is not, as that can invalidate PIDs already minted.

## Additional Implementation Details

**Land in this order.**
One-study enforcement and the first part of the PID scheme are on `dev` already (#455): a new root at `V = 1`, with dataset blocks unique within the study.
The rest collects on `dev_edlc` in this order: version continuation and declared replacement on `submit` (#623); dataset blocks unique within the lineage; the reuse accession together with the file-set match; then declared replacement end to end, together with the portal's "updated version available" hint.
`dev_edlc` is merged into `dev` only once all of these are done.
The DINS retain-instead-of-consume fix is independent of all of these and can land at any point.
The monorepo builds on `reused_accession` before the published metadata model has it, so data stewards and submitters meet the slot only once reuse works.
Adding the slot to a model moves the artifact payloads and the test bed's expected artifacts with it.

**Develop the archival/mapping inversion on one branch and cut over in a single step.**
That strand is the RS cardinality relaxation, the archival inversion, the study-centric mapping endpoint, and the portal's mapping rework.

**The file admin panel lands after the cutover.**
"Files archived but never mapped" only comes into existence once the inversion ships.

---

### metldata — accession scheme and accession store

`AccessionRegistry` (`libs/metldata/src/metldata/accession_registry/accession_registry.py`) mints a flat `prefix + random numeric suffix` per resource type from `prefix_mapping`.
It will be replaced or augmented by a lineage-aware accessioning path that, given the continued predecessor if there is one, the aliases and the dataset file sets, produces the structured PIDs:

1. Mint the study PID: with a continued predecessor, keep its root and set `V = predecessor version + 1`; otherwise mint a new root, drawing a root block against the current year's bucket, at `V = 1`.
2. Mint `{study_pid}.DS.ZZZ` per dataset: where the dataset's file set matches a dataset of any version in the lineage, reuse that dataset block, else draw a new one within the lineage.
   A new root has no earlier versions, so all its dataset blocks are new.
3. Mint `{study_pid}.{alias}` for every other entity.

The file-set match compares against every version of the lineage, `R.1` … `R.n`, not just the continued predecessor.
The cost is reading every version's file sets.
In return the invariant is clean: within a lineage, the same dataset block means the same file set.
An empty file set never matches, so a dataset without files always gets a new dataset block.
Within a study, a file may belong to one dataset only.
Two file entities hold the same file when their `reused_accession` chains lead back to the same accession.
metldata must check this before minting, since the loader's check in `load/validate.py` compares literal accessions and runs only after minting.

The file-set match is scoped to the lineage, never to the ancestry, merge or not.
The dataset PID contains the study PID, so its root already makes it unique everywhere, and the same dataset block under different roots means nothing.

Minting a new block — a root block within a year, a dataset block within a lineage — proceeds as:

1. Draw a random block and check it against the bucket, up to 100 attempts.
   The attempt count is a constant, not a config field.
2. If all 100 attempts collide, gather the blocks still unused in that bucket and pick one at random.
3. Raise an error only if that list is empty.

`AccessionStore` (`accession_store.py`) will be restructured by year, keyed by `YY`, so "is this root block free this year" is a lookup in that year's bucket rather than a linear scan over every accession ever minted.
It also keeps the dataset blocks of each root, so a new one can be checked against the whole lineage.
The dataset blocks minted so far are only in the submission store and must be added from there.
It keeps a flat list alongside for legacy-scheme accessions, which have no year to bucket by and stay reserved forever.
The store is an index, not the authority — it must be rebuildable from the submission store if lost.

The **submission store is the accession source of truth**: it records each study's assigned PIDs next to its metadata and its predecessors.
The new version follows from the predecessor's PID alone, but checking that the predecessor exists and is not already replaced reads the stored predecessors.
The accession store ensures that a new dataset block is unused in its lineage.
The file-set match reads the stored metadata of every version of the lineage, and that of any study a reuse chain passes through.

#### Work to be performed

- [ ] Validate the submission before minting — exactly one study, aliases unique across all entities of the study, each file in one dataset of the study only, compared by `reused_accession` chain — naming the offending studies or entities and minting nothing on failure
- [ ] Add the lifecycle accessioning path alongside `AccessionRegistry`, with the PID scheme constants above
- [ ] Restructure `AccessionStore` into per-year buckets, the dataset blocks per root and a flat legacy list, and add the dataset blocks the submission store already holds
- [ ] Extend the submission record to carry the assigned PIDs and the predecessors
- [ ] Resolve the declared predecessors on both declaration paths — `submit`, before minting, and `replace-study`, which mints nothing: reject an already-replaced predecessor and a cycle-closing declaration
- [ ] Compute dataset file sets and match them against every version of the lineage for dataset block reuse
- [ ] Compute all three reuse findings dskit prompts on: reuse declared without a predecessor, reused accessions absent from the ancestry, and governance drift via the shared traversal, each naming what it found
- [ ] Add tests covering: PID format; per-year root block uniqueness; the random path, the fallback to picking from the unused blocks, and the error on a full bucket; lineage-scoped dataset block uniqueness; version continuation from a new-scheme predecessor; new root from a legacy predecessor; dataset block reuse from the continued predecessor and from an earlier version of the lineage, and a miss; a merge reusing dataset blocks from the continued predecessor's lineage only; a new root after a merge keeping no dataset blocks; alias-uniqueness violation surfaced as an error; multi-study submission rejected before any PID is minted; a file in two datasets of one study rejected before any PID is minted, with the same reused accession and through a chain; two datasets without files getting different dataset blocks; an already-replaced predecessor rejected on both declaration paths; a cycle closed via `replace-study` rejected; each of the three reuse findings computed, with the accessions and committees it names

---

### metldata — declared replacement, ancestry, and the loader

The declared relation `predecessor PID -> successor PID` is **received, never computed**.
No PID parsing is involved in deciding supersede, since a predecessor may be a legacy accession with no version at all. metldata must enforce that each study is replaced by at most one successor, so the successor chain stays single-valued.
The reverse is unconstrained: several studies may name the same successor, which is how a merge is expressed.

It is persisted in two places for two readers:

1. **On the submission record**, so the declared relation and the metadata it describes stay one object.
   This is what metldata's offline checks read for version continuation, ancestry resolution and the cycle check.
2. **In a new server-side ancestry collection**, written by the loader, exposed through `GET /studies/{study_pid}/successor`.
   This is what the portal hint resolves against.

`load/collect.py` currently takes `content["studies"][0]["accession"]` for publishable artifacts and silently discards any further studies.
It must assert a single study and fail loudly.
The submit path rejects multi-study submissions upstream, but the loader is a separate trust boundary — reachable over HTTP by anything holding the loader token — and must not depend on that.

The loader (`load/api.py`, `load/load.py`, `load/event_publisher.py`) must apply the replacement carried in the payload:

1. Mark each named predecessor superseded by the successor.
2. Emit `searchable_resource_deleted` for the superseded studies' primary-dataset resources, so they leave the search track.
   The artifacts must stay in Mongo and queryable through the artifacts API — hidden from search must not mean deleted or unreachable.
3. Write the relation into the ancestry collection.
4. Reject a declaration whose predecessor is already replaced.
5. Reject a declaration that would close a cycle, and bound the chain walk in `GET /studies/{study_pid}/successor` by a hop limit.
   metldata checks this offline on both declaration paths, but the loader is a separate trust boundary and the endpoint is what fails to terminate if a cycle ever reaches the ancestry collection.

Re-application of the same declaration must be idempotent, and a `replace-study` declaration must produce the same three effects as one arriving with a successor's artifacts.
That second path is easy to miss: supersede status can change without any new artifacts being loaded.

**Governance resolution lives here too.**
The file → dataset → `data_access_policy` → `data_access_committee` traversal is written **once**, as a function in `libs/metldata` parameterised over the metadata representation, so the submit path calls it offline against the submission store and the loader calls it against artifacts.
The sharing is at function level, not endpoint level: warning 3 asks a historical question ("what applied before?"), the admin panel a current one ("what applies now?").
The loader denormalises the result into an accession-keyed governance collection, mirroring the ancestry collection above; governance only changes at load, so precomputing costs no freshness.
`POST /file-governance/query` serves that collection to RS.

#### Work to be performed

- [ ] Persist the declared replacement on the submission record, enforcing that each study is replaced by at most one successor
- [ ] Add the ancestry collection and its loader write path
- [ ] Add `GET /studies/{study_pid}/successor`, resolving a full chain (e.g. the chain a->b->c resolves to c for a) and returning `null` when there is no successor, including for legacy predecessors, and bounding the walk by a hop limit
- [ ] Reject a cycle-closing declaration in the loader as well, not only in the offline checks
- [ ] Replace the `studies[0]` truncation in `load/collect.py` with a hard assertion
- [ ] Apply supersede in the loader: mark, emit deletions, write ancestry
- [ ] Handle the `replace-study` path through the same code
- [ ] Add the `reused_accession` property to the metadata model's file classes, and regenerate the artifact models
- [ ] Add the governance traversal function, parameterised over the metadata representation, and call it from both the submit-path reuse findings and the loader
- [ ] Add the governance collection, its loader write path, and `POST /file-governance/query`
- [ ] Add tests covering: idempotent re-declaration; already-replaced predecessor rejected; legacy predecessor; merge with several predecessors; chain resolution over more than one hop; superseded artifacts still retrievable through the artifacts API after the deletion event; a cycle-closing declaration rejected, and the successor endpoint terminating on a chain that was cycled into the collection behind the loader's back; the traversal function giving the same answer offline and against artifacts for the same input

---

### dskit — replacement declaration and the warning surface

The checks in this section run in the same process as `dskit metadata submit`, but they are metldata's code: dskit imports it, as it already does for minting.
What they read is metldata's existing submission store — per previously submitted study, its PID, the studies it declares it replaces, and its submitted metadata.
Since the store holds metadata only, nothing here resolves a reuse accession to a physical file.

The store lives on the data steward VM, which is the trusted source and its durability is not a lifecycle concern here.

Both declaration paths must fail when:

1. the named predecessor is already replaced — a study may be replaced only once, so each superseded study has exactly one successor while a successor may have many predecessors;
2. following the predecessor's successor chain already reaches the successor.
   Rule 1 alone does not prevent this: after `A -> B`, a steward correcting a mistake with `replace-study B A` passes rule 1 and closes a cycle, after which "follow the chain to the newest study" never terminates.

The three reuse warnings are all computed from submitted metadata alone:

| # | condition | steward sees |
|---|---|---|
| 1 | the study reuses files but declares no predecessor | warning + confirm |
| 2 | the study declares predecessor(s), but some reused file accessions occur nowhere in its ancestry | warning + confirm, naming the offending accessions |
| 3 | for the reused files, the `data_access_policy` — including its nested `data_access_committee` — reachable via their dataset(s) does not match what applied before | warning + confirm, naming the committees that would gain authority |

Check 3 must compare **content, never accessions or aliases**.
The comparison is per file, since a file may sit in datasets with different policies.
It resolves governance through the shared `libs/metldata` traversal function, called here against the submission store.

The case check 3 exists for is a file becoming subject to *additional* DACs — a governance change — so the message must name the committees that would gain authority.

Note that the "reused file must belong to my own lineage" rule is deliberately **not** implemented anywhere.
A merge's ancestry spans several roots and legacy accessions, so there is no single lineage to validate against, which is why the judgement moves offline into these warnings.
The ancestry isn't enforced either: warnings 1 and 2 ask for confirmation but never refuse.
`replace-study` can link a study to its predecessors after submission, so at submit time its ancestry may be incomplete.

**Where these rules live.**
They are metldata's, not dskit's: each one reads the submission store, walks the ancestry or knows the GHGA metadata model, which is what metldata's accessioning path already does for version continuation and the dataset block match.
Hence metldata validates, resolves and returns findings; dskit is the CLI that renders them, prompts, applies the auto-confirm option and either aborts or lets the operation proceed.
Both declaration paths run the same resolution, on `submit` ahead of minting and on `replace-study`, which mints nothing.

#### Work to be performed

- [ ] Add repeatable `--replaces` and, for a merge, the prompt choosing the continued predecessor or a new root
- [ ] Add `metadata replace-study <old PID> <new PID>`, running the same predecessor resolution as `--replaces`
- [ ] Render the validation failures as CLI errors, naming what metldata reported: multi-study, duplicate alias, a file in two datasets, already-replaced predecessor, cycle closure
- [ ] Prompt for the three reuse warnings reported by metldata, plus the auto-confirm option
- [ ] Carry reuse accessions through the submission untouched
- [ ] Add tests covering: the merge prompt, both answers; each warning firing and being overridden; auto-confirm accepting all three; each validation failure surfacing with the names metldata reported

---

### RS — cardinality, archival inversion, mapping surface, admin panel

**Relaxing the accession-to-file relation needs no schema change or migration.**
`FileAccession` in RS is already keyed by `pid` with `file_id` as an ordinary nullable field, so many accessions pointing at one file already fit the store.
What enforces 1:1 today is in `store_accession_map`: the duplicate-`file_id` check plus the "every active file in the box must be mapped" check together force each submission to be a bijection over the box's files.
Those two are what relax.

**Keep** the per-accession guard in `FileController.map_accessions_to_file_ids` that rejects re-binding an already-mapped accession to a different `file_id` or study.
That is the single-valued `accession -> file` direction the design preserves.

**The archival/mapping dependency inverts, it is not removed.**
Remove the requirement that every active file carry an accession, so a box can be archived with no mapping at all — archival then only requires no `init`/`inbox` files at the UCS level.
Conversely, `store_accession_map` currently rejects archived boxes; that guard inverts to *require* the box be archived.

**Study-centric mapping surface.**
Mapping becomes driven by study rather than by a single box.
`POST /upload-boxes/{box_id}/file-ids` is replaced by `POST /studies/{study_id}/file-ids`, which takes one accession map for the whole study regardless of which archived box each file was uploaded into.

- **Reuse-referenced files** — for each file entity carrying a reuse accession, bind the new entity's accession to that file's `file_id` and report the list of studies the file already maps to.
  Getting `reused_accession` as far as RS needs no `libs/ghga-event-schemas` change, since `SearchableResource.content` is an untyped `dict` — but it is not free either.
  RS consumes that content through `_LegacyResourceContent`, whose `files` is a flat list of accession strings (`rs/core/legacy_resources.py`), so a per-file reuse accession has nowhere to ride today.
  The embedded content's `files` aggregation and RS's parsing of it have to widen, and to ship together: content that no longer validates is dropped with nothing but a warning (`legacy_resources.py`).
  RS still verifies that the referenced accession exists and is mapped.
  There is **no same-lineage validation here** — that judgement was made offline at submit time.
- **Unreferenced files** — let the steward add a pool of archived boxes as candidates, then map by alias/filename with manual corrections, against the post-archival box/file inventory.

**File admin panel API.**
Because files can now be archived without ever being mapped, no existing surface is keyed to find them.
`GET /upload-boxes/{box_id}/uploads` is file-first but scoped to one named box, and returns UCS `FileUpload` records that carry no accession, so it cannot say whether a file is mapped.
`GET /studies/{study_id}/file-ids` is accession-first, so a file with no accession never appears — that endpoint surfaces the opposite population, accessions still awaiting a file.
A steward will use the file admin panel to view the information:

| field | source |
|---|---|
| GHGA accession(s) — plural | `FileAccession` rows for that `file_id` |
| file UUID (`file_id`) | UCS `FileUpload` |
| mapped / unmapped | derived — whether any `FileAccession` row points at this `file_id` |
| study/studies | `FileAccession.study_id` per accession |
| governing `data_access_policy` + nested `data_access_committee` | resolved by metldata, fetched per page by RS (below) |
| upload box | the RDUB/FUB the upload belongs to |

**metldata resolves governance, RS serves it, the portal only renders it.**
RS calls `POST /file-governance/query` with the accessions on the page and composes them into the rows it returns, so `GET /files` is complete on its own.
The portal does no joining.
This keeps the panel's contract stable: it is written once against `GET /files` and does not change when ownership moves.
RS already makes synchronous calls to sibling services, so the pattern is established.
A metldata failure must degrade the governance cells only — the listing itself still returns.
Responses should be cached, since governance changes only at load.
An archived-but-unmapped file carries no accession and so has no governance to resolve: those cells are empty, which is a different state from a degraded cell and must read differently in the panel, since that population is the reason the panel exists.

Since a file may back several accessions across several studies, and those accessions may sit in datasets with different policies, the column can legitimately show more than one policy for the same physical file.
That is precisely the situation warning 3 exists to make deliberate, which makes this panel its audit trail.

This arrangement is interim by design.
Once RS owns study metadata it resolves governance internally and the metldata client, the cache and the degradation path all disappear — with the `GET /files` contract unchanged.
Same shape as the `superseded_by_id` handover under "Not included".

**RS is a consumer of supersede status, not its author.**
The steward authors the relation and metldata records and propagates it.
`superseded_by_id` is left unset in this rollout, as recorded under "Not included".

#### Work to be performed

- [ ] Add `POST /studies/{study_id}/file-ids`, taking one accession map for the whole study across archived boxes, including the "already maps to studies X, Y" report
- [ ] Remove `POST /upload-boxes/{box_id}/file-ids` once the new endpoint is in place
- [ ] Carry the relaxed rules over into the new endpoint: no duplicate-`file_id` check, no "all active files mapped" check, and the archived-box guard inverted to require archival
- [ ] Remove the accession requirement from `_check_archival_prerequisites`
- [ ] Keep and test the re-binding guard in `FileController.map_accessions_to_file_ids`
- [ ] Widen the embedded content's `files` aggregation and `_LegacyResourceContent` together so `reused_accession` reaches RS at all, keeping the two in step
- [ ] Verify the accession named in `reused_accession` is itself mapped, since the new accession copies its `file_id`
- [ ] Add the paginated, filterable archived-file listing
- [ ] Add the metldata governance client with caching, composing the governance columns into the listing rows, degrading those cells alone when metldata is unavailable
- [ ] Add tests covering: N accessions on one `file_id`; re-binding an accession rejected; archiving a box with zero mappings; mapping against an unarchived box rejected; mapping against an archived box accepted; listing a file with no box (legacy); listing an archived-but-unmapped file; filtering by mapped/unmapped and by box; a metldata outage leaving the listing intact with only the governance cells degraded; an unmapped file's governance cells reading as empty rather than as degraded

---

### DINS — retain per-file information instead of consuming it

IFRS announces a file's size, checksum and storage alias once, at archival.
DINS treats that as a one-time hand-off: it parks the payload as a `PendingFileInfo` keyed by `file_id`, merges it into the first accession that claims it, and then deletes the pending record.

Under file reuse a second accession is mapped much later, IFRS never re-announces, and nothing is left to merge.
The dataset page then shows blank size and checksum indefinitely, with only a "still waiting for `FileInternallyRegistered`" log line to explain it.

DINS must therefore:

1. Retain the per-file record rather than deleting it after the first merge.
2. Serve it to any accession bound to that file, however late that accession appears.
3. Clear all such accessions when the file is deleted.
   `delete_file_information` currently resolves a `file_id` to a single accession via `find_one` and deletes only that one.

#### Work to be performed

- [ ] Stop deleting the per-file record after a successful merge
- [ ] Merge the retained record into every later accession bound to the same `file_id`
- [ ] Make `delete_file_information` clear every accession bound to the file, not just the first
- [ ] Add tests covering: two accessions mapped to one file, the second arriving long after the registration event, both serving size and checksum; deletion clearing both; the existing single-accession path unchanged

---

### MASS — no change required

MASS is event-driven and does no diffing, so hiding superseded datasets is achieved entirely by the upstream deletion signal: when a replacement is declared, the superseded studies' datasets receive `searchable_resource_deleted` and drop out of the index.
This now also has to fire for a `replace-study` declaration, not only as part of loading a successor's artifacts — that is a metldata obligation, not a MASS one.

There is no retained "hidden" flag and no steward search that can still see superseded datasets.
They remain reachable by direct URL through the artifacts API, which is the only guaranteed route to them once they leave the index.

#### Work to be performed

- [ ] Confirm by integration test that a declared replacement removes the predecessor's datasets from search while leaving them retrievable by URL

---

### data portal — hint, mapping rework, admin panel

- **"Updated version available" hint.**
  On `dataset/:id` and `study/:id`, detect that the entity belongs to a superseded study and render a hint linking to its successor, following the chain to the terminal study.
  The successor is resolved from metldata's successor endpoint; RS is not involved.
  Because merges exist, the hint may lead from several old studies to the same successor.
- **Study-centric mapping UI.**
  Rework `frontend/data-portal/src/app/upload/features/upload-box-mapping/` and its services from box-centric to study-centric: select a study; show confirmed reused-file entities together with the "already maps to studies X, Y" information; for unmapped entities let the steward choose a pool of archived boxes and map by alias/filename with manual corrections, reusing today's matching UX.
  Remove the submit-map-then-archive coupling — archival becomes an independent action.
- **Reused-file view.**
  Surface, in the mapping view, which entities are satisfied by a prior GHGA accession and which still need a physical file.
- **File admin panel.**
  A browsable table over every archived file, backed by the RS listing.
  The governing `data_access_policy` and nested `data_access_committee` arrive as part of that listing — the portal renders them and joins nothing itself, and does not call metldata for this view.
  The box column is empty for legacy files that never came through a box.
  This is the only place an archived-but-unmapped file becomes findable.
  Expect it to be used to *find* the files a later mapping pass needs, so filtering by mapped/unmapped and by box matters more than presentation.

#### Work to be performed

- [ ] Resolve and render the "updated version available" hint on `dataset/:id` and `study/:id`
- [ ] Rework `upload-box-mapping/` and its services from box-centric to study-centric
- [ ] Remove the submit-map-then-archive coupling; make archival an independent action
- [ ] Distinguish reuse-satisfied entities from those needing a physical file
- [ ] Build the file admin panel with mapped/unmapped and box filters, rendering the governance columns as served and showing degraded cells when RS could not resolve them

---

### Test bed

The integration test bed's example metadata is a **single submission containing two studies** — `STUDY_A` and `STUDY_B`, mapped to separate upload boxes.
It exercises exactly the case this epic forbids and must be split into two submissions.

Feature files referencing the two studies and needing review: `202_upload_completed.feature`, `320_search_datasets.feature`, `350_combined_browsing.feature`, `502_data_portal_uploads.feature`.

#### Work to be performed

- [ ] Split the example metadata into two single-study submissions
- [ ] Update the affected feature files and their step implementations
- [ ] Add a scenario covering a superseded study: absent from search, reachable by URL, hint shown
- [ ] Add a scenario covering file reuse across two studies end to end, including DINS serving size and checksum for the later accession

## Cross-cutting invariants to preserve

- **One study per submission** — metldata's pre-mint validation on the `submit` path, asserted again in the loader.
- **Aliases unique within a study** — the same pre-mint validation; child accessions derive from the alias.
- **Within a lineage, the same dataset block means the same file set** — metldata's minting path, matching every version of the lineage; a new root keeps no dataset blocks.
- **A study is replaced at most once** — metldata, on both declaration paths; keeps the successor chain single-valued.
- **The successor relation is acyclic** — metldata walking the chain in the submission store on either declaration path, with the loader rejecting a cycle-closing declaration and the successor endpoint bounded by a hop limit, so a cycle reaching the ancestry collection cannot hang the resolver.
- **`accession -> file` single-valued and immutable once bound** — RS `FileController.map_accessions_to_file_ids`; only `file -> accession` becomes many.
- **Legacy accessions stay valid forever** — never rewritten, never assumed parseable into root and version.
- **Superseded artifacts stay resolvable by URL after leaving search** — the loader hides them from the index without deleting the artifacts.
- **Re-load and re-declare are idempotent** — consumers already tolerate missing targets.

## Human Resource/Time Estimation

Number of sprints required: 3

Number of developers required: 3
