"""Convert scholarly EPUB XHTML into a pragmatic TEI XML prototype."""

import argparse
import copy
import json
import re
import zipfile
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Tuple
from xml.etree import ElementTree as ET


TEI = "http://www.tei-c.org/ns/1.0"
XHTML = "http://www.w3.org/1999/xhtml"
OPF = "http://www.idpf.org/2007/opf"
DC = "http://purl.org/dc/elements/1.1/"
XML = "http://www.w3.org/XML/1998/namespace"
EPUB = "http://www.idpf.org/2007/ops"

NS = {
    "tei": TEI,
    "xh": XHTML,
    "opf": OPF,
    "dc": DC,
    "epub": EPUB,
}

ET.register_namespace("", TEI)
ET.register_namespace("math", "http://www.w3.org/1998/Math/MathML")


def _q(ns: str, name: str) -> str:
    return "{%s}%s" % (ns, name)


def _tei(name: str) -> str:
    return _q(TEI, name)


def _xml_attr(name: str) -> str:
    return _q(XML, name)


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _norm_space(text: Optional[str]) -> str:
    return " ".join((text or "").split())


def _element_text(element: Optional[ET.Element]) -> str:
    if element is None:
        return ""
    return _norm_space("".join(element.itertext()))


def _child(parent: ET.Element, tag: str, text: Optional[str] = None, **attrs: str) -> ET.Element:
    element = ET.SubElement(parent, _tei(tag), attrs)
    if text is not None:
        element.text = text
    return element


def _append_text(parent: ET.Element, text: Optional[str]) -> None:
    if not text:
        return
    if len(parent):
        last = parent[-1]
        last.tail = (last.tail or "") + text
    else:
        parent.text = (parent.text or "") + text


def _sanitize_article_id(identifier: str) -> str:
    value = identifier.strip().removeprefix("https://doi.org/").removeprefix("http://doi.org/")
    value = value.replace("/", "_").replace("(", "").replace(")", "")
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", value)
    return value.strip("_") or "article"


def _attrs_by_local_name(element: ET.Element) -> Dict[str, str]:
    return {_local_name(key): value for key, value in element.attrib.items()}


def _class_tokens(element: ET.Element) -> set:
    return set((element.get("class") or "").split())


def _find_container_opf(epub: zipfile.ZipFile) -> str:
    container = ET.fromstring(epub.read("META-INF/container.xml"))
    rootfile = container.find(".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile")
    if rootfile is None or not rootfile.get("full-path"):
        raise ValueError("EPUB container.xml does not point to an OPF package.")
    return rootfile.get("full-path")


def _read_xml(epub: zipfile.ZipFile, path: str) -> ET.Element:
    return ET.fromstring(epub.read(path))


def _opf_metadata(opf_root: ET.Element) -> Dict[str, object]:
    metadata = opf_root.find("opf:metadata", NS)
    if metadata is None:
        return {}
    creators = [_element_text(item) for item in metadata.findall("dc:creator", NS)]
    features = [
        _element_text(item)
        for item in metadata.findall("opf:meta", NS)
        if item.get("property") == "schema:accessibilityFeature"
    ]
    identifier = _element_text(metadata.find("dc:identifier", NS))
    title = _element_text(metadata.find("dc:title", NS))
    language = _element_text(metadata.find("dc:language", NS))
    modified = ""
    for item in metadata.findall("opf:meta", NS):
        if item.get("property") == "dcterms:modified":
            modified = _element_text(item)
            break
    return {
        "identifier": identifier,
        "title": title,
        "creators": creators,
        "language": language,
        "modified": modified,
        "accessibility_features": features,
    }


def _manifest(opf_root: ET.Element) -> Dict[str, Dict[str, str]]:
    items = {}
    for item in opf_root.findall("opf:manifest/opf:item", NS):
        item_id = item.get("id")
        if item_id:
            items[item_id] = {
                "href": item.get("href") or "",
                "media_type": item.get("media-type") or "",
                "properties": item.get("properties") or "",
            }
    return items


