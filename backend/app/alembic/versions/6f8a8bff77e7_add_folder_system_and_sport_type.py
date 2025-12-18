"""add_folder_system_and_sport_type

Revision ID: 6f8a8bff77e7
Revises: d3900a931ea7
Create Date: 2025-11-18 07:11:01.464437

"""
from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes


# revision identifiers, used by Alembic.
revision = '6f8a8bff77e7'
down_revision = 'd3900a931ea7'
branch_labels = None
depends_on = None


def upgrade():
    # Define enum types (they will be created automatically when used in tables)
    sporttype_enum = sa.Enum('SOURCE', 'BASKETBALL', 'SOCCER', 'VOLLEYBALL', 'TENNIS', 'LACROSSE', 'OTHERS', name='sporttype')
    foldertype_enum = sa.Enum('ROOT', 'CUSTOM', 'SYSTEM', name='foldertype')
    foldercategory_enum = sa.Enum('SOURCE', 'CLIP', name='foldercategory')
    videotype_new_enum = sa.Enum('SOURCE', 'CLIP', name='videotype')
    
    # Create sporttype enum explicitly (needed before adding column)
    sporttype_enum.create(op.get_bind(), checkfirst=True)
    
    # Create folder table (this will automatically create foldertype and foldercategory enums)
    op.create_table('folder',
    sa.Column('name', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
    sa.Column('description', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
    sa.Column('type', foldertype_enum, nullable=False),
    sa.Column('category', foldercategory_enum, nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('parent_id', sa.Integer(), nullable=True),
    sa.ForeignKeyConstraint(['parent_id'], ['folder.id'], ),
    sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('user_id', 'parent_id', 'name', name='uq_folder_user_parent_name')
    )
    op.create_index('ix_folder_parent_id', 'folder', ['parent_id', 'id'], unique=False)
    op.create_index('ix_folder_user_parent', 'folder', ['user_id', 'parent_id'], unique=False)
    
    # Add sport_type column to video table
    op.add_column('video', sa.Column('sport_type', sporttype_enum, nullable=True))
    
    # Migrate existing video_type data to sport_type
    # Convert existing video_type values (stored as uppercase strings) to sport_type enum
    op.execute("""
        UPDATE video 
        SET sport_type = CASE 
            WHEN video_type = 'SOURCE' THEN 'SOURCE'::sporttype
            WHEN video_type = 'BASKETBALL' THEN 'BASKETBALL'::sporttype
            WHEN video_type = 'SOCCER' THEN 'SOCCER'::sporttype
            WHEN video_type = 'VOLLEYBALL' THEN 'VOLLEYBALL'::sporttype
            WHEN video_type = 'TENNIS' THEN 'TENNIS'::sporttype
            WHEN video_type = 'LACROSSE' THEN 'LACROSSE'::sporttype
            WHEN video_type = 'OTHERS' THEN 'OTHERS'::sporttype
            ELSE 'SOURCE'::sporttype
        END
    """)
    
    # Add folder_id and parent_video_id columns
    op.add_column('video', sa.Column('folder_id', sa.Integer(), nullable=True))
    op.add_column('video', sa.Column('parent_video_id', sa.Integer(), nullable=True))
    
    # Change video_type to new enum (SOURCE, CLIP)
    # Step 1: Convert column to varchar temporarily
    op.execute("ALTER TABLE video ALTER COLUMN video_type TYPE varchar USING video_type::text")
    
    # Step 2: Update all values to CLIP (existing videos are clips in the current database)
    op.execute("UPDATE video SET video_type = 'CLIP'")
    
    # Step 3: Drop the old videotype enum and create new one
    op.execute("DROP TYPE IF EXISTS videotype")
    videotype_new_enum.create(op.get_bind())
    
    # Step 4: Convert column back to enum with new videotype
    op.execute("ALTER TABLE video ALTER COLUMN video_type TYPE videotype USING video_type::videotype")
    op.alter_column('video', 'video_type', nullable=False)
    
    # Create indexes on new video columns
    op.create_index(op.f('ix_video_parent_video_id'), 'video', ['parent_video_id'], unique=False)
    op.create_index('ix_video_folder_id_id', 'video', ['folder_id', 'id'], unique=False)
    
    # Add foreign key constraints
    op.create_foreign_key('fk_video_folder_id', 'video', 'folder', ['folder_id'], ['id'])
    op.create_foreign_key('fk_video_parent_video_id', 'video', 'video', ['parent_video_id'], ['id'])


def downgrade():
    # Drop foreign key constraints
    op.drop_constraint('fk_video_parent_video_id', 'video', type_='foreignkey')
    op.drop_constraint('fk_video_folder_id', 'video', type_='foreignkey')
    
    # Drop indexes
    op.drop_index(op.f('ix_video_parent_video_id'), table_name='video')
    op.drop_index('ix_video_folder_id_id', table_name='video')
    
    # Restore old video_type enum with all sport types
    old_videotype_enum = sa.Enum('SOURCE', 'BASKETBALL', 'SOCCER', 'VOLLEYBALL', 'TENNIS', 'LACROSSE', 'OTHERS', name='videotype')
    
    # Step 1: Convert video_type to varchar temporarily
    op.execute("ALTER TABLE video ALTER COLUMN video_type TYPE varchar")
    
    # Step 2: Drop current videotype enum and create old one
    op.execute("DROP TYPE IF EXISTS videotype")
    old_videotype_enum.create(op.get_bind())
    
    # Step 3: Restore sport_type data back to video_type and convert to enum
    op.execute("""
        ALTER TABLE video 
        ALTER COLUMN video_type TYPE videotype 
        USING COALESCE(sport_type::text, 'SOURCE')::videotype
    """)
    
    # Drop new columns
    op.drop_column('video', 'parent_video_id')
    op.drop_column('video', 'folder_id')
    op.drop_column('video', 'sport_type')
    
    # Drop folder table
    op.drop_index('ix_folder_user_parent', table_name='folder')
    op.drop_index('ix_folder_parent_id', table_name='folder')
    op.drop_table('folder')
    
    # Drop new enum types
    op.execute("DROP TYPE IF EXISTS sporttype")
    op.execute("DROP TYPE IF EXISTS foldertype")
    op.execute("DROP TYPE IF EXISTS foldercategory")
