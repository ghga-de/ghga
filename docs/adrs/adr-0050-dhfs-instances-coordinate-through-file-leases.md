---
status: proposed
date: 2026-11-09
amended: 2026-12-11
tags: [backend, deploy]
related: [ADR-0005]
---

# ADR-0050 — DHFS instances coordinate through file leases in FIS

## Summary

In the context of **a Data Hub running more than one DHFS instance against FIS**

facing **every instance receiving the same waiting files and re-encrypting each of them**

we decided for **a renewable lease per file in FIS, claimed through a new POST endpoint that picks one of the first few waiting files at random and leases it with an optimistic-locking update: each claim serves one file to one instance, which renews the lease while it works**

and neglected **static sharding by `hash(file_id) % n`, leases sized from an assumed throughput, a find-and-modify method in the hexkit DAO and a claim on the existing GET**

to achieve **any number of instances sharing one queue without configuration**

accepting that **claims racing for the same file losing and retrying, one claim per file plus renewals, a restarted instance losing its lease, and a DHFS that predates leases ignoring them until FIS retires the GET it lists through**.

## Details

### Context

DHFS re-encrypts one file at a time, so a hub short on compute can add throughput only by adding instances.
`GET /storages/{storage_alias}/uploads` returns every waiting file to every caller, so two instances re-encrypt the same files.
Each re-encryption draws a new secret, so the second report conflicts with the first: FIS answers 409 or 500 and logs at CRITICAL.
That is wasteful and noisy, not unsafe.

The DHFS chart runs a Deployment, so pod names are random and `replicaCount` can change at any time, and some hubs do not run Kubernetes at all.

An *instance* is one running DHFS process; "replica" refers only to `replicaCount`.

**Amended 2026-12-11:** DHFS writes each re-encrypted object under a new random ID, and FIS learns that ID only from the success report.
So FIS cannot tell an abandoned object from one whose report is still on its way, or from one it doesn't know because its database is empty or restored.
The DHFS cleanup job therefore keeps every object FIS has no record of.
Every lost lease and every give-up leaves such an object behind, and so does a file cancelled or deleted after a claim, and these objects stay in the bucket for good.

### Decision

- **Claim.**
  FIS stores `leased_until` and `leased_by` on each file.
  A new endpoint, `POST /rpc/storages/{storage_alias}/uploads/claim`, serves at most one waiting file whose lease is null or expired, and leases it to the caller.
  It serves one file because an instance renews only the file it works on: the rest of a batch would wait unrenewed while DHFS works through it serially, and their leases would expire.
- **Renewal.**
  A lease is short, 22 minutes by default, and the instance renews it every 4 minutes while it works on the file.
  So a lease survives four failed renewals in a row, each already retried by the retry transport, and the fifth renewal still arrives 2 minutes before expiry.
  The renewal interval is a constant in DHFS, since renewal, not the lease length, adapts to the file size and the hub's throughput.
  The lease length is a FIS setting, `lease_duration_seconds`, though production is expected to keep the default; FIS refuses a value shorter than one renewal interval.
  FIS refuses a renewal once a claim has been held longer than a hold cap, which guards against an instance that is alive but stuck: its renewal task keeps running while its interrogation hangs, and renewals carry no progress.
  The cap is a setting; its default of 72 hours covers the 5 TB file from [Army Ant](../epics/epic-0091-army-ant.md), about 58 hours at 25 MiB/s.
- **Release.**
  An instance that gives up on a file releases it, and FIS backs the file off exponentially.
  Without the backoff, every instance would claim and release a file that fails within seconds, such as one still being written to the inbox, in a tight loop.
  A stopped instance releases nothing.
  Releasing on SIGTERM would need a signal handler, cancelling the interrogation and a release inside the 30 second grace period: a lot of DHFS code to save one file per stopped instance a wait of one lease.
