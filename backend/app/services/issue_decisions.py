"""A person overruling the analysis agent on whether an issue belongs in the release notes.

Both directions are stored on the issue's snapshot (`JobJiraIssue.relevance_decision`,
with who and when) and outrank the agent on every later evaluation. Stored rather than
applied once, because a change to the issue in Jira sends it back through evaluation, and
the agent would only decide the same way again.

* **Include** — for an issue with no note. Writing its note needs a model, and nothing in a
  request handler may call one, so this only records the decision and sets the issue back
  to pending; the caller queues a run, and the pipeline's `_evaluate` enforces the decision.
* **Exclude** — for any issue. Nothing needs a model, so it happens at once: the issue is
  unlinked from its notes, a note left with no issue is **rejected** (not deleted, so the
  work can be brought back), and a note that still has other issues is flagged, since its
  text may still describe the excluded change. The caller reassembles the topics.

The workspace routes and the workspace chat both come through here, so a decision made by
asking the agent is the same decision as one made with a button.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional, Sequence
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.database import (
    HistoryEvent, IssueRelevance, ItemStatus, Job, JobJiraIssue, RelevanceDecision, ReleaseNoteItem,
)
from app.services.workspace_service import record_history


class IssueDecisionError(ValueError):
    """The decision cannot be made; the message is safe to show a person."""


def include_issues(db: Session, issues: Sequence[JobJiraIssue], user_id: Optional[UUID]) -> None:
    """Record that these issues belong in the notes. The caller must queue a run."""
    for issue in issues:
        if not issue.in_query:
            raise IssueDecisionError(
                f"{issue.issue_key} no longer matches the release's query, so a run would not see it.")
        if issue.item_links:
            raise IssueDecisionError(f"{issue.issue_key} already has a note in this release.")
    now = datetime.now(timezone.utc)
    for issue in issues:
        issue.relevance_decision = RelevanceDecision.INCLUDE
        issue.decided_by_id = user_id
        issue.decided_at = now
        issue.relevance = IssueRelevance.PENDING  # what puts it in front of the analysis agent
    db.flush()


@dataclass
class ExcludeOutcome:
    rejected: List[ReleaseNoteItem] = field(default_factory=list)
    flagged: List[ReleaseNoteItem] = field(default_factory=list)

    @property
    def changed(self) -> List[ReleaseNoteItem]:
        return self.rejected + self.flagged


def exclude_issue(db: Session, issue: JobJiraIssue, user_id: Optional[UUID], actor: str = "user") -> ExcludeOutcome:
    """Take an issue out of the release now. The caller reassembles the topics."""
    outcome = ExcludeOutcome()
    key = issue.issue_key
    for link in list(issue.item_links):
        item = link.item
        issue.item_links.remove(link)
        db.delete(link)
        db.flush()
        db.refresh(item, attribute_names=["issue_links"])
        if not item.issue_links:
            previous = item.status
            if previous != ItemStatus.REJECTED:
                item.status = ItemStatus.REJECTED
                item.approved_by_id = None
                item.approved_at = None
            record_history(
                db, item, HistoryEvent.ISSUE_EXCLUDED,
                f"{key} was excluded from the release; this note came only from it, so it was rejected",
                actor=actor, user_id=user_id, details={"issue_key": key, "from_status": previous},
            )
            outcome.rejected.append(item)
        else:
            item.needs_attention = True
            item.attention_reason = f"{key} was excluded from the release; check this note no longer describes it"
            record_history(
                db, item, HistoryEvent.ISSUE_EXCLUDED, f"{key} was excluded from the release",
                actor=actor, user_id=user_id, details={"issue_key": key},
            )
            outcome.flagged.append(item)
    issue.relevance_decision = RelevanceDecision.EXCLUDE
    issue.decided_by_id = user_id
    issue.decided_at = datetime.now(timezone.utc)
    issue.relevance = IssueRelevance.NOT_RELEVANT
    issue.relevance_reason = "Excluded by a person"
    db.flush()
    return outcome


def find_issue(job: Job, key: str) -> Optional[JobJiraIssue]:
    key = (key or "").strip().upper()
    return next((i for i in job.issues if i.issue_key.upper() == key), None)
