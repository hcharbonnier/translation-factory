"""Modèles ORM SQLAlchemy 2.0 (source de vérité : PostgreSQL + pgvector).

Contraintes clés :
- `translations.idempotency_key` UNIQUE ;
- index sur `segment_terms(entity_id)` ;
- `term_decisions` et `style_guide` en append-only (nouvelle version = nouvelle ligne).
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
    # Archivage webui (W6) : marquage, pas de suppression — la provenance reste
    # consultable (invariant 9). Un job actif interdit l'archivage.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Verrou d'acquisition de jobs (BF-05) : chaque création de job incrémente
    # cette colonne dans sa transaction — le verrou de ligne qui en résulte
    # atomise la section critique « contrôle des conflits + insertion » entre
    # processus. Aucune logique métier ne lit cette valeur.
    job_lock_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Politique de traduction : noms (personnages, organisations, lieux) et
    # conventions de mesures (distance, poids, volume, surface, vitesse,
    # temperature). `NULL` = `auto` sur les trois categories de noms et
    # `original` sur les six mesures : comportement historique des oeuvres
    # anterieures. Les valeurs sont validees a l'ecriture par l'API
    # (`factory.translation_policy`).
    translation_policy: Mapped[dict[str, Any] | None] = mapped_column(
        JsonType, nullable=True
    )
    # Origine heritee d'une serie : id de l'oeuvre de reference dont la
    # politique a ete copiee (jamais la provenance d'un choix local).
    translation_policy_origin: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    # Confirmation explicite de la politique (migration `0035`) : chaque PUT
    # reussi pose la date courante. `NULL` = jamais confirmee (la pre-passe
    # avertit sans bloquer). Metadonnee hors du JSON de politique et hors de
    # toute empreinte : elle n'invalide rien. Jamais copiee par l'heritage.
    translation_policy_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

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
    inline_tags: Mapped[str | None] = mapped_column(Text)  # JSON list de jetons

    chapter: Mapped[Chapter] = relationship(back_populates="segments")


class ChapterAuthorNote(Base):
    """Paratexte retiré à l'ingestion, tracé (E-5/E-5b : rien sans trace).

    ``cause`` : `rule` (règle de profil) | `repeated-header` (repli structurel).
    Append-only par remplacement d'œuvre : `save_work` purge et recrée.
    """

    __tablename__ = "chapter_author_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chapter_id: Mapped[str] = mapped_column(ForeignKey("chapters.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    cause: Mapped[str] = mapped_column(String(24), default="rule")

    chapter: Mapped[Chapter] = relationship(back_populates="author_notes")


class WorkMetadata(Base):
    """Traduction des métadonnées d'œuvre (E-4 : étape « métadonnées »).

    ``field`` : `title` | `author` — forme cible du titre et de l'auteur pour
    l'export (DC). Append-only : la dernière ligne par champ fait foi
    (invariant 9, provenance complète : modèle et version de prompt).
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
    # C-2 : genre réduit (vote majoritaire pondéré par les preuves) + régime
    # courant (`gender_from_chapter` = chapitre d'entrée de la transition).
    gender: Mapped[str | None] = mapped_column(String(16), nullable=True)
    gender_from_chapter: Mapped[int | None] = mapped_column(Integer)
    # D-8 : rôle narratif réduit (heuristique de priorité du noyau de bible).
    role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # D-4 : homonyme discriminé + lien d'alias daté (révélation d'identité).
    # `alias_of` = ID de l'entité cible — intégrité portée par le code (comme
    # `supersedes_id`), pas de FK : la cible peut être élaguée sans casser la
    # source (append-only, jamais de suppression de ligne).
    disambiguator: Mapped[str | None] = mapped_column(String(128), nullable=True)
    alias_of: Mapped[str | None] = mapped_column(String(40), nullable=True)
    alias_of_from_chapter: Mapped[int | None] = mapped_column(Integer)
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
    # Confiance déclarée par le namer **ou le conseil** (migration 0020, plan
    # nommage N5) : `None` pour une décision mécanique ou une édition humaine —
    # jamais pour une décision `council` (stratégie et confiance exigées par
    # `prepass.review.persist_corrections`).
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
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
    # D-5 : fold de faits — remplacement d'un **lot** (condensé pré-passe) et
    # facettes structurées (statut / camp de l'entité à la date du fait).
    supersedes_ids: Mapped[list[int] | None] = mapped_column(JsonType, nullable=True)
    statut: Mapped[str | None] = mapped_column(String(64), nullable=True)
    camp: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Héritage inter-œuvres (série) — cf. `Entity.origin_work_id`.
    origin_work_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin_ref_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