def _spine_paths(opf_root: ET.Element, manifest: Dict[str, Dict[str, str]], opf_path: str) -> List[str]:
    base = PurePosixPath(opf_path).parent
    paths = []
    for itemref in opf_root.findall("opf:spine/opf:itemref", NS):
        if itemref.get("linear") == "no":
            continue
        item = manifest.get(itemref.get("idref") or "")
        if not item:
            continue
        href = item["href"]
        if item["media_type"] == "application/xhtml+xml":
            paths.append(str(base / href))
    return paths


def _all_xhtml_paths(manifest: Dict[str, Dict[str, str]], opf_path: str) -> List[str]:
    base = PurePosixPath(opf_path).parent
    return [
        str(base / item["href"])
        for item in manifest.values()
        if item["media_type"] == "application/xhtml+xml"
    ]


def _first_article_root(epub: zipfile.ZipFile, paths: Iterable[str]) -> Tuple[str, ET.Element]:
    for path in paths:
        root = _read_xml(epub, path)
        article = root.find(".//xh:article", NS)
        if article is not None:
            return path, root
    raise ValueError("No XHTML article element found in EPUB spine.")


def _extract_authors(article: ET.Element, metadata: Dict[str, object]) -> List[Dict[str, str]]:
    authors = []
    for author in article.findall(".//*[@property='author']", NS):
        given = _element_text(author.find(".//*[@property='givenName']", NS))
        family = _element_text(author.find(".//*[@property='familyName']", NS))
        orcid = ""
        for link in author.findall(".//xh:a", NS):
            href = link.get("href") or ""
            if "orcid.org" in href:
                orcid = href
                break
        full_name = _norm_space("%s %s" % (given, family)) or _element_text(author)
        if full_name:
            authors.append({"name": full_name, "given": given, "family": family, "orcid": orcid})
    if not authors:
        for name in metadata.get("creators", []):
            authors.append({"name": str(name), "given": "", "family": "", "orcid": ""})
    return authors


def _extract_keywords(article: ET.Element) -> List[str]:
    return [
        _element_text(keyword)
        for keyword in article.findall(".//*[@{%s}type='keyword']" % EPUB, NS)
        if _element_text(keyword)
    ]


def _extract_pub_metadata(article: ET.Element) -> Dict[str, str]:
    data = {}
    fields = {
        "journal": ".//*[@property='isPartOf']//*[@property='name']",
        "date_published": ".//*[@property='datePublished']",
        "volume": ".//*[@property='volumeNumber']",
        "issue": ".//*[@property='issueNumber']",
        "page_start": ".//*[@property='pageStart']",
        "page_end": ".//*[@property='pageEnd']",
        "doi_url": ".//*[@property='sameAs']",
    }
    for key, path in fields.items():
        value = _element_text(article.find(path, NS))
        if value:
            data[key] = value
    return data


def _is_reference_section(section: ET.Element) -> bool:
    if section.find(".//*[@class='citations']", NS) is not None:
        return True
    heading = _element_text(section.find("xh:h2", NS)).lower()
    return heading in {"references", "bibliography"}


def _convert_inline_children(source: ET.Element, target: ET.Element) -> None:
    _append_text(target, source.text)
    for child in source:
        converted = _convert_inline(child)
        if converted is not None:
            target.append(converted)
        _append_text(target, child.tail)


def _convert_inline(source: ET.Element) -> Optional[ET.Element]:
    name = _local_name(source.tag)
    attrs = _attrs_by_local_name(source)

    if name == "a":
        ref_type = "link"
        target = source.get("href") or ""
        rid = source.get("data-xml-rid")
        if source.get("role") == "doc-biblioref" or "biblioref" in attrs.get("type", ""):
            ref_type = "bibr"
            target = "#%s" % rid if rid else target
        elif target.endswith(".xhtml") and target.startswith("t"):
            ref_type = "table"
        ref = ET.Element(_tei("ref"), {"type": ref_type})
        if target:
            ref.set("target", target)
        _convert_inline_children(source, ref)
        return ref

    if name in {"i", "em"}:
        element = ET.Element(_tei("hi"), {"rend": "italic"})
        _convert_inline_children(source, element)
        return element

    if name in {"b", "strong"}:
        element = ET.Element(_tei("hi"), {"rend": "bold"})
        _convert_inline_children(source, element)
        return element

    if name == "sub":
        element = ET.Element(_tei("hi"), {"rend": "subscript"})
        _convert_inline_children(source, element)
        return element

    if name == "sup":
        element = ET.Element(_tei("hi"), {"rend": "superscript"})
        _convert_inline_children(source, element)
        return element

    if name == "br":
        return ET.Element(_tei("lb"))

    if name == "math":
        formula = ET.Element(_tei("formula"), {"notation": "MathML"})
        formula.append(copy.deepcopy(source))
        return formula

    if name == "figure":
        return _convert_figure(source)

    if name == "table":
        return _convert_table(source)

    if name == "div" and source.get("role") == "list":
        return _convert_list(source)

    if name == "div" and source.get("role") == "paragraph":
        segment = ET.Element(_tei("seg"))
        _convert_inline_children(source, segment)
        return segment

    if name == "img":
        graphic = ET.Element(_tei("graphic"))
        if source.get("src"):
            graphic.set("url", source.get("src"))
        if source.get("alt"):
            graphic.set("n", source.get("alt"))
        return graphic

    passthrough = ET.Element(_tei("seg"))
    _convert_inline_children(source, passthrough)
    return passthrough


