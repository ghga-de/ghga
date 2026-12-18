# Handling Large Submission Metadata (Pufferfish)

**Epic Type:** Exploratory Epic

Epic planning and implementation follow the Epic Planning and Marathon SOP.

## Principal Components of Exploration

Studies with many thousands of files produce metadata that is too large for parts of the archive.
MongoDB caps a document and a request at 16 MiB, and our Kafka brokers are set to cap a message batch at 15 MB after compression.
metldata already ran into this: a study's `added_accessions` event of about 15.7 MB was rejected by the broker after the artifact had been stored.
The NAKO cohort is expected to submit about 360,000 files, which we estimate at 250-300 MB of submission JSON.

This epic measures how large real submissions get, finds where the archive breaks, and tries designs that keep metadata compact and keep whole datapacks out of events.
It produces measurements, prototypes and a recommendation, not production code.

Two pipelines are in play.
The current one is LinkML-based: ghga-validator, ghga-transpiler, the GHGA Data Steward Kit (DSKit), metldata and the reverse transpiler service.
The schemapack-based one, with the GHGA registry service and the EM transformation service, replaces it ([epic 87](./epic-0087-mermaids-purse.md), [epic 89](./epic-0089-apollo.md)).
The epic finds the breaking points and the stopgaps on the current pipeline, and tries designs only on the schemapack-based one.

