"""Render a GROBID TEI document into a lightweight local HTML reader."""

import argparse
import html
from pathlib import Path
from typing import Iterable, Optional
from xml.etree import ElementTree as ET


TEI_NS = {"tei": "http://www.tei-c.org/ns/1.0"}
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _text_content(element: Optional[ET.Element]) -> str:
    if element is None:
        return ""
    return " ".join("".join(element.itertext()).split())


def _first_text(root: ET.Element, path: str) -> str:
    return _text_content(root.find(path, TEI_NS))


def _escape_attr(value: Optional[str]) -> str:
    return html.escape(value or "", quote=True)


def _render_children(element: ET.Element) -> str:
    parts = []
    if element.text:
        parts.append(html.escape(element.text))
    for child in element:
        parts.append(_render_element(child))
        if child.tail:
            parts.append(html.escape(child.tail))
    return "".join(parts)


def _render_ref(element: ET.Element) -> str:
    target = element.get("target")
    ref_type = element.get("type") or "ref"
    body = _render_children(element) or html.escape(target or ref_type)
    href = _escape_attr(target) if target else "#"
    return '<a class="xref xref-%s" href="%s">%s</a>' % (
        _escape_attr(ref_type),
        href,
        body,
    )


def _render_formula(element: ET.Element) -> str:
    formula_id = element.get(XML_ID)
    coords = element.get("coords")
    body = _render_children(element).strip()
    if not body:
        body = _text_content(element)
    return (
        '<div class="formula" id="%s" data-coords="%s"><code>%s</code></div>'
        % (_escape_attr(formula_id), _escape_attr(coords), html.escape(body))
    )


def _render_table(element: ET.Element) -> str:
    rows = []
    for row in element:
        if _local_name(row.tag) != "row":
            continue
        cells = []
        for cell in row:
            if _local_name(cell.tag) != "cell":
                continue
            attrs = []
            if cell.get("cols"):
                attrs.append('colspan="%s"' % _escape_attr(cell.get("cols")))
            if cell.get("rows"):
                attrs.append('rowspan="%s"' % _escape_attr(cell.get("rows")))
            cells.append("<td %s>%s</td>" % (" ".join(attrs), _render_children(cell)))
        rows.append("<tr>%s</tr>" % "".join(cells))
    return '<div class="table-wrap"><table>%s</table></div>' % "".join(rows)


def _render_figure(element: ET.Element, level: int = 2) -> str:
    figure_id = element.get(XML_ID)
    figure_type = element.get("type") or "figure"
    heading = _text_content(element.find("tei:head", TEI_NS))
    label = _text_content(element.find("tei:label", TEI_NS))
    caption = _text_content(element.find("tei:figDesc", TEI_NS))
    table = element.find("tei:table", TEI_NS)

    title = heading or label or figure_type.title()
    rendered = [
        '<figure class="%s" id="%s" data-coords="%s">'
        % (
            "tei-table" if figure_type == "table" else "tei-figure",
            _escape_attr(figure_id),
            _escape_attr(element.get("coords")),
        )
    ]
    if table is not None:
        rendered.append('<figcaption><strong>%s</strong>%s</figcaption>' % (
            html.escape(title),
            ": " + html.escape(caption) if caption and caption != title else "",
        ))
        rendered.append(_render_table(table))
    else:
        rendered.append('<figcaption><strong>%s</strong>%s</figcaption>' % (
            html.escape(title),
            ": " + html.escape(caption) if caption and caption != title else "",
        ))
    rendered.append("</figure>")
    return "".join(rendered)


def _render_bibl(element: ET.Element) -> str:
    label = _text_content(element.find("tei:label", TEI_NS))
    title = _text_content(element.find(".//tei:title", TEI_NS))
    authors = [
        _text_content(author)
        for author in element.findall(".//tei:analytic/tei:author", TEI_NS)
    ]
    date = _text_content(element.find(".//tei:date", TEI_NS))
    doi = ""
    for idno in element.findall(".//tei:idno", TEI_NS):
        if (idno.get("type") or "").upper() == "DOI":
            doi = _text_content(idno)
            break
    pieces = []
    if label:
        pieces.append("<strong>%s</strong>" % html.escape(label))
    if authors:
        pieces.append(html.escape(", ".join(authors)))
    if date:
        pieces.append(html.escape(date))
    if title:
        pieces.append("<em>%s</em>" % html.escape(title))
    if doi:
        pieces.append(
            '<a href="https://doi.org/%s">%s</a>'
            % (_escape_attr(doi), html.escape(doi))
        )
    return '<li id="%s">%s</li>' % (
        _escape_attr(element.get(XML_ID)),
        ". ".join(pieces) or html.escape(_text_content(element)),
    )


def _render_list_bibl(element: ET.Element) -> str:
    items = [
        _render_bibl(child)
        for child in element
        if _local_name(child.tag) == "biblStruct"
    ]
    return '<section class="references"><h2>References</h2><ol>%s</ol></section>' % "".join(items)


