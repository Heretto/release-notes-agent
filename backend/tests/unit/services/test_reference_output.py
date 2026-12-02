"""The app can produce a real house style's release notes, element for element.

`tests/fixtures/output_guidance_ex1` holds one team's Output guidance and two releases
they published by hand (trimmed: fewer notes, review markup removed, the Jira host
replaced). `describe-it-template.dita` is the template "Describe it" should turn that
guidance into. Each test takes the notes out of a published release, runs them through
the same path a run does — `normalize_fragment` on the writer's output, then assembly
with that template — and requires the published topic back.

What this does not prove is that a model *writes* that template and those notes; that is
`tests/integration/test_reference_output_live.py`, which is opt-in because it calls one.

Left out of the comparison, because the guidance never asks for them and a person added
them after the run (assembly cannot know about them, and a test that expected them would
be testing nothing): a populated <shortdesc> (the guidance says leave it empty), the
<note conref> under a product heading, and paragraphs under a product heading other than
the Cloud Publishing introduction the guidance spells out.

One conflict in the fixture, settled in favour of the published topics: the guidance says
the Cloud Publishing introduction goes *before* its heading, both releases put it after.
"""
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest
from lxml import etree

from app.models.database import ChunkingStrategy
from app.services.topic_assembler import (
    Layout, build_topic_xml, normalize_fragment, plan_topics, template_errors, validate_topic,
)

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "output_guidance_ex1"
TEMPLATE = (FIXTURE / "describe-it-template.dita").read_text()

# How the published topics name products (keys), and the names organize would give groups.
PRODUCT_KEYS = {
    "varsProperNouns/productName": "Heretto CCMS",
    "varsProperNouns/productAPI": "Heretto Deploy API",
    "varsProperNouns/productPortal": "Heretto Portal",
}
CLOUD_PUBLISHING = "Cloud Publishing"


def _parse(text: str) -> etree._Element:
    parser = etree.XMLParser(load_dtd=False, no_network=True, resolve_entities=False, remove_blank_text=True)
    root = etree.fromstring(text.encode(), parser)
    etree.strip_elements(root, etree.PI, etree.Comment, with_tail=False)
    return root


def _published(name: str) -> etree._Element:
    return _parse((FIXTURE / name).read_text())


def _is_heading(el) -> bool:
    return el.tag == "p" and len(el) == 1 and el[0].tag == "b" and not (el.text or "").strip()


def _heading_text(p) -> str:
    """A product heading as text, with the product's conkeyref spelled out."""
    parts = [p[0].text or ""]
    for child in p[0]:
        parts.append(PRODUCT_KEYS.get(child.get("conkeyref", ""), "") + (child.tail or ""))
    return " ".join("".join(parts).split())


def _groups(body):
    """(group name, [li]) per product heading, in the published order."""
    groups, name = [], None
    for el in body:
        if _is_heading(el):
            name = _heading_text(el)
            groups.append((name, []))
        elif el.tag == "ul" and name:
            groups[-1][1].extend(li for li in el if li.tag == "li")
    return groups


def _items(published):
    """The notes in a published topic, stored as a run would have stored them."""
    items, position = [], 0
    for group, lis in _groups(published.find("body")):
        for li in lis:
            content = "".join(etree.tostring(c, encoding="unicode") for c in li)
            # The writer marks a whole note conditional with one wrapper; see CONDITION_ATTRS.
            if li.get("audience"):
                content = f'<div audience="{li.get("audience")}">{content}</div>'
            fragment_id = f"rn-{uuid.uuid4().hex[:8]}"
            items.append(SimpleNamespace(
                id=uuid.uuid4(), fragment_id=fragment_id, title="", summary="", group_name=group,
                position=position, status="draft", issues=[], created_at=None,
                dita_content=normalize_fragment(content, fragment_id, ""),
            ))
            position += 1
    return items