def _convert_table(source: ET.Element) -> ET.Element:
    table = ET.Element(_tei("table"))
    for row_source in source.findall(".//xh:tr", NS):
        row = ET.SubElement(table, _tei("row"))
        if row_source.find("xh:th", NS) is not None:
            row.set("role", "label")
        for cell_source in list(row_source):
            if _local_name(cell_source.tag) not in {"th", "td"}:
                continue
            cell = ET.SubElement(row, _tei("cell"))
            if _local_name(cell_source.tag) == "th":
                cell.set("role", "label")
            if cell_source.get("colspan"):
                cell.set("cols", cell_source.get("colspan"))
            if cell_source.get("rowspan"):
                cell.set("rows", cell_source.get("rowspan"))
            if cell_source.get("data-xml-align"):
                cell.set("rend", "align(%s)" % cell_source.get("data-xml-align"))
            _convert_inline_children(cell_source, cell)
    return table


def _convert_figure(source: ET.Element) -> ET.Element:
    attrs = {}
    if source.get("id"):
        attrs[_xml_attr("id")] = source.get("id")
    if "table" in _class_tokens(source):
        attrs["type"] = "table"
    figure = ET.Element(_tei("figure"), attrs)

    caption = source.find("xh:figcaption", NS)
    if caption is not None:
        head = ET.SubElement(figure, _tei("head"))
        _convert_inline_children(caption, head)

    table = source.find(".//xh:table", NS)
    if table is not None:
        figure.append(_convert_table(table))

    for image in source.findall(".//xh:img", NS):
        graphic = ET.SubElement(figure, _tei("graphic"))
        if image.get("src"):
            graphic.set("url", image.get("src"))
        if image.get("alt"):
            graphic.set("n", image.get("alt"))

    return figure


def _convert_list(source: ET.Element) -> ET.Element:
    target = ET.Element(_tei("list"))
    for item_source in source.findall("xh:div[@role='listitem']", NS):
        item = ET.SubElement(target, _tei("item"))
        label = _element_text(item_source.find("xh:div[@class='label']", NS))
        if label:
            item.set("n", label.rstrip("."))
        content = item_source.find("xh:div[@class='content']", NS)
        if content is not None:
            for child in content:
                converted = _convert_block(child)
                if converted is not None:
                    item.append(converted)
        else:
            paragraph = ET.SubElement(item, _tei("p"))
            _convert_inline_children(item_source, paragraph)
    return target


def _convert_paragraph(source: ET.Element) -> ET.Element:
    paragraph = ET.Element(_tei("p"))
    _convert_inline_children(source, paragraph)
    return paragraph


def _convert_section(source: ET.Element, depth: int = 0) -> ET.Element:
    attrs = {}
    if source.get("id"):
        attrs[_xml_attr("id")] = source.get("id")
    if source.get("data-type"):
        attrs["type"] = source.get("data-type")
    elif source.get(_q(EPUB, "type")):
        attrs["type"] = source.get(_q(EPUB, "type"))
    div = ET.Element(_tei("div"), attrs)

    for child in source:
        name = _local_name(child.tag)
        if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            head = ET.SubElement(div, _tei("head"))
            _convert_inline_children(child, head)
            continue
        converted = _convert_block(child, depth=depth + 1)
        if converted is not None:
            div.append(converted)
    return div


