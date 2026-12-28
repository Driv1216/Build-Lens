# Upgrading and retained history

Migrations `0001`–`0005` retain their upgrade semantics. Forward migrations `0006` and `0007`
quarantine old derived runs and repair ownership. Migration `0008` requires pgvector 0.8.6 in
`public` and creates persistent embedding evidence. Migration `0009` adds the immutable lexical
normalizer and GIN expression indexes without regenerating evidence. Test upgrades in disposable databases first.
Migration `0022_engineering_plans` adds the Plan and native-tool records; additive migration
`0023_investigations` adds investigations, leases, events, previews, policy decisions and scoped
graph indexes. Populated upgrades and historical receipt/revision preservation have local
verification receipts in the [Stages 19–20 report](STAGES19_20_IMPLEMENTATION_REPORT.md).
For a real installation, stop the API and **take and verify a backup before migration**:

```sh
cd backend
uv run --no-sync buildlens db status
uv run --no-sync buildlens db upgrade
uv run --no-sync buildlens diagnostics
```

`db upgrade` writes a dump, verifies it and then applies the pending migrations. Migrations `0045`–`0053`
change derived evidence contracts, so existing projects need a new snapshot and a full rebuild
afterwards. The steps are in the
[overhaul record](ARCHITECTURE_OVERHAUL.md#upgrading-an-existing-installation). Migration `0054` stores
conversations and needs no rebuild.

The Alpine-to-pgvector image transition must use logical backup/restore into a new volume; never
attach the old Alpine volume to the Debian image. Follow the complete
[Stage 7 rollout runbook](STAGE7_ROLLOUT.md).

Quarantined legacy violations are preserved under PostgreSQL `NOT VALID` constraints. New
writes must satisfy those constraints; diagnostics explicitly lists pending validation. Review
legacy violations before validating them. The repair never deletes historical rows to make a
constraint pass. Repair downgrades refuse unsafe rollback; restore a compatible backup instead.
Stage 4 downgrade also refuses when multiple retained structural runs violate the older model.

Run counts and stored-content sizes grow intentionally. `buildlens diagnostics` reports counts,
chunk bytes, vector storage, embedding outcomes, and unvalidated constraints without exposing
content. `buildlens doctor` verifies connectivity, extension version/schema, and a cosine probe.
There is no automatic deletion policy. `buildlens storage` can remove a small, reviewed set of
superseded evidence after a verified backup; see [STORAGE.md](STORAGE.md).

Regenerate through the UI/API only when the named snapshot's bytes are available or compatible
verified evidence can be reused. If old snapshot bytes no longer exist, preserve that snapshot
and create a new one. Never relabel current bytes as an old snapshot.
