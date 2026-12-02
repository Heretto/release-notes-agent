"""Does a real model, given a real house style's Output guidance, produce that house style?

Opt-in: it calls a model (about twenty requests, most of them one per note) and so costs
money and takes a few minutes. Run it with

    RUN_LIVE_EVAL=1 ANTHROPIC_API_KEY=... pytest -s tests/integration/test_reference_output_live.py

`LIVE_EVAL_MODEL` picks the model (default claude-opus-5-5, what the server runs),
`LIVE_EVAL_AGENT_DESCRIPTION` gives the agent a description (the server's has none), and
`LIVE_EVAL_OUT` names a directory to keep the topic, template and report in. Needs the
development Postgres, like the rest of this directory.

The whole pipeline runs — evaluate, consolidate, organize, quiet releases, the template
agent, the writer, assembly — with only Jira faked. The issues are made up from the notes
in `tests/fixtures/output_guidance_ex1/october-22-2026.dita` (the published October 22
release), one per issue behind its public notes, plus one internal-only Portal v5 issue so the guidance's
"nothing to report" rule has something to do. Internal notes are left out: nothing in a
Jira issue or the guidance says which notes are internal, so no model could be asked to
reproduce that.

It checks the rules the guidance states, not the published text: no two runs of a model
word a note the same way, and the published topic carries things a person added later
(see tests/unit/services/test_reference_output.py, which checks assembly against it
exactly). Two rules are reported rather than asserted — each note's "We …" opening and
past tense — because the published notes themselves do not always follow them.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, List, Optional

import pytest
from lxml import etree

from tests.integration.test_pipeline_with_fakes import DB_AVAILABLE, _run, _ticket, db, seeded_job  # noqa: F401

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "output_guidance_ex1"
MODEL = os.environ.get("LIVE_EVAL_MODEL", "claude-opus-5-5")

pytestmark = [
    pytest.mark.skipif(not DB_AVAILABLE, reason="development database is not reachable"),
    pytest.mark.skipif(os.environ.get("RUN_LIVE_EVAL") != "1" or not os.environ.get("ANTHROPIC_API_KEY"),
                       reason="calls a model: set RUN_LIVE_EVAL=1 and ANTHROPIC_API_KEY to run it"),
]

# Product → (Jira fix version, Jira component), in the guidance's order. The fix version
# names are a guess at Jira's; the headings are the guidance's job to derive from them.
PRODUCTS = [
    ("Heretto CCMS Next-Gen", "CCMS 2026.10.22 (Next-Gen Infrastructure)", "Heretto CCMS",
     r"CCMS.*2026\.10\.22.*Next-Gen"),
    ("Heretto Deploy API", "Deploy API 26.10.22", "Heretto Deploy API", r"Deploy API.*26\.10\.22"),
    ("Heretto Portal v5", "Portal v5 26.10.22", "Heretto Portal v5", r"Portal v5.*26\.10\.22"),
    ("Heretto Portal v6", "Portal v6 26.10.22", "Heretto Portal v6", r"Portal v6.*26\.10\.22"),
    ("Cloud Publishing", "Cloud Publishing 26.10.22", "Cloud Publishing", r"Cloud Publishing.*26\.10\.22"),
]
KEYREFS = {
    "varsProperNouns/productName": "Heretto CCMS",
    "varsProperNouns/productAPI": "Heretto Deploy API",
    "varsProperNouns/productPortal": "Heretto Portal",
    "varsProperNouns/productPortalShort": "Heretto Portal",
}
LABELS = ("Added.", "Changed.", "Enhanced.", "Fixed.", "Removed.")
QUIET_KEY = "SOL-9001"


class LiveAgent:
    """The pipeline's agent interface (see app.services.agents.ResolvedAgent), on hop-core's
    own runner, so the prompt is assembled exactly as in production."""

    def __init__(self, model: str, api_key: str, description: Optional[str]):
        from hop_core.agents import AgentDefinition, AgentRunner
        from hop_core.agents.definition import AiConfiguration
        from hop_core.agents.providers import CredentialAiService

        self.name = "Release notes writer"
        self.definition = AgentDefinition(
            name=self.name, description=description,
            ai_configuration=AiConfiguration(credential_id="live-eval", name="live eval",
                                             provider="anthropic", model=model),
        )
        self.runner = AgentRunner(CredentialAiService("anthropic", model, api_key))
        self.calls = 0

    async def run(self, instructions: str, input_text: str = "", max_tokens=4096, temperature=None):
        from hop_core.agents import AgentRequest

        self.calls += 1
        return await self.runner.run(self.definition, AgentRequest(
            instructions=instructions, input=input_text, max_tokens=max_tokens, temperature=temperature))


def _text(el) -> str:
    """An element's text with product conkeyrefs spelled out."""
    parts = [el.text or ""]
    for child in el:
        if not isinstance(child.tag, str):
            parts.append(child.tail or "")
            continue
        parts.append(KEYREFS.get(child.get("conkeyref", ""), "") or _text(child))
        parts.append(child.tail or "")
    return " ".join("".join(parts).split())


def _is_heading(el) -> bool:
    return el.tag == "p" and len(el) == 1 and el[0].tag == "b" and not (el.text or "").strip()


