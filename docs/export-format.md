# EPUB + JSONL export format

Reference document for the format produced by `translate-factory export` (M5, E-7,
V11 registry). The export is **deterministic and offline**: it rebuilds from the
persisted IR, applies the typography of the target language profile and depends
on no model call.

## Files produced

For a work `work_id` and an output directory `out`:

- `out/<work_id>.epub`: rebuilt EPUB 3.
- `out/<work_id>.jsonl`: bilingual alignment, one JSON line per published segment.

`translate-factory export <work_id> --jsonl-only` writes only the JSONL. Without
this option, both files are produced.

## EPUB structure

- One XHTML file per **rendered** chapter, named `chapter_<index:04d>.xhtml`
  (chapter index on 4 digits). A chapter is rendered if it has at least one
  published body segment (`accepted` or `flagged`) outside title. A chapter
  whose title alone is translated is excluded from the EPUB and from the JSONL.
- Stable anchors:
  - chapter section: `id="chapter-<index:04d>"` (for example
    `chapter-0001`);
  - chapter title: `id="<segment_id>"` of the `title` segment when it is
    published, otherwise the section anchor;
  - each body paragraph: `id="<segment_id>"` (for example
    `w1.c0001.p00002`).
- The segment identifiers are those of the IR, generated at ingestion and
  never derived from the text.
- The table of contents (`nav.xhtml` and `toc.ncx`) is hierarchical:
  - level 1: each named arc, which corresponds to a volume or a part when a
    volume header opened the arc (`Volume 1`, `Partie 2`, etc.). An unnamed arc
    uses the fallback `#<index>`;
  - level 2: the chapters of the arc, in reading order;
  - appendices: glossary and notes stay at level 1, outside arc sections;
  - chapters outside any arc slice: level 1.
- Each chapter entry points to the stable section anchor
  (`chapter_0001.xhtml#chapter-0001`). The appendices point to
  `glossaire.xhtml#glossary` and `notes.xhtml#notes`.
- The chapter, glossary and notes labels come from the target language profile
  (`chapter_label`, `glossary_label`, `notes_label`), with the fallbacks
  documented in `factory/languages.py`.

## JSONL

### Encoding and order

- UTF-8, LF line endings, one JSON object per line, `ensure_ascii=False`.
- Canonical order: increasing `chapter`, then increasing `segment`, then
  increasing `id` (final tie-break). The order is applied on write; it does not
  depend on the SQL line order.
- Only the chapters rendered in the EPUB are exported: each `anchor` points to
  a file and an id actually present.
- A re-export from the same IR produces a byte-for-byte identical file.

### Compatibility

The schema is additive: the historical fields (`id`, `chapter`, `segment`,
`type`, `source`, `target`, `context_hash`, `model`, `status`, `author`) keep
their name and meaning. `schema`, `arc`, `arc_name` and `anchor` are new
fields; a reader that ignores unknown fields remains compatible. A strict
reader must check `schema` before assuming the presence of the additional
fields.

### Versioned schema

Current version: `translation-factory/export-jsonl/v1`, carried by the `schema`
field of each line. The fields are serialized in this order:

| Field | Type | Description |
|---|---|---|
| `schema` | string | Schema version (`translation-factory/export-jsonl/v1`). |
| `id` | string | Stable segment ID (`w<oeuvre>.c<chapitre>.p<index>`). |
| `chapter` | int | Chapter index in the work. |
| `segment` | int | Segment index in the chapter. |
| `type` | string | `dialogue`, `narration`, `poem`, `system`, `author_note` or `title`. |
| `arc` | int \| null | Index of the arc/volume containing the chapter, otherwise `null`. |
| `arc_name` | string \| null | Name of the arc/volume, otherwise `null`. |
| `anchor` | string | Stable link `chapter_<index>.xhtml#<segment_id>`. |
| `source` | string | Clean source text (inline markup removed, spaces normalized). |
| `target` | string | Typographed clean target text. |
| `context_hash` | string \| null | Fingerprint of the published translation context. |
| `model` | string \| null | Model of the published attempt. |
| `status` | string | `accepted` or `flagged`. |
| `author` | string | `human` for a human edition, otherwise `machine`. |

The source and target text is cleaned before serialization: the inline tags
`<i>`, `<b>`, `</i>`, `</b>` and `<br/>` are replaced by a space, then the runs
of spaces are collapsed. Typography (quotation marks, non-breaking spaces) is
applied to `target` by the target language profile.

### Escaping

`json.dumps` escapes quotation marks, backslashes, line breaks and control
characters. A JSONL line therefore never contains a raw line break. The
non-ASCII characters remain readable (`ensure_ascii` disabled).

Example line (fields folded for readability):

```json
{"schema": "translation-factory/export-jsonl/v1", "id": "w1.c0001.p00002", "chapter": 1, "segment": 2, "type": "dialogue", "arc": 1, "arc_name": "Volume 1", "anchor": "chapter_0001.xhtml#w1.c0001.p00002", "source": "...", "target": "...", "context_hash": "...", "model": "...", "status": "accepted", "author": "machine"}
```

## Idempotency and determinism

- No LLM call is made by the export.
- The selection of the final translation is the highest attempt among
  `accepted` / `flagged`, with `(attempt, id)` tie-break.
- The file names, EPUB item IDs and anchors are derived from the indexes and
  stable IDs, never from the text.
- The EPUB archive is rewritten with a fixed timestamp, `mimetype` first and
  uncompressed, members sorted by name: two exports of the same IR are
  byte-for-byte identical.
- The counters returned by `build_epub` (`chapter_count`, `segment_count`)
  reflect exactly the rendered content.

## Tests

- `tests/integration/test_m5.py`: EPUB validity, hierarchical TOC, anchors,
  JSONL schema, order, idempotency, JSONL-only export.
- `tests/unit/test_export_jsonl.py`: schema, stable order, anchors, cleaning,
  escaping, title-only chapters excluded.