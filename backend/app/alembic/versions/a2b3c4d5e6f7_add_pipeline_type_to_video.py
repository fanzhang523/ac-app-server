"""Add pipeline_type column to video table

Revision ID: a2b3c4d5e6f7
Revises: f0a0ab6883ad
Create Date: 2026-03-31 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a2b3c4d5e6f7'
down_revision = 'f0a0ab6883ad'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'video',
        sa.Column(
            'pipeline_type',
            sa.VARCHAR(length=20),
            nullable=False,
            server_default='standard',
        ),
    )


def downgrade():
    op.drop_column('video', 'pipeline_type')