def current_fact_rows(rows: Sequence[CharacterFact]) -> list[CharacterFact]:
    """Faits courants d'une entité : les remplacés sortent de la vue (D-5).

    Une ligne remplacée par une édition (`supersedes_id`) ou par un fold de la
    pré-passe (`supersedes_ids`) n'est plus servie ; l'historique reste en base
    (append-only, invariant 9). Partagé par le fold pré-passe et le chargement
    de la bible : une seule définition du « fait courant », pour que le plafond
    de fiche et la fiche rendue ne divergent jamais.
    """
    superseded: set[int] = set()
    for f in rows:
        if f.supersedes_id is not None:
            superseded.add(f.supersedes_id)
        superseded.update(f.supersedes_ids or ())
    return [f for f in rows if f.id not in superseded]


class PersonMarker(Base):
    """Marqueur de personne (C-2, append-only) : genre, auto-désignation, honorifique.

    Une ligne par observation datée — la matière du vote de genre
    (`kind="gender"`), de l'auto-désignation (`kind="self_ref"`) et de
    l'honorifique (`kind="honorific"`, `peer_entity_id` = locuteur).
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
    # Provenance : prepass (extraction) | human (webui) | inherited. Invariant 9.
    auteur: Mapped[str] = mapped_column(String(16), default="prepass")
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
    # P9 : niveau de registre de l'appel (familier | neutre | respectueux |
    # honorifique) — `None` = non observé (ligne antérieure à la colonne).
    niveau: Mapped[str | None] = mapped_column(String(16), nullable=True)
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
    # Indexé : filtre/groupe des aperçus d'impact et du drift de config (§7.4,
    # D-M24) — la plus grosse table, jamais de parcours complet en admin.
    model: Mapped[str | None] = mapped_column(String(256), index=True)
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    # Empreinte de contenu du prompt effectif (invariant 6, plan §2.3) : un
    # écart avec l'empreinte courante signale « produit par une version
    # antérieure du prompt » (écran de relecture, J4). Nullable, sans backfill.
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
    # Version du protocole de score (`qa/routing.SCORE_VERSION`, migration 0021) :
    # `NULL` = score historique ; jamais de comparaison entre deux versions.
    score_version: Mapped[str | None] = mapped_column(String(32))
    # Jeu de seuils appliqué (`qa/thresholds.ThresholdSet.id`, migration 0022) :
    # identifiant horodaté `ts-AAAA-MM-JJ-<empreinte>` ; `NULL` = ligne écrite
    # avant cette migration. Jamais de comparaison entre deux jeux de seuils
    # (plan §2.1) — le lecteur regroupe par `threshold_set`.
    threshold_set: Mapped[str | None] = mapped_column(String(64))
    verdict: Mapped[str | None] = mapped_column(String(16))
    judge_model: Mapped[str | None] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditFindingRow(Base):
    """Signalement de l'audit de cohérence, **persisté par ronde** (G-1).

    Append-only (invariant 9) : une ronde d'audit n'écrase jamais la précédente.
    `status` trace ce que la boucle fermée a fait du signalement :
    `reported` (warning, jamais de réécriture, G-4), `repaired` (absent de la
    ronde suivante), `remaining` (toujours présent à la fin de la boucle
    bornée) ; `open` n'existe qu'entre la détection et la ronde suivante.
    """

    __tablename__ = "audit_findings"
    __table_args__ = (
        # Historique d'audit : filtre par œuvre + tri `round DESC, id`.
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
    # Filtre par rôle (stats de traduction, journal de provenance) : indexé —
    # la table croît à chaque appel LLM (migration 0014).
    role: Mapped[str] = mapped_column(String(32), index=True)
    model: Mapped[str] = mapped_column(String(256))
    # Backend ayant servi l'appel (`llm_backends.id`, migration 0016) :
    # provenance multi-backend (D-M1/D-M8) — quel endpoint a produit quoi.
    backend_id: Mapped[str | None] = mapped_column(String(64), index=True)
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
    # Debug opt-in (`llm_debug_payloads`, migration 0031) : corps de requete et
    # texte de reponse effectivement echanges, tailles UTF-8 et leviers de
    # raisonnement utilises. `NULL` quand le reglage est desactive (aucune
    # ecriture, aucun cout). Ces colonnes ne sont jamais lues par les
    # consommateur existants (telemetrie, provenance) : acces debug explicite.
    request_payload: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    response_payload: Mapped[str | None] = mapped_column(Text, nullable=True)
    request_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thinking: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    # Provenance d'unite de travail (migration 0033) : job, chapitre et fenetre
    # quand l'appelant les connait. Nullables, sans backfill : un appel hors
    # pipeline (calibrage, outil) reste explicitement sans provenance inventee.
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chapter_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    window_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Provenance de passe du juge : index de passe, nombre total de passes et
    # index de lot. `None` pour un appel qui n'est pas une passe de juge.
    pass_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    judge_passes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    batch_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Raison du mode renforce d'une fenetre difficile (`hard_window`,
    # `scene_risk`), pour attribuer un surcout de passes a sa cause.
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
    # Version de configuration épinglée au run (D-M12, migration 0016) :
    # compteur applicatif de `llm_config_versions` (D-M4), 0 = pré-migration.
    config_version: Mapped[int | None] = mapped_column(Integer)
    git_commit: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="running")
    # Couverture de chapitres du manifeste de pré-passe (BF-03, migration 0019) :
    # liste triée des index de chapitres réellement couverts par le gel. `None` =
    # manifeste ancien, couverture inconnue — jamais pris pour une pré-passe
    # complète. Inerte pour les autres types de run.
    coverage: Mapped[list[int] | None] = mapped_column(JsonType, nullable=True)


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


class LlmBackend(Base):
    """Backend LLM : provider + adresse + secret (migration de config, D-M1).

    L'id stable (`bk_` + 12 hex) entre dans le `spec` des rôles (D-M8) :
    renommer un backend n'invalide aucune traduction. La clé API n'est jamais
    stockée en clair (`api_key_enc`, D-M3) ni jamais renvoyée par l'API (D-M11).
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
    # Debit d'emissions de ce backend (appels par seconde) : NULL = herite du
    # reglage global `llm_rate_limit_per_second`, 0 = illimite. Processus-local.
    rate_limit_per_second: Mapped[float | None] = mapped_column(Float, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LlmModel(Base):
    """Modèle enregistré sur un backend (choisi et configuré par l'admin, D-M6/D-M7).

    `active` distingue le modèle **ajouté à l'instance** (choix de l'admin :
    saisie manuelle ou ajout depuis le catalogue) du simple candidat découvert
    par un relevé de catalogue — seul un modèle `active` est proposé aux rôles.
    Le profil de thinking (`reasoning_options`, D-M16) reprend les options que le
    provider publie ; le mode actif (`thinking` / `reasoning_effort` /
    `reasoning_budget`) est desormais porte par le **role** (`llm_roles`), plus
    par le modele. Les trois colonnes correspondantes restent ici en **legacy
    deprecie** (migration additive reversible `0030`) : plus aucune resolution de
    role ne les lit. Pas de colonne de prix (D-M22) : le cout vient de la carte
    du SDK, hors carte / local = 0 $.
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
    #: Ajouté à l'instance (choix de l'admin) vs candidat découvert au relevé.
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    supports_structured_output: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reasoning_options: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    #: Legacy deprecie (migration `0030`) : le mode actif vit sur `llm_roles`.
    #: Colonnes conservees (jamais supprimees) mais plus lues par la resolution.
    thinking: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reasoning_effort: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reasoning_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LlmRole(Base):
    """Affectation d'un modele a un role (D-M14 : ecran « Roles »).

    Le thinking (`thinking` / `reasoning_effort` / `reasoning_budget`) est porte
    par le **role** (decision operateur, migration `0030`) : deux roles partageant
    le meme modele peuvent penser differemment. Le profil publie
    (`llm_models.reasoning_options`) reste la source des valeurs autorisees et
    borne le choix. `effort_ladder` pilote l'escalade des fenetres difficiles
    (D-M20) et reste hors `spec`.
    """

    __tablename__ = "llm_roles"

    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    backend_id: Mapped[str] = mapped_column(ForeignKey("llm_backends.id"), index=True)
    model: Mapped[str] = mapped_column(String(256))
    max_token: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Température du rôle (F-9, T11) : `NULL` = défaut du rôle
    #: (`roles.DEFAULT_ROLE_TEMPERATURES`), jamais une valeur inventée.
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: Leviers de raisonnement du rôle (migration `0030`) : `NULL` = aucun
    #: reglage explicite (defaut du provider). `thinking: false` est le
    #: kill-switch operateur ; il exclut effort et budget.
    thinking: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reasoning_effort: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reasoning_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)
    effort_ladder: Mapped[list[str] | None] = mapped_column(JsonType)
    output_mode: Mapped[str] = mapped_column(String(16), default="tool_call")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AppSetting(Base):
    """Réglage d'application typé (ex-`.env`, D-M23/D-M26).

    La valeur est validée contre `SETTING_SCHEMAS` à l'écriture
    (`factory.llm.config_store`) : jamais de valeur opaque.
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JsonType)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LlmConfigVersion(Base):
    """Journal de configuration : audit + épinglage de run (D-M12).

    Instantané de la config effective (sans secret) à chaque changement ;
    consultation seule — pas de restore (D-M19). Le compteur est applicatif
    (D-M4) : rotation de clé ou migration sans invalidation de traduction.
    """

    __tablename__ = "llm_config_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JsonType)
    changed_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