def _convert_block(source: ET.Element, depth: int = 0) -> Optional[ET.Element]:
    name = _local_name(source.tag)

    if name == "section":
        if _is_reference_section(source):
            return None
        return _convert_section(source, depth=depth)

    if name == "figure":
        return _convert_figure(source)

    if name == "table":
        return _convert_table(source)

    if name == "div" and source.get("role") == "paragraph":
        return _convert_paragraph(source)

    if name == "div" and source.get("role") == "list":
        return _convert_list(source)

    if name in {"p", "blockquote"}:
        return _convert_paragraph(source)

    if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        head = ET.Element(_tei("head"))
        _convert_inline_children(source, head)
        return head

    container = ET.Element(_tei("div")) if list(source) else None
    if container is None:
        return None
    for child in source:
        converted = _convert_block(child, depth=depth)
        if converted is not None:
            container.append(converted)
    return container if len(container) else None


def _make_bibl(raw_item: ET.Element) -> ET.Element:
    label = _element_text(raw_item.find("xh:div[@class='label']", NS))
    citation = raw_item.find(".//*[@class='citations']", NS)
    citation_id = citation.get("id") if citation is not None else raw_item.get("id")
    bibl = ET.Element(_tei("bibl"))
    if citation_id:
        bibl.set(_xml_attr("id"), citation_id)
    if label:
        _child(bibl, "label", label)
    note = ET.SubElement(bibl, _tei("note"), {"type": "raw"})
    if citation is not None:
        _convert_inline_children(citation, note)
    else:
        note.text = _element_text(raw_item)
    return bibl


def _build_back(article: ET.Element) -> Optional[ET.Element]:
    bib_items = []
    for item in article.findall(".//xh:div[@role='listitem']", NS):
        if item.find(".//*[@class='citations']", NS) is not None:
            bib_items.append(item)
    if not bib_items:
        return None
    back = ET.Element(_tei("back"))
    div = ET.SubElement(back, _tei("div"), {"type": "references"})
    _child(div, "head", "References")
    list_bibl = ET.SubElement(div, _tei("listBibl"))
    seen = set()
    for item in bib_items:
        bibl = _make_bibl(item)
        bibl_id = bibl.get(_xml_attr("id"))
        if bibl_id in seen:
            continue
        seen.add(bibl_id)
        list_bibl.append(bibl)
    return back


