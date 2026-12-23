"""Project ownership is enforced on both sides of every relationship."""

from sqlalchemy import Index, UniqueConstraint

from buildlens.infrastructure.persistence.knowledge_schema import field, key, parent, record

TRACES = record(
    "native_traces",
    field("source"),
    field("operation"),
)
Index("ix_native_traces_lookup", TRACES.c.project_id, TRACES.c.source, TRACES.c.created_at)

ANCHORS = record(
    "trace_anchors",
    key("trace"),
    parent("trace", TRACES.name),
    field("native"),
    field("kind"),
)
Index(
    "ix_trace_anchors_lookup",
    ANCHORS.c.project_id,
    ANCHORS.c.native,
    ANCHORS.c.kind,
    ANCHORS.c.created_at,
)

PINS = record(
    "trace_pins",
    key("trace"),
    parent("trace", TRACES.name),
    field("reason"),
    UniqueConstraint("project_id", "trace", "reason"),
)
Index("ix_trace_pins_lookup", PINS.c.project_id, PINS.c.trace, PINS.c.created_at)

DATASETS = record(
    "evaluation_revisions",
    field("family"),
)
Index(
    "ix_evaluation_revisions_lookup",
    DATASETS.c.project_id,
    DATASETS.c.family,
    DATASETS.c.created_at,
)

EXPERIMENTS = record(
    "evaluation_experiments",
    key("dataset"),
    parent("dataset", DATASETS.name),
    field("state"),
)
Index(
    "ix_evaluation_experiments_lookup",
    EXPERIMENTS.c.project_id,
    EXPERIMENTS.c.dataset,
    EXPERIMENTS.c.created_at,
)

TRIALS = record(
    "evaluation_trials",
    key("experiment"),
    parent("experiment", EXPERIMENTS.name),
    field("slot"),
    field("state"),
    UniqueConstraint("project_id", "experiment", "slot"),
)
Index("ix_evaluation_trials_lookup", TRIALS.c.project_id, TRIALS.c.experiment, TRIALS.c.created_at)

REVIEWS = record(
    "evaluation_reviews",
    key("trial"),
    parent("trial", TRIALS.name),
    field("reviewer"),
)
Index("ix_evaluation_reviews_lookup", REVIEWS.c.project_id, REVIEWS.c.trial, REVIEWS.c.created_at)

LEGACY = record(
    "evaluation_archives",
    field("family"),
)
Index("ix_evaluation_archives_lookup", LEGACY.c.project_id, LEGACY.c.family, LEGACY.c.created_at)

INCIDENTS = record(
    "failure_incidents",
    key("trace"),
    parent("trace", TRACES.name),
)
Index(
    "ix_failure_incidents_lookup", INCIDENTS.c.project_id, INCIDENTS.c.trace, INCIDENTS.c.created_at
)

FINDINGS = record(
    "failure_findings",
    key("incident"),
    parent("incident", INCIDENTS.name),
    field("kind"),
)
Index(
    "ix_failure_findings_lookup", FINDINGS.c.project_id, FINDINGS.c.incident, FINDINGS.c.created_at
)

REGRESSIONS = record(
    "failure_regressions",
    key("incident"),
    parent("incident", INCIDENTS.name),
    key("dataset"),
    parent("dataset", DATASETS.name),
)
Index(
    "ix_failure_regressions_lookup",
    REGRESSIONS.c.project_id,
    REGRESSIONS.c.incident,
    REGRESSIONS.c.created_at,
)

EXPORTS = record(
    "observability_exports",
    field("state"),
    field("purpose"),
)
Index(
    "ix_observability_exports_lookup", EXPORTS.c.project_id, EXPORTS.c.state, EXPORTS.c.created_at
)

ATTEMPTS = record(
    "observability_attempts",
    key("export_id"),
    parent("export_id", EXPORTS.name),
    field("state"),
)
Index(
    "ix_observability_attempts_lookup",
    ATTEMPTS.c.project_id,
    ATTEMPTS.c.export_id,
    ATTEMPTS.c.created_at,
)

FEEDBACK = record(
    "observability_feedback",
    key("export_id"),
    parent("export_id", EXPORTS.name),
    field("remote"),
    UniqueConstraint("project_id", "export_id", "remote"),
)
Index(
    "ix_observability_feedback_lookup",
    FEEDBACK.c.project_id,
    FEEDBACK.c.export_id,
    FEEDBACK.c.created_at,
)


MEMBERS = record(
    "evaluation_members",
    key("dataset"),
    parent("dataset", DATASETS.name),
    field("identity_digest"),
    field("split"),
    UniqueConstraint("project_id", "dataset", "identity_digest"),
)
Index("ix_evaluation_members_identity", MEMBERS.c.project_id, MEMBERS.c.identity_digest)
