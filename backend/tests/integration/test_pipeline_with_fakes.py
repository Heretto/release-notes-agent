"""The pipeline end to end against the local database, with fake Jira and fake agents.

Runs a job twice: the first run drafts notes from three issues (one of which is not
user-facing); the rerun sees one issue changed, one removed and one added, and must leave the
unchanged note alone, rewrite the changed one with history, flag the one whose issue left the
query, and draft the new one.

Needs the development Postgres from docker-compose (skipped when it is not reachable).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from typing import Dict, List

import pytest
from sqlalchemy import text

from app.config import get_settings
from app.models.schemas import JiraTicket

try:
    from hop_core.db import get_engine, get_session_factory, init_engine
    init_engine(get_settings().database_url)
    with get_engine().connect() as connection:
        connection.execute(text("SELECT 1"))
    DB_AVAILABLE = True
except Exception:  # pragma: no cover - environment-dependent
    DB_AVAILABLE = False

pytestmark = pytest.mark.skipif(not DB_AVAILABLE, reason="development database is not reachable")


# ── Fakes ────────────────────────────────────────────────────────────────────────────

def _ticket(key: str, summary: str, description: str = "", status: str = "Done", issue_type: str = "Story",
            components=None, comments=None, fix_versions=None) -> JiraTicket:
    return JiraTicket(
        key=key, summary=summary, description=description, issue_type=issue_type, status=status, priority="High",
        labels=[], components=components or ["Web"], fix_versions=fix_versions or ["2026.10"], comments=comments or [],
        custom_fields={}, url=f"https://jira.example/browse/{key}",
    )


@dataclass
class FakeResult:
    output: str
    provider: str = "fake"
    model: str = "fake-1"


@dataclass
class FakeAgent:
    """Answers each stage from the instruction text; records every call."""
    name: str = "Fake Writer"
    calls: List[Dict] = field(default_factory=list)

    async def run(self, instructions: str, input_text: str = "", max_tokens=None, temperature=None) -> FakeResult:
        self.calls.append({"instructions": instructions[:60], "input": input_text, "temperature": temperature})
        if "deciding what belongs in the release notes" in instructions or "reviewing Jira issues" in instructions:
            issues = json.loads(input_text)
            out = {"issues": []}
            for issue in issues:
                relevant = "refactor" not in issue["summary"].lower()
                notes = [{"title": f"Note for {issue['key']}", "summary": f"Summary of {issue['summary']}", "category": "Improvements"}] if relevant else []
                out["issues"].append({"key": issue["key"], "relevant": relevant, "reason": "fake", "notes": notes})
            return FakeResult(json.dumps(out))
        if "final list of notes" in instructions:
            candidates = json.loads(input_text)
            return FakeResult(json.dumps({"items": [
                {"title": c["title"], "summary": c["summary"], "category": c["category"], "issue_keys": c["issue_keys"]}
                for c in candidates
            ]}))
        if "no release note was written for them" in instructions:
            releases = json.loads(input_text)
            entries = [{"version": r["version"], "group": f"Product {r['version']}", "focus": "stability"}
                       for r in releases]
            return FakeResult(json.dumps({"entries": entries, "order": []}))
        if "organizing release notes" in instructions:
            items = json.loads(input_text)
            return FakeResult(json.dumps({"groups": [{"name": "Improvements", "notes": [i["n"] for i in items]}]}))
        # write / rewrite
        record = json.loads(input_text.split("\n\n## ", 1)[0])
        if record.get("kind") == "nothing_to_report":
            return FakeResult(f'<p>In version {record["release"]}, there are no end-user updates to report.</p>')
        marker = "rewritten" if "what_changed_in_jira" in record else "written"
        return FakeResult(f'<div><p><b>{record["title"]}</b></p><p>{marker}: {record["summary"]}</p></div>')


# ── Fixtures ─────────────────────────────────────────────────────────────────────────

@pytest.fixture
def db():
    session = get_session_factory()()
    yield session
    session.rollback()
    session.close()


@pytest.fixture
def seeded_job(db):
    """An organization, user, agent, instruction set and job that are deleted afterwards."""
    from app.models.database import Agent, InstructionSet, Job, JobStatus, JobTrigger, Organization, User

    suffix = uuid.uuid4().hex[:8]
    org = Organization(name=f"Pipeline test {suffix}", slug=f"pipeline-test-{suffix}")
    db.add(org)
    db.flush()
    user = User(email=f"pipeline-{suffix}@example.test", password_hash="x", is_active=True)
    db.add(user)
    db.flush()
    agent = Agent(organization_id=org.id, user_id=user.id, name="Fake Writer", is_active=True)
    db.add(agent)
    db.flush()
    instruction_set = InstructionSet(
        user_id=user.id, organization_id=org.id, name="Test set", jql_query="project = T",
        writer_agent_id=agent.id, product_name="Testo", chunking_strategy="single",
    )
    db.add(instruction_set)
    db.flush()
    job = Job(
        user_id=user.id, organization_id=org.id, instruction_set_id=instruction_set.id, jql_query="project = T",
        status=JobStatus.PENDING, triggered_by=JobTrigger.MANUAL, output_filename="test-notes.dita", title="Testo 2026.10",
    )
    db.add(job)
    db.commit()
    yield job
    db.rollback()
    db.delete(db.get(Job, job.id))
    db.delete(db.get(InstructionSet, instruction_set.id))
    db.delete(db.get(Agent, agent.id))
    db.delete(db.get(User, user.id))
    db.delete(db.get(Organization, org.id))
    db.commit()


def _run(db, job_id, tickets: List[JiraTicket], agent: FakeAgent):
    from app.services import release_notes_pipeline as module

    pipeline = module.ReleaseNotesPipeline(db, job_id)

    async def fake_fetch(job):
        return tickets

    def fake_resolve(job):
        pipeline.writer = agent
        pipeline.analyst = agent

    pipeline._fetch_issues = fake_fetch
    pipeline._resolve_agents = fake_resolve
    asyncio.run(pipeline.run())
    db.expire_all()
    return db.get(module.Job, job_id)


# ── Tests ────────────────────────────────────────────────────────────────────────────

def test_first_run_then_rerun_with_changes(db, seeded_job):
    from app.models.database import HistoryEvent, IssueRelevance, ItemStatus

    agent = FakeAgent()
    first = [
        _ticket("T-1", "Faster search", "Search got faster"),
        _ticket("T-2", "Export to PDF", "You can export"),
        _ticket("T-3", "Refactor the build", "internal"),
    ]
    job = _run(db, seeded_job.id, first, agent)

    assert job.status.value == "completed", job.error_message
    assert job.stage == "done"
    by_key = {i.issue_key: i for i in job.issues}
    assert by_key["T-3"].relevance == IssueRelevance.NOT_RELEVANT
    assert by_key["T-1"].relevance == IssueRelevance.RELEVANT
    titles = sorted(i.title for i in job.items)
    assert titles == ["Note for T-1", "Note for T-2"]
    for item in job.items:
        assert item.group_name == "Improvements"
        assert "written:" in item.dita_content
        # A note stores its content; the element around it is added at assembly.
        assert not item.dita_content.lstrip().startswith("<div")
        assert [h.event_type for h in item.history] == [HistoryEvent.CREATED]
    assert len(job.topics) == 1
    topic = job.topics[0]
    assert topic.title == "Testo 2026.10"
    assert all(item.fragment_id in topic.dita_content for item in job.items)
    assert any(a.artifact_type == "dita" for a in job.artifacts)
    # Several Anthropic models reject temperature with a 400; no stage may send one.
    assert [c for c in agent.calls if c["temperature"] is not None] == []

    # A person edits the T-2 note; the rerun must not overwrite it.
    t2_item = next(i for i in job.items if "T-2" in [l.issue.issue_key for l in i.issue_links])
    t2_item.user_edited = True
    t2_item.dita_content = f'<div id="{t2_item.fragment_id}" outputclass="release-note"><p><b>Hand written</b></p></div>'
    db.commit()
    t1_item = next(i for i in job.items if i is not t2_item)
    t1_content_before = t1_item.dita_content

    # Rerun: T-1 changed (status + comment), T-2 changed, T-3 gone, T-4 new.
    second = [
        _ticket("T-1", "Faster search", "Search got faster", status="Released", comments=["Shipped!"]),
        _ticket("T-2", "Export to PDF and DOCX", "You can export"),
        _ticket("T-4", "Dark mode", "Dark mode is here"),
    ]
    agent.calls.clear()
    job = _run(db, seeded_job.id, second, agent)

    assert job.status.value == "completed", job.error_message
    assert job.run_count == 2
    items = {i.title: i for i in job.items}
    assert set(items) == {"Note for T-1", "Note for T-2", "Note for T-4"}

    # T-1: untouched note is rewritten, with the change and the previous content on record.
    t1 = items["Note for T-1"]
    assert t1.dita_content != t1_content_before and "rewritten:" in t1.dita_content
    events = [h.event_type for h in t1.history]
    assert HistoryEvent.JIRA_CHANGED in events and HistoryEvent.REGENERATED in events
    change = next(h for h in t1.history if h.event_type == HistoryEvent.JIRA_CHANGED)
    assert "Status: Done → Released" in change.summary and "1 new comment" in change.summary
    assert change.details["changes"]["comments"]["added"] == ["Shipped!"]
    regenerated = next(h for h in t1.history if h.event_type == HistoryEvent.REGENERATED)
    assert regenerated.details["previous_dita"] == t1_content_before
    assert not t1.needs_attention

    # T-2: the person's edit is kept and the note is flagged instead.
    t2 = items["Note for T-2"]
    assert "Hand written" in t2.dita_content
    assert t2.needs_attention and "T-2 changed in Jira" in t2.attention_reason
    assert HistoryEvent.FLAGGED in [h.event_type for h in t2.history]

    # T-3 was never a note; T-4 is new and joins the existing group.
    t4 = items["Note for T-4"]
    assert t4.group_name == "Improvements" and "written:" in t4.dita_content
    assert [h.event_type for h in t4.history] == [HistoryEvent.CREATED]

    # The snapshot keeps T-3 out of the query without deleting it.
    by_key = {i.issue_key: i for i in job.issues}
    assert set(by_key) == {"T-1", "T-2", "T-3", "T-4"}
    assert by_key["T-3"].in_query is False and by_key["T-4"].in_query is True

    # Only the new and the rewritten notes went to the writer.
    write_calls = [c for c in agent.calls if c["instructions"].startswith("Write the release note") or c["instructions"].startswith("Your previous")]
    assert len(write_calls) == 2

    # Topics were re-assembled with every included note.
    assert len(job.topics) == 1
    for item in job.items:
        if item.status != ItemStatus.REJECTED:
            assert item.fragment_id in job.topics[0].dita_content


def test_removed_issue_flags_its_note(db, seeded_job):
    from app.models.database import HistoryEvent

    agent = FakeAgent()
    job = _run(db, seeded_job.id, [_ticket("T-9", "Only change", "x")], agent)
    assert job.status.value == "completed", job.error_message
    assert len(job.items) == 1

    job = _run(db, seeded_job.id, [], agent)
    assert job.status.value == "completed", job.error_message
    item = job.items[0]
    assert item.needs_attention and "no longer matches" in item.attention_reason
    assert HistoryEvent.ISSUE_REMOVED in [h.event_type for h in item.history]
    # The note still has its source issue.
    assert [l.issue.issue_key for l in item.issue_links] == ["T-9"]


def test_rerun_evaluates_issues_a_failed_run_left_pending(db, seeded_job):
    """A run that snapshots issues and then fails must not leave them unjudged forever."""
    from app.models.database import IssueRelevance

    class ExplodingAgent(FakeAgent):
        async def run(self, instructions, input_text="", max_tokens=None, temperature=None):
            raise RuntimeError("Anthropic returned HTTP 400: boom")

    tickets = [_ticket("T-5", "Keyboard shortcuts", "Shortcuts for everything")]
    job = _run(db, seeded_job.id, tickets, ExplodingAgent())
    assert job.status.value == "failed"
    assert [i.relevance for i in job.issues] == [IssueRelevance.PENDING]
    assert job.items == []

    job = _run(db, seeded_job.id, tickets, FakeAgent())
    assert job.status.value == "completed", job.error_message
    assert [i.relevance for i in job.issues] == [IssueRelevance.RELEVANT]
    assert [i.title for i in job.items] == ["Note for T-5"]


def test_output_guidance_reaches_organize_and_the_writer(db, seeded_job):
    """One field describes the output; it used to be split across two that each reached
    different agents, so most of a description written in either was ignored."""
    marker = "OUTPUT-GUIDANCE-MARKER: one group per product"
    seeded_job.instruction_set.layout = {"guidance": marker}
    db.commit()

    seen: Dict[str, bool] = {}

    @dataclass
    class Recording(FakeAgent):
        async def run(self, instructions, input_text="", max_tokens=None, temperature=None):
            stage = "organize" if "organizing release notes" in instructions else (
                "write" if instructions.startswith("Write the release note") else None)
            if stage:
                seen[stage] = seen.get(stage, False) or marker in instructions
            return await super().run(instructions, input_text, max_tokens, temperature)

    job = _run(db, seeded_job.id, [_ticket("T-1", "Faster search", "Search got faster")], Recording())
    assert job.status.value == "completed", job.error_message
    assert seen == {"organize": True, "write": True}


def test_a_release_with_nothing_to_report_gets_an_entry_until_it_has_notes(db, seeded_job):
    """Guidance can ask for an entry when a release's issues are all internal. It stands for
    that release only while that holds: a rerun that finds a real note retires it."""
    from app.models.database import IssueRelevance, ItemKind

    seeded_job.instruction_set.layout = {
        "guidance": "One group per product. When a release has nothing to report, say so in one entry.",
    }
    db.commit()
    agent = FakeAgent()
    first = [
        _ticket("T-1", "Faster search", "Search got faster", fix_versions=["CCMS 2026.10"]),
        _ticket("T-2", "Refactor the portal cache", "internal", fix_versions=["Portal 26.10"]),
    ]
    job = _run(db, seeded_job.id, first, agent)
    assert job.status.value == "completed", job.error_message
    assert {i.issue_key: i.relevance for i in job.issues}["T-2"] == IssueRelevance.NOT_RELEVANT
    entries = [i for i in job.items if i.kind == ItemKind.NOTHING_TO_REPORT]
    assert [(e.fix_version, e.group_name) for e in entries] == [("Portal 26.10", "Product Portal 26.10")]
    assert "no end-user updates" in entries[0].dita_content          # the writer wrote it
    assert "no end-user updates" in job.topics[0].dita_content         # and it is published

    # Rerun: the portal release now has a user-facing change. The untouched entry goes.
    second = first + [_ticket("T-3", "Portal dark mode", "Dark mode is here", fix_versions=["Portal 26.10"])]
    job = _run(db, seeded_job.id, second, agent)
    assert job.status.value == "completed", job.error_message
    assert [i for i in job.items if i.kind == ItemKind.NOTHING_TO_REPORT] == []
    assert "no end-user updates" not in job.topics[0].dita_content


def test_an_issue_a_person_includes_gets_a_note_and_keeps_it(db, seeded_job):
    """The analysis agent can be wrong about an issue being internal. A person including it
    outranks the agent — on the run that follows and on every later one."""
    from app.models.database import IssueRelevance

    agent = FakeAgent()  # judges anything with "refactor" in its summary not relevant, every time
    tickets = [_ticket("T-1", "Faster search", "Search got faster"),
               _ticket("T-2", "Refactor the export queue", "Exports no longer time out on big maps")]
    job = _run(db, seeded_job.id, tickets, agent)
    assert job.status.value == "completed", job.error_message
    t2 = next(i for i in job.issues if i.issue_key == "T-2")
    assert t2.relevance == IssueRelevance.NOT_RELEVANT and not t2.item_links

    # What POST /jobs/{id}/issues/include does before it queues the run.
    from app.services.issue_decisions import include_issues
    include_issues(db, [t2], seeded_job.user_id)
    db.commit()

    seen: List[str] = []

    @dataclass
    class Recording(FakeAgent):
        async def run(self, instructions, input_text="", max_tokens=None, temperature=None):
            if "deciding what belongs in the release notes" in instructions or "reviewing Jira issues" in instructions:
                seen.append(input_text)
            return await super().run(instructions, input_text, max_tokens, temperature)

    job = _run(db, seeded_job.id, tickets, Recording())
    assert job.status.value == "completed", job.error_message
    assert len(seen) == 1 and '"included_by_person": true' in seen[0] and '"T-1"' not in seen[0]
    t2 = next(i for i in job.issues if i.issue_key == "T-2")
    assert t2.relevance == IssueRelevance.RELEVANT
    assert t2.relevance_reason.startswith("Included by a person")
    assert len(t2.item_links) == 1
    note = t2.item_links[0].item
    assert note.title == "Refactor the export queue"  # the agent wrote none, so it came from the issue
    assert note.fragment_id in job.topics[0].dita_content

    # The issue changes in Jira: it is rewritten like any other note, not judged out again.
    tickets[1] = _ticket("T-2", "Refactor the export queue", "Exports no longer time out, even on huge maps")
    job = _run(db, seeded_job.id, tickets, agent)
    assert job.status.value == "completed", job.error_message
    t2 = next(i for i in job.issues if i.issue_key == "T-2")
    assert t2.relevance == IssueRelevance.RELEVANT and len(t2.item_links) == 1


def test_the_include_route_records_the_decision_and_queues_a_run(db, seeded_job):
    from types import SimpleNamespace
    from fastapi import BackgroundTasks, HTTPException
    from app.api.routes.jobs import include_issues
    from app.models.database import IssueRelevance, JobStatus, User
    from app.models.schemas import IncludeIssuesRequest

    job = _run(db, seeded_job.id, [_ticket("T-1", "Faster search", "Search got faster"),
                                   _ticket("T-2", "Refactor the cache", "internal")], FakeAgent())
    t1, t2 = sorted(job.issues, key=lambda i: i.issue_key)
    user = db.get(User, job.user_id)
    context = SimpleNamespace(user=user, organization_id=job.organization_id)

    def include(*ids):
        tasks = BackgroundTasks()
        result = asyncio.run(include_issues(job.id, IncludeIssuesRequest(issue_ids=list(ids)), tasks, context, db))
        return result, tasks

    with pytest.raises(HTTPException) as refused:
        include(uuid.uuid4())
    assert refused.value.status_code == 404
    with pytest.raises(HTTPException) as refused:
        include(t1.id)  # already has a note
    assert refused.value.status_code == 400

    job.status = JobStatus.RUNNING
    db.commit()
    with pytest.raises(HTTPException) as refused:
        include(t2.id)
    assert refused.value.status_code == 409
    job.status = JobStatus.COMPLETED
    db.commit()

    result, tasks = include(t2.id)
    db.refresh(t2)
    assert (t2.relevance_decision, t2.decided_by_id) == ("include", user.id) and t2.decided_at is not None
    assert t2.relevance == IssueRelevance.PENDING
    assert result.status == "pending" and len(tasks.tasks) == 1


def test_an_excluded_issue_loses_its_note_and_stays_out(db, seeded_job):
    """Excluding is immediate (no model): a note that came only from the issue is rejected,
    one with other issues is flagged, and no later run asks the agent about it again."""
    from app.models.database import IssueRelevance, ItemStatus, ReleaseNoteItemIssue
    from app.services.issue_decisions import exclude_issue
    from app.services.workspace_service import assemble_job_topics

    tickets = [_ticket("T-1", "Faster search", "Search got faster"),
               _ticket("T-2", "Export to PDF", "You can export"),
               _ticket("T-3", "Bulk export", "Export many at once")]
    job = _run(db, seeded_job.id, tickets, FakeAgent())
    by_key = {i.issue_key: i for i in job.issues}
    only_t1 = by_key["T-1"].item_links[0].item
    shared = by_key["T-2"].item_links[0].item
    db.delete(by_key["T-3"].item_links[0].item)       # make T-2's note come from T-2 and T-3
    db.add(ReleaseNoteItemIssue(item_id=shared.id, issue_id=by_key["T-3"].id))
    db.commit()
    db.refresh(by_key["T-3"])

    outcome = exclude_issue(db, by_key["T-1"], seeded_job.user_id)
    assert outcome.rejected == [only_t1] and outcome.flagged == []
    outcome = exclude_issue(db, by_key["T-3"], seeded_job.user_id)
    assert outcome.flagged == [shared] and outcome.rejected == []
    assemble_job_topics(db, job)
    db.commit()

    assert only_t1.status == ItemStatus.REJECTED and not only_t1.issue_links
    db.refresh(only_t1)
    assert only_t1.history[0].event_type == "issue_excluded"  # newest first
    assert only_t1.fragment_id not in job.topics[0].dita_content
    assert shared.needs_attention and "T-3" in shared.attention_reason
    assert [l.issue.issue_key for l in shared.issue_links] == ["T-2"]

    # T-1 changes in Jira. A run would normally re-judge a changed issue with no note; this
    # one is not even shown to the agent.
    seen: List[str] = []

    @dataclass
    class Recording(FakeAgent):
        async def run(self, instructions, input_text="", max_tokens=None, temperature=None):
            if "reviewing Jira issues" in instructions:
                seen.append(input_text)
            return await super().run(instructions, input_text, max_tokens, temperature)

    tickets[0] = _ticket("T-1", "Faster search", "Search got much faster")
    job = _run(db, seeded_job.id, tickets, Recording())
    assert job.status.value == "completed", job.error_message
    t1 = next(i for i in job.issues if i.issue_key == "T-1")
    assert seen == [] and t1.relevance == IssueRelevance.NOT_RELEVANT and not t1.item_links


def test_the_exclude_route(db, seeded_job):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from app.api.routes.jobs import exclude_issue
    from app.models.database import JobStatus, User

    job = _run(db, seeded_job.id, [_ticket("T-1", "Faster search", "Search got faster")], FakeAgent())
    t1 = job.issues[0]
    note = t1.item_links[0].item
    context = SimpleNamespace(user=db.get(User, job.user_id), organization_id=job.organization_id)

    with pytest.raises(HTTPException) as refused:
        asyncio.run(exclude_issue(job.id, uuid.uuid4(), context, db))
    assert refused.value.status_code == 404
    job.status = JobStatus.RUNNING
    db.commit()
    with pytest.raises(HTTPException) as refused:
        asyncio.run(exclude_issue(job.id, t1.id, context, db))
    assert refused.value.status_code == 409
    job.status = JobStatus.COMPLETED
    db.commit()

    response = asyncio.run(exclude_issue(job.id, t1.id, context, db))
    assert response.issue.relevance_decision == "exclude" and response.issue.decided_by_email == context.user.email
    assert response.issue.item_ids == [] and response.changed_item_ids == [note.id]
    db.refresh(job)
    assert note.fragment_id not in job.topics[0].dita_content


def test_the_chat_can_include_and_exclude(db, seeded_job):
    """Asking the agent is the same decision as pressing the button; including from chat
    makes the chat route queue the run that writes the note."""
    from types import SimpleNamespace
    from fastapi import BackgroundTasks
    from hop_core.dita import DitaValidator
    from app.api.routes import jobs as routes
    from app.models.database import ItemStatus, User
    from app.models.schemas import ChatSendRequest
    from app.services.workspace_chat import WorkspaceChat

    job = _run(db, seeded_job.id, [_ticket("T-1", "Faster search", "Search got faster"),
                                   _ticket("T-2", "Refactor the cache", "internal")], FakeAgent())
    chat = WorkspaceChat(db, job, job.user_id, validator=DitaValidator())
    context = chat._workspace_context(None)
    assert "T-2 | Refactor the cache |" in context.split("## Issues in this release with no note")[1]

    assert "already has a note" in chat._tool_include_issues({"issue_keys": ["T-1"]})
    assert "Not part of this release: NOPE-1" in chat._tool_include_issues({"issue_keys": ["NOPE-1"]})
    assert not chat.run_requested
    assert "Excluded T-1" in chat._tool_exclude_issue({"issue_key": "t-1"})
    t1 = next(i for i in job.issues if i.issue_key == "T-1")
    assert t1.relevance_decision == "exclude" and not t1.item_links and chat.topics_changed
    assert all(i.status == ItemStatus.REJECTED for i in job.items if i.title == "Note for T-1")
    db.commit()

    # Through the route: a chat turn that includes T-1 and T-2 queues one run.
    async def fake_send(self, message, selected_item_id=None):
        self._tool_include_issues({"issue_keys": ["T-1", "T-2"]})
        db.commit()
        return routes.ChatSendResponse(user_message=_msg("user"), assistant_message=_msg("assistant"))

    original = WorkspaceChat.send
    WorkspaceChat.send = fake_send
    try:
        tasks = BackgroundTasks()
        user = db.get(User, job.user_id)
        response = asyncio.run(routes.send_chat_message(
            job.id, ChatSendRequest(message="T-1 and T-2 belong in the notes"), tasks,
            SimpleNamespace(user=user, organization_id=job.organization_id), db))
    finally:
        WorkspaceChat.send = original
    assert response.run_started and len(tasks.tasks) == 1
    db.refresh(job)
    assert {i.issue_key: i.relevance_decision for i in job.issues} == {"T-1": "include", "T-2": "include"}


def _msg(role):
    from datetime import datetime
    from app.models.schemas import ChatMessageResponse
    return ChatMessageResponse(id=uuid.uuid4(), role=role, content="", created_at=datetime.now())
