#!/usr/bin/env python3
"""Deterministic EPUB series splitter.

Splits one EPUB into consecutive volumes of N chapters. Chapters are discovered
from the OPF spine, with the navigation document used to identify chapter
documents and their titles. Chapter XHTML payloads are copied byte for byte;
the package document, navigation document and container are rebuilt for each
volume. Output archives use fixed timestamps and a fixed entry order, so two
runs on the same input produce byte-identical EPUBs.

Only the standard library is used.

Example:

    python scripts/split_epub_series.py example/book.epub \
        --output-dir example/series --chapters-per-volume 3
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import html
import io
import json
import posixpath
import re
import sys
import uuid
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

MIMETYPE = b"application/epub+zip"
CONTAINER_PATH = "META-INF/container.xml"
ZIP_DT = (1980, 1, 1, 0, 0, 0)
ZIP_LEVEL = 9
OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
XHTML_NS = "http://www.w3.org/1999/xhtml"
EPUB_NS = "http://www.idpf.org/2007/ops"
XML_NS = "http://www.w3.org/XML/1998/namespace"
XHTML_TYPES = frozenset({"application/xhtml+xml", "text/html"})
TEXT_SUFFIXES = frozenset({".css", ".svg", ".xhtml", ".html", ".htm", ".xml", ".ncx"})
UUID_NAMESPACE = uuid.UUID("6ba7b811-9dad-11d1-80b4-00c04fd430c8")

ET.register_namespace("", OPF_NS)
ET.register_namespace("dc", DC_NS)


class EpubError(Exception):
    """Raised when the source EPUB cannot be split safely."""


@dataclass(frozen=True)
class ManifestItem:
    id: str
    href: str
    media_type: str
    properties: str
    zip_path: str
    attrs: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class SpineRef:
    idref: str
    attrs: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Chapter:
    index: int
    id: str
    href: str
    zip_path: str
    title: str
    sha256: str
    size: int
    itemref_attrs: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class NavInfo:
    titles: dict[str, str]
    lang: str | None
    title: str | None
    heading: str | None
    stylesheets: tuple[str, ...]


@dataclass(frozen=True)
class Book:
    source_name: str
    source_sha256: str
    opf_path: str
    opf_dir: str
    package_attrs: tuple[tuple[str, str], ...]
    metadata: ET.Element
    unique_identifier_id: str | None
    identifier_text: str
    title: str
    language: str
    manifest: tuple[ManifestItem, ...]
    manifest_by_id: dict[str, ManifestItem]
    spine_attrs: tuple[tuple[str, str], ...]
    spine: tuple[SpineRef, ...]
    chapters: tuple[Chapter, ...]
    nav_path: str
    nav_href: str
    nav_item: ManifestItem | None
    nav: NavInfo
    resource_paths: tuple[str, ...]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child(elem: ET.Element, local: str) -> ET.Element | None:
    for candidate in elem:
        if _local(candidate.tag) == local:
            return candidate
    return None


def _text(elem: ET.Element | None) -> str:
    if elem is None:
        return ""
    return " ".join("".join(elem.itertext()).split())


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def _register_namespaces(data: bytes) -> None:
    try:
        for _event, (prefix, uri) in ET.iterparse(io.BytesIO(data), events=("start-ns",)):
            if not prefix or prefix == "xml":
                continue
            with contextlib.suppress(ValueError):
                ET.register_namespace(prefix, uri)
    except ET.ParseError:
        pass


def _resolve_zip_path(href: str, base_dir: str) -> str | None:
    """Resolve an EPUB href to a zip path, or None for external/empty targets."""
    href = html.unescape(href).strip()
    href = href.split("#", 1)[0].split("?", 1)[0]
    if not href or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", href):
        return None
    if href.startswith("/"):
        return None
    path = posixpath.normpath(posixpath.join(base_dir, unquote(href)))
    if path in ("", ".", "..") or path.startswith("../"):
        return None
    return path


def _find_opf_path(zf: zipfile.ZipFile) -> str:
    try:
        root = ET.fromstring(zf.read(CONTAINER_PATH))
    except KeyError as exc:
        raise EpubError(f"missing {CONTAINER_PATH}") from exc
    except ET.ParseError as exc:
        raise EpubError(f"invalid {CONTAINER_PATH}: {exc}") from exc
    for elem in root.iter():
        if _local(elem.tag) == "rootfile":
            path = elem.get("full-path")
            if path:
                return posixpath.normpath(unquote(path))
    raise EpubError("container.xml has no rootfile")


def _parse_manifest_item(elem: ET.Element, opf_dir: str) -> ManifestItem | None:
    item_id = elem.get("id")
    href = elem.get("href")
    media_type = elem.get("media-type") or ""
    if not item_id or not href:
        return None
    zip_path = _resolve_zip_path(href, opf_dir)
    if zip_path is None:
        return None
    return ManifestItem(
        id=item_id,
        href=href,
        media_type=media_type,
        properties=elem.get("properties") or "",
        zip_path=zip_path,
        attrs=tuple(elem.attrib.items()),
    )


def _parse_nav(zf: zipfile.ZipFile, nav_path: str | None, fallback_lang: str) -> NavInfo:
    if not nav_path:
        return NavInfo({}, fallback_lang or None, None, None, ())
    try:
        data = zf.read(nav_path)
    except KeyError:
        return NavInfo({}, fallback_lang or None, None, None, ())
    nav_dir = posixpath.dirname(nav_path)
    titles: dict[str, str] = {}
    lang: str | None = None
    title: str | None = None
    heading: str | None = None
    stylesheets: list[str] = []
    try:
        root = ET.fromstring(data)
        lang = root.get(f"{{{XML_NS}}}lang") or root.get("lang") or fallback_lang or None
        for elem in root.iter():
            local = _local(elem.tag)
            if local == "title" and title is None:
                title = _text(elem) or None
            elif local == "h1" and heading is None:
                heading = _text(elem) or None
            elif local == "link":
                rel = (elem.get("rel") or "").lower()
                href = elem.get("href")
                if href and "stylesheet" in rel.split():
                    stylesheets.append(href)
            elif local == "a":
                href = elem.get("href")
                if not href:
                    continue
                target = _resolve_zip_path(href, nav_dir)
                label = _text(elem)
                if target and label and target not in titles:
                    titles[target] = label
    except ET.ParseError:
        text = data.decode("utf-8", "replace")
        title = title or _regex_text(text, r"<title\b[^>]*>(.*?)</title>")
        heading = heading or _regex_text(text, r"<h1\b[^>]*>(.*?)</h1>")
        for match in re.finditer(
            r"<a\b[^>]*href\s*=\s*([\"'])(.*?)\1[^>]*>(.*?)</a>",
            text,
            re.IGNORECASE | re.DOTALL,
        ):
            target = _resolve_zip_path(match.group(2), nav_dir)
            label = _regex_text(match.group(3), r"(?s)(.*)")
            if target and label and target not in titles:
                titles[target] = label
        for match in re.finditer(
            r"<link\b[^>]*href\s*=\s*([\"'])(.*?)\1[^>]*>",
            text,
            re.IGNORECASE | re.DOTALL,
        ):
            tag = match.group(0).lower()
            if "stylesheet" in tag:
                stylesheets.append(match.group(2))
    return NavInfo(titles, lang, title, heading, tuple(stylesheets))


def _regex_text(text: str, pattern: str) -> str | None:
    match = re.search(pattern, text, re.IGNORECASE | re.DOTALL)
    if not match:
        return None
    cleaned = re.sub(r"<[^>]+>", " ", match.group(1))
    cleaned = " ".join(html.unescape(cleaned).split())
    return cleaned or None


def _chapter_title(data: bytes) -> str | None:
    """Return a chapter title, tolerating malformed XHTML."""
    try:
        root = ET.fromstring(data)
        for elem in root.iter():
            if _local(elem.tag) == "title":
                text = _text(elem)
                if text:
                    return text
    except ET.ParseError:
        pass
    match = re.search(rb"<title\b[^>]*>(.*?)</title>", data, re.IGNORECASE | re.DOTALL)
    if not match:
        return None
    cleaned = re.sub(rb"<[^>]+>", b" ", match.group(1)).decode("utf-8", "replace")
    cleaned = " ".join(html.unescape(cleaned).split())
    return cleaned or None


def _extract_refs(data: bytes) -> Iterable[str]:
    text = data.decode("utf-8", "replace")
    for match in re.finditer(r"(?:href|src)\s*=\s*([\"'])(.*?)\1", text, re.IGNORECASE):
        yield match.group(2)
    for match in re.finditer(r"url\(\s*([\"']?)(.*?)\1\s*\)", text, re.IGNORECASE):
        yield match.group(2)


def _is_text_path(path: str) -> bool:
    return Path(path).suffix.lower() in TEXT_SUFFIXES


def _collect_resources(
    zf: zipfile.ZipFile, manifest: tuple[ManifestItem, ...], chapters: tuple[Chapter, ...]
) -> tuple[str, ...]:
    names = zf.namelist()
    available = set(names)
    selected: set[str] = set()
    for item in manifest:
        if item.media_type in XHTML_TYPES:
            continue
        if item.zip_path in available:
            selected.add(item.zip_path)
    queue: list[str] = list(selected) + [chapter.zip_path for chapter in chapters]
    scanned: set[str] = set()
    while queue:
        path = queue.pop(0)
        if path in scanned or path not in available:
            continue
        scanned.add(path)
        if not _is_text_path(path):
            continue
        try:
            data = zf.read(path)
        except KeyError:
            continue
        base_dir = posixpath.dirname(path)
        for ref in _extract_refs(data):
            target = _resolve_zip_path(ref, base_dir)
            if target is None or target not in available or target in selected:
                continue
            if Path(target).suffix.lower() in {".xhtml", ".html", ".htm"}:
                continue
            selected.add(target)
            queue.append(target)
    return tuple(name for name in names if name in selected)


def read_book(source: Path) -> tuple[Book, zipfile.ZipFile]:
    """Read the source EPUB. The caller owns the returned ZipFile."""
    try:
        zf = zipfile.ZipFile(source)
    except (OSError, zipfile.BadZipFile) as exc:
        raise EpubError(f"cannot open {source}: {exc}") from exc
    try:
        opf_path = _find_opf_path(zf)
        try:
            opf_data = zf.read(opf_path)
        except KeyError as exc:
            raise EpubError(f"missing package document {opf_path}") from exc
        _register_namespaces(opf_data)
        try:
            package = ET.fromstring(opf_data)
        except ET.ParseError as exc:
            raise EpubError(f"invalid package document {opf_path}: {exc}") from exc
        opf_dir = posixpath.dirname(opf_path)
        manifest_el = _child(package, "manifest")
        spine_el = _child(package, "spine")
        metadata_el = _child(package, "metadata")
        if manifest_el is None or spine_el is None or metadata_el is None:
            raise EpubError("package document lacks metadata, manifest or spine")

        manifest: list[ManifestItem] = []
        for elem in manifest_el:
            if _local(elem.tag) != "item":
                continue
            item = _parse_manifest_item(elem, opf_dir)
            if item is not None:
                manifest.append(item)
        manifest_by_id = {item.id: item for item in manifest}
        if not manifest_by_id:
            raise EpubError("package manifest is empty")

        nav_item = next((item for item in manifest if "nav" in item.properties.split()), None)
        nav_path = nav_item.zip_path if nav_item else posixpath.join(opf_dir, "nav.xhtml")
        nav_href = nav_item.href if nav_item else "nav.xhtml"

        title = _text(_first_by_local(metadata_el, "title"))
        language = _text(_first_by_local(metadata_el, "language"))
        unique_identifier_id = package.get("unique-identifier")
        identifier_text = ""
        for elem in metadata_el.iter():
            if _local(elem.tag) != "identifier":
                continue
            if unique_identifier_id and elem.get("id") == unique_identifier_id:
                identifier_text = _text(elem)
                break
            if not identifier_text:
                identifier_text = _text(elem)
        nav = _parse_nav(zf, nav_item.zip_path if nav_item else None, language)

        spine_refs: list[SpineRef] = []
        for elem in spine_el:
            if _local(elem.tag) != "itemref":
                continue
            idref = elem.get("idref")
            if idref:
                spine_refs.append(SpineRef(idref, tuple(elem.attrib.items())))

        candidates: list[tuple[SpineRef, ManifestItem]] = []
        for ref in spine_refs:
            item = manifest_by_id.get(ref.idref)
            if item is None or item.media_type not in XHTML_TYPES:
                continue
            if item.id == (nav_item.id if nav_item else None):
                continue
            if "nav" in item.properties.split():
                continue
            candidates.append((ref, item))

        if nav.titles:
            chosen = [pair for pair in candidates if pair[1].zip_path in nav.titles]
            if not chosen:
                chosen = candidates
        else:
            chosen = candidates
        if not chosen:
            raise EpubError("no chapter documents found in the spine")

        chapters: list[Chapter] = []
        for index, (ref, item) in enumerate(chosen, start=1):
            try:
                data = zf.read(item.zip_path)
            except KeyError as exc:
                raise EpubError(f"missing spine document {item.zip_path}") from exc
            chapter_title = nav.titles.get(item.zip_path) or _chapter_title(data)
            chapters.append(
                Chapter(
                    index=index,
                    id=item.id,
                    href=item.href,
                    zip_path=item.zip_path,
                    title=chapter_title or f"Chapter {index}",
                    sha256=_sha256(data),
                    size=len(data),
                    itemref_attrs=ref.attrs,
                )
            )
        if len({chapter.zip_path for chapter in chapters}) != len(chapters):
            raise EpubError("spine lists the same chapter document more than once")

        resources = _collect_resources(zf, tuple(manifest), tuple(chapters))
        book = Book(
            source_name=source.name,
            source_sha256=_sha256(source.read_bytes()),
            opf_path=opf_path,
            opf_dir=opf_dir,
            package_attrs=tuple(package.attrib.items()),
            metadata=copy.deepcopy(metadata_el),
            unique_identifier_id=unique_identifier_id,
            identifier_text=identifier_text,
            title=title,
            language=language,
            manifest=tuple(manifest),
            manifest_by_id=manifest_by_id,
            spine_attrs=tuple(spine_el.attrib.items()),
            spine=tuple(spine_refs),
            chapters=tuple(chapters),
            nav_path=nav_path,
            nav_href=nav_href,
            nav_item=nav_item,
            nav=nav,
            resource_paths=resources,
        )
        return book, zf
    except Exception:
        zf.close()
        raise


def _first_by_local(elem: ET.Element, local: str) -> ET.Element | None:
    for candidate in elem.iter():
        if _local(candidate.tag) == local:
            return candidate
    return None


def plan_volumes(chapters: tuple[Chapter, ...], per_volume: int) -> list[tuple[Chapter, ...]]:
    if per_volume < 1:
        raise EpubError("chapters-per-volume must be at least 1")
    return [chapters[start : start + per_volume] for start in range(0, len(chapters), per_volume)]


def _volume_identifier(book: Book, volume: tuple[Chapter, ...]) -> str:
    name = "translation-factory/epub-split/" + book.identifier_text
    name += "|" + ",".join(chapter.id for chapter in volume)
    return "urn:uuid:" + str(uuid.uuid5(UUID_NAMESPACE, name))


def _element(local: str, attrs: Iterable[tuple[str, str]] = ()) -> ET.Element:
    elem = ET.Element(f"{{{OPF_NS}}}{local}")
    for key, value in attrs:
        elem.set(key, value)
    return elem


def _build_opf(book: Book, volume: tuple[Chapter, ...]) -> bytes:
    identifier = _volume_identifier(book, volume)
    package = _element("package", book.package_attrs)
    if book.unique_identifier_id:
        package.set("unique-identifier", book.unique_identifier_id)
    metadata = copy.deepcopy(book.metadata)
    target_identifier: ET.Element | None = None
    first_identifier: ET.Element | None = None
    for elem in metadata.iter():
        if _local(elem.tag) != "identifier":
            continue
        if first_identifier is None:
            first_identifier = elem
        if book.unique_identifier_id and elem.get("id") == book.unique_identifier_id:
            target_identifier = elem
            break
    if target_identifier is None:
        target_identifier = first_identifier
    if target_identifier is None:
        target_identifier = ET.SubElement(metadata, f"{{{DC_NS}}}identifier")
        if not book.unique_identifier_id:
            package.set("unique-identifier", "pub-id")
            target_identifier.set("id", "pub-id")
    target_identifier.text = identifier
    has_modified = any(
        _local(elem.tag) == "meta" and elem.get("property") == "dcterms:modified" for elem in metadata.iter()
    )
    if not has_modified:
        meta = ET.SubElement(metadata, f"{{{OPF_NS}}}meta")
        meta.set("property", "dcterms:modified")
        meta.text = "1980-01-01T00:00:00Z"
    package.append(metadata)

    manifest = ET.SubElement(package, f"{{{OPF_NS}}}manifest")
    if book.nav_item is not None:
        nav_attrs = list(book.nav_item.attrs)
        if not any(key == "properties" for key, _ in nav_attrs):
            nav_attrs.append(("properties", "nav"))
        manifest.append(_element("item", nav_attrs))
    else:
        manifest.append(
            _element(
                "item",
                (
                    ("id", "nav"),
                    ("href", book.nav_href),
                    ("media-type", "application/xhtml+xml"),
                    ("properties", "nav"),
                ),
            )
        )
    chapter_ids = {chapter.id for chapter in volume}
    for item in book.manifest:
        if item.id == (book.nav_item.id if book.nav_item else None):
            continue
        if item.id in chapter_ids:
            continue
        if item.media_type in XHTML_TYPES:
            continue
        if item.zip_path not in book.resource_paths:
            continue
        manifest.append(_element("item", item.attrs))
    for chapter in volume:
        item = book.manifest_by_id[chapter.id]
        manifest.append(_element("item", item.attrs))

    spine = _element("spine", book.spine_attrs)
    for chapter in volume:
        spine.append(_element("itemref", chapter.itemref_attrs))
    package.append(spine)
    return ET.tostring(package, encoding="utf-8", xml_declaration=True)


def _build_container(opf_path: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<container version="1.0" '
        'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "<rootfiles>\n"
        f'<rootfile full-path="{_esc(opf_path)}" '
        'media-type="application/oebps-package+xml"/>\n'
        "</rootfiles>\n"
        "</container>\n"
    ).encode()


def _build_nav(book: Book, volume: tuple[Chapter, ...]) -> bytes:
    nav_dir = posixpath.dirname(book.nav_path)
    lang = book.nav.lang or book.language or "en"
    title = book.nav.title or "Contents"
    heading = book.nav.heading or title
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        f'<html xmlns="{XHTML_NS}" xmlns:epub="{EPUB_NS}" xml:lang="{_esc(lang)}" lang="{_esc(lang)}">',
        "<head>",
        f"<title>{_esc(title)}</title>",
    ]
    for stylesheet in book.nav.stylesheets:
        lines.append(f'<link rel="stylesheet" type="text/css" href="{_esc(stylesheet)}"/>')
    lines.extend(["</head>", "<body>", '<nav epub:type="toc" id="toc">', f"<h1>{_esc(heading)}</h1>", "<ol>"])
    for chapter in volume:
        href = posixpath.relpath(chapter.zip_path, nav_dir) if nav_dir else chapter.zip_path
        lines.append(f'<li><a href="{_esc(href)}">{_esc(chapter.title)}</a></li>')
    lines.extend(["</ol>", "</nav>", "</body>", "</html>", ""])
    return "\n".join(lines).encode("utf-8")


def _write_zip(path: Path, entries: Iterable[tuple[str, bytes, int]]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", compresslevel=ZIP_LEVEL) as zf:
            for name, data, compression in entries:
                info = zipfile.ZipInfo(name, date_time=ZIP_DT)
                info.compress_type = compression
                info.create_system = 3
                info.external_attr = (0o100644 & 0xFFFF) << 16
                info.flag_bits = 0
                zf.writestr(info, data)
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _write_volume(path: Path, book: Book, source: zipfile.ZipFile, volume: tuple[Chapter, ...]) -> None:
    entries: list[tuple[str, bytes, int]] = [
        ("mimetype", MIMETYPE, zipfile.ZIP_STORED),
        (CONTAINER_PATH, _build_container(book.opf_path), zipfile.ZIP_DEFLATED),
        (book.opf_path, _build_opf(book, volume), zipfile.ZIP_DEFLATED),
        (book.nav_path, _build_nav(book, volume), zipfile.ZIP_DEFLATED),
    ]
    for resource in book.resource_paths:
        entries.append((resource, source.read(resource), zipfile.ZIP_DEFLATED))
    for chapter in volume:
        entries.append((chapter.zip_path, source.read(chapter.zip_path), zipfile.ZIP_DEFLATED))
    names = [name for name, _data, _compression in entries]
    if len(set(names)) != len(names):
        raise EpubError(f"duplicate archive entries for {path.name}")
    _write_zip(path, entries)


def _verify_volume(path: Path, volume: tuple[Chapter, ...]) -> None:
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            if not names or names[0] != "mimetype":
                raise EpubError(f"{path.name}: mimetype is not the first entry")
            if zf.read("mimetype") != MIMETYPE:
                raise EpubError(f"{path.name}: invalid mimetype payload")
            opf_path = _find_opf_path(zf)
            package = ET.fromstring(zf.read(opf_path))
            manifest_el = _child(package, "manifest")
            spine_el = _child(package, "spine")
            if manifest_el is None or spine_el is None:
                raise EpubError(f"{path.name}: rebuilt package lacks manifest or spine")
            by_id = {}
            for elem in manifest_el:
                if _local(elem.tag) == "item" and elem.get("id"):
                    by_id[elem.get("id")] = elem
            ordered: list[str] = []
            for elem in spine_el:
                if _local(elem.tag) != "itemref":
                    continue
                item = by_id.get(elem.get("idref") or "")
                if item is None:
                    raise EpubError(f"{path.name}: spine references an unknown item")
                resolved = _resolve_zip_path(item.get("href") or "", posixpath.dirname(opf_path))
                if resolved is None:
                    raise EpubError(f"{path.name}: invalid spine href")
                ordered.append(resolved)
            expected = [chapter.zip_path for chapter in volume]
            if ordered != expected:
                raise EpubError(f"{path.name}: spine order does not match the source")
            for chapter in volume:
                data = zf.read(chapter.zip_path)
                if _sha256(data) != chapter.sha256:
                    raise EpubError(f"{path.name}: chapter bytes changed for {chapter.zip_path}")
            nav_item = next(
                (elem for elem in manifest_el if "nav" in (elem.get("properties") or "").split()),
                None,
            )
            if nav_item is None:
                raise EpubError(f"{path.name}: rebuilt package has no nav document")
            nav_path = _resolve_zip_path(nav_item.get("href") or "", posixpath.dirname(opf_path))
            if nav_path is None or nav_path not in names:
                raise EpubError(f"{path.name}: nav document is missing")
            nav_root = ET.fromstring(zf.read(nav_path))
            targets = {
                _resolve_zip_path(elem.get("href") or "", posixpath.dirname(nav_path))
                for elem in nav_root.iter()
                if _local(elem.tag) == "a"
            }
            missing = [chapter.zip_path for chapter in volume if chapter.zip_path not in targets]
            if missing:
                raise EpubError(f"{path.name}: nav misses {missing}")
    except zipfile.BadZipFile as exc:
        raise EpubError(f"{path.name}: not a valid zip archive: {exc}") from exc


def _volume_filename(prefix: str, order: int, first: int, last: int) -> str:
    return f"{prefix}-{order:02d}-chapters-{first:03d}-{last:03d}.epub"


def split_epub(
    source: Path,
    output_dir: Path,
    *,
    chapters_per_volume: int = 3,
    prefix: str = "volume",
    manifest_name: str = "manifest.json",
    force: bool = False,
) -> dict[str, object]:
    if not source.is_file():
        raise EpubError(f"source not found: {source}")
    if "/" in prefix or "\\" in prefix or not prefix.strip():
        raise EpubError("prefix must be a non-empty file name fragment")
    book, zf = read_book(source)
    try:
        volumes = plan_volumes(book.chapters, chapters_per_volume)
        output_dir.mkdir(parents=True, exist_ok=True)
        plan: list[tuple[int, tuple[Chapter, ...], Path]] = []
        for order, volume in enumerate(volumes, start=1):
            filename = _volume_filename(prefix, order, volume[0].index, volume[-1].index)
            plan.append((order, volume, output_dir / filename))
        existing = [path for _order, _volume, path in plan if path.exists()]
        if existing and not force:
            raise EpubError(
                "output already exists (use --force to overwrite): "
                + ", ".join(path.name for path in existing)
            )
        seen: set[str] = set()
        records: list[dict[str, object]] = []
        for order, volume, path in plan:
            for chapter in volume:
                if chapter.zip_path in seen:
                    raise EpubError(f"duplicate chapter in plan: {chapter.zip_path}")
                seen.add(chapter.zip_path)
            _write_volume(path, book, zf, volume)
            _verify_volume(path, volume)
            records.append(
                {
                    "order": order,
                    "filename": path.name,
                    "chapter_start": volume[0].index,
                    "chapter_end": volume[-1].index,
                    "chapter_count": len(volume),
                    "sha256": _sha256(path.read_bytes()),
                    "chapters": [
                        {
                            "order": chapter.index,
                            "id": chapter.id,
                            "href": chapter.href,
                            "title": chapter.title,
                            "sha256": chapter.sha256,
                        }
                        for chapter in volume
                    ],
                }
            )
        manifest = {
            "schema_version": 1,
            "source_filename": book.source_name,
            "source_sha256": book.source_sha256,
            "series_title": book.title,
            "language": book.language,
            "chapters_per_volume": chapters_per_volume,
            "chapter_count": len(book.chapters),
            "volume_count": len(records),
            "volumes": records,
        }
        manifest_path = output_dir / manifest_name
        payload = json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        tmp = manifest_path.with_name(manifest_path.name + ".tmp")
        tmp.write_text(payload, encoding="utf-8", newline="\n")
        tmp.replace(manifest_path)
        return manifest
    finally:
        zf.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Split an EPUB into deterministic volumes of N chapters.",
    )
    parser.add_argument("source", type=Path, help="source EPUB")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="output directory (default: <source parent>/series)",
    )
    parser.add_argument(
        "--chapters-per-volume",
        type=int,
        default=3,
        help="chapters per volume (default: 3)",
    )
    parser.add_argument(
        "--prefix",
        default="volume",
        help="output file name prefix (default: volume)",
    )
    parser.add_argument(
        "--manifest",
        default="manifest.json",
        help="manifest file name inside the output directory (default: manifest.json)",
    )
    parser.add_argument("--force", action="store_true", help="overwrite existing outputs")
    args = parser.parse_args(argv)
    output_dir = args.output_dir if args.output_dir is not None else args.source.parent / "series"
    try:
        manifest = split_epub(
            args.source,
            output_dir,
            chapters_per_volume=args.chapters_per_volume,
            prefix=args.prefix,
            manifest_name=args.manifest,
            force=args.force,
        )
    except EpubError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"wrote {manifest['volume_count']} volumes to {output_dir}")
    for record in manifest["volumes"]:
        print(
            f"  {record['filename']}: chapters "
            f"{record['chapter_start']}-{record['chapter_end']} "
            f"({record['chapter_count']})"
        )
    print(f"manifest: {output_dir / args.manifest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
