"""change project id to str

Revision ID: 4c617807dd95
Revises: f9f346659cb2
Create Date: 2025-01-07 14:57:44.206306

"""
from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes


# revision identifiers, used by Alembic.
revision = '4c617807dd95'
down_revision = 'f9f346659cb2'
branch_labels = None
depends_on = None

def upgrade():
    # Drop the existing foreign key constraint
    op.drop_constraint("export_project_id_fkey", "export", type_="foreignkey")
    op.drop_constraint("projectvideoassociation_project_id_fkey", "projectvideoassociation", type_="foreignkey")

    # Alter column types
    op.alter_column('project', 'id',
               existing_type=sa.INTEGER(),
               type_=sqlmodel.sql.sqltypes.AutoString(),
               existing_nullable=False,
               existing_server_default=None)  # Remove any default if not compatible
    op.alter_column('export', 'project_id',
               existing_type=sa.INTEGER(),
               type_=sqlmodel.sql.sqltypes.AutoString(),
               existing_nullable=True)
    op.alter_column('projectvideoassociation', 'project_id',
               existing_type=sa.INTEGER(),
               type_=sqlmodel.sql.sqltypes.AutoString(),
               existing_nullable=False)

    # Recreate the foreign key constraints
    op.create_foreign_key(
        "export_project_id_fkey", "export", "project", ["project_id"], ["id"]
    )
    op.create_foreign_key(
        "projectvideoassociation_project_id_fkey", "projectvideoassociation", "project", ["project_id"], ["id"]
    )


def downgrade():
    # Drop the existing foreign key constraints
    op.drop_constraint("export_project_id_fkey", "export", type_="foreignkey")
    op.drop_constraint("projectvideoassociation_project_id_fkey", "projectvideoassociation", type_="foreignkey")

    # Revert column types
    op.alter_column('projectvideoassociation', 'project_id',
               existing_type=sqlmodel.sql.sqltypes.AutoString(),
               type_=sa.INTEGER(),
               existing_nullable=False)
    op.alter_column('export', 'project_id',
               existing_type=sqlmodel.sql.sqltypes.AutoString(),
               type_=sa.INTEGER(),
               existing_nullable=True)
    op.alter_column('project', 'id',
               existing_type=sqlmodel.sql.sqltypes.AutoString(),
               type_=sa.INTEGER(),
               existing_nullable=False,
               existing_server_default=sa.text("nextval('project_id_seq'::regclass)"))

    # Recreate the foreign key constraints
    op.create_foreign_key(
        "export_project_id_fkey", "export", "project", ["project_id"], ["id"]
    )
    op.create_foreign_key(
        "projectvideoassociation_project_id_fkey", "projectvideoassociation", "project", ["project_id"], ["id"]
    )
