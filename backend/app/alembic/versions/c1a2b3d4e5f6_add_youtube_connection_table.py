"""add youtube_connection table and has_password to user

Revision ID: c1a2b3d4e5f6
Revises: b973a94a4a13
Create Date: 2026-01-11 09:00:00.000000

"""
from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes

# revision identifiers, used by Alembic.
revision = 'c1a2b3d4e5f6'
down_revision = 'b973a94a4a13'
branch_labels = None
depends_on = None


def upgrade():
    # Create youtube_connection table
    op.create_table(
        'youtube_connection',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('channel_id', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
        sa.Column('channel_name', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True),
        sa.Column('channel_avatar', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
        sa.Column('access_token', sqlmodel.sql.sqltypes.AutoString(length=2048), nullable=False),
        sa.Column('refresh_token', sqlmodel.sql.sqltypes.AutoString(length=2048), nullable=False),
        sa.Column('token_expires_at', sa.DateTime(), nullable=False),
        sa.Column('scopes', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=False, server_default='youtube.readonly'),
        sa.Column('created_at', sa.DateTime(), nullable=False, server_default=sa.text('now()')),
        sa.Column('updated_at', sa.DateTime(), nullable=False, server_default=sa.text('now()')),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    
    # Create indexes
    op.create_index('ix_youtube_connection_user_id', 'youtube_connection', ['user_id'], unique=True)
    op.create_index('ix_youtube_connection_channel_id', 'youtube_connection', ['channel_id'], unique=False)
    
    # Add has_password column to user table
    op.add_column('user', sa.Column('has_password', sa.Boolean(), nullable=False, server_default='true'))
    
    # Update existing OAuth users to have has_password=False
    # Users with oauth_provider set and no real password should have has_password=False
    op.execute("""
        UPDATE "user" 
        SET has_password = false 
        WHERE oauth_provider IS NOT NULL
    """)


def downgrade():
    # Remove has_password column from user table
    op.drop_column('user', 'has_password')
    
    # Drop indexes
    op.drop_index('ix_youtube_connection_channel_id', table_name='youtube_connection')
    op.drop_index('ix_youtube_connection_user_id', table_name='youtube_connection')
    
    # Drop youtube_connection table
    op.drop_table('youtube_connection')
