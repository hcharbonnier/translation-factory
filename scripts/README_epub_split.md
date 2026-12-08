# Deterministic EPUB series splitter

`scripts/split_epub_series.py` splits one EPUB into consecutive volumes of N
chapters. It is a reusable, standard-library-only tool: no database, no LLM, no
network.

## Usage

```sh
python scripts/split_epub_series.py example/book.epub \
    --output-dir example/series \
    --chapters-per-volume 3
```

Options:

| Option | Default | Meaning |
|---|---|---|
| `--output-dir` | `<source parent>/series` | directory receiving the volumes |
| `--chapters-per-volume` | `3` | chapter count per volume; the last volume may be shorter |
| `--prefix` | `volume` | output file name prefix |
| `--manifest` | `manifest.json` | manifest file name inside the output directory |
| `--force` | off | overwrite existing volume files |

The output directory and the emitted EPUBs are gitignored (`example/`, `*.epub`).

## What it preserves

- Chapter discovery and reading order come from the OPF `spine`, never from file
  names. All linear spine XHTML documents are chapters; `linear="no"` documents
  are auxiliary and are used only when no linear chapter exists. The navigation
  document supplies titles; a chapter missing from the nav is still kept, and nav
  entries outside the spine are ignored. When the nav is missing or unparseable,
  chapter `<title>` elements and then an NCX `navMap` are used.
- Each chapter XHTML payload is copied byte for byte. Its SHA-256 is recorded in
  the manifest and re-checked after the archive is written.
- Metadata (title, creator, language, role, and the remaining `dc`/`meta`
  entries) is copied from the source package. The `dc:identifier` is replaced by
  a deterministic UUIDv5 derived from the source file hash, the source
  identifier and the chapter IDs, so every volume has a distinct but reproducible
  identifier. A missing or dangling `unique-identifier` reference is repaired.
- The OPF manifest and spine are rebuilt for the volume subset. Shared non-XHTML
  resources (CSS, images, fonts) are copied at their original paths. An NCX is
  rebuilt for the volume when the source has one; the EPUB 2 `spine@toc`
  attribute is dropped because the output package declares EPUB 3.
- The EPUB 3 navigation document is created when absent and rebuilt with the
  volume chapter list, keeping the source language, titles and stylesheet links.
- The `container.xml` and `mimetype` entries are regenerated. Duplicate manifest
  IDs are rejected instead of silently collapsed.

Chapter documents are not edited. A cross-chapter hyperlink inside a chapter
would therefore point outside its volume; the sample corpus has no such links.
Encrypted EPUBs (`META-INF/encryption.xml`) are rejected rather than copied
without their encryption metadata.

## Determinism

- Fixed zip timestamps (`1980-01-01T00:00:00`), fixed Unix file mode, fixed
  entry order (`mimetype`, container, package, nav, NCX, resources, chapters).
- `mimetype` is stored uncompressed, has no extra field, and is always the first
  entry at offset zero.
- Package serialization uses fixed namespace prefixes (default OPF, `dc`), so
  output bytes do not depend on the source prefixes or on earlier files read in
  the same process.
- The manifest JSON uses sorted keys and contains no timestamps or absolute
  paths.
- Two runs on the same source produce byte-identical EPUBs and manifest,
  including under different `PYTHONHASHSEED` values.

## Manifest

`manifest.json` lists the volumes in sequel order for later ingestion:

```json
{
  "schema_version": 1,
  "source_filename": "book.epub",
  "source_sha256": "...",
  "series_title": "...",
  "language": "zh",
  "chapters_per_volume": 3,
  "chapter_count": 20,
  "volume_count": 7,
  "volumes": [
    {
      "order": 1,
      "filename": "volume-01-chapters-001-003.epub",
      "chapter_start": 1,
      "chapter_end": 3,
      "chapter_count": 3,
      "sha256": "...",
      "chapters": [
        {"order": 1, "id": "ch001", "href": "ch001.xhtml", "title": "...", "sha256": "..."}
      ]
    }
  ]
}
```

## Validation

Each volume is reopened after writing. The tool checks the mimetype entry
(uncompressed, first, no extra field), the container, duplicate archive and
manifest IDs, the rebuilt spine order against the planned chapter order, every
chapter SHA-256, the presence of every chapter in the nav, and the rebuilt NCX
when present. A volume that fails verification is deleted. The command exits with
status 2 and a message on any inconsistency.

Run the unit tests with:

```sh
pytest tests/unit/test_epub_split.py
```

The test suite builds synthetic EPUBs whose spine order differs from their file
names and whose nav order is scrambled. It covers a malformed chapter document, a
malformed nav, a missing nav, a nav that omits a spine chapter, a nav entry
outside the spine, `linear="no"` documents, duplicate manifest IDs, an empty or
dangling source identifier, an NCX-only source, and byte-level determinism. It
checks counts, byte preservation, metadata, nav and NCX order, no duplicate
chapters and fixed package prefixes.