def _published_tickets():
    """One made-up issue per public note in the published October 22 release."""
    parser = etree.XMLParser(load_dtd=False, no_network=True, resolve_entities=False)
    body = etree.parse(str(FIXTURE / "october-22-2026.dita"), parser).getroot().find("body")
    tickets, product_of, group = [], {}, None
    for el in body:
        if _is_heading(el):
            heading = _text(el)
            group = next(p for p in PRODUCTS if re.search(p[3], heading))
        elif el.tag == "ul" and group:
            for li in el.findall("li"):
                hrefs = [x.get("href") for x in li.iter("xref") if "jira.example" in (x.get("href") or "")]
                if li.get("audience") or not hrefs:
                    continue
                key = hrefs[0].rsplit("/", 1)[-1]
                text = _text(li)
                body_text = text.split(".", 1)[1].strip() if text.startswith(LABELS) else text
                if key in product_of:  # one issue behind two published notes
                    same = next(t for t in tickets if t.key == key)
                    same.description += "\n\n" + body_text
                    continue
                summary = body_text.split(". ")[0][:120]
                tickets.append(_ticket(key, summary, body_text, components=[group[2]], fix_versions=[group[1]]))
                product_of[key] = group[0]
    v5 = next(p for p in PRODUCTS if p[0] == "Heretto Portal v5")
    tickets.append(_ticket(
        QUIET_KEY, "Refactor the Portal v5 page cache",
        "Internal refactor of the page cache module. No change in behaviour; covered by existing tests.",
        issue_type="Task", components=[v5[2]], fix_versions=[v5[1]],
    ))
    product_of[QUIET_KEY] = v5[0]
    return tickets, product_of


def test_the_guidance_produces_its_house_style(db, seeded_job, tmp_path):
    from app.models.database import ItemKind
    from app.services.topic_assembler import validate_topic

    guidance = (FIXTURE / "output-guidance.txt").read_text()
    seeded_job.title = "October 22, 2026"
    seeded_job.instruction_set.product_name = "Heretto"
    seeded_job.instruction_set.relevance_guidance = (
        "Anything a customer or administrator would notice. Internal refactors, test work and "
        "changes nobody can see are not relevant.")
    seeded_job.instruction_set.layout = {"mode": "agent", "guidance": guidance}
    db.commit()

    tickets, product_of = _published_tickets()
    agent = LiveAgent(MODEL, os.environ["ANTHROPIC_API_KEY"], os.environ.get("LIVE_EVAL_AGENT_DESCRIPTION"))
    job = _run(db, seeded_job.id, tickets, agent)

    out = Path(os.environ.get("LIVE_EVAL_OUT") or tmp_path)
    out.mkdir(parents=True, exist_ok=True)
    report: List[str] = [f"model {MODEL}, {agent.calls} calls, {len(tickets)} issues"]
    try:
        assert job.status.value == "completed", job.error_message
        # The template agent produced a usable template; without one assembly falls back to
        # a section per group and nothing below would be the guidance's doing.
        assert job.topic_template, "the template agent returned no usable template (see the job's request log)"
        (out / "template.dita").write_text(job.topic_template)
        assert len(job.topics) == 1
        xml = job.topics[0].dita_content
        (out / "topic.dita").write_text(xml)
        assert validate_topic(xml) == []

        topic = etree.fromstring(xml.split("\n", 2)[2].encode() if xml.startswith("<?xml") else xml.encode())
        shortdesc = topic.find("shortdesc")
        assert shortdesc is not None and not "".join(shortdesc.itertext()).strip(), "shortdesc must be empty"

        body = [el for el in topic.find("body") if isinstance(el.tag, str)]
        headings = [(i, _text(el)) for i, el in enumerate(body) if _is_heading(el)]
        report.append("headings: " + " | ".join(h for _, h in headings))
        products = [next((p[0] for p in PRODUCTS if re.search(p[3], h)), f"?{h}") for _, h in headings]
        assert products == [p[0] for p in PRODUCTS], "one heading per product release, in the guidance's order"

        intros = [i for i, el in enumerate(body) if "umbrella term" in _text(el)]
        cloud_at = headings[-1][0]
        assert len(intros) == 1, "the Cloud Publishing introduction appears once"
        assert intros[0] in (cloud_at - 2, cloud_at - 1, cloud_at + 1), "the introduction sits next to its heading"
        assert body[intros[0]].find(".//ph[@conkeyref='varsProperNouns/productName']") is not None
        report.append("Cloud Publishing intro " + ("before" if intros[0] < cloud_at else "after") + " its heading")

        we, total = 0, 0
        for (at, heading), product in zip(headings, products):
            following = [el for el in body[at + 1:] if not ("umbrella" in _text(el) or "independently of" in _text(el))]
            assert following and following[0].tag == "ul", f"{heading}: the heading is followed by its list"
            notes = following[0].findall("li")
            assert notes, f"{heading}: an empty list"
            if product == "Heretto Portal v5":
                assert len(notes) == 1 and "no end-user updates to report" in _text(notes[0]), \
                    "a release with nothing to report gets the guidance's one-line entry"
                continue
            for li in notes:
                lead = li.find("p")
                assert lead is not None, f"{heading}: each <li> contains a <p>"
                text = _text(lead)
                assert text.startswith(LABELS), f"{heading}: a note must open with a label: {text[:80]}"
                total += 1
                we += text.split(".", 1)[1].strip().startswith("We ")
                xrefs = [x for x in li.iter("xref") if "jira.example" in (x.get("href") or "")]
                assert xrefs, f"{heading}: a note links its issue: {text[:80]}"
                for x in xrefs:
                    assert (x.get("audience"), x.get("scope"), x.get("format")) == ("internal", "external", "html")
                    key = x.get("href").rsplit("/", 1)[-1]
                    assert product_of.get(key) == product, f"{key} is filed under {heading}"
        report.append(f'{we} of {total} notes open with "We" after the label (reported, not asserted)')

        kinds = [i.kind for i in job.items]
        assert kinds.count(ItemKind.NOTHING_TO_REPORT) == 1
    finally:
        (out / "report.txt").write_text("\n".join(report) + "\n")
        print("\n" + "\n".join(report) + f"\noutput in {out}")
