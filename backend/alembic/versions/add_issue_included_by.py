"""Let a person put an issue the analysis agent left out back into the release notes

`included_by_id`/`included_at` record that decision on the issue's snapshot. Once set,
every later evaluation treats the issue as relevant, so a rerun cannot drop it again.
Existing rows were all decided by the agent alone, so both start empty.

NOTE: revision IDs must stay <= 32 characters — alembic_version.version_num is
VARCHAR(32), and a longer ID fails the version-table write *after* the DDL runs.

Revision ID: add_issue_included_by
Revises: add_item_kind
Create Date: 2026-12-02
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = 'add_issue_included_by'
down_revision = 'add_item_kind'
branch_labels = None
depends_on = None


def upgrade():
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("job_jira_issues")}
    if "included_by_id" not in columns:
        op.add_column('job_jira_issues', sa.Column(
            'included_by_id', UUID(as_uuid=True),
            sa.ForeignKey('users.id', ondelete='SET NULL', name='fk_job_jira_issues_included_by'), nullable=True))
    if "included_at" not in columns:
        op.add_column('job_jira_issues', sa.Column('included_at', sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_constraint('fk_job_jira_issues_included_by', 'job_jira_issues', type_='foreignkey')
    op.drop_column('job_jira_issues', 'included_at')
    op.drop_column('job_jira_issues', 'included_by_id')