- **Claimant ID.**
  Each instance generates a random claimant ID at startup and sends it in the request body of every claim, renewal and release.
  Renewal and release apply only for the claimant ID stored in `leased_by`.
  Without that check, a release could end another instance's live lease: A's lease expires while A still works, B claims the file, and A's release replaces B's lease with a backoff, after which C claims the file while B still works on it.
- **Optimistic locking with the existing DAO.**
  FIS writes leases with the DAO's `update`, whose precondition is the whole document as FIS read it, so the write fails if anything changed in between.
  A claim reads up to five waiting files of the highest-priority box and picks one at random, so claims made at the same time rarely pick the same file.
  A claim that loses retries with a fresh read, up to three times; if it still loses, FIS answers 503, which the DHFS retry transport retries.
- **Only an old DHFS uses the GET.**
  `GET /storages/{storage_alias}/uploads` keeps listing every waiting file but doesn't touch leases, so a DHFS that predates leases keeps working unchanged.
  Newer DHFS instances (with leases) never call it.
  FIS removes it once `dhfs_version_constraint` excludes every DHFS that lists.
  FIS raises that constraint only after the hubs have upgraded.
  Raising it earlier would be a flag day: a DHFS on an old image gets 426, stops on a `CriticalError` and crash-loops until its hub upgrades.
- **`dhfs verify` checks the version through its own endpoint.**
  `GET /storages/{storage_alias}/validate-version` runs the Data Hub JWT and User-Agent checks and reads no file, so a verify run claims nothing.
- **Object ledger.**
  **Amended 2026-12-11:** each claim issues a fresh object ID, which FIS returns as `reencrypted_object_id` and DHFS writes the re-encrypted object under.
  FIS records each object ID it issues in a claim or accepts in a success report, with its `file_id` and `storage_alias`, and keeps the records for good.
  Before FIS deletes a file document because UCS deleted the FileUpload, it sets `file_upload_deleted` on the file's records.
  `POST /storages/{storage_alias}/uploads/can_remove` marks an object removable only if it has a record for that storage alias, and the record's file is archived or cancelled, or `file_upload_deleted` is true.
  Every other object stays in the bucket, including every object FIS has no record of.

[Leafcutter Ant](../epics/epic-0094-leafcutter-ant.md) specifies the implementation.

### Consequences

- Instances can be added or removed at any time, and no instance needs to know how many others run.
- A dead instance parks its file for at most one lease; a stuck but live one parks it until the hold cap.
- FIS takes one claim per file instead of one per batch, plus a renewal every 4 minutes per working instance.
- DHFS must poll again right after each file, because sleeping one poll interval per file caps an instance at one file per interval, over sixteen hours for a thousand files at the default of 60 seconds.
  The backoff keeps a file that fails fast from turning this into a hot loop: the file is missing from the next claim, which comes back empty and sends the instance to sleep.
- The claimant ID is unique without any deployment setting, but a restarted instance gets a new one, so the file it held waits out one lease.
- The retry transport can repeat a claim, stranding up to three leases until they expire.
- Lease writes replace the whole document, but only while it still matches what FIS read, so they cannot overwrite a state the outbox subscriber writes.
  FIS runs its API and the subscriber as separate deployments, `fis` and `fis-consumer`, and the subscriber replaces whole documents.
  Without the precondition, a claim could overwrite a cancellation written in between and return the file to the inbox, the read-modify-write hazard of [ADR-0005](adr-0005-db-event-consistency.md).
  The subscriber overwrites a lease only when it cancels, fails, archives or requeues the file, which ends the lease anyway.
- A DHFS that predates leases lists through the GET and ignores leases, so as a hub's only instance it behaves as it does today, until FIS removes the GET.
  A hub must run a DHFS that claims before it adds instances.
  During a rolling update, the old pod can still re-encrypt a file the new pod claimed, as two instances do today.
- hexkit needs no change.
  Claims that pick the same file race, and all but one read again; under heavy contention a claim can lose three times and get a 503.

**Amended 2026-12-11:** the object ledger has these consequences:

