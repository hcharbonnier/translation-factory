"""Unit checks for the deterministic EPUB series splitter (stdlib only)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import posixpath
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import pytest

OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
XHTML_NS = "http://www.w3.org/1999/xhtml"
CONTAINER = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<container version="1.0" '
    'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
    '<rootfiles><rootfile full-path="OEBPS/content.opf" '
    'media-type="application/oebps-package+xml"/></rootfiles>\n'
    "</container>\n"
)


def _load_script() -> Any:
    path = Path(__file__).resolve().parents[2] / "scripts" / "split_epub_series.py"
    spec = importlib.util.spec_from_file_location("split_epub_series", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _chapter(title: str, body: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<html xmlns="{XHTML_NS}" xml:lang="en" lang="en">'
        f"<head><title>{title}</title>"
        '<link rel="stylesheet" type="text/css" href="style.css"/></head>'
        f"<body><p>{body}</p></body></html>"
    ).encode()


MALFORMED_CHAPTER = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter Three</title>'
    b"</head><body><p>broken & <b>bold</body></html>"
)

CHAPTERS = {
    "c1": ("zz.xhtml", "Chapter One", _chapter("Chapter One", "one")),
    "c2": ("aa.xhtml", "Chapter Two", _chapter("Chapter Two", "two")),
    "c3": ("mm.xhtml", "Chapter Three", MALFORMED_CHAPTER),
    "c4": ("bb.xhtml", "Chapter Four", _chapter("Chapter Four", "four")),
    "c5": ("cc.xhtml", "Chapter Five", _chapter("Chapter Five", "five")),
}
SPINE = ("c2", "c1", "c3", "c4", "c5")
NAV_ORDER = ("c1", "c3", "c2", "c5", "c4")
ALL_ENTRIES = [(CHAPTERS[item_id][0], CHAPTERS[item_id][1]) for item_id in NAV_ORDER]


def _opf(
    manifest: list[str],
    spine: list[str],
    *,
    identifier: str = "urn:uuid:11111111-1111-1111-1111-111111111111",
    identifier_id: str = "pub-id",
    unique_identifier_id: str = "pub-id",
    version: str = "3.0",
) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<package xmlns="{OPF_NS}" xmlns:dc="{DC_NS}" version="{version}" '
        f'unique-identifier="{unique_identifier_id}" xml:lang="en">\n'
        "<metadata>\n"
        f'<dc:identifier id="{identifier_id}">{identifier}</dc:identifier>\n'
        "<dc:title>Fixture Book</dc:title>\n"
        "<dc:creator>Fixture Author</dc:creator>\n"
        "<dc:language>en</dc:language>\n"
        '<meta property="dcterms:modified">2020-01-01T00:00:00Z</meta>\n'
        "</metadata>\n"
        "<manifest>\n" + "\n".join(manifest) + "\n</manifest>\n"
        "<spine>\n" + "\n".join(spine) + "\n</spine>\n"
        "</package>\n"
    )


def _nav(entries: list[tuple[str, str]], *, malformed: bool = False) -> str:
    items = "\n".join(f'<li><a href="{href}">{title}</a></li>' for href, title in entries)
    if malformed:
        return (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            "<html><head><title>Contents</title></head><body><nav><ol>\n" + items
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<html xmlns="{XHTML_NS}" xmlns:epub="http://www.idpf.org/2007/ops" '
        'xml:lang="en" lang="en">\n'
        "<head><title>Contents</title>"
        '<link rel="stylesheet" type="text/css" href="style.css"/></head>\n'
        '<body><nav epub:type="toc" id="toc"><h1>Contents</h1><ol>\n'
        + items
        + "\n</ol></nav></body></html>\n"
    )


def _ncx(entries: list[tuple[str, str]]) -> str:
    points = "\n".join(
        f'<navPoint id="navPoint-{index}" playOrder="{index}">'
        f"<navLabel><text>{title}</text></navLabel>"
        f'<content src="{href}"/></navPoint>'
        for index, (href, title) in enumerate(entries, start=1)
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        '<head><meta name="dtb:uid" content="urn:uuid:fixture"/></head>\n'
        "<docTitle><text>Contents</text></docTitle>\n"
        "<navMap>\n" + points + "\n</navMap>\n</ncx>\n"
    )


def _write_epub(path: Path, files: dict[str, str | bytes]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", b"application/epub+zip")
        zf.writestr("META-INF/container.xml", CONTAINER)
        for name, data in files.items():
            zf.writestr(name, data)


def _build_source(
    path: Path,
    *,
    include_nav: bool = True,
    include_ncx: bool = False,
    write_nav_file: bool = True,
    nav_entries: list[tuple[str, str]] | None = None,
    spine: tuple[str, ...] = SPINE,
    linear_no: tuple[str, ...] = (),
    malformed_nav: bool = False,
    duplicate_ids: bool = False,
    identifier: str = "urn:uuid:11111111-1111-1111-1111-111111111111",
    identifier_id: str = "pub-id",
    unique_identifier_id: str = "pub-id",
) -> None:
    manifest = ['<item id="css" href="style.css" media-type="text/css"/>']
    if include_nav:
        manifest.append(
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        )
    if include_ncx:
        manifest.append('<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')
    for item_id, (href, _title, _data) in CHAPTERS.items():
        manifest.append(f'<item id="{item_id}" href="{href}" media-type="application/xhtml+xml"/>')
    if duplicate_ids:
        manifest.append('<item id="c1" href="dup.xhtml" media-type="application/xhtml+xml"/>')
    spine_lines = [
        f'<itemref idref="{item_id}"' + (' linear="no"' if item_id in linear_no else "") + "/>"
        for item_id in spine
    ]
    entries = nav_entries if nav_entries is not None else ALL_ENTRIES
    files: dict[str, str | bytes] = {
        "OEBPS/content.opf": _opf(
            manifest,
            spine_lines,
            identifier=identifier,
            identifier_id=identifier_id,
            unique_identifier_id=unique_identifier_id,
        ),
        "OEBPS/style.css": "p { margin: 0; }\n",
    }
    if include_nav and write_nav_file:
        files["OEBPS/nav.xhtml"] = _nav(entries, malformed=malformed_nav)
    if include_ncx:
        files["OEBPS/toc.ncx"] = _ncx(entries)
    for _item_id, (href, _title, data) in CHAPTERS.items():
        files[f"OEBPS/{href}"] = data
    if duplicate_ids:
        files["OEBPS/dup.xhtml"] = _chapter("Duplicate", "duplicate")
    _write_epub(path, files)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _opf_path(zf: zipfile.ZipFile) -> str:
    root = ET.fromstring(zf.read("META-INF/container.xml"))
    for elem in root.iter():
        if elem.tag.rsplit("}", 1)[-1] == "rootfile":
            return elem.get("full-path") or ""
    raise AssertionError("no rootfile")


def _read_opf(epub: Path) -> Any:
    with zipfile.ZipFile(epub) as zf:
        return ET.fromstring(zf.read(_opf_path(zf)))


def _spine_hrefs(epub: Path) -> list[str]:
    with zipfile.ZipFile(epub) as zf:
        opf_path = _opf_path(zf)
        root = ET.fromstring(zf.read(opf_path))
        by_id: dict[str, str] = {}
        for elem in root.iter():
            if elem.tag.rsplit("}", 1)[-1] == "item" and elem.get("id"):
                by_id[elem.get("id") or ""] = elem.get("href") or ""
        refs: list[str] = []
        for elem in root.iter():
            if elem.tag.rsplit("}", 1)[-1] != "itemref":
                continue
            href = by_id[elem.get("idref") or ""]
            refs.append(posixpath.normpath(posixpath.join(posixpath.dirname(opf_path), href)))
        return refs


def _text(root: Any, local: str) -> str:
    for elem in root.iter():
        if elem.tag.rsplit("}", 1)[-1] == local:
            return "".join(elem.itertext()).strip()
    return ""


def _identifier(root: Any) -> str:
    for elem in root.iter():
        if elem.tag == f"{{{DC_NS}}}identifier":
            return "".join(elem.itertext()).strip()
    raise AssertionError("no identifier")


def _package_attr(epub: Path, name: str) -> str:
    root = _read_opf(epub)
    return root.get(name) or ""


def _manifest_href(epub: Path, media_type: str, properties: str | None = None) -> str:
    root = _read_opf(epub)
    for elem in root.iter():
        if elem.tag.rsplit("}", 1)[-1] != "item":
            continue
        if (elem.get("media-type") or "").lower() != media_type:
            continue
        if properties is not None and properties not in (elem.get("properties") or "").split():
            continue
        return elem.get("href") or ""
    raise AssertionError(f"manifest item not found: {media_type}")


def _nav_titles(epub: Path) -> list[str]:
    with zipfile.ZipFile(epub) as zf:
        opf_path = _opf_path(zf)
        nav_path = posixpath.normpath(
            posixpath.join(posixpath.dirname(opf_path), _manifest_href(epub, "application/xhtml+xml", "nav"))
        )
        nav_root = ET.fromstring(zf.read(nav_path))
        return [
            "".join(elem.itertext()).strip() for elem in nav_root.iter() if elem.tag.rsplit("}", 1)[-1] == "a"
        ]


def _ncx_hrefs(epub: Path) -> list[str]:
    with zipfile.ZipFile(epub) as zf:
        opf_path = _opf_path(zf)
        ncx_path = posixpath.normpath(
            posixpath.join(posixpath.dirname(opf_path), _manifest_href(epub, "application/x-dtbncx+xml"))
        )
        ncx_root = ET.fromstring(zf.read(ncx_path))
        return [
            posixpath.normpath(posixpath.join(posixpath.dirname(ncx_path), elem.get("src") or ""))
            for elem in ncx_root.iter()
            if elem.tag.rsplit("}", 1)[-1] == "content"
        ]


def test_split_uses_spine_order_and_preserves_chapter_bytes(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source)
    output = tmp_path / "out"

    manifest = module.split_epub(source, output, chapters_per_volume=2)

    assert manifest["chapter_count"] == 5
    assert manifest["volume_count"] == 3
    expected_names = [
        "volume-01-chapters-001-002.epub",
        "volume-02-chapters-003-004.epub",
        "volume-03-chapters-005-005.epub",
    ]
    assert [record["filename"] for record in manifest["volumes"]] == expected_names

    with zipfile.ZipFile(source) as source_zip:
        source_bytes = {
            f"OEBPS/{href}": source_zip.read(f"OEBPS/{href}") for href, _title, _data in CHAPTERS.values()
        }

    expected_spines = [
        ["OEBPS/aa.xhtml", "OEBPS/zz.xhtml"],
        ["OEBPS/mm.xhtml", "OEBPS/bb.xhtml"],
        ["OEBPS/cc.xhtml"],
    ]
    expected_titles = [
        ["Chapter Two", "Chapter One"],
        ["Chapter Three", "Chapter Four"],
        ["Chapter Five"],
    ]
    identifiers: list[str] = []
    for filename, spine, titles in zip(expected_names, expected_spines, expected_titles, strict=True):
        epub = output / filename
        assert zipfile.is_zipfile(epub)
        with zipfile.ZipFile(epub) as zf:
            mimetype = zf.getinfo("mimetype")
            assert mimetype.compress_type == zipfile.ZIP_STORED
            assert mimetype.header_offset == 0
            assert mimetype.extra == b""
            assert zf.read("mimetype") == b"application/epub+zip"
            opf_raw = zf.read(_opf_path(zf))
            assert b'<package xmlns="http://www.idpf.org/2007/opf"' in opf_raw
            assert b'xmlns:dc="http://purl.org/dc/elements/1.1/"' in opf_raw
            for path in spine:
                assert _sha(zf.read(path)) == _sha(source_bytes[path])
        assert _spine_hrefs(epub) == spine
        assert _nav_titles(epub) == titles
        root = _read_opf(epub)
        assert _text(root, "title") == "Fixture Book"
        assert _text(root, "creator") == "Fixture Author"
        assert _text(root, "language") == "en"
        identifiers.append(_identifier(root))
    assert len(set(identifiers)) == len(identifiers)


def test_split_is_byte_deterministic(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source)
    first = tmp_path / "first"
    second = tmp_path / "second"

    module.split_epub(source, first, chapters_per_volume=2)
    module.split_epub(source, second, chapters_per_volume=2)

    for path in sorted(first.iterdir()):
        assert path.read_bytes() == (second / path.name).read_bytes()
    assert (first / "manifest.json").read_bytes() == (second / "manifest.json").read_bytes()


def test_manifest_lists_volumes_in_sequel_order(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source)
    output = tmp_path / "out"
    module.split_epub(source, output, chapters_per_volume=2)

    payload = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert [volume["order"] for volume in payload["volumes"]] == [1, 2, 3]
    assert [volume["chapter_start"] for volume in payload["volumes"]] == [1, 3, 5]
    assert [volume["chapter_end"] for volume in payload["volumes"]] == [2, 4, 5]
    assert [chapter["order"] for chapter in payload["volumes"][0]["chapters"]] == [1, 2]
    assert payload["source_filename"] == "source.epub"


def test_no_chapter_is_duplicated_across_volumes(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source)
    output = tmp_path / "out"
    module.split_epub(source, output, chapters_per_volume=2)

    seen: list[str] = []
    for volume in json.loads((output / "manifest.json").read_text(encoding="utf-8"))["volumes"]:
        seen.extend(chapter["href"] for chapter in volume["chapters"])
    assert len(seen) == len(set(seen)) == 5


def test_missing_nav_is_created_from_chapter_titles(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source, include_nav=False)
    output = tmp_path / "out"

    manifest = module.split_epub(source, output, chapters_per_volume=5)

    assert manifest["chapter_count"] == 5
    epub = output / "volume-01-chapters-001-005.epub"
    assert _nav_titles(epub) == [
        "Chapter Two",
        "Chapter One",
        "Chapter Three",
        "Chapter Four",
        "Chapter Five",
    ]
    assert _manifest_href(epub, "application/xhtml+xml", "nav")


def test_missing_nav_file_is_rebuilt(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source, write_nav_file=False)
    output = tmp_path / "out"

    manifest = module.split_epub(source, output, chapters_per_volume=5)

    assert manifest["chapter_count"] == 5
    epub = output / "volume-01-chapters-001-005.epub"
    assert _nav_titles(epub) == [
        "Chapter Two",
        "Chapter One",
        "Chapter Three",
        "Chapter Four",
        "Chapter Five",
    ]


def test_spine_chapter_missing_from_nav_is_kept(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(
        source,
        nav_entries=[(CHAPTERS["c2"][0], CHAPTERS["c2"][1]), (CHAPTERS["c1"][0], CHAPTERS["c1"][1])],
    )
    output = tmp_path / "out"

    manifest = module.split_epub(source, output, chapters_per_volume=5)

    assert manifest["chapter_count"] == 5
    epub = output / "volume-01-chapters-001-005.epub"
    assert _spine_hrefs(epub) == [
        "OEBPS/aa.xhtml",
        "OEBPS/zz.xhtml",
        "OEBPS/mm.xhtml",
        "OEBPS/bb.xhtml",
        "OEBPS/cc.xhtml",
    ]
    assert _nav_titles(epub) == [
        "Chapter Two",
        "Chapter One",
        "Chapter Three",
        "Chapter Four",
        "Chapter Five",
    ]


def test_nav_entries_outside_spine_are_ignored(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source, nav_entries=[*ALL_ENTRIES, ("extra.xhtml", "Extra")])
    output = tmp_path / "out"

    manifest = module.split_epub(source, output, chapters_per_volume=5)

    assert manifest["chapter_count"] == 5
    epub = output / "volume-01-chapters-001-005.epub"
    assert all("extra" not in href for href in _spine_hrefs(epub))


def test_linear_no_spine_items_are_not_chapters(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source, linear_no=("c4",))
    output = tmp_path / "out"

    manifest = module.split_epub(source, output, chapters_per_volume=4)

    assert manifest["chapter_count"] == 4
    epub = output / "volume-01-chapters-001-004.epub"
    assert "OEBPS/bb.xhtml" not in _spine_hrefs(epub)


def test_all_linear_no_spine_items_are_kept_as_fallback(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source, linear_no=SPINE)
    output = tmp_path / "out"

    manifest = module.split_epub(source, output, chapters_per_volume=5)

    assert manifest["chapter_count"] == 5


def test_duplicate_manifest_ids_are_rejected(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source, duplicate_ids=True)
    with pytest.raises(module.EpubError, match="duplicate manifest id"):
        module.split_epub(source, tmp_path / "out", chapters_per_volume=2)


def test_empty_source_identifier_still_yields_unique_volume_ids(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source, identifier="")
    output = tmp_path / "out"

    module.split_epub(source, output, chapters_per_volume=2)

    identifiers = [_identifier(_read_opf(epub)) for epub in sorted(output.glob("volume-*.epub"))]
    assert len(identifiers) == 3
    assert len(set(identifiers)) == 3
    assert all(identifier.startswith("urn:uuid:") for identifier in identifiers)


def test_missing_unique_identifier_element_is_repaired(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source, identifier_id="other", unique_identifier_id="missing")
    output = tmp_path / "out"

    module.split_epub(source, output, chapters_per_volume=5)

    epub = output / "volume-01-chapters-001-005.epub"
    assert _package_attr(epub, "unique-identifier") == "other"
    assert _identifier(_read_opf(epub)).startswith("urn:uuid:")


def test_ncx_titles_are_used_when_nav_is_missing(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source, include_nav=False, include_ncx=True)
    output = tmp_path / "out"

    module.split_epub(source, output, chapters_per_volume=2)

    epub = output / "volume-01-chapters-001-002.epub"
    assert _nav_titles(epub) == ["Chapter Two", "Chapter One"]
    assert _ncx_hrefs(epub) == ["OEBPS/aa.xhtml", "OEBPS/zz.xhtml"]


def test_malformed_nav_falls_back_to_regex(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source, malformed_nav=True)
    output = tmp_path / "out"

    module.split_epub(source, output, chapters_per_volume=2)

    epub = output / "volume-01-chapters-001-002.epub"
    assert _nav_titles(epub) == ["Chapter Two", "Chapter One"]


def test_malformed_chapter_title_is_recovered() -> None:
    module = _load_script()
    assert module._chapter_title(MALFORMED_CHAPTER) == "Chapter Three"


def test_manifest_name_must_be_a_plain_file_name(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source)
    with pytest.raises(module.EpubError, match="plain file name"):
        module.split_epub(source, tmp_path / "out", manifest_name="sub/manifest.json")


def test_existing_output_requires_force(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source)
    output = tmp_path / "out"

    module.split_epub(source, output, chapters_per_volume=2)
    with pytest.raises(module.EpubError, match="already exists"):
        module.split_epub(source, output, chapters_per_volume=2)
    module.split_epub(source, output, chapters_per_volume=2, force=True)


def test_rejects_non_positive_chapters_per_volume(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source)
    with pytest.raises(module.EpubError):
        module.split_epub(source, tmp_path / "out", chapters_per_volume=0)
