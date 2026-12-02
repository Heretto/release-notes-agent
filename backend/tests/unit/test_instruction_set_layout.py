"""An instruction set's topic layout has to survive the round trip through the API.

The response schema once lacked a ``layout`` field, so Pydantic dropped it silently: the
editor loaded the defaults, and the next save wrote them over what had been stored.
"""
import uuid
from datetime import datetime
from types import SimpleNamespace

from app.api.routes.instructions import _to_response
from app.models.schemas import InstructionSetCreate


AGENT_LAYOUT = {
    "mode": "agent",
    "guidance": "One bold paragraph per product, then its notes as a list.",
}


def _stored_set(layout):
    return SimpleNamespace(
        id=uuid.uuid4(), user_id=uuid.uuid4(), name="Set", description=None,
        source_mode="jql", jira_project=None, extra_jql=None, jql_query="project = X",
        variables={}, jira_credential_id=None, dita_template_id=None,
        heretto_folder_id=None, heretto_credential_id=None, publish_to_heretto=False,
        is_default=False, writer_agent_id=None, analysis_agent_id=None,
        writer_agent=None, analysis_agent=None, product_name=None,
        relevance_guidance=None, chunking_strategy="single",
        layout=layout, created_at=datetime.now(), updated_at=None,
    )


def test_response_carries_the_stored_layout():
    body = _to_response(_stored_set(AGENT_LAYOUT)).model_dump(mode="json")
    assert body["layout"]["mode"] == "agent"
    assert body["layout"]["guidance"] == AGENT_LAYOUT["guidance"]


def test_create_keeps_the_layout_it_was_sent():
    fields = InstructionSetCreate(
        name="Set", jql_query="project = X", layout=AGENT_LAYOUT
    ).model_dump(mode="json")
    assert fields["layout"]["mode"] == "agent"
    assert fields["layout"]["guidance"] == AGENT_LAYOUT["guidance"]


# "Describe it" is the only layout mode; "Choose a pattern" and "Write a DITA template" were
# removed. Their stored settings still round-trip (so the removal can be rolled back without
# losing them), but nothing reads them.

PATTERN_LAYOUT = {
    "mode": "structured",
    "guidance": "One bold paragraph per product.",
    "structured": {"group_heading": "paragraph", "notes_wrapper": "ul", "note_element": "li"},
}


def test_a_set_stored_in_a_removed_mode_comes_back_in_describe_it_mode():
    body = _to_response(_stored_set(PATTERN_LAYOUT)).model_dump(mode="json")
    assert body["layout"]["mode"] == "agent"
    assert body["layout"]["guidance"] == PATTERN_LAYOUT["guidance"]
    assert body["layout"]["structured"]["notes_wrapper"] == "ul"  # kept, for a rollback


def test_saving_a_removed_mode_stores_describe_it():
    fields = InstructionSetCreate(
        name="Set", jql_query="project = X", layout={"mode": "template", "guidance": ""}
    ).model_dump(mode="json")
    assert fields["layout"]["mode"] == "agent"


def test_output_guidance_is_optional():
    fields = InstructionSetCreate(name="Set", jql_query="project = X").model_dump(mode="json")
    assert fields["layout"] == {**fields["layout"], "mode": "agent", "guidance": ""}


def test_assembly_ignores_the_removed_modes_settings():
    from app.services.topic_assembler import Layout

    stored = SimpleNamespace(layout={
        **PATTERN_LAYOUT,
        "template": {"dita": "<topic id='x'><title>{title}</title><body/></topic>"},
    })
    layout = Layout.of(stored)
    assert layout.mode == "agent"
    assert layout.guidance == PATTERN_LAYOUT["guidance"]
    assert layout.template == ""
    assert (layout.group_heading, layout.notes_wrapper) == ("section", "none")
