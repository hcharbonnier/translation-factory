"""SQLAlchemy 2.0 ORM models (source of truth: PostgreSQL + pgvector).

Key constraints:
- `translations.idempotency_key` UNIQUE;
- index on `segment_terms(entity_id)`;
- `term_decisions` and `style_guide` append-only (new version = new row).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JsonType = JSONB().with_variant(JSON(), "sqlite")


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Work(Base):
    __tablename__ = "works"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    title: Mapped[str] = mapped_column(String(512))
    author: Mapped[str | None] = mapped_column(String(256))
    source_language: Mapped[str] = mapped_column(String(16), default="zh-s")
    target_language: Mapped[str] = mapped_column(String(16), default="fr")
    source_file: Mapped[str | None] = mapped_column(String(1024))
    source_sha256: Mapped[str | None] = mapped_column(String(64))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Webui archiving (W6): marking, no deletion - provenance stays
    # consultable (invariant 9). An active job forbids archiving.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Job acquisition lock (BF-05): each job creation increments
    # this column in its transaction - the resulting row lock
    # atomizes the critical section "conflict check + insertion" between
    # processes. No business logic reads this value.
    job_lock_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Translation policy: names (characters, organizations, places) and
    # measurement conventions (distance, weight, volume, area, speed,
    # temperature). `NULL` = `auto` on the three name categories and
    # `original` on the six measures: historical behavior of earlier
    # works. Values are validated on write by the API
    # (`factory.translation_policy`).
    translation_policy: Mapped[dict[str, Any] | None] = mapped_column(
        JsonType, nullable=True
    )
    # Origin inherited from a series: id of the reference work whose
    # policy was copied (never the provenance of a local choice).
    translation_policy_origin: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    # Explicit confirmation of the policy (migration `0035`): each successful
    # PUT sets the current date. `NULL` = never confirmed (the pre-pass
    # warns without blocking). Metadata outside the policy JSON and outside
    # any fingerprint: it invalidates nothing. Never copied by inheritance.
    translation_policy_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    arcs: Mapped[list[Arc]] = relationship(back_populates="work")
    chapters: Mapped[list[Chapter]] = relationship(back_populates="work")


class WorkRelation(Base):
    """Relation between works (literary series): sequel, same universe, prequel.

    `work_id` declares its relation to `related_work_id`: `sequel` (direct sequel),
    `same_universe` (same universe, not a sequel) or `prequel`. A work can
    carry several relations; the chain of `sequel` orders a series
    (volume 1 -> volume 2 -> ...). Application constraints: never a self-link,
    acyclicity of `sequel` (`factory.bible.inherit`).
    """

    __tablename__ = "work_relations"
    __table_args__ = (
        UniqueConstraint("work_id", "related_work_id", "kind", name="uq_work_relation_triple"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    related_work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Arc(Base):
    __tablename__ = "arcs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    index: Mapped[int] = mapped_column(Integer)
    name: Mapped[str | None] = mapped_column(String(256))
    chapter_start: Mapped[int] = mapped_column(Integer)
    chapter_end: Mapped[int] = mapped_column(Integer)

    work: Mapped[Work] = relationship(back_populates="arcs")


class Chapter(Base):
    __tablename__ = "chapters"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    arc_id: Mapped[str | None] = mapped_column(ForeignKey("arcs.id"))
    index: Mapped[int] = mapped_column(Integer)
    title: Mapped[str | None] = mapped_column(String(512))
    char_count: Mapped[int] = mapped_column(Integer, default=0)
    segment_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="ingested")

    work: Mapped[Work] = relationship(back_populates="chapters")
    segments: Mapped[list[Segment]] = relationship(back_populates="chapter")
    author_notes: Mapped[list[ChapterAuthorNote]] = relationship(
        back_populates="chapter"
    )


class Segment(Base):
    __tablename__ = "segments"

    id: Mapped[str] = mapped_column(String(56), primary_key=True)
    chapter_id: Mapped[str] = mapped_column(ForeignKey("chapters.id"), index=True)
    index: Mapped[int] = mapped_column(Integer)
    source_text: Mapped[str] = mapped_column(Text)
    source_hash: Mapped[str] = mapped_column(String(64), index=True)
    char_count: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(16), default="narration")
    inline_tags: Mapped[str | None] = mapped_column(Text)  # JSON list of tokens

    chapter: Mapped[Chapter] = relationship(back_populates="segments")


class ChapterAuthorNote(Base):
    """Paratext removed at ingestion, traced (E-5/E-5b: nothing without a trace).

    ``cause``: `rule` (profile rule) | `repeated-header` (structural fallback).
    Append-only per work replacement: `save_work` purges and recreates.
    """

    __tablename__ = "chapter_author_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chapter_id: Mapped[str] = mapped_column(ForeignKey("chapters.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    cause: Mapped[str] = mapped_column(String(24), default="rule")

    chapter: Mapped[Chapter] = relationship(back_populates="author_notes")


class WorkMetadata(Base):
    """Translation of work metadata (E-4: "metadata" stage).

    ``field``: `title` | `author` - target form of the title and the author for
    the export (DC). Append-only: the last row per field prevails
    (invariant 9, full provenance: model and prompt version).
    """

    __tablename__ = "work_metadata"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    field: Mapped[str] = mapped_column(String(16))
    source_text: Mapped[str] = mapped_column(String(1024))
    target_text: Mapped[str] = mapped_column(String(1024))
    model: Mapped[str] = mapped_column(String(256), default="")
    prompt_version: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Entity(Base):
    __tablename__ = "entities"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    type: Mapped[str] = mapped_column(String(16))
    canonical_form: Mapped[str] = mapped_column(String(256))
    first_chapter: Mapped[int | None] = mapped_column(Integer)
    revealed_at_chapter: Mapped[int | None] = mapped_column(Integer)
    # C-2: reduced gender (majority vote weighted by evidence) + current
    # regime (`gender_from_chapter` = chapter where the transition starts).
    gender: Mapped[str | None] = mapped_column(String(16), nullable=True)
    gender_from_chapter: Mapped[int | None] = mapped_column(Integer)
    # D-8: reduced narrative role (bible core priority heuristic).
    role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # D-4: disambiguated homonym + dated alias link (identity reveal).
    # `alias_of` = ID of the target entity - integrity carried by the code (like
    # `supersedes_id`), no FK: the target can be pruned without breaking the
    # source (append-only, never a row deletion).
    disambiguator: Mapped[str | None] = mapped_column(String(128), nullable=True)
    alias_of: Mapped[str | None] = mapped_column(String(40), nullable=True)
    alias_of_from_chapter: Mapped[int | None] = mapped_column(Integer)
    # Inter-work inheritance (series, WorkRelation): row copied from the bible
    # of an earlier work (`auteur="inherited"`). No FK - like
    # `supersedes_id`, provenance survives the purge of the source; integrity
    # is carried by the code (append-only, never a row deletion).
    origin_work_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin_ref_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    aliases: Mapped[list[Alias]] = relationship(back_populates="entity")
    decisions: Mapped[list[TermDecision]] = relationship(back_populates="entity")


class Alias(Base):
    __tablename__ = "aliases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    alias_form: Mapped[str] = mapped_column(String(256))
    from_chapter: Mapped[int | None] = mapped_column(Integer)
    to_chapter: Mapped[int | None] = mapped_column(Integer)
    frequency: Mapped[int] = mapped_column(Integer, default=0)
    # Shared versioned regime (W6, invariants 2/6/9): an edit creates a
    # new row for (entity_id, alias_form) - append-only.
    version: Mapped[int] = mapped_column(Integer, default=1)
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
    # Inter-work inheritance (series) - cf. `Entity.origin_work_id`.
    origin_work_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin_ref_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    entity: Mapped[Entity] = relationship(back_populates="aliases")


class TermDecision(Base):
    __tablename__ = "term_decisions"
    __table_args__ = (
        UniqueConstraint("entity_id", "version", name="uq_term_decisions_entity_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    target_form: Mapped[str] = mapped_column(String(512))
    strategie: Mapped[str | None] = mapped_column(String(256))
    justification: Mapped[str | None] = mapped_column(Text)
    valid_from_chapter: Mapped[int | None] = mapped_column(Integer)
    valid_to_chapter: Mapped[int | None] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer, default=1)
    auteur: Mapped[str] = mapped_column(String(32), default="nomenclature")
    # Confidence declared by the namer **or the council** (migration 0020, naming
    # plan N5): `None` for a mechanical decision or a human edit -
    # never for a `council` decision (strategy and confidence required by
    # `prepass.review.persist_corrections`).
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Inter-work inheritance (series) - cf. `Entity.origin_work_id`.
    origin_work_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin_ref_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    entity: Mapped[Entity] = relationship(back_populates="decisions")


class CharacterFact(Base):
    __tablename__ = "character_facts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    fact: Mapped[str] = mapped_column(Text)
    revealed_at_chapter: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer, default=1)
    # Provenance: prepass (extraction) | human (webui). Append-only, invariant 9.
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
    # Edit of a fact (W6): the new row **replaces** the
    # `supersedes_id` row (never an overwrite - history stays consultable).
    # Plain integer, no FK constraint: migration `0010` creates the column
    # as is, integrity is carried by the code (append-only, never a
    # row deletion).
    supersedes_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # D-5: fact fold - replacement of a **batch** (pre-pass digest) and
    # structured facets (statut / camp of the entity at the fact date).
    supersedes_ids: Mapped[list[int] | None] = mapped_column(JsonType, nullable=True)
    statut: Mapped[str | None] = mapped_column(String(64), nullable=True)
    camp: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Inter-work inheritance (series) - cf. `Entity.origin_work_id`.
    origin_work_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin_ref_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


def current_fact_rows(rows: Sequence[CharacterFact]) -> list[CharacterFact]:
    """Current facts of an entity: replaced ones leave the view (D-5).

    A row replaced by an edit (`supersedes_id`) or by a pre-pass fold
    (`supersedes_ids`) is no longer served; history stays in the database
    (append-only, invariant 9). Shared by the pre-pass fold and the bible
    loading: a single definition of the "current fact", so that the sheet
    cap and the rendered sheet never diverge.
    """
    superseded: set[int] = set()
    for f in rows:
        if f.supersedes_id is not None:
            superseded.add(f.supersedes_id)
        superseded.update(f.supersedes_ids or ())
    return [f for f in rows if f.id not in superseded]


class PersonMarker(Base):
    """Person marker (C-2, append-only): gender, self-reference, honorific.

    One row per dated observation - the material for the gender vote
    (`kind="gender"`), the self-reference (`kind="self_ref"`) and the
    honorific (`kind="honorific"`, `peer_entity_id` = speaker).
    """

    __tablename__ = "person_markers"
    __table_args__ = (
        UniqueConstraint(
            "entity_id", "kind", "form", "chapter", "version", name="uq_person_marker_obs"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    form: Mapped[str] = mapped_column(String(256))
    chapter: Mapped[int] = mapped_column(Integer)
    gender: Mapped[str | None] = mapped_column(String(16), nullable=True)
    register: Mapped[str | None] = mapped_column(String(64), nullable=True)
    peer_entity_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    evidence: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    # Provenance: prepass (extraction) | human (webui) | inherited. Invariant 9.
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Inter-work inheritance (series) - cf. `Entity.origin_work_id`.
    origin_work_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin_ref_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class EntityRelation(Base):
    __tablename__ = "entity_relations"
    __table_args__ = (
        UniqueConstraint("subject_id", "object_id", "version", name="uq_entity_relation_pair_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    subject_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    object_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    relation: Mapped[str] = mapped_column(String(256))
    evidence: Mapped[str | None] = mapped_column(Text)
    from_chapter: Mapped[int | None] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer, default=1)
    # Provenance: prepass (extraction) | human (webui). Append-only, invariant 9.
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Inter-work inheritance (series) - cf. `Entity.origin_work_id`.
    origin_work_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin_ref_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class SegmentRisk(Base):
    __tablename__ = "segment_risks"
    __table_args__ = (
        UniqueConstraint("segment_id", "version", name="uq_segment_risk_segment_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    segment_id: Mapped[str] = mapped_column(ForeignKey("segments.id"), index=True)
    note: Mapped[str] = mapped_column(Text)
    chapter_index: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer, default=1)
    # Provenance: prepass (extraction) | human (webui). Append-only, invariant 9.
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AddressRule(Base):
    __tablename__ = "address_matrix"
    __table_args__ = (
        UniqueConstraint("entity_a", "entity_b", "version", name="uq_address_pair_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_a: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    entity_b: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    form: Mapped[str] = mapped_column(String(8))
    # P9: register level of address (familier | neutre | respectueux |
    # honorifique) - `None` = not observed (row predating the column).
    niveau: Mapped[str | None] = mapped_column(String(16), nullable=True)
    from_chapter: Mapped[int | None] = mapped_column(Integer)
    to_chapter: Mapped[int | None] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer, default=1)
    # Provenance: prepass (extraction) | human (webui). Append-only, invariant 9.
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Inter-work inheritance (series) - cf. `Entity.origin_work_id`.
    origin_work_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin_ref_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class StyleGuide(Base):
    __tablename__ = "style_guide"
    __table_args__ = (UniqueConstraint("work_id", "version", name="uq_style_guide_work_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    content: Mapped[dict[str, Any]] = mapped_column(JsonType)
    # Provenance: prepass (extraction) | human (webui). Append-only, invariant 9.
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Inter-work inheritance (series) - cf. `Entity.origin_work_id`.
    origin_work_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin_ref_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class Summary(Base):
    __tablename__ = "summaries"
    __table_args__ = (
        UniqueConstraint("work_id", "scope", "ref_id", "version", name="uq_summary_scope_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    scope: Mapped[str] = mapped_column(String(16))
    ref_id: Mapped[str] = mapped_column(String(56))
    text: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SegmentTerm(Base):
    __tablename__ = "segment_terms"
    __table_args__ = (
        UniqueConstraint("segment_id", "entity_id", name="uq_segment_term"),
        Index("ix_segment_terms_entity_id", "entity_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    segment_id: Mapped[str] = mapped_column(ForeignKey("segments.id"), index=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id"))
    decision_version: Mapped[int] = mapped_column(Integer, default=1)
    occurrence_count: Mapped[int] = mapped_column(Integer, default=0)


class Translation(Base):
    __tablename__ = "translations"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_translations_idempotency"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    segment_id: Mapped[str] = mapped_column(ForeignKey("segments.id"), index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    texte: Mapped[str] = mapped_column(Text)
    context_hash: Mapped[str] = mapped_column(String(64), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    # Indexed: filter/group of impact previews and config drift (section 7.4,
    # D-M24) - the largest table, never a full scan in admin.
    model: Mapped[str | None] = mapped_column(String(256), index=True)
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    # Content fingerprint of the effective prompt (invariant 6, plan section 2.3): a
    # gap with the current fingerprint signals "produced by an earlier
    # version of the prompt" (review screen, J4). Nullable, no backfill.
    prompt_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bible_version: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class QaResult(Base):
    __tablename__ = "qa_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    translation_id: Mapped[int] = mapped_column(ForeignKey("translations.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # deterministic | judge
    checks: Mapped[Any | None] = mapped_column(JsonType)
    score: Mapped[float | None] = mapped_column(Float)
    # Version of the scoring protocol (`qa/routing.SCORE_VERSION`, migration 0021):
    # `NULL` = historical score; never a comparison between two versions.
    score_version: Mapped[str | None] = mapped_column(String(32))
    # Applied threshold set (`qa/thresholds.ThresholdSet.id`, migration 0022):
    # timestamped identifier `ts-YYYY-MM-DD-<fingerprint>`; `NULL` = row written
    # before this migration. Never a comparison between two threshold sets
    # (plan section 2.1) - the reader groups by `threshold_set`.
    threshold_set: Mapped[str | None] = mapped_column(String(64))
    verdict: Mapped[str | None] = mapped_column(String(16))
    judge_model: Mapped[str | None] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditFindingRow(Base):
    """Consistency audit finding, **persisted per round** (G-1).

    Append-only (invariant 9): an audit round never overwrites the previous one.
    `status` traces what the closed loop did with the finding:
    `reported` (warning, never rewritten, G-4), `repaired` (absent from the
    next round), `remaining` (still present at the end of the bounded
    loop); `open` only exists between detection and the next round.
    """

    __tablename__ = "audit_findings"
    __table_args__ = (
        # Audit history: filter by work + sort `round DESC, id`.
        Index("ix_audit_findings_work_round", "work_id", "round", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    round: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(16), default="warning")
    entity_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    segment_id: Mapped[str | None] = mapped_column(
        String(56), ForeignKey("segments.id"), nullable=True, index=True
    )
    details: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LlmCall(Base):
    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str | None] = mapped_column(String(64), index=True)
    # Filter by role (translation stats, provenance log): indexed -
    # the table grows with each LLM call (migration 0014).
    role: Mapped[str] = mapped_column(String(32), index=True)
    model: Mapped[str] = mapped_column(String(256))
    # Backend that served the call (`llm_backends.id`, migration 0016):
    # multi-backend provenance (D-M1/D-M8) - which endpoint produced what.
    backend_id: Mapped[str | None] = mapped_column(String(64), index=True)
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    # Effective bible version at the time of the call (invariant 2/9);
    # None for calls outside the bible (upstream pre-pass, calibration).
    bible_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0)
    reasoning_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), index=True)
    status: Mapped[str] = mapped_column(String(16), default="ok")
    payload_ref: Mapped[str | None] = mapped_column(String(1024))
    # Opt-in debug (`llm_debug_payloads`, migration 0031): request body and
    # response text actually exchanged, UTF-8 sizes and reasoning levers
    # used. `NULL` when the setting is disabled (no
    # write, no cost). These columns are never read by the
    # existing consumers (telemetry, provenance): explicit debug access.
    request_payload: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    response_payload: Mapped[str | None] = mapped_column(Text, nullable=True)
    request_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thinking: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    # Provenance of the unit of work (migration 0033): job, chapter and window
    # when the caller knows them. Nullable, no backfill: a call outside the
    # pipeline (calibration, tool) stays explicitly without invented provenance.
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chapter_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    window_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Judge pass provenance: pass index, total number of passes and
    # batch index. `None` for a call that is not a judge pass.
    pass_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    judge_passes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    batch_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Reason for the reinforced mode of a hard window (`hard_window`,
    # `scene_risk`), to attribute an extra pass cost to its cause.
    hard_window_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    models: Mapped[str | None] = mapped_column(JsonType)
    prompts_version: Mapped[str | None] = mapped_column(String(32))
    bible_version: Mapped[int | None] = mapped_column(Integer)
    config: Mapped[str | None] = mapped_column(JsonType)
    # Configuration version pinned to the run (D-M12, migration 0016):
    # application counter of `llm_config_versions` (D-M4), 0 = pre-migration.
    config_version: Mapped[int | None] = mapped_column(Integer)
    git_commit: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="running")
    # Chapter coverage of the pre-pass manifest (BF-03, migration 0019):
    # sorted list of chapter indexes actually covered by the freeze. `None` =
    # old manifest, unknown coverage - never taken for a complete
    # pre-pass. Inert for the other run types.
    coverage: Mapped[list[int] | None] = mapped_column(JsonType, nullable=True)


class User(Base):
    """Webui account (D-W2). Roles: `admin` | `editor` | `reader`."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="reader")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Seed `admin`/`admin`: password change is forced on first login.
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Webui theme preference (`dark`/`light`): follows the account; `None` =
    # follow the browser (`localStorage` then `prefers-color-scheme`).
    theme: Mapped[str | None] = mapped_column(String(8), nullable=True)


