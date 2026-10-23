"""Modèles ORM SQLAlchemy 2.0 (source de vérité : PostgreSQL + pgvector).

Contraintes clés :
- `translations.idempotency_key` UNIQUE ;
- index sur `segment_terms(entity_id)` ;
- `term_decisions` et `style_guide` en append-only (nouvelle version = nouvelle ligne).
"""

from __future__ import annotations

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
    # Archivage webui (W6) : marquage, pas de suppression — la provenance reste
    # consultable (invariant 9). Un job actif interdit l'archivage.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    arcs: Mapped[list[Arc]] = relationship(back_populates="work")
    chapters: Mapped[list[Chapter]] = relationship(back_populates="work")


class WorkRelation(Base):
    """Relation entre œuvres (série littéraire) : suite, même univers, préquelle.

    `work_id` déclare sa relation à `related_work_id` : `sequel` (suite directe),
    `same_universe` (même univers, pas une suite) ou `prequel`. Une œuvre peut
    porter plusieurs relations ; la chaîne des `sequel` ordonne une série
    (tome 1 → tome 2 → …). Contraintes applicatives : jamais d'auto-lien,
    acyclicité des `sequel` (`factory.bible.inherit`).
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


class Segment(Base):
    __tablename__ = "segments"

    id: Mapped[str] = mapped_column(String(56), primary_key=True)
    chapter_id: Mapped[str] = mapped_column(ForeignKey("chapters.id"), index=True)
    index: Mapped[int] = mapped_column(Integer)
    source_text: Mapped[str] = mapped_column(Text)
    source_hash: Mapped[str] = mapped_column(String(64), index=True)
    char_count: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(16), default="narration")
    inline_tags: Mapped[str | None] = mapped_column(Text)  # JSON list de jetons

    chapter: Mapped[Chapter] = relationship(back_populates="segments")


class Entity(Base):
    __tablename__ = "entities"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    type: Mapped[str] = mapped_column(String(16))
    canonical_form: Mapped[str] = mapped_column(String(256))
    first_chapter: Mapped[int | None] = mapped_column(Integer)
    revealed_at_chapter: Mapped[int | None] = mapped_column(Integer)
    # Héritage inter-œuvres (série, WorkRelation) : ligne copiée depuis la bible
    # d'une œuvre antérieure (`auteur="inherited"`). Pas de FK — comme
    # `supersedes_id`, la provenance survit à la purge de la source ; l'intégrité
    # est portée par le code (append-only, jamais de suppression de ligne).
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
    # Régime versionné partagé (W6, invariants 2/6/9) : une édition crée une
    # nouvelle ligne pour (entity_id, alias_form) — append-only.
    version: Mapped[int] = mapped_column(Integer, default=1)
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
    # Héritage inter-œuvres (série) — cf. `Entity.origin_work_id`.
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
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Héritage inter-œuvres (série) — cf. `Entity.origin_work_id`.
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
    # Provenance : prepass (extraction) | human (webui). Append-only, invariant 9.
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
    # Édition d'un fait (W6) : la nouvelle ligne **remplace** la ligne
    # `supersedes_id` (jamais d'écrasement — l'historique reste consultable).
    # Entier simple, pas de contrainte FK : la migration `0010` crée la colonne
    # telle quelle, l'intégrité est portée par le code (append-only, jamais de
    # suppression de ligne).
    supersedes_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Héritage inter-œuvres (série) — cf. `Entity.origin_work_id`.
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
    # Provenance : prepass (extraction) | human (webui). Append-only, invariant 9.
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Héritage inter-œuvres (série) — cf. `Entity.origin_work_id`.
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
    # Provenance : prepass (extraction) | human (webui). Append-only, invariant 9.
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
    from_chapter: Mapped[int | None] = mapped_column(Integer)
    to_chapter: Mapped[int | None] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer, default=1)
    # Provenance : prepass (extraction) | human (webui). Append-only, invariant 9.
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Héritage inter-œuvres (série) — cf. `Entity.origin_work_id`.
    origin_work_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin_ref_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class StyleGuide(Base):
    __tablename__ = "style_guide"
    __table_args__ = (UniqueConstraint("work_id", "version", name="uq_style_guide_work_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    content: Mapped[dict[str, Any]] = mapped_column(JsonType)
    # Provenance : prepass (extraction) | human (webui). Append-only, invariant 9.
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Héritage inter-œuvres (série) — cf. `Entity.origin_work_id`.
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
    model: Mapped[str | None] = mapped_column(String(256))
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    bible_version: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class QaResult(Base):
    __tablename__ = "qa_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    translation_id: Mapped[int] = mapped_column(ForeignKey("translations.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # deterministic | judge
    checks: Mapped[str | None] = mapped_column(JsonType)
    score: Mapped[float | None] = mapped_column(Float)
    verdict: Mapped[str | None] = mapped_column(String(16))
    judge_model: Mapped[str | None] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LlmCall(Base):
    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str | None] = mapped_column(String(64), index=True)
    # Filtre par rôle (stats de traduction, journal de provenance) : indexé —
    # la table croît à chaque appel LLM (migration 0014).
    role: Mapped[str] = mapped_column(String(32), index=True)
    model: Mapped[str] = mapped_column(String(256))
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    # Version de bible effective au moment de l'appel (invariant 2/9) ;
    # None pour les appels hors bible (pré-passe amont, calibrage).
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
    git_commit: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="running")


class User(Base):
    """Compte de la webui (D-W2). Rôles : `admin` | `editor` | `reader`."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="reader")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Seed `admin`/`admin` : le changement de mot de passe est forcé à la 1re connexion.
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Préférence de thème webui (`dark`/`light`) : suit le compte ; `None` =
    # suivre le navigateur (`localStorage` puis `prefers-color-scheme`).
    theme: Mapped[str | None] = mapped_column(String(8), nullable=True)


class UserSession(Base):
    """Session serveur révocable (D-W2). Jamais le jeton en clair : `token_hash`."""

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
    """Exécution d'une étape pilotable depuis la webui (D-W3)."""

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    stage: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    params: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    result: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    # Progression courante `{phase, current, total, message}` (W6) : les
    # événements SSE `job.progress` sont éphémères, cette colonne survit au
    # rechargement de la page.
    progress: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    triggered_by: Mapped[str | None] = mapped_column(String(64))
    workflow_id: Mapped[str | None] = mapped_column(String(128))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditLog(Base):
    """Journal des modifications humaines (invariant 9, D-W4)."""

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
