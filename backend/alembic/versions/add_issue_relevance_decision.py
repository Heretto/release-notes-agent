"""Let a person overrule the analysis agent on whether an issue belongs in the notes

`relevance_decision` ("include" / "exclude"), with `decided_by_id` and `decided_at`,
records that decision on the issue's snapshot. Once set it outranks the agent on every
later evaluation, so a rerun cannot undo it. Existing rows were all decided by the agent
alone, so all three start empty.

NOTE: revision IDs must stay <= 32 characters — alembic_version.version_num is
VARCHAR(32), and a longer ID fails the version-table write *after* the DDL runs.

Revision ID: add_issue_relevance_decision
Revises: add_item_kind
Create Date: 2026-12-02
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = 'add_issue_relevance_decision'
down_revision = 'add_item_kind'
branch_labels = None
depends_on = None


def upgrade():
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("job_jira_issues")}
    if "relevance_decision" not in columns:
        op.add_column('job_jira_issues', sa.Column('relevance_decision', sa.String(20), nullable=True))
    if "decided_by_id" not in columns:
        op.add_column('job_jira_issues', sa.Column(
            'decided_by_id', UUID(as_uuid=True),
            sa.ForeignKey('users.id', ondelete='SET NULL', name='fk_job_jira_issues_decided_by'), nullable=True))
    if "decided_at" not in columns:
        op.add_column('job_jira_issues', sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_constraint('fk_job_jira_issues_decided_by', 'job_jira_issues', type_='foreignkey')
    op.drop_column('job_jira_issues', 'decided_at')
    op.drop_column('job_jira_issues', 'decided_by_id')
    op.drop_column('job_jira_issues', 'relevance_decision')