def _without_human_additions(published):
    """The published topic minus what a person added after the run (see the docstring)."""
    shortdesc = published.find("shortdesc")
    if shortdesc is not None:
        shortdesc.clear()
    body, group = published.find("body"), None
    for el in list(body):
        if _is_heading(el):
            group = _heading_text(el)
        elif el.tag == "note" or (el.tag == "p" and not (group or "").startswith(CLOUD_PUBLISHING)):
            body.remove(el)
    for heading in (el for el in body if _is_heading(el)):
        text = _heading_text(heading)
        heading[0][:] = []
        heading[0].text = text  # assembly writes the group name as text
    return published


def _canon(el):
    """Element tree as comparable data: whitespace collapsed, assembly's bookkeeping dropped."""
    def norm(s):
        return " ".join((s or "").split())
    attrs = {k: v for k, v in el.attrib.items() if k not in ("class", "id")}
    if attrs.get("outputclass") == "release-note":
        del attrs["outputclass"]
    return (el.tag, sorted(attrs.items()), norm(el.text),
            [_canon(c) for c in el if isinstance(c.tag, str)], norm(el.tail))


def _assembled(published):
    title = published.findtext("title")
    plan = plan_topics(_items(published), ChunkingStrategy.SINGLE, title, "n")[0]
    xml = build_topic_xml(plan, layout=Layout(template=TEMPLATE))
    return xml, _parse(xml.split("\n", 2)[2] if xml.startswith("<?xml") else xml)


def test_the_template_is_usable():
    assert template_errors(TEMPLATE) == []


@pytest.mark.parametrize("release", ["october-22-2026.dita", "october-23-2026.dita"])
def test_assembly_reproduces_the_published_topic(release):
    xml, got = _assembled(_published(release))
    want = _without_human_additions(_published(release))

    assert got.findtext("title") == want.findtext("title")
    assert _canon(got.find("shortdesc")) == _canon(want.find("shortdesc"))
    got_body, want_body = got.find("body"), want.find("body")
    # Shape first, so a failure says which element is off before diffing their content.
    assert [c.tag for c in got_body] == [c.tag for c in want_body]
    for got_el, want_el in zip(got_body, want_body):
        assert _canon(got_el) == _canon(want_el)
    assert validate_topic(xml) == []


def test_the_house_style_shape():
    """The rules the guidance states, checked directly so a failure reads as the rule."""
    _, got = _assembled(_published("october-22-2026.dita"))
    body = list(got.find("body"))

    headings = [_heading_text(el) for el in body if _is_heading(el)]
    assert headings == [
        "Heretto CCMS 2026.10.22 (Next-Gen Infrastructure)",
        "Heretto Deploy API 26.10.22",
        "Heretto Portal v6 26.10.22",
        "Cloud Publishing 26.10.22",
    ]
    # Each product heading is followed by its one list, with only the Cloud Publishing
    # introduction allowed between them.
    for index, el in enumerate(body):
        if _is_heading(el):
            rest = body[index + 1:]
            between = [e for e in rest[:next(i for i, e in enumerate(rest) if e.tag == "ul")]]
            if _heading_text(el).startswith(CLOUD_PUBLISHING):
                assert len(between) == 2 and "umbrella term" in "".join(between[0].itertext())
            else:
                assert between == []
    assert sum("umbrella term" in "".join(el.itertext()) for el in body) == 1

    notes = [li for ul in got.find("body").findall("ul") for li in ul if li.tag == "li"]
    labels = ("Added.", "Changed.", "Enhanced.", "Fixed.", "Removed.")
    for li in notes:
        assert "".join(li.find("p").itertext()).strip().startswith(labels)
        assert li.get("outputclass") == "release-note" and li.get("id")
    # A whole internal note is filtered as a whole: the condition is on its <li>.
    assert any(li.get("audience") == "internal" for li in notes)
    assert all(x.get("audience") == "internal" for x in got.iter("xref") if "jira.example" in (x.get("href") or ""))