def _make_header(metadata: Dict[str, object], article: ET.Element) -> ET.Element:
    title = str(metadata.get("title") or _element_text(article.find(".//*[@{%s}type='title']" % EPUB, NS)))
    identifier = str(metadata.get("identifier") or "")
    authors = _extract_authors(article, metadata)
    abstract = article.find(".//*[@role='doc-abstract']", NS)
    keywords = _extract_keywords(article)
    pub = _extract_pub_metadata(article)

    header = ET.Element(_tei("teiHeader"))
    file_desc = _child(header, "fileDesc")
    title_stmt = _child(file_desc, "titleStmt")
    _child(title_stmt, "title", title)
    for author_data in authors:
        author = _child(title_stmt, "author")
        person = _child(author, "persName")
        if author_data.get("given") or author_data.get("family"):
            if author_data.get("given"):
                _child(person, "forename", author_data["given"])
            if author_data.get("family"):
                _child(person, "surname", author_data["family"])
        else:
            person.text = author_data["name"]
        if author_data.get("orcid"):
            _child(author, "idno", author_data["orcid"], type="ORCID")

    publication_stmt = _child(file_desc, "publicationStmt")
    publisher = "Taylor & Francis Group"
    copyright_text = _element_text(article.find(".//*[@class='copyright']", NS))
    if copyright_text:
        publisher = copyright_text
    _child(publication_stmt, "publisher", publisher)
    if pub.get("date_published"):
        _child(publication_stmt, "date", pub["date_published"], type="published")
    availability = _child(publication_stmt, "availability", status="free")
    license_link = article.find(".//*[@class='core-license']//xh:a", NS)
    if license_link is not None and license_link.get("href"):
        _child(availability, "licence", _element_text(license_link), target=license_link.get("href"))

    source_desc = _child(file_desc, "sourceDesc")
    bibl = _child(source_desc, "biblStruct")
    analytic = _child(bibl, "analytic")
    _child(analytic, "title", title, level="a")
    for author_data in authors:
        author = _child(analytic, "author")
        _child(author, "persName", author_data["name"])
    monogr = _child(bibl, "monogr")
    if pub.get("journal"):
        _child(monogr, "title", pub["journal"], level="j")
    imprint = _child(monogr, "imprint")
    for key, unit in [("volume", "volume"), ("issue", "issue")]:
        if pub.get(key):
            _child(imprint, "biblScope", pub[key], unit=unit)
    if pub.get("page_start") or pub.get("page_end"):
        pages = _child(imprint, "biblScope", unit="page")
        if pub.get("page_start"):
            pages.set("from", pub["page_start"])
        if pub.get("page_end"):
            pages.set("to", pub["page_end"])
    if identifier:
        _child(bibl, "idno", identifier, type="DOI")

    encoding_desc = _child(header, "encodingDesc")
    project = _child(encoding_desc, "projectDesc")
    _child(project, "p", "Generated from EPUB XHTML by elsevier_access.epub_tei.")

    profile_desc = _child(header, "profileDesc")
    if abstract is not None:
        abstract_target = _child(profile_desc, "abstract")
        for para in abstract.findall(".//*[@role='paragraph']", NS):
            abstract_target.append(_convert_paragraph(para))
    if keywords:
        text_class = _child(profile_desc, "textClass")
        keywords_target = _child(text_class, "keywords")
        for keyword in keywords:
            _child(keywords_target, "term", keyword)

    revision_desc = _child(header, "revisionDesc")
    _child(revision_desc, "change", "Initial EPUB-to-TEI prototype conversion.", when=date.today().isoformat())
    return header


def _build_body(article: ET.Element) -> ET.Element:
    body = ET.Element(_tei("body"))
    bodymatter = article.find(".//*[@{%s}type='bodymatter']" % EPUB, NS)
    source = bodymatter if bodymatter is not None else article
    for child in source:
        converted = _convert_block(child)
        if converted is not None:
            body.append(converted)
    return body


def _build_tei(root: ET.Element, metadata: Dict[str, object]) -> ET.Element:
    article = root.find(".//xh:article", NS)
    if article is None:
        raise ValueError("XHTML file has no article element.")
    tei = ET.Element(_tei("TEI"))
    tei.append(_make_header(metadata, article))
    text = ET.SubElement(tei, _tei("text"))
    text.append(_build_body(article))
    back = _build_back(article)
    if back is not None:
        text.append(back)
    return tei


def _section_ir(div: ET.Element) -> Dict[str, object]:
    head = div.find("tei:head", NS)
    return {
        "id": div.get(_xml_attr("id"), ""),
        "type": div.get("type", ""),
        "title": _element_text(head),
        "paragraph_count": len(div.findall(".//tei:p", NS)),
        "subsections": [_section_ir(child) for child in div.findall("tei:div", NS)],
    }


def _article_ir(tei_root: ET.Element) -> Dict[str, object]:
    body = tei_root.find("tei:text/tei:body", NS)
    authors = []
    for author in tei_root.findall("tei:teiHeader/tei:fileDesc/tei:titleStmt/tei:author", NS):
        authors.append(
            {
                "name": _element_text(author.find("tei:persName", NS)),
                "orcid": _element_text(author.find("tei:idno[@type='ORCID']", NS)),
            }
        )
    return {
        "schema": "article-ir/v0",
        "source_format": "epub",
        "title": _element_text(tei_root.find("tei:teiHeader/tei:fileDesc/tei:titleStmt/tei:title", NS)),
        "doi": _element_text(tei_root.find(".//tei:idno[@type='DOI']", NS)),
        "authors": authors,
        "abstract": _element_text(tei_root.find("tei:teiHeader/tei:profileDesc/tei:abstract", NS)),
        "keywords": [
            _element_text(term)
            for term in tei_root.findall("tei:teiHeader/tei:profileDesc/tei:textClass/tei:keywords/tei:term", NS)
        ],
        "counts": _tei_counts(tei_root),
        "sections": [_section_ir(div) for div in body.findall("tei:div", NS)] if body is not None else [],
    }