class UserSession(Base):
    """Revocable server session (D-W2). Never the token in clear: `token_hash`."""

    __tablename__ = "sessions"
    __table_args__ = (Index("ix_sessions_token_hash", "token_hash", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    csrf_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(512))


class Job(Base):
    """Execution of a step controllable from the webui (D-W3)."""

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    stage: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    params: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    result: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    # Current progress `{phase, current, total, message}` (W6): the
    # SSE events `job.progress` are ephemeral, this column survives the
    # page reload.
    progress: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    triggered_by: Mapped[str | None] = mapped_column(String(64))
    workflow_id: Mapped[str | None] = mapped_column(String(128))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditLog(Base):
    """Log of human modifications (invariant 9, D-W4)."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    action: Mapped[str] = mapped_column(String(64))
    entity_type: Mapped[str | None] = mapped_column(String(32))
    entity_id: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LlmBackend(Base):
    """LLM backend: provider + address + secret (config migration, D-M1).

    The stable id (`bk_` + 12 hex) enters the `spec` of the roles (D-M8):
    renaming a backend invalidates no translation. The API key is never
    stored in clear (`api_key_enc`, D-M3) nor ever returned by the API (D-M11).
    """

    __tablename__ = "llm_backends"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    provider: Mapped[str] = mapped_column(String(64))
    base_url: Mapped[str] = mapped_column(String(512))
    protocol: Mapped[str] = mapped_column(String(32))  # openai_chat | openai_responses
    api_key_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_hint: Mapped[str | None] = mapped_column(String(8), nullable=True)
    key_cipher_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    extra_headers: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    timeout_s: Mapped[float] = mapped_column(Float, default=600.0)
    max_concurrency: Mapped[int] = mapped_column(Integer, default=0)
    # Emission rate of this backend (calls per second): NULL = inherits the
    # global setting `llm_rate_limit_per_second`, 0 = unlimited. Process-local.
    rate_limit_per_second: Mapped[float | None] = mapped_column(Float, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LlmModel(Base):
    """Model registered on a backend (chosen and configured by the admin, D-M6/D-M7).

    `active` distinguishes the model **added to the instance** (admin choice:
    manual entry or addition from the catalog) from the mere candidate discovered
    by a catalog scan - only an `active` model is offered to the roles.
    The thinking profile (`reasoning_options`, D-M16) reuses the options that the
    provider publishes; the active mode (`thinking` / `reasoning_effort` /
    `reasoning_budget`) is now carried by the **role** (`llm_roles`), no longer
    by the model. The three corresponding columns remain here in **legacy
    deprecated** (reversible additive migration `0030`): no role resolution
    reads them anymore. No price column (D-M22): the cost comes from the SDK
    map, off-map / local = 0 $.
    """

    __tablename__ = "llm_models"
    __table_args__ = (
        UniqueConstraint("backend_id", "model_name", name="uq_llm_models_backend_model"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    backend_id: Mapped[str] = mapped_column(
        ForeignKey("llm_backends.id", ondelete="CASCADE"), index=True
    )
    model_name: Mapped[str] = mapped_column(String(256))
    source: Mapped[str] = mapped_column(String(16))  # provider | manual | catalog
    #: Added to the instance (admin choice) vs candidate discovered by the scan.
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    supports_structured_output: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reasoning_options: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    #: Legacy deprecated (migration `0030`): the active mode lives on `llm_roles`.
    #: Columns kept (never deleted) but no longer read by the resolution.
    thinking: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reasoning_effort: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reasoning_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LlmRole(Base):
    """Assignment of a model to a role (D-M14: "Roles" screen).

    Thinking (`thinking` / `reasoning_effort` / `reasoning_budget`) is carried
    by the **role** (operator decision, migration `0030`): two roles sharing
    the same model can think differently. The published profile
    (`llm_models.reasoning_options`) remains the source of allowed values and
    bounds the choice. `effort_ladder` drives the escalation of hard windows
    (D-M20) and stays outside `spec`.
    """

    __tablename__ = "llm_roles"

    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    backend_id: Mapped[str] = mapped_column(ForeignKey("llm_backends.id"), index=True)
    model: Mapped[str] = mapped_column(String(256))
    max_token: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Role temperature (F-9, T11): `NULL` = role default
    #: (`roles.DEFAULT_ROLE_TEMPERATURES`), never an invented value.
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: Reasoning levers of the role (migration `0030`): `NULL` = no
    #: explicit setting (provider default). `thinking: false` is the
    #: operator kill-switch; it excludes effort and budget.
    thinking: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reasoning_effort: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reasoning_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)
    effort_ladder: Mapped[list[str] | None] = mapped_column(JsonType)
    output_mode: Mapped[str] = mapped_column(String(16), default="tool_call")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AppSetting(Base):
    """Typed application setting (ex-`.env`, D-M23/D-M26).

    The value is validated against `SETTING_SCHEMAS` on write
    (`factory.llm.config_store`): never an opaque value.
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JsonType)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LlmConfigVersion(Base):
    """Configuration log: audit + run pinning (D-M12).

    Snapshot of the effective config (without secret) at each change;
    read-only - no restore (D-M19). The counter is application-level
    (D-M4): key rotation or migration without translation invalidation.
    """

    __tablename__ = "llm_config_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JsonType)
    changed_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