- Each fact about an object lives in one place.
  The ledger holds the file an object belongs to, which never changes, and the file document holds the file's state, which the subscriber already keeps.
  So cancellation and archival write nothing to the ledger; only a deletion does, because it removes the file document.
- An object waits until its file is archived, cancelled or deleted, since by then a permanent copy exists or nobody wants the file.
  Removing it earlier is unsafe: a success report may still be in flight when the next claim supersedes the object, and a restored database can make an accepted object look superseded.
  The objects of a deleted file are safe to remove, because UCS never deletes a FileUpload in `awaiting_archival` or `archived`.
- An empty or restored FIS database can only make the cleanup keep objects, never delete them.
- A DHFS that predates the object ID draws its own, and FIS records it when it accepts the report, so only the objects such a DHFS abandons stay unknown.
- The ledger grows by one small record per claim, and `can_remove` takes two queries per request: one on the ledger and one on the files.

### Alternatives

- **Static sharding by `hash(file_id) % n`.**
  Each instance filters the list down to the files matching its ordinal, which needs no change in FIS.
  Rejected: it needs stable ordinals, which a Deployment does not give, changing `n` moves files between instances mid-work, a shard stalls while its pod is down, and a few large files balance poorly.
- **A lease sized once from the file's size and an assumed throughput**, set per hub or derived by FIS from past claims and reports.
  Rejected: throughput differs between hubs and changes with their infrastructure, so the lease either parks a dead instance's file for hours or expires under a working one.
  It also cannot cover a multi-terabyte file.
- **A find-and-modify method in the hexkit DAO, `update_first`.**
  It would select, sort and change a resource in one atomic call and change only the given fields, so claims would never race.
  Rejected: a partial update skips whole-model validation, so every provider would have to validate each changed value, and every provider and `DaoPublisher` would need the method.
  The race it avoids is rare at the instance counts a hub runs, and a retry handles it.
- **Leases in their own collection.**
  The claim could no longer filter on lease state in MongoDB and would fetch every waiting file.
- **`service_instance_id` as the claimant ID.**
  Deployments set it per Deployment: the charts give every replica one constant, such as `rs_1`, so two instances would pass every `leased_by` check without a warning.
  It is unique only with the chart's `serviceInstanceId.fromPodName`, which is off by default and exists only on Kubernetes.
  An ID that survived restarts, so that a restarted container kept its lease, would need persistent identity per instance, such as a StatefulSet, tying the code to one kind of deployment.
- **The claim on the existing GET.**
  It binds every DHFS from the moment FIS ships, but an old DHFS gains nothing from that: it never renews, so it must run alone anyway.
  It would cut an old DHFS to one file per poll interval until its hub upgrades, because that DHFS sleeps after every round.
  It would also make every `dhfs verify` run leave a real file leased for 22 minutes with no instance working on it, and give a GET side effects.
- **`GET /health` for the version check in `dhfs verify`.**
  It already returns 426 for a rejected DHFS version, but it takes no JWT, so verify would no longer prove that FIS accepts the hub's token.

**Amended 2026-12-11:** for the object ledger, these were rejected:

- **A minimum object age in the cleanup job.**
  With an empty or restored FIS database every object is unknown, and an age alone would delete accepted objects that wait for archival, whose inbox copy UCS has already deleted.
- **A list of issued object IDs on the file document, and deletion records with a TTL for deleted files.**
  The subscriber replaces the whole file document with the event's copy, so each of those writes would have to carry the list over.
  An object whose deletion record expires before the next cleanup run stays for good.
- **A `removable` flag on each ledger record.**
  It copies the file's state, so every cancellation and archival must set it, including a redelivered event that FIS ignores as outdated.
- **A missing file document read as deleted**, which needs no `file_upload_deleted`.
  An emptied `files` collection next to a full ledger would make every object removable, including accepted objects that are not archived yet.
- **The file ID in each object's S3 metadata.**
  The cleanup would need a HEAD request per object, and would delete by a tag DHFS wrote instead of an ID FIS issued.