def _tei_counts(tei_root: ET.Element) -> Dict[str, int]:
    return {
        "sections": len(tei_root.findall(".//tei:body//tei:div", NS)),
        "paragraphs": len(tei_root.findall(".//tei:body//tei:p", NS)),
        "figures": len(tei_root.findall(".//tei:figure", NS)),
        "tables": len(tei_root.findall(".//tei:table", NS)),
        "formulas": len(tei_root.findall(".//tei:formula", NS)),
        "references": len(tei_root.findall(".//tei:listBibl/tei:bibl", NS)),
        "bibliographic_refs": len(tei_root.findall(".//tei:ref[@type='bibr']", NS)),
        "lists": len(tei_root.findall(".//tei:list", NS)),
    }


def _source_counts(article_root: ET.Element) -> Dict[str, int]:
    article = article_root.find(".//xh:article", NS)
    if article is None:
        return {}
    unique_citations = {
        item.get("id")
        for item in article.findall(".//*[@class='citations']", NS)
        if item.get("id")
    }
    return {
        "sections": len(article.findall(".//xh:section", NS)),
        "paragraph_role_blocks": len(article.findall(".//*[@role='paragraph']", NS)),
        "list_items": len(article.findall(".//*[@role='listitem']", NS)),
        "figures": len(article.findall(".//xh:figure", NS)),
        "tables": len(article.findall(".//xh:table", NS)),
        "mathml": len(article.findall(".//{http://www.w3.org/1998/Math/MathML}math")),
        "bibliographic_refs": len(article.findall(".//*[@role='doc-biblioref']", NS)),
        "references": len(unique_citations),
    }


def convert_epub(epub_path: Path, output_dir: Path) -> Dict[str, object]:
    with zipfile.ZipFile(epub_path) as epub:
        opf_path = _find_container_opf(epub)
        opf_root = _read_xml(epub, opf_path)
        metadata = _opf_metadata(opf_root)
        manifest = _manifest(opf_root)
        spine_paths = _spine_paths(opf_root, manifest, opf_path)
        article_path, article_root = _first_article_root(epub, spine_paths or _all_xhtml_paths(manifest, opf_path))

    tei_root = _build_tei(article_root, metadata)
    output_dir.mkdir(parents=True, exist_ok=True)
    tei_path = output_dir / "article.tei.xml"
    ir_path = output_dir / "article_ir.json"
    summary_path = output_dir / "summary.json"

    ET.indent(tei_root, space="  ")
    ET.ElementTree(tei_root).write(tei_path, encoding="utf-8", xml_declaration=True)

    ir = _article_ir(tei_root)
    ir_path.write_text(json.dumps(ir, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    summary = {
        "source_epub": str(epub_path),
        "article_xhtml": article_path,
        "article_id": _sanitize_article_id(str(metadata.get("identifier") or ir.get("doi") or ir.get("title") or "article")),
        "title": metadata.get("title") or ir.get("title"),
        "identifier": metadata.get("identifier") or ir.get("doi"),
        "output_tei": str(tei_path),
        "output_ir": str(ir_path),
        "source_counts": _source_counts(article_root),
        "tei_counts": _tei_counts(tei_root),
        "notes": [
            "Prototype conversion preserves EPUB XHTML structure, MathML, tables, figures, citations, and raw references.",
            "Bibliography entries are kept as raw TEI bibl notes rather than fully parsed biblStruct records.",
        ],
    }
    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("epub", type=Path, help="Input EPUB path.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Output directory. Defaults to data/processing/epub_tei/<doi-or-title-id>.",
    )
    args = parser.parse_args()

    with zipfile.ZipFile(args.epub) as epub:
        opf_path = _find_container_opf(epub)
        metadata = _opf_metadata(_read_xml(epub, opf_path))
    article_id = _sanitize_article_id(str(metadata.get("identifier") or args.epub.stem))
    output_dir = args.output_dir or Path("data/processing/epub_tei") / article_id

    summary = convert_epub(args.epub, output_dir)
    print("Wrote TEI to %s" % summary["output_tei"])
    print("Wrote IR to %s" % summary["output_ir"])
    print("Counts: %s" % json.dumps(summary["tei_counts"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
