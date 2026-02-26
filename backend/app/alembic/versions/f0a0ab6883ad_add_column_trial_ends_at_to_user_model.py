"""Add column trial_ends_at to User model

Revision ID: f0a0ab6883ad
Revises: a1b2c3d4e5f6
Create Date: 2026-02-25 10:21:25.693586

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f0a0ab6883ad'
down_revision = 'a1b2c3d4e5f6'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('user', sa.Column('trial_ends_at', sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column('user', 'trial_ends_at')
