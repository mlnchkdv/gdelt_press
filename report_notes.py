"""Create native Word footnotes for the source markers in project reports."""

import re

from docx.opc.constants import CONTENT_TYPE, RELATIONSHIP_TYPE
from docx.opc.packuri import PackURI
from docx.opc.part import XmlPart
from docx.oxml import OxmlElement
from docx.oxml.ns import qn


def element(tag, attributes=(), text=None):
    child = OxmlElement("w:" + tag)
    for key, value in attributes:
        child.set(qn(key), str(value))
    if text is not None:
        child.text = text
    return child


def footnote_run(tag, note_id=None):
    run = element("r")
    styling = element("rPr")
    styling.append(element("vertAlign", (("w:val", "superscript"),)))
    run.append(styling)
    run.append(element(tag, (("w:id", note_id),) if note_id is not None else ()))
    return run


def add_notes(document, sources):
    root = element("footnotes")
    part = XmlPart(PackURI("/word/footnotes.xml"), CONTENT_TYPE.WML_FOOTNOTES, root, document.part.package)
    for key, kind in ((-1, "separator"), (0, "continuationSeparator")):
        note = element("footnote", (("w:type", kind), ("w:id", key)))
        paragraph, run = element("p"), element("r")
        run.append(element(kind))
        paragraph.append(run)
        note.append(paragraph)
        root.append(note)

    note_id = 0
    for node in document.element.xpath(".//w:t"):
        marker = re.fullmatch(r"\[\[([A-Z0-9_]+)\]\]", node.text or "")
        if not marker:
            continue
        citation, title, url = sources[marker[1]]
        prefix, found, suffix = citation.partition(title)
        if not found:
            raise ValueError(f"В сноске {marker[1]} отсутствует название источника")
        note_id += 1
        previous = node.getparent()
        previous.getparent().replace(previous, footnote_run("footnoteReference", note_id))
        note = element("footnote", (("w:id", note_id),))
        paragraph = element("p")
        props = element("pPr")
        props.append(element("spacing", (("w:after", "0"), ("w:line", "240"), ("w:lineRule", "auto"))))
        paragraph.append(props)
        paragraph.append(footnote_run("footnoteRef"))
        for value, linked in ((" " + prefix, False), (title, True), (suffix, False)):
            run, props = element("r"), element("rPr")
            props.append(element("sz", (("w:val", "20"),)))
            run.append(props)
            run.append(element("t", (("xml:space", "preserve"),), value))
            if linked:
                relation = part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
                link = element("hyperlink", (("r:id", relation),))
                link.append(run)
                paragraph.append(link)
            else:
                paragraph.append(run)
        note.append(paragraph)
        root.append(note)
    if note_id:
        document.part.relate_to(part, RELATIONSHIP_TYPE.FOOTNOTES)
