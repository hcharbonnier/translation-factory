"""Unit checks for the deterministic EPUB series splitter (stdlib only)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
XHTML_NS = "http://www.w3.org/1999/xhtml"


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


def _build_source(path: Path) -> None:
    manifest = [
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '<item id="css" href="style.css" media-type="text/css"/>',
    ]
    for item_id, (href, _title, _data) in CHAPTERS.items():
        manifest.append(f'<item id="{item_id}" href="{href}" media-type="application/xhtml+xml"/>')
    spine = "\n".join(f'<itemref idref="{item_id}"/>' for item_id in SPINE)
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<package xmlns="{OPF_NS}" xmlns:dc="{DC_NS}" version="3.0" '
        'unique-identifier="pub-id" xml:lang="en">\n'
        "<metadata>\n"
        '<dc:identifier id="pub-id">urn:uuid:11111111-1111-1111-1111-111111111111</dc:identifier>\n'
        "<dc:title>Fixture Book</dc:title>\n"
        "<dc:creator>Fixture Author</dc:creator>\n"
        "<dc:language>en</dc:language>\n"
        '<meta property="dcterms:modified">2020-01-01T00:00:00Z</meta>\n'
        "</metadata>\n"
        "<manifest>\n" + "\n".join(manifest) + "\n</manifest>\n"
        "<spine>\n" + spine + "\n</spine>\n"
        "</package>\n"
    )
    nav_items = "\n".join(
        f'<li><a href="{CHAPTERS[item_id][0]}">{CHAPTERS[item_id][1]}</a></li>' for item_id in NAV_ORDER
    )
    nav = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<html xmlns="{XHTML_NS}" xmlns:epub="http://www.idpf.org/2007/ops" '
        'xml:lang="en" lang="en">\n'
        "<head><title>Contents</title>"
        '<link rel="stylesheet" type="text/css" href="style.css"/></head>\n'
        '<body><nav epub:type="toc" id="toc"><h1>Contents</h1><ol>\n'
        + nav_items
        + "\n</ol></nav></body></html>\n"
    )
    container = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<container version="1.0" '
        'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles>\n'
        "</container>\n"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", b"application/epub+zip")
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/nav.xhtml", nav)
        zf.writestr("OEBPS/style.css", "p { margin: 0; }\n")
        for _item_id, (href, _title, data) in CHAPTERS.items():
            zf.writestr(f"OEBPS/{href}", data)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _opf_path(zf: zipfile.ZipFile) -> str:
    root = __import__("xml.etree.ElementTree", fromlist=["ElementTree"]).fromstring(
        zf.read("META-INF/container.xml")
    )
    for elem in root.iter():
        if elem.tag.rsplit("}", 1)[-1] == "rootfile":
            return elem.get("full-path") or ""
    raise AssertionError("no rootfile")


def _read_opf(epub: Path) -> Any:
    import xml.etree.ElementTree as ET

    with zipfile.ZipFile(epub) as zf:
        return ET.fromstring(zf.read(_opf_path(zf)))


def _spine_hrefs(epub: Path) -> list[str]:
    import posixpath
    import xml.etree.ElementTree as ET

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


def _nav_titles(epub: Path) -> list[str]:
    import xml.etree.ElementTree as ET

    with zipfile.ZipFile(epub) as zf:
        opf_path = _opf_path(zf)
        root = ET.fromstring(zf.read(opf_path))
        nav_href = ""
        for elem in root.iter():
            if elem.tag.rsplit("}", 1)[-1] == "item" and "nav" in (elem.get("properties") or "").split():
                nav_href = elem.get("href") or ""
        import posixpath

        nav_path = posixpath.normpath(posixpath.join(posixpath.dirname(opf_path), nav_href))
        nav_root = ET.fromstring(zf.read(nav_path))
        return [
            "".join(elem.itertext()).strip() for elem in nav_root.iter() if elem.tag.rsplit("}", 1)[-1] == "a"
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
            assert zf.namelist()[0] == "mimetype"
            assert zf.read("mimetype") == b"application/epub+zip"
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


def test_malformed_chapter_title_is_recovered() -> None:
    module = _load_script()
    assert module._chapter_title(MALFORMED_CHAPTER) == "Chapter Three"


def test_rejects_non_positive_chapters_per_volume(tmp_path: Path) -> None:
    module = _load_script()
    source = tmp_path / "source.epub"
    _build_source(source)
    with pytest.raises(module.EpubError):
        module.split_epub(source, tmp_path / "out", chapters_per_volume=0)