The first three groups of questions below must be answered with measurements.
Each design group must end in a comparison by the criteria under [Additional Implementation Details](#additional-implementation-details); a prototype is required only where that section names one.

- Measuring large submissions:
  - Start with the study whose `added_accessions` event the broker rejected: how large are its submission JSON, its artifacts and its events, and by which factor does each step grow the metadata?
  - Which pipeline will take the NAKO submission, given when it is expected and when the schemapack-based pipeline goes live?
  - How large is a real NAKO submission as submission JSON, per class, as datapack, as each metldata artifact and as each event?
  - Which fields vary per record, and which are constant across a class or follow from a participant number?
  - How much do zstd and zlib compress it?
  - How much memory do the ghga-validator, the transpiler, metldata (transform and load), DSKit and the reverse transpiler service need for it?
  - Which step fails first, and with which error?
- Other large studies:
  - Survey all large studies that are submitted or planned, not only NAKO and Epignostix: cohorts, clinical trials, longitudinal studies such as MASTER, and studies from broader programs such as HIPO and NCT POP.
    For each, estimate the number of files, participants and samples, and the metadata size.
    The Epignostix submission (3,724 files, 4.5 MB) is the largest one we have measured so far.
  - Do longitudinal studies grow through repeated submissions to the same study, and how large do its artifacts and events become over the years?
  - Do they have the same structure as NAKO (pseudonymised participants, sequential file names), or do they carry free text or other high-cardinality fields per record?
  - What do GRZ submissions from the genomDE Modellvorhaben look like: how many files and how much metadata per submission, and which pipeline do they take into the archive?
  - Which scale must the implementation support: how many files per study and per dataset, now and in five years?
  - Can the data stewards split a large study into several datasets or submissions, and what does that cost submitters and requesters, who need access per dataset?
- Where a whole study or dataset sits in one piece:
  - List every document, event and request that holds a whole study, artifact or dataset file list, with its limit.
    [AC-0008](../architecture/ac-0008-metadata-and-file-journeys.md) and the [Kafka cascades map](../architecture/ac-0009-kafka-cascade-map.md) are the starting point.
    Known so far on the current pipeline:
    - metldata's `added_accessions` documents and events;
    - the `EmbeddedDataset` resource, a dataset with all its files, samples and experiments embedded: one metldata document, one event on the `searchable-resources` topic, one MASS document and one response to the data portal's dataset page;
    - the dataset events and the WPS and DINS documents with file lists;
    - the single HTTP request in which DSKit loads all artifacts.
  - What takes the place of each on the schemapack-based pipeline?
    Known so far: the EM transformation service stores and publishes whole AEMPacks, and epic 89 expects the registry service's study metadata and accession maps to need GridFS.
- Compact metadata storage:
  - Can a datapack store a series of resources compactly, as a name template with a numeric range or list, shared values set once, links derived from the participant key, and dictionary-coded columns for the fields that vary?
    Example: `genotype_nako_{n:06}_{channel}.idat` with `channel` in `Red` and `Grn`.
  - Where should the compact form live: in schemapack's datapack encoding, in the schemapack-based GHGA metadata model, or only as an input format that is expanded on ingest?
  - Can validation, transformation, storage and transport work on the compact form, and where must it be expanded (data portal, workbook export)?
  - How must accessions be assigned so that the artifacts stay compact: in consecutive blocks per series, or derived from the study ID and the submitter's identifier, as epic 89 plans?
  - How do we cap expansion, so that a small compact submission cannot expand to an arbitrary size?
- Processing without a whole study in memory:
  - Can validation, transformation and loading iterate over resources or classes, without building a whole `DataPack`?
  - Can artifacts and packs be loaded one by one or as a stream, in place of one request that holds them all?
- Storing documents above 16 MiB:
  - The reverse transpiler service already stores study metadata and workbooks in GridFS; can metldata's whole-artifact store and the EM transformation service follow the same approach?
  - Compare GridFS with one document per resource or per class, and with object storage, for size, queries, atomic updates and migration effort.
- Avoiding whole datapacks in events:
  - Investigate the patterns for large payloads and how each fits our services:
    - compressed payloads, as metldata already does with zstd;
    - compact datapacks inline (see above);
    - claim check: store the artifact in GridFS or object storage and publish only a reference;
    - event notification: publish only the study accession and a version or content hash, and let consumers fetch the data over REST from the owning service;
    - splitting the payload into one event per resource or per chunk;
    - publishing only the changes since the previous version.
  - What does each pattern cost in coupling, availability, ordering, retries and memory for the consumers (reverse transpiler service, the dataset consumers)?
  - How do the patterns work with hexkit's outbox, which keeps the published payload in a MongoDB document?
  - How should dataset file lists be split out of the dataset event and the WPS and DINS documents?
- Reading large datasets:
  - How do MASS and the data portal's dataset page handle a dataset with 360,000 files: what can they load page by page, and what must be precomputed (counts, summaries)?
  - Which HTTP responses return a whole file list (DINS, WPS, metldata), and which clients (data portal, GHGA connector) need it whole?
- Stopgaps on the current pipeline:
  - Which limits can be raised safely for now (`kafka_max_message_size`, pod memory), and which checks must fail early, before an artifact is stored?

## Not part of this Exploration

- Production implementation of the chosen design; that follows in an implementation epic, after an ADR.
- Designs that stay backward compatible with the LinkML-based pipeline; it gets stopgaps only.
- Limits of file transfer and object storage; this epic covers metadata only.
- Raising MongoDB's 16 MiB limit, which is fixed.

## Material and Resources

- A NAKO submission, or a representative part of it, the Epignostix submission, and submissions or file and sample counts from the other large studies.
  A synthetic submission of NAKO's size stands in until the real one is available.
- Example GRZ submission metadata, from the people who run the GRZ path.
- [Metadata lifecycle](../architecture/ac-0002-metadata-lifecycle.md) and [asynchronous inter-service communications](../architecture/ac-0006-asynchronous-interservice-communications.md).
- [Schemapack (Irukandji)](./epic-0066-irukandji.md), the [schemapack library](../../libs/schemapack/) and [metldata](../../libs/metldata/).
- [Preliminary EM Transformation Service (Question Mark Chrysalis)](./epic-0083-question-mark-chrysalis.md).
- [Global Unique IDs, Aggregate Transformations, and Workflow API (Mermaid's Purse)](./epic-0087-mermaids-purse.md), which benchmarks a workflow on the Epignostix dataset, and [Initial Version of the GHGA Registry Service (Apollo)](./epic-0089-apollo.md), which defines how accessions are assigned.
- [ADR-0011](../adrs/adr-0011-uuids-datetimes-mongodb.md) on BSON UUIDs and dates, which already reduces document size.
- hexkit's `kafka_max_message_size` and `kafka_compression_type` settings and the [MongoDB provider guide](../../libs/hexkit/docs/user_guide/providers/mongodb.qmd).
- The schemapack owners, and the data stewards who handle NAKO and GRZ submissions.

## Additional Implementation Details

- Keep measurement scripts and results reproducible, but keep real submission data out of the repository.
- Write a generator for synthetic submissions of a given size and structure, so that every measurement can be repeated without real data.
- Compare all designs by the same criteria: size in storage and in transit, peak memory, coupling between services, migration effort, and what submitters and data stewards must change.
- Prototype the compact form in schemapack as `compress()` and `expand()` with lossless round-trip tests, and measure size and memory against the expanded form on the NAKO submission.
- Prototype one design that works without the compact form, for example a pack stored in GridFS and announced by a reference event, so that the recommendation compares two measured designs.
- Processing resource by resource may get a prototype too: one transformation step, with its peak memory measured against the same step on a whole `DataPack`.
- A synthetic Epignostix-like datapack with 100,000 resources already takes 35.5 MB as JSON and 150 MB in memory; scaled to NAKO, that is about 1.3 GB per datapack, so memory must be measured with each design, not only size.
- Record the outcome as an architecture concept and as an ADR for the chosen design; the ADR names the stopgaps to apply until it is implemented.

## Human Resource/Time Estimation

Number of sprints required: 2

Number of developers required: 2
