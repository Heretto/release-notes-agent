"""Jobs: running the pipeline, and the workspace a person finishes the result in."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, selectinload

from app.api.dependencies import CurrentUserContext, get_current_active_user_with_org
from app.config import get_settings
from app.core.security import decrypt_credentials
from app.models.database import (
    ChunkingStrategy, Credential, CredentialType, HistoryEvent, InstructionSet, ItemStatus, Job,
    JobArtifact, JobRequest, JobStatus, JobTrigger,
    ReleaseNoteItem, ReleaseNoteItemComment, ReleaseNoteTopic, User, get_db, user_organizations,
)
from app.models.schemas import (
    ChatMessageResponse, ChatSendRequest, ChatSendResponse, ExcludeIssueResponse, IncludeIssuesRequest, ItemCommentCreate, ItemCommentResponse,
    ItemCommentUpdate,
    JiraPreviewRequest, JiraPreviewResponse, JobArtifactResponse, JobCreate, JobIssueResponse, JobResponse,
    JobStatusEnum, JobUpdate, ReassembleRequest, ReleaseNoteItemDetailResponse, ReleaseNoteItemResponse,
    ReleaseNoteItemUpdate, ReleaseNoteTopicResponse,
)
from hop_core import dtd_sets
from hop_core.dita import DitaValidator

from app.services import issue_decisions
from app.services.job_orchestrator import JobOrchestrator
from app.services.jql_variables import RELEASE_VARIABLE, query_for_job, release_query, resolve as resolve_jql
from app.services.topic_assembler import FragmentError, safe_dita_filename
from app.services.workspace_chat import ChatUnavailable, WorkspaceChat
from app.services.workspace_service import (
    PublishError, assemble_job_topics, chat_message_to_response, comment_to_response,
    issue_to_response, item_to_detail,
    item_to_response, job_to_response, move_item, publish_topics, record_history, set_item_content,
    topic_to_response,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/jobs")

ACTIVE_STATUSES = (JobStatus.PENDING, JobStatus.RUNNING)


# ── Helpers ──────────────────────────────────────────────────────────────────────────

def _job_query(db: Session, organization_id):
    return db.query(Job).options(
        selectinload(Job.items).selectinload(ReleaseNoteItem.issue_links),
        selectinload(Job.issues),
        selectinload(Job.topics),
        selectinload(Job.instruction_set),
    ).filter(Job.organization_id == organization_id)


def _get_job(job_id: UUID, context: CurrentUserContext, db: Session) -> Job:
    job = _job_query(db, context.organization_id).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return job


def _organization_member(user_id: UUID, context: CurrentUserContext, db: Session) -> User:
    """A user who is in this organization, or 404.

    Review is for signed-in members of the organization that owns the release — that is the
    whole of the access rule, and it is enforced here rather than by the link.
    """
    user = (
        db.query(User)
        .join(user_organizations, user_organizations.c.user_id == User.id)
        .filter(User.id == user_id, user_organizations.c.organization_id == context.organization_id)
        .first()
    )
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="That person is not in this organization")
    return user


def _get_item(job: Job, item_id: UUID) -> ReleaseNoteItem:
    item = next((i for i in job.items if i.id == item_id), None)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Release note not found")
    return item


def _require_idle(job: Job) -> None:
    if job.status in ACTIVE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The job is running. Wait for it to finish before editing its release notes.",
        )


def _queue_run(job: Job, background_tasks: BackgroundTasks, db: Session) -> None:
    # Pick up an instruction set edited since the last run. Everything else the pipeline
    # uses — agents, guidance, the Jira credential, publish settings — it already reads
    # live from the set; the query is the one thing frozen on the job, so it is refreshed
    # here rather than left to drift. See jql_variables.query_for_job for what it will not
    # touch.
    refreshed = query_for_job(job)
    if refreshed != job.jql_query:
        logger.info("Job %s query refreshed from its instruction set", job.id)
        job.jql_query = refreshed

    job.status = JobStatus.PENDING
    job.error_message = None
    job.stage = None
    job.stage_message = "Queued"
    db.commit()
    background_tasks.add_task(JobOrchestrator().process_job, job_id=job.id)


def _validator_for(db: Session, job: Job) -> DitaValidator:
    """The grammar this release validates against — see hop_core.dtd_sets.validator_for.

    Resolved per request rather than cached: an admin can change the organization's DTD
    set between one save and the next, and a stale validator would accept markup the set
    no longer allows.
    """
    agent_id = job.instruction_set.writer_agent_id if job.instruction_set else None
    return dtd_sets.validator_for(db, job.organization_id, agent_id)


def _reassemble(db: Session, job: Job) -> None:
    try:
        assemble_job_topics(db, job, validator=_validator_for(db, job))
    except FragmentError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="The topic would not be valid DITA: " + "; ".join(exc.errors[:3]))


def _safe_filename(name: str) -> str:
    from pathlib import PurePosixPath
    safe = PurePosixPath(name or "download").name.replace("\\", "")
    return re.sub(r"[^\w.\-]", "_", safe).strip("_.") or "download"


# ── Jobs ─────────────────────────────────────────────────────────────────────────────

@router.get("", response_model=List[JobResponse])
async def list_jobs(
    status_filter: Optional[JobStatusEnum] = None,
    limit: int = 50,
    offset: int = 0,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """List jobs with optional filtering."""
    settings = get_settings()
    limit = min(limit, settings.max_query_limit)
    query = _job_query(db, context.organization_id)
    if status_filter:
        query = query.filter(Job.status == status_filter)
    jobs = query.order_by(Job.created_at.desc()).offset(offset).limit(limit).all()
    return [job_to_response(job) for job in jobs]


@router.post("", response_model=JobResponse)
async def create_job(
    job_data: JobCreate,
    background_tasks: BackgroundTasks,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Create a job and start its first run."""
    instruction_set = db.query(InstructionSet).filter(
        InstructionSet.id == job_data.instruction_set_id,
        InstructionSet.organization_id == context.organization_id,
    ).first()
    if not instruction_set:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Instruction set not found")
    if instruction_set.writer_agent_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The instruction set has no writer agent. Pick one before running a job.",
        )

    # Resolve the query server-side. A custom query sent by the client wins outright;
    # otherwise the set's template is filled from the submitted variable values. Values are
    # injected as quoted literals by jql_variables.resolve, so one can never rewrite the
    # query — see that module for why this never happens in the browser.
    used_variables: dict[str, str] = {}
    # False only for a caller-supplied query; see Job.uses_instruction_query.
    from_instruction_set = True
    if job_data.jql_query:
        resolved_jql = job_data.jql_query
        from_instruction_set = False
    elif (instruction_set.source_mode or "jql") == "releases":
        # The chosen Jira release is the only variable this mode has; recording it under the
        # name the query uses keeps `jobs.variables` readable for both modes.
        used_variables = {RELEASE_VARIABLE: (job_data.release or "").strip()}
        try:
            resolved_jql = release_query(
                instruction_set.jira_project or "", job_data.release or "", instruction_set.extra_jql
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    else:
        used_variables = {name: (value or "").strip() for name, value in job_data.variables.items()}
        try:
            resolved_jql = resolve_jql(instruction_set.jql_query or "", used_variables)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))

    job = Job(
        user_id=context.user.id,
        organization_id=context.organization_id,
        instruction_set_id=job_data.instruction_set_id,
        title=(job_data.title or "").strip() or None,
        jql_query=resolved_jql,
        variables=used_variables,
        uses_instruction_query=from_instruction_set,
        output_filename=job_data.output_filename,
        heretto_folder_id=job_data.heretto_folder_id,
        auto_publish=job_data.publish_to_heretto,
        max_tickets=job_data.max_tickets,
        chunking_strategy=job_data.chunking_strategy or instruction_set.chunking_strategy or ChunkingStrategy.SINGLE,
        triggered_by=JobTrigger.MANUAL,
        status=JobStatus.PENDING,
        stage_message="Queued",
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    background_tasks.add_task(JobOrchestrator().process_job, job_id=job.id)
    return job_to_response(_get_job(job.id, context, db))


@router.get("/{job_id}", response_model=JobResponse)
async def get_job(
    job_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    return job_to_response(_get_job(job_id, context, db))


@router.patch("/{job_id}", response_model=JobResponse)
async def update_job(
    job_id: UUID,
    update: JobUpdate,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Change a release's configuration.

    Only while the job is idle: these are the inputs a run reads, and changing them
    underneath a run would make the result unexplainable.
    """
    job = _get_job(job_id, context, db)
    _require_idle(job)

    fields = update.model_fields_set
    if "title" in fields:
        job.title = (update.title or "").strip() or None
    if "output_filename" in fields and update.output_filename:
        job.output_filename = update.output_filename.strip()
    if "max_tickets" in fields:
        job.max_tickets = update.max_tickets
    if "publish_to_heretto" in fields:
        job.auto_publish = bool(update.publish_to_heretto)
    if "heretto_folder_id" in fields:
        job.heretto_folder_id = (update.heretto_folder_id or "").strip() or None

    # New variable values mean a new query, built here from the instruction set's current
    # template — the browser never sends a query. A release that used a caller-supplied
    # query keeps it: there is no template to re-resolve against.
    instruction_set = job.instruction_set
    if ("variables" in fields or "release" in fields) and job.uses_instruction_query and instruction_set:
        values = dict(job.variables or {})
        if update.variables is not None:
            values.update({name: (value or "").strip() for name, value in update.variables.items()})
        if update.release is not None:
            values[RELEASE_VARIABLE] = (update.release or "").strip()
        try:
            if (instruction_set.source_mode or "jql") == "releases":
                job.jql_query = release_query(
                    instruction_set.jira_project or "",
                    values.get(RELEASE_VARIABLE, ""),
                    instruction_set.extra_jql,
                )
            else:
                job.jql_query = resolve_jql(instruction_set.jql_query or "", values)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
        job.variables = values

    # Chunking is how the existing notes are split into topics, so changing it reassembles
    # them now rather than waiting for a run that may never come.
    if "chunking_strategy" in fields and update.chunking_strategy and update.chunking_strategy != job.chunking_strategy:
        job.chunking_strategy = update.chunking_strategy
        if job.items:
            _reassemble(db, job)

    db.commit()
    db.refresh(job)
    return job_to_response(job)


@router.post("/{job_id}/cancel")
async def cancel_job(
    job_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    job = _get_job(job_id, context, db)
    if job.status not in ACTIVE_STATUSES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Cannot cancel job with status: {job.status.value}")
    job.status = JobStatus.CANCELLED
    job.completed_at = datetime.now(timezone.utc)
    db.commit()
    return {"message": "Job cancelled successfully"}


@router.post("/{job_id}/rerun", response_model=JobResponse)
async def rerun_job(
    job_id: UUID,
    background_tasks: BackgroundTasks,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Run the pipeline again on this job: unchanged issues keep their notes, changes are recorded."""
    job = _get_job(job_id, context, db)
    _require_idle(job)
    _queue_run(job, background_tasks, db)
    return job_to_response(job)


@router.post("/{job_id}/retry", response_model=JobResponse)
async def retry_job(
    job_id: UUID,
    background_tasks: BackgroundTasks,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Retry a failed job (the same as a rerun)."""
    job = _get_job(job_id, context, db)
    if job.status != JobStatus.FAILED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Can only retry failed jobs")
    _queue_run(job, background_tasks, db)
    return job_to_response(job)


@router.delete("/{job_id}")
async def delete_job(
    job_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    job = _get_job(job_id, context, db)
    db.delete(job)
    db.commit()
    return {"message": "Job deleted successfully", "job_id": str(job_id)}


@router.get("/{job_id}/requests")
async def get_job_requests(
    job_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """The run log: every Jira, agent and Heretto call the pipeline made."""
    job = _get_job(job_id, context, db)
    requests = db.query(JobRequest).filter(JobRequest.job_id == job.id).order_by(JobRequest.created_at).all()
    formatted = []
    for req in requests:
        def parse(raw):
            try:
                return json.loads(raw) if raw else {}
            except (json.JSONDecodeError, ValueError):
                return {}
        formatted.append({
            "id": str(req.id), "type": req.request_type, "status": req.status,
            "timestamp": req.created_at.isoformat() if req.created_at else None,
            "duration_ms": req.duration_ms, "error_message": req.error_message,
            "request_data": parse(req.request_data), "response_data": parse(req.response_data),
        })
    return formatted


# ── Artifacts (download of the assembled topics) ─────────────────────────────────────

@router.get("/{job_id}/artifacts", response_model=List[JobArtifactResponse])
async def get_job_artifacts(
    job_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    job = _get_job(job_id, context, db)
    return db.query(JobArtifact).filter(JobArtifact.job_id == job.id).order_by(JobArtifact.created_at).all()


def _get_artifact(job: Job, artifact_id: UUID, db: Session) -> JobArtifact:
    artifact = db.query(JobArtifact).filter(JobArtifact.id == artifact_id, JobArtifact.job_id == job.id).first()
    if not artifact:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")
    return artifact


@router.get("/{job_id}/artifacts/{artifact_id}/content")
async def get_artifact_content(
    job_id: UUID,
    artifact_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    artifact = _get_artifact(_get_job(job_id, context, db), artifact_id, db)
    is_xml = artifact.artifact_type == "dita" or artifact.filename.endswith((".dita", ".xml"))
    return {"filename": artifact.filename, "content": artifact.content,
            "content_type": "application/xml" if is_xml else "text/plain"}


@router.get("/{job_id}/artifacts/{artifact_id}/download")
async def download_artifact(
    job_id: UUID,
    artifact_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    artifact = _get_artifact(_get_job(job_id, context, db), artifact_id, db)
    is_xml = artifact.artifact_type == "dita" or artifact.filename.endswith((".dita", ".xml"))
    safe_name = _safe_filename(artifact.filename)
    return Response(
        content=artifact.content,
        media_type="application/xml" if is_xml else "text/plain",
        headers={"Content-Disposition": f"attachment; filename=\"{safe_name}\"; filename*=UTF-8''{quote(safe_name)}"},
    )


@router.delete("/{job_id}/artifacts")
async def delete_all_job_artifacts(
    job_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    job = _get_job(job_id, context, db)
    deleted = db.query(JobArtifact).filter(JobArtifact.job_id == job.id).delete()
    db.commit()
    return {"message": f"Successfully deleted {deleted} artifacts", "job_id": str(job_id), "deleted_count": deleted}


@router.delete("/{job_id}/artifacts/{artifact_id}")
async def delete_job_artifact(
    job_id: UUID,
    artifact_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    artifact = _get_artifact(_get_job(job_id, context, db), artifact_id, db)
    filename = artifact.filename
    db.delete(artifact)
    db.commit()
    return {"message": f"Successfully deleted artifact: {filename}", "artifact_id": str(artifact_id), "filename": filename}


# ── Workspace: issues and notes ──────────────────────────────────────────────────────

@router.get("/{job_id}/issues", response_model=List[JobIssueResponse])
async def list_job_issues(
    job_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    job = _get_job(job_id, context, db)
    return [issue_to_response(i) for i in sorted(job.issues, key=lambda i: i.issue_key)]


@router.post("/{job_id}/issues/include", response_model=JobResponse)
async def include_issues(
    job_id: UUID,
    body: IncludeIssuesRequest,
    background_tasks: BackgroundTasks,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Put issues the analysis agent left out back into the release notes, and run.

    See app.services.issue_decisions: the decision is stored and outranks the agent from
    now on; writing the note needs a model, so this queues a run.
    """
    job = _get_job(job_id, context, db)
    _require_idle(job)
    by_id = {issue.id: issue for issue in job.issues}
    missing = [str(i) for i in body.issue_ids if i not in by_id]
    if missing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Not an issue in this release: {', '.join(missing[:5])}")
    try:
        issue_decisions.include_issues(db, [by_id[i] for i in dict.fromkeys(body.issue_ids)], context.user.id)
    except issue_decisions.IssueDecisionError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    _queue_run(job, background_tasks, db)
    return job_to_response(job)


@router.post("/{job_id}/issues/{issue_id}/exclude", response_model=ExcludeIssueResponse)
async def exclude_issue(
    job_id: UUID,
    issue_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Take an issue out of the release: no note now, and none on any later run.

    A note that came only from this issue is rejected (not deleted); one with other issues
    is flagged. See app.services.issue_decisions.
    """
    job = _get_job(job_id, context, db)
    _require_idle(job)
    issue = next((i for i in job.issues if i.id == issue_id), None)
    if issue is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not an issue in this release")
    outcome = issue_decisions.exclude_issue(db, issue, context.user.id)
    _reassemble(db, job)
    db.commit()
    db.refresh(issue)
    return ExcludeIssueResponse(issue=issue_to_response(issue), changed_item_ids=[i.id for i in outcome.changed])


@router.get("/{job_id}/items", response_model=List[ReleaseNoteItemResponse])
async def list_job_items(
    job_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    job = _get_job(job_id, context, db)
    return [item_to_response(i) for i in sorted(job.items, key=lambda i: i.position)]


@router.get("/{job_id}/items/{item_id}", response_model=ReleaseNoteItemDetailResponse)
async def get_job_item(
    job_id: UUID,
    item_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    job = _get_job(job_id, context, db)
    return item_to_detail(_get_item(job, item_id))


@router.patch("/{job_id}/items/{item_id}", response_model=ReleaseNoteItemDetailResponse)
async def update_job_item(
    job_id: UUID,
    item_id: UUID,
    update: ReleaseNoteItemUpdate,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Edit a note: headline, summary, DITA content, status, group, review, or its attention flag."""
    job = _get_job(job_id, context, db)
    # Only the fields the pipeline also writes need the job to be idle. A reviewer marking
    # a note read during a rerun changes nothing the run touches, and refusing it would
    # mean the review page breaks whenever the writer reruns.
    if update.model_fields_set - {"reviewer_id", "reviewed"}:
        _require_idle(job)
    item = _get_item(job, item_id)
    user_id = context.user.id
    changed = False

    if update.title is not None and update.title.strip() != item.title:
        previous = item.title
        item.title = update.title.strip()
        item.user_edited = True
        record_history(db, item, HistoryEvent.CONTENT_EDITED, f"Headline changed from “{previous}” to “{item.title}”",
                       actor="user", user_id=user_id, details={"field": "title", "from": previous, "to": item.title})
        changed = True
    if update.summary is not None and update.summary.strip() != (item.summary or "").strip():
        previous = item.summary
        item.summary = update.summary.strip()
        item.user_edited = True
        record_history(db, item, HistoryEvent.CONTENT_EDITED, "Summary edited", actor="user", user_id=user_id,
                       details={"field": "summary", "from": previous, "to": item.summary})
        changed = True
    if update.dita_content is not None:
        try:
            if set_item_content(db, item, update.dita_content, actor="user", user_id=user_id,
                                validator=_validator_for(db, job)):
                changed = True
        except FragmentError as exc:
            db.rollback()
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                                detail={"message": "The fragment is not valid DITA", "errors": exc.errors})
    if update.status is not None and update.status != item.status:
        previous = item.status
        item.status = update.status
        # The signature travels with the status: set on the way into approved, cleared on
        # the way out, because "approved by X" about a note that is now a draft is a lie.
        if item.status == ItemStatus.APPROVED:
            item.approved_by_id = user_id
            item.approved_at = datetime.now(timezone.utc)
        elif previous == ItemStatus.APPROVED:
            item.approved_by_id = None
            item.approved_at = None
        record_history(db, item, HistoryEvent.STATUS_CHANGED, f"Status changed from {previous} to {item.status}",
                       actor="user", user_id=user_id, details={"from": previous, "to": item.status})
        changed = True
    if update.group_name is not None and (update.group_name.strip() or None) != item.group_name:
        previous = item.group_name
        move_item(job, item, update.group_name.strip(), None)
        record_history(db, item, HistoryEvent.MOVED, f"Moved to group “{item.group_name or '(none)'}”",
                       actor="user", user_id=user_id, details={"from_group": previous, "to_group": item.group_name})
        changed = True
    if update.notes is not None and update.notes.strip() != (item.notes or "").strip():
        item.notes = update.notes.strip()
        record_history(db, item, HistoryEvent.NOTES_EDITED,
                       "Notes edited" if item.notes else "Notes cleared",
                       actor="user", user_id=user_id)
        # Notes are a person's own context; they never reach the assembled topic, so this
        # deliberately does not set `changed` and does not trigger a reassemble.
    # Review lives alongside the writer's status, so neither of these sets `changed`: they
    # say nothing about the content and must not trigger a reassemble.
    if "reviewer_id" in update.model_fields_set and update.reviewer_id != item.reviewer_id:
        previous = item.reviewer_id
        reviewer = None
        if update.reviewer_id is not None:
            reviewer = _organization_member(update.reviewer_id, context, db)
        item.reviewer_id = update.reviewer_id
        # Someone else's "done" says nothing about the new reviewer's reading of it.
        if previous is not None:
            item.reviewed = False
            item.reviewed_at = None
        record_history(
            db, item, HistoryEvent.REVIEWER_ASSIGNED,
            f"Reviewer set to {reviewer.email}" if reviewer else "Reviewer cleared",
            actor="user", user_id=user_id, details={"reviewer_id": str(update.reviewer_id) if update.reviewer_id else None},
        )
    if update.reviewed is not None and bool(update.reviewed) != bool(item.reviewed):
        item.reviewed = bool(update.reviewed)
        item.reviewed_at = datetime.now(timezone.utc) if item.reviewed else None
        record_history(db, item, HistoryEvent.REVIEWED,
                       "Marked as reviewed" if item.reviewed else "Review undone",
                       actor="user", user_id=user_id)

    if update.clear_attention and item.needs_attention:
        item.needs_attention = False
        item.attention_reason = None
        record_history(db, item, HistoryEvent.FLAGGED, "Attention flag cleared", actor="user", user_id=user_id)

    if changed:
        _reassemble(db, job)
    db.commit()
    db.refresh(item)
    return item_to_detail(item)


@router.get("/{job_id}/items/{item_id}/comments", response_model=List[ItemCommentResponse])
async def list_item_comments(
    job_id: UUID,
    item_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Every comment on one note, oldest first."""
    item = _get_item(_get_job(job_id, context, db), item_id)
    return [comment_to_response(c) for c in item.comments]


@router.post("/{job_id}/items/{item_id}/comments", response_model=ItemCommentResponse)
async def add_item_comment(
    job_id: UUID,
    item_id: UUID,
    comment_data: ItemCommentCreate,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Leave a comment on a note.

    Deliberately not behind `_require_idle`: a reviewer reads and comments while the writer
    reruns, and a comment touches nothing the pipeline writes.
    """
    job = _get_job(job_id, context, db)
    item = _get_item(job, item_id)
    comment = ReleaseNoteItemComment(
        item_id=item.id, user_id=context.user.id, body=comment_data.body.strip()
    )
    db.add(comment)
    record_history(db, item, HistoryEvent.COMMENT_ADDED,
                   f"Comment from {context.user.email}", actor="user", user_id=context.user.id)
    db.commit()
    db.refresh(comment)
    return comment_to_response(comment)


@router.patch("/{job_id}/items/{item_id}/comments/{comment_id}", response_model=ItemCommentResponse)
async def resolve_item_comment(
    job_id: UUID,
    item_id: UUID,
    comment_id: UUID,
    update: ItemCommentUpdate,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Mark a comment resolved, or reopen it.

    Anyone in the organization can resolve any comment — the writer answering a reviewer and
    the reviewer accepting the answer are both normal, and arguing about which of them owns
    the button would cost more than it saves. Like commenting, this is exempt from the
    job-is-idle check: it touches nothing a run writes.
    """
    job = _get_job(job_id, context, db)
    item = _get_item(job, item_id)
    comment = next((c for c in item.comments if c.id == comment_id), None)
    if comment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Comment not found")

    if bool(update.resolved) != bool(comment.resolved):
        comment.resolved = bool(update.resolved)
        comment.resolved_at = datetime.now(timezone.utc) if comment.resolved else None
        comment.resolved_by_id = context.user.id if comment.resolved else None
        record_history(
            db, item, HistoryEvent.COMMENT_RESOLVED,
            f"Comment from {comment.user.email if comment.user else 'someone'} "
            + ("resolved" if comment.resolved else "reopened"),
            actor="user", user_id=context.user.id,
        )
        db.commit()
        db.refresh(comment)
    return comment_to_response(comment)


class ItemMoveRequest(BaseModel):
    group_name: Optional[str] = Field(None, max_length=255)
    position: Optional[int] = Field(None, ge=1)


@router.post("/{job_id}/items/{item_id}/move", response_model=List[ReleaseNoteItemResponse])
async def move_job_item(
    job_id: UUID,
    item_id: UUID,
    move: ItemMoveRequest,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Reorder a note (1-based position within its group) and/or change its group."""
    job = _get_job(job_id, context, db)
    _require_idle(job)
    item = _get_item(job, item_id)
    previous = item.group_name
    move_item(job, item, move.group_name, move.position)
    where = f"to group “{item.group_name}”" if move.group_name is not None and move.group_name != previous else "within its group"
    if move.position:
        where += f" at position {move.position}"
    record_history(db, item, HistoryEvent.MOVED, f"Moved {where}", actor="user", user_id=context.user.id,
                   details={"from_group": previous, "to_group": item.group_name, "position": move.position})
    _reassemble(db, job)
    db.commit()
    return [item_to_response(i) for i in sorted(job.items, key=lambda i: i.position)]


@router.get("/{job_id}/topics", response_model=List[ReleaseNoteTopicResponse])
async def list_job_topics(
    job_id: UUID,
    render: bool = True,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    job = _get_job(job_id, context, db)
    return [topic_to_response(t, with_html=render) for t in sorted(job.topics, key=lambda t: t.position)]


@router.post("/{job_id}/topics/reassemble", response_model=List[ReleaseNoteTopicResponse])
async def reassemble_job_topics(
    job_id: UUID,
    data: ReassembleRequest,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Re-split the notes into topics with another chunking strategy."""
    job = _get_job(job_id, context, db)
    _require_idle(job)
    try:
        assemble_job_topics(db, job, data.chunking_strategy, _validator_for(db, job))
    except FragmentError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="The topic would not be valid DITA: " + "; ".join(exc.errors[:3]))
    db.commit()
    return [topic_to_response(t) for t in sorted(job.topics, key=lambda t: t.position)]


@router.get("/{job_id}/topics/{topic_id}/download")
async def download_topic(
    job_id: UUID,
    topic_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    job = _get_job(job_id, context, db)
    topic = next((t for t in job.topics if t.id == topic_id), None)
    if topic is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Topic not found")
    safe_name = _safe_filename(topic.filename)
    return Response(
        content=topic.dita_content, media_type="application/xml",
        headers={"Content-Disposition": f"attachment; filename=\"{safe_name}\"; filename*=UTF-8''{quote(safe_name)}"},
    )


class PublishResult(BaseModel):
    success: bool
    document_id: Optional[str] = None
    message: str
    #: Which topic this is, so a list of results can be read without counting.
    title: Optional[str] = None


class PublishResponse(BaseModel):
    """What was published, and the folder to open to see it."""
    folder_id: Optional[str] = None
    #: Heretto's own address for that folder; absent if it could not be built.
    folder_url: Optional[str] = None
    results: List[PublishResult] = Field(default_factory=list)


class PublishFilename(BaseModel):
    topic_id: UUID
    filename: str = Field(..., min_length=1, max_length=255)


class PublishRequest(BaseModel):
    """`folder_id` publishes this one time somewhere other than the usual folder.

    `credential_id` is the Heretto that folder is in. Sent with it, because a folder id
    chosen in one connection means nothing in another.

    `filenames` renames topics before publishing. Unlike the folder, these **are** kept:
    a filename is what the topic is called, not a property of one publish, and the next
    run would otherwise write the old name back.
    """
    folder_id: Optional[str] = Field(None, max_length=255)
    credential_id: Optional[UUID] = None
    filenames: List[PublishFilename] = Field(default_factory=list)


@router.post("/{job_id}/publish", response_model=PublishResponse)
async def publish_job(
    job_id: UUID,
    request: Optional[PublishRequest] = None,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Create or update every topic in Heretto."""
    job = _get_job(job_id, context, db)
    _require_idle(job)
    if not job.topics:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="There are no topics to publish yet.")

    for chosen in (request.filenames if request else []):
        topic = next((t for t in job.topics if t.id == chosen.topic_id), None)
        if topic is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="One of the topics being renamed is not part of this release.",
            )
        filename = safe_dita_filename(chosen.filename)
        if filename != topic.filename:
            # A rename means the old document is no longer this topic's; publishing finds
            # or creates the one that matches the new name.
            topic.filename = filename
            topic.heretto_doc_id = None
    if request and request.filenames:
        db.commit()

    try:
        outcome = await publish_topics(
            db, job,
            (request.folder_id if request else None) or None,
            (request.credential_id if request else None),
        )
    except PublishError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return PublishResponse(
        folder_id=outcome.folder_id,
        folder_url=outcome.folder_url,
        results=[
            PublishResult(
                success=r.success, document_id=r.document_id, message=r.message,
                title=getattr(r, "title", None),
            )
            for r in outcome.results
        ],
    )


# ── Workspace: chat ──────────────────────────────────────────────────────────────────

@router.get("/{job_id}/chat", response_model=List[ChatMessageResponse])
async def list_chat_messages(
    job_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    job = _get_job(job_id, context, db)
    return [chat_message_to_response(m) for m in sorted(job.chat_messages, key=lambda m: m.created_at or 0)]


@router.post("/{job_id}/chat", response_model=ChatSendResponse)
async def send_chat_message(
    job_id: UUID,
    data: ChatSendRequest,
    background_tasks: BackgroundTasks,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    """Ask the writer agent to change or explain the release notes."""
    job = _get_job(job_id, context, db)
    _require_idle(job)
    chat = WorkspaceChat(db, job, context.user.id)
    try:
        response = await chat.send(data.message, data.selected_item_id)
    except ChatUnavailable as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if chat.run_requested:
        # The agent included issues; their notes need a run, which a chat turn cannot be.
        _queue_run(job, background_tasks, db)
        response.run_started = True
    return response


@router.delete("/{job_id}/chat")
async def clear_chat(
    job_id: UUID,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    job = _get_job(job_id, context, db)
    for message in list(job.chat_messages):
        db.delete(message)
    db.commit()
    return {"message": "Chat cleared"}


# ── Jira preview ─────────────────────────────────────────────────────────────────────

@router.post("/preview", response_model=JiraPreviewResponse)
async def preview_jira_query(
    preview_request: JiraPreviewRequest,
    context: CurrentUserContext = Depends(get_current_active_user_with_org),
    db: Session = Depends(get_db),
):
    credential = db.query(Credential).filter(
        Credential.id == preview_request.credential_id,
        Credential.organization_id == context.organization_id,
        Credential.type == "jira",
    ).first()
    if not credential:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Jira credential not found")

    from app.services.jira_service import JiraService
    decrypted = decrypt_credentials(credential.encrypted_data)
    jira_service = JiraService(server=decrypted["server_url"], email=decrypted["email"], api_token=decrypted["api_token"])
    try:
        tickets = await jira_service.execute_query(jql=preview_request.jql_query, max_results=10)
        return JiraPreviewResponse(count=len(tickets), tickets=tickets)
    except Exception as exc:
        logger.error("JQL query preview failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="JQL query failed — check your query syntax and Jira credentials")