def _render_div(element: ET.Element, level: int = 2) -> str:
    div_id = element.get(XML_ID)
    rendered = ['<section id="%s">' % _escape_attr(div_id)]
    head = element.find("tei:head", TEI_NS)
    if head is not None:
        heading_level = min(max(level, 2), 6)
        number = head.get("n")
        heading = _render_children(head)
        if number and not heading.strip().startswith(number):
            heading = '<span class="section-number">%s</span> %s' % (
                html.escape(number),
                heading,
            )
        rendered.append("<h%d>%s</h%d>" % (heading_level, heading, heading_level))
    for child in element:
        if _local_name(child.tag) == "head":
            continue
        rendered.append(_render_element(child, level=level + 1))
    rendered.append("</section>")
    return "".join(rendered)


def _render_element(element: ET.Element, level: int = 2) -> str:
    name = _local_name(element.tag)
    if name == "div":
        return _render_div(element, level=level)
    if name == "p":
        return "<p>%s</p>" % _render_children(element)
    if name == "s":
        return '<span class="sentence">%s</span> ' % _render_children(element)
    if name == "ref":
        return _render_ref(element)
    if name == "formula":
        return _render_formula(element)
    if name == "figure":
        return _render_figure(element, level=level)
    if name == "table":
        return _render_table(element)
    if name == "listBibl":
        return _render_list_bibl(element)
    if name in {"body", "back"}:
        return "".join(_render_element(child, level=level) for child in element)
    if name in {"head", "label", "figDesc"}:
        return _render_children(element)
    return _render_children(element)


def render_tei(root: ET.Element) -> str:
    title = _first_text(root, ".//tei:titleStmt/tei:title") or "GROBID Article"
    authors = [
        _text_content(author)
        for author in root.findall(".//tei:sourceDesc//tei:author", TEI_NS)
    ]
    abstract = root.find(".//tei:profileDesc/tei:abstract", TEI_NS)
    keywords = [
        _text_content(term)
        for term in root.findall(".//tei:profileDesc//tei:term", TEI_NS)
    ]
    body = root.find(".//tei:text/tei:body", TEI_NS)
    back = root.find(".//tei:text/tei:back", TEI_NS)

    parts = [
        "<!doctype html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>%s</title>" % html.escape(title),
        "<style>%s</style>" % _css(),
        "</head>",
        "<body>",
        "<main>",
        '<header class="article-header">',
        "<h1>%s</h1>" % html.escape(title),
    ]
    if authors:
        parts.append('<p class="authors">%s</p>' % html.escape("; ".join(authors)))
    if abstract is not None:
        parts.append('<section class="abstract"><h2>Abstract</h2><p>%s</p></section>' % _render_children(abstract))
    if keywords:
        parts.append(
            '<p class="keywords">%s</p>'
            % " ".join('<span>%s</span>' % html.escape(term) for term in keywords)
        )
    parts.append("</header>")
    if body is not None:
        parts.append(_render_element(body))
    if back is not None:
        parts.append(_render_element(back))
    parts.extend(["</main>", "</body>", "</html>"])
    return "\n".join(parts)


def _css() -> str:
    return """
body {
  margin: 0;
  color: #222;
  background: #f7f7f5;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  line-height: 1.55;
}
main {
  max-width: 880px;
  margin: 0 auto;
  padding: 32px 18px 72px;
  background: #fff;
}
h1, h2, h3, h4, h5, h6 { line-height: 1.2; color: #111; }
h1 { font-size: 2rem; margin: 0 0 12px; }
h2 { margin-top: 2.2rem; border-bottom: 1px solid #ddd; padding-bottom: 0.25rem; }
p { margin: 0.85rem 0; }
.article-header { border-bottom: 2px solid #222; margin-bottom: 2rem; padding-bottom: 1rem; }
.authors { color: #444; font-size: 0.95rem; }
.abstract { background: #f1f3f4; padding: 1rem; border-radius: 6px; margin-top: 1.25rem; }
.abstract h2 { margin-top: 0; border: 0; }
.keywords span {
  display: inline-block;
  margin: 0 0.35rem 0.35rem 0;
  padding: 0.15rem 0.45rem;
  border: 1px solid #ccc;
  border-radius: 999px;
  font-size: 0.86rem;
}
.xref { color: #07579a; text-decoration: none; border-bottom: 1px solid #b8d4ee; }
.formula {
  margin: 1rem 0;
  padding: 0.8rem 1rem;
  background: #fbfbfb;
  border-left: 3px solid #777;
  overflow-x: auto;
}
.formula code { white-space: pre-wrap; font-family: "SF Mono", Menlo, Consolas, monospace; }
figure {
  margin: 1.4rem 0;
  padding: 0.8rem 0;
  border-top: 1px solid #ddd;
  border-bottom: 1px solid #ddd;
}
figcaption { margin-bottom: 0.8rem; color: #333; }
.table-wrap { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-size: 0.88rem; }
td, th { border: 1px solid #d3d3d3; padding: 0.35rem 0.45rem; vertical-align: top; }
tr:first-child td { font-weight: 600; background: #f1f1ef; }
.references ol { padding-left: 1.4rem; }
.references li { margin-bottom: 0.65rem; }
""".strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Input GROBID TEI XML path.")
    parser.add_argument("output", type=Path, help="Output HTML path.")
    args = parser.parse_args()

    root = ET.parse(args.input).getroot()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render_tei(root), encoding="utf-8")
    print("Wrote HTML reader to %s" % args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
