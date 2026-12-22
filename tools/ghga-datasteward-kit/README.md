<!-- rumdl-disable MD013 -->
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://www.mypy-lang.org/static/mypy_badge.svg)](https://mypy-lang.org/)
<!-- rumdl-enable MD013 -->

# GHGA Data Steward Kit

Utilities for data stewards interacting with GHGA infrastructure.

## Installation

The kit is not published to PyPI; the last release there is 5.4.3.
It ships with the platform release instead, and you run it from a checkout of a release tag, so that `uv.lock` at the tag pins the service and library versions it was tested with.
You need `git` and [uv](https://docs.astral.sh/uv/getting-started/installation/); uv fetches the matching Python itself.

Pick a `ghga/X.Y.Z` tag from the [releases](https://github.com/ghga-de/ghga/releases), then clone it and run the kit from the checkout:

```text
git clone --depth 1 --branch ghga/X.Y.Z https://github.com/ghga-de/ghga.git
cd ghga
uv run --locked ghga-datasteward-kit --help
```

With `--locked`, uv refuses to run rather than resolve versions other than the pinned ones.
The first run creates the environment in `.venv`, and later runs reuse it.
To move to another release, clone that tag afresh.

## Step by Step Guide

The kit covers the metadata path only.
Files are uploaded with the [GHGA Connector](../ghga-connector) into an upload box and mapped to metadata in the data portal, neither of which involves this kit.

### Metadata Preparation

The data steward kit has no functionality to help with metadata preparation, however, it is still described here for completeness of the workflow.

To define metadata for a submission, you have two options:

**Option 1:** Use an excel spreadsheet (please do not use Google Spreadsheets because of data protection).
Templates are in the [metadata schema repository](https://github.com/ghga-de/ghga-metadata-schema/tree/main/spreadsheets).
You may validate the metadata by:

1. Running the [GHGA Metadata Transpiler](https://github.com/ghga-de/ghga-transpiler) to generate JSON (as in Option 2).
2. Run the [GHGA Metadata Validator](https://github.com/ghga-de/ghga-validator/) on the produced JSON.

**Option 2:** Directly specify the metadata using JSON compliant with our [LinkML schema](https://github.com/ghga-de/ghga-metadata-schema/blob/main/src/schema/submission.yaml).
Validation of the metadata can be achieved using the [GHGA Metadata Validator](https://github.com/ghga-de/ghga-validator/).

Once your spreadsheet or JSON file have passed validation, you may send the metadata to the Central Data Steward.

### Central Data Steward

The Central Data Steward is responsible for ingesting the metadata into the running system.
This is performed with the following steps:

1. **Generate credentials**: Central data stewards need credentials for authentication with GHGA Central Services.
   To create these credentials the `ghga-datasteward-kit generate-credentials` command is used.
   Please see [this section](#generate-credentials) for further details.
2. **Transpile Metadata Spreadsheet**: If the Local Data Steward provided a metadata spreadsheet, this spreadsheet has to be first transpiled to the JSON format using the `ghga-datasteward-kit metadata transpile` command.
   Please see [this section](#metadata) for further details.
3. **Include in Submission Registry**: The submission JSON is included in a submission registry on the local file system using the `ghga-datasteward-kit metadata submit` command.
   Please see [this section](#metadata) for further details.
   If the new study supersedes earlier studies, name each of them with `--replaces`.
   Please see [this section](#superseding-studies-with-metadata-submit) for further details.
   If the submission was accessioned with legacy accessions, before study PIDs, and only gained files since, use the `ghga-datasteward-kit metadata amend` command instead, so that the accessions already assigned are kept.
   Please see [this section](#metadata-amend) for further details.
   If the study was promised a legacy accession before its metadata arrived, use the `ghga-datasteward-kit metadata submit-legacy` command instead, so that the study gets that accession.
   Please see [this section](#metadata-submit-legacy) for further details.
   If the study needs its PID before its metadata arrives, reserve it with `ghga-datasteward-kit metadata reserve-study-pid`, and submit the metadata later with `ghga-datasteward-kit metadata submit-pending` instead of `submit`.
   Please see [this section](#metadata-reserve-study-pid-and-submit-pending) for further details.
4. **Produce Metadata Artifacts**: A transformation workflow is run on all submissions in the submission registry to produce multiple query-specific metadata artifacts using the `ghga-datasteward-kit metadata transform` command.
   Please see [this section](#metadata) for further details.
5. **Publish Metadata**: To publish all metadata artifacts of all submissions to the running system so that they are available on the GHGA website, the `ghga-datasteward-kit load` command can be used.

The kit trusts the submission store and the event store it reads, so keep their directories writable by central data stewards only.

## Details per Command

An overview of all commands is provided using:

```text
ghga-datasteward-kit --help
```

The following paragraphs provide additional help for using the different commands.

### metadata

*To be performed by Central Data Stewards only.*

The metadata label groups metadata related commands.

Some of them require a configuration file as described in the [metadata config](./metadata_config.md).

The production accession store from before study PIDs is a flat list of accessions.
Convert it once with `ghga-datasteward-kit metadata migrate-accession-store --config-path <config>` before the next `metadata submit`; the original is kept next to it as `<store>.bak`.
A later release removes the command once the production store is converted.

#### Superseding studies with metadata submit

When a new study supersedes earlier ones, name the exact PID of each with `--replaces`, a study PID or a legacy accession, and repeat the option to merge several studies:

```text
ghga-datasteward-kit metadata submit \
  --submission-title <title> \
  --submission-description <description> \
  --metadata-path <metadata JSON> \
  --config-path <metadata config YAML> \
  --replaces <study PID or legacy accession>
```

The new study's PID depends on what it supersedes:

- one study with a study PID, such as `GHGA.24.ABC.1`: it continues that lineage as `GHGA.24.ABC.2`;
- one legacy accession: it gets a new lineage at version `1`;
- several studies, a merge: the command lists those with a study PID and asks which lineage to continue, or none for a new lineage, so it has to run in a terminal; a merge of legacy accessions only gets a new lineage without asking.

A dataset of a continued study can keep its block, the last part of its PID.
If its files are the same as those of a dataset in any earlier version of the lineage, it gets that dataset's block, such as `GHGA.24.ABC.2.DS.K7Q` after `GHGA.24.ABC.1.DS.K7Q`.
Files count as the same through `reused_accession`: a file that reuses an earlier file, directly or through other files, is that file.
A dataset without files always gets a new block.
A new lineage gets new blocks for all its datasets, also after a merge.

A study can be superseded only once.
Before writing anything, the command refuses a study that is named twice, that no stored submission holds, whose submission is not completed, or that another study supersedes already.
If that other study's submission is pending, such as one left by a run that stopped before completing, the message names it; finish it with `metadata submit-pending`.

#### metadata replace-study

Records that a study supersedes another study when both are submitted already, such as a study submitted with `metadata submit-pending`, which takes no `--replaces`:

```text
ghga-datasteward-kit metadata replace-study <old PID> <new PID> \
  --config-path <metadata config YAML>
```

Each PID is the exact PID of a study, a study PID or a legacy accession.
The command first asks `Study <new PID> will supersede study <old PID>. No command reverses this. Continue?`, so that swapped PIDs are caught; without a terminal it refuses instead of asking.
The command adds the old PID to the studies the new study supersedes and prints `Study <new PID> now supersedes <old PID>.`.
It changes nothing else: the new study keeps its PID, its metadata and its dataset PIDs, and no source event is published.

Before writing anything, the command refuses:

- an old or new study that no stored submission holds, or whose submission is not completed, such as a reserved study PID;
- an old study that another study supersedes already, as for `--replaces`;
- an old study that is the new study itself or one of its successors, since the relation would close a cycle;
- a write that would change more of the new study's stored submission than the studies it supersedes.

If the new study supersedes the old one already, the command prints a warning, writes nothing and succeeds.
It only adds a relation; a wrong one is corrected by hand in the submission store.

#### metadata submit-legacy

Submits metadata as a new submission with legacy accessions, for a study that was promised a legacy accession before its metadata arrived.
A legacy accession is `GHGA`, one letter and 14 digits, such as `GHGAS12345678901234`, the scheme used before study PIDs.

Make sure to only use this command for studies with legacy accessions, and *do not* use `metadata submit`, because the latter will generate a new study PID using the current structured PID scheme instead of the legacy format.

```text
ghga-datasteward-kit metadata submit-legacy \
  --submission-title <title> \
  --submission-description <description> \
  --study-accession <legacy accession> \
  --metadata-path <metadata JSON> \
  --config-path <metadata config YAML>
```

The study gets the accession specified in `--study-accession`.
Every other resource gets a new legacy accession.
The submission is stored as completed, and the command prints `Submission <id> submitted.` as its last line.
Make note of the ID, since `metadata amend` asks for it when the submission gains files.

Before minting or writing anything, the command refuses any of the following:

- a study accession that is not a legacy study accession, `GHGAS` and 14 digits (`StudyAccessionNotLegacyError`);
- a study accession that a submission in the submission store already has as its study accession (`StudyAccessionInUseError`, naming that submission);
- metadata that fails validation against the model, or uses an alias twice within one class; the same alias in two classes is allowed, since a legacy accession does not contain the alias;
- metadata with resources of a class that has no legacy prefix (`AccessionGenerationError`).

A study accession already listed under `legacy` in the accession store is accepted, since it may have been entered there by hand.
Once the submission is written, the command adds the study accession to `legacy` if it is not there yet.
A run that is refused for its metadata, or cannot write the submission, stores no submission, so it can be repeated once the cause is corrected.

If the command fails after that, while publishing the source event, it prints no ID, and a rerun is refused because the stored submission holds the study accession.
The refusal names that submission; `grep -l <study accession> <submission_store_dir>/*.json` finds it as well.
Run `metadata amend --submission-id <id>` with the same metadata path to publish its source event; it keeps every accession and asks nothing.

#### metadata reserve-study-pid and submit-pending

Gives a study its study PID before its metadata arrives, so that the PID can be handed to the submitter.

First reserve the PID, with the internal name of the study as title:

```text
ghga-datasteward-kit metadata reserve-study-pid \
  --submission-title <internal name> \
  --config-path <metadata config YAML>
```

The command stores a new pending submission without content that holds a new study PID, such as `GHGA.26.ABC.1`, and prints `Study PID <pid> reserved in submission <id>.` as its last line.
Hand the PID to the submitter and keep the submission ID: both are needed once the metadata arrives.
A description can be given with `--submission-description`, but is optional.
The PID keeps the year it was reserved in, even when the metadata arrives in a later year.

Once the metadata arrives, submit it to that submission:

```text
ghga-datasteward-kit metadata submit-pending \
  --submission-id <id> \
  --study-pid <pid> \
  --submission-title <title> \
  --submission-description <description> \
  --metadata-path <metadata JSON> \
  --config-path <metadata config YAML>
```

The study gets the reserved PID and the datasets get PIDs derived from it, as with `metadata submit`.
The title and description replace the internal name, and the submission is stored as completed.
The command prints `Submission <id> ('<title>') submitted.` as its last line.
The title is the one the submission had before this run: the internal name, which shows which reservation was filled, or the real title when a failed run is repeated.

Before writing, the command shows the current title of the submission and asks whether the metadata belongs there; it has to run in a terminal to be answered.
The command refuses, before writing anything:

- a submission ID that does not exist;
- a submission that does not hold the given study PID (`StudyPidMismatchError`), such as the ID of another reservation;
- a submission that is not pending, such as one already submitted;
- metadata that fails validation; the reservation then stays as it was, and the corrected metadata can be submitted to it.

If the command fails after the metadata is stored but before the submission is completed, run it again with the same arguments: it keeps the study PID and completes the submission.
The datasets get their PIDs anew on every run, since the metadata may have changed in between; a dataset whose files are the same as those of a dataset in an earlier version of the study, compared through `reused_accession`, gets that dataset's block again.
A `metadata submit` run that stopped before completing can be finished the same way, with the ID and study PID of its stored submission, where running `metadata submit` again would mint a second study PID.
Do not run `metadata submit` for a study with a reserved PID, since it mints a second PID for the study; use `submit-pending` with the reserved PID instead.
`metadata list-pending` shows the ID, study PID and title of every pending submission.

#### metadata list-pending

Lists the pending submissions, so that a reservation or a stopped run can be found again:

```text
ghga-datasteward-kit metadata list-pending --config-path <metadata config YAML>
```

The command prints one line per pending submission, with its study PID, its submission ID and its title, which for a reservation is the internal name of the study.
A submission without a study PID yet, from a `metadata submit` run that stopped before storing the metadata, shows `-` in its place.
If nothing is pending, it prints `No pending submissions.`

#### metadata amend

Adds to a completed submission accessioned with legacy accessions, keeping its existing accessions.
A legacy accession is `GHGA`, one letter and 14 digits, such as `GHGAF12345678901234`, the scheme used before study PIDs.

Use this, not a second `metadata submit`, whenever such a submission gains files.
A second `submit` creates a new submission with a fresh set of accessions, which breaks every reference to the files already ingested from that submission.
In the legacy upload path the file accession is also the file's storage ID, and the identifiers derived from it cannot be recovered.

The command refuses a submission whose study has a study PID (`AccessionNotLegacyError`), one without a study accession, and one that is not completed, before anything is validated or minted.

```text
ghga-datasteward-kit metadata amend \
  --submission-id <id> \
  --metadata-path <metadata JSON> \
  --config-path <metadata config YAML>
```

The command replaces the whole content of the submission.
Aliases that already have an accession keep it, and each new alias gets a new legacy accession, such as `GHGAF` and 14 digits for a file, registered under `legacy` in the accession store so that it is never given out twice.
The study keeps its accession even under a new alias.
Before minting anything, the command validates the metadata against the model and rejects an alias used twice within one class; the same alias in two classes is allowed, since a legacy accession does not contain the alias.

The command reports what it will do to the files before writing anything: the dropped, new and kept files of the five file classes, each with its count and up to 20 aliases.
It asks for confirmation when the amendment would drop files, or when it would keep none at all, since both usually mean the wrong submission or the wrong aliases.
That question cannot be skipped, by design: a dropped file is removed from the running system on the next `load`.
Once the submission is written, the command prints `Submission <id> amended.`; it does not list the accessions it minted.

Such an amendment can only be applied from a terminal.
There is no `--yes`, and the prompt cannot be answered through a pipe either: when stdin is not a terminal the command refuses and changes nothing, rather than reading an answer nobody typed.
An amendment that drops no file and keeps at least one is not affected, so adding files stays scriptable.

**Only files are reported.**
Every other class follows the same alias matching without appearing in the report or raising the prompt:

- Renaming or removing the alias of a dataset, sample, experiment or individual drops its accession, and the next `load` removes that resource from the running system.
- A field changed on a resource that already has an accession is not an accession change: it is written through, keeps its accession, and the next `load` updates that resource.

Nothing in the tool restricts an amendment to added files; that is a rule for the people using it.
Compare the metadata with the submitted version before amending when the change is more than added files.

The submission's own record in the submission store is what makes this work: its `accession_map` is the only place an alias is tied to an accession.
Keep that store backed up.

### load

*To be performed by Central Data Stewards only.*

The load command makes files and metadata available to user in the running system.

It needs a configuration parameters as described in the [load config](./load_config.md).

### generate-credentials

A command to generate a token/hash pair for interacting with GHGA Central services.

The generated token file should not be moved to a different system and never be shared with another user.
The token hash (**not the token*) must be shared with the GHGA Central Operation Team.
This process has to be done only once per data steward and system (if a data steward is working with multiple compute environments, one set of credentials per environment should be created).

## Development

For setting up the development environment, we rely on the [devcontainer feature](https://code.visualstudio.com/docs/remote/containers) of vscode in combination with Docker Compose.

To use it, you have to have Docker Compose as well as vscode with its "Remote - Containers" extension (`ms-vscode-remote.remote-containers`) installed.
Then open this repository in vscode and run the command `Remote-Containers: Reopen in Container` from the vscode "Command Palette".

This will give you a full-fledged, pre-configured development environment including:

- infrastructural dependencies (databases, etc.)
- all relevant vscode extensions pre-installed
- pre-configured linting and auto-formating
- a pre-configured debugger
- automatic license-header insertion

If you prefer not to use vscode, you could get a similar setup (without the editor specific features) by running the following commands:

``` bash
# Execute in the repo's root dir:
cd ./.devcontainer

# build and run the environment with docker-compose
docker-compose up

# attach to the main container:
# (you can open multiple shell sessions like this)
docker exec -it devcontainer_app_1 /bin/bash
```

## License

This repository is free to use and modify according to the [Apache 2.0 License](./LICENSE).
