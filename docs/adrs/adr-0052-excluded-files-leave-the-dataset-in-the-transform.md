---
status: proposed
date: 2026-12-07
tags: [data, backend]
---

# ADR-0052 — Excluded files leave the dataset in the transform

## Summary

In the context of **datasets whose submission declares files that were not included in the submission**

facing **consumers of the artifacts taking every declared file for a dataset file, so that downloads fail**

we decided for **a declared workflow step, `split_excluded_files`, that moves excluded files out of the dataset's file lists into `*_excluded` slots, which stay in the artifacts**

and neglected **deleting the file resources, deleting the references to them, and filtering at the loader**

to achieve **one rule that is visible in `metadata_config.yaml` and in the artifacts, with no change to events or services**

accepting that **the artifact models change on rollout, the loader's global file count filters on `included_in_submission`, the sample and experiment summaries name the `*_excluded` slots, these slot names must not end in `_files`, and the registry service keeps the unmapped accessions it already recorded**.

## Details

### Context

A file in a submission carries `included_in_submission`.
`false` marks a file that the submitter declared but did not submit, so it is never uploaded.

The metadata transform ignored the flag.
`infer_multiway_references` put every file that names a dataset into that dataset's file lists, and everything downstream read those lists: the work package service, the dataset information service, the search index, the registry service, the data portal and the per-dataset file statistics.
A dataset with 15 submitted and 5 excluded files was served as 20 files, and a download work package for it failed.

The excluded files still carry information.
A sample, experiment or individual can be linked to the dataset only through an excluded file, and other resources reference files through single-valued or mandatory slots.

### Decision

- **A transformation that splits references.**
  `split_references` moves, from a multivalued reference slot of a class, the identifiers whose referenced resource matches a condition into a new slot of the same class.
  The referenced resource is not changed.
  A referenced resource that lacks the condition's slot stays where it is, so files of older submissions without the flag remain dataset files.
- **A step after inference.**
  The GHGA archive workflow runs it as `split_excluded_files`, after `infer_multiway_references` and before `merge_dataset_file_lists`.
  Everything inferred through the files is computed before the step and stays.
  The merged `files` list is built after it and holds only submitted files.
- **Configured in `metadata_config.yaml`.**
  Each of the five `Dataset.*_files` lists gets an instruction that moves files with `included_in_submission: false` into a sibling slot such as `research_data_files_excluded`.
- **The new slot is written only when a reference moves.**
  A dataset without excluded files produces the same resource as before, so the loader emits no event for it.
- **The summaries follow the dataset's lists.**
  The sample and experiment summaries in `aggregate_stats` walk from the file lists, so their input paths also name the `*_excluded` slots.
  The file summary does not: an excluded file is not counted as a file.
- **The loader's global file count skips excluded files.**
  Global statistics count file resources, not dataset lists, so this is the one place outside the transform that applies the rule.

### Consequences

- Consumers of the artifacts and of the `MetadataDatasetOverview` event need no change: they read the five lists or the merged list.
- What was excluded stays on record: the `*_excluded` slots are public accession lists, and the file resources stay in the artifacts.
- `Dataset` and `EmbeddedDataset` gain slots, so the artifact models change and the metldata chart's artifact values are regenerated with the step.
- A `*_excluded` slot name must not end in `_files`, because the data portal and the test bed treat every `*_files` key of a dataset as a list of file objects.
- A new summary operation that starts at a file list has to name the `*_excluded` twin of its path, or it drops what is reached only through excluded files.
- The registry service only ever adds unmapped file accessions, so a study loaded before the change keeps the entries for its excluded files.
  New loads create none.

### Alternatives

- **Delete the excluded file resources before inference.**
  Rejected: it severs every link inferred through them, so a sample reached only through an excluded file leaves the dataset, and a single-valued or mandatory reference to a deleted file cannot be pruned.
- **Delete only the references to excluded files.**
  Rejected for the same single-valued and mandatory references, and because nothing in the artifacts would then say which files were excluded.
- **Filter at the loader, when it builds the dataset overview.**
  Rejected: the artifacts would still list the excluded files while the services do not, a difference that no config or model documents, and every other reader of the artifacts would need the same filter.
