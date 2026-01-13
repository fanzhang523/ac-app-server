"""Stripe integration - User fields, Invoice tables, UserProductHistory, Product.date_deleted

Revision ID: a1b2c3d4e5f6
Revises: b973a94a4a13
Create Date: 2026-01-12 12:00:00.000000

Stripe Test Mode Price IDs:
- Pro Monthly (USD $20/month): price_1Soo56ADjKt4uvi6fchQztLz
- Pro Yearly Early Bird (USD $99/year): price_1Soo5VADjKt4uvi67LsKsWXr
- Pro Lifetime Early Bird (USD $299 one-time): price_1Soo7PADjKt4uvi6fBx5vIS9
"""
from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes


# revision identifiers, used by Alembic.
revision = 'a1b2c3d4e5f6'
down_revision = 'b973a94a4a13'
branch_labels = None
depends_on = None


def upgrade():
    # 1. Add User stripe fields
    op.add_column('user', sa.Column('product_id', sqlmodel.sql.sqltypes.GUID(), nullable=True))
    op.add_column('user', sa.Column('stripe_customer_id', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True))
    op.create_foreign_key('fk_user_product_id', 'user', 'product', ['product_id'], ['id'])
    op.create_index('ix_user_stripe_customer_id', 'user', ['stripe_customer_id'], unique=True)

    # 2. Create Invoice table
    op.create_table('invoice',
        sa.Column('stripe_invoice_id', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True),
        sa.Column('stripe_payment_intent_id', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True),
        sa.Column('status', sqlmodel.sql.sqltypes.AutoString(length=20), nullable=False, server_default='unpaid'),
        sa.Column('subtotal', sa.Float(), nullable=False),
        sa.Column('tax_amount', sa.Float(), nullable=False, server_default='0.0'),
        sa.Column('total_amount', sa.Float(), nullable=False),
        sa.Column('currency', sqlmodel.sql.sqltypes.AutoString(length=3), nullable=False, server_default='usd'),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('paid_at', sa.DateTime(), nullable=True),
        sa.Column('due_date', sa.DateTime(), nullable=True),
        sa.Column('notes', sqlmodel.sql.sqltypes.AutoString(length=1000), nullable=True),
        sa.Column('id', sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('stripe_invoice_id'),
        sa.UniqueConstraint('stripe_payment_intent_id')
    )
    op.create_index('ix_invoice_stripe_invoice_id', 'invoice', ['stripe_invoice_id'])
    op.create_index('ix_invoice_stripe_payment_intent_id', 'invoice', ['stripe_payment_intent_id'])
    op.create_index('ix_invoice_user_id', 'invoice', ['user_id'])

    # 3. Create InvoiceItem table
    op.create_table('invoice_item',
        sa.Column('product_id', sqlmodel.sql.sqltypes.GUID(), nullable=True),
        sa.Column('description', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
        sa.Column('quantity', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('unit_price', sa.Float(), nullable=False),
        sa.Column('total_price', sa.Float(), nullable=False),
        sa.Column('id', sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column('invoice_id', sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.ForeignKeyConstraint(['invoice_id'], ['invoice.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['product_id'], ['product.id']),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_invoice_item_invoice_id', 'invoice_item', ['invoice_id'])

    # 4. Create UserProductHistory table
    op.create_table('user_product_history',
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('from_product_id', sqlmodel.sql.sqltypes.GUID(), nullable=True),
        sa.Column('to_product_id', sqlmodel.sql.sqltypes.GUID(), nullable=True),
        sa.Column('change_type', sqlmodel.sql.sqltypes.AutoString(length=20), nullable=False),
        sa.Column('changed_at', sa.DateTime(), nullable=False),
        sa.Column('stripe_subscription_id', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True),
        sa.Column('invoice_id', sqlmodel.sql.sqltypes.GUID(), nullable=True),
        sa.Column('notes', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
        sa.Column('id', sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['user.id']),
        sa.ForeignKeyConstraint(['from_product_id'], ['product.id']),
        sa.ForeignKeyConstraint(['to_product_id'], ['product.id']),
        sa.ForeignKeyConstraint(['invoice_id'], ['invoice.id']),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_user_product_history_user_id', 'user_product_history', ['user_id'])
    op.create_index('ix_user_product_history_changed_at', 'user_product_history', ['changed_at'])

    # 5. Add Product.date_deleted for soft deletes
    op.add_column('product', sa.Column('date_deleted', sa.DateTime(), nullable=True))


def downgrade():
    # 5. Remove Product.date_deleted
    op.drop_column('product', 'date_deleted')

    # 4. Drop UserProductHistory
    op.drop_index('ix_user_product_history_changed_at', table_name='user_product_history')
    op.drop_index('ix_user_product_history_user_id', table_name='user_product_history')
    op.drop_table('user_product_history')

    # 3. Drop InvoiceItem
    op.drop_index('ix_invoice_item_invoice_id', table_name='invoice_item')
    op.drop_table('invoice_item')

    # 2. Drop Invoice
    op.drop_index('ix_invoice_user_id', table_name='invoice')
    op.drop_index('ix_invoice_stripe_payment_intent_id', table_name='invoice')
    op.drop_index('ix_invoice_stripe_invoice_id', table_name='invoice')
    op.drop_table('invoice')

    # 1. Remove User stripe fields
    op.drop_index('ix_user_stripe_customer_id', table_name='user')
    op.drop_constraint('fk_user_product_id', 'user', type_='foreignkey')
    op.drop_column('user', 'stripe_customer_id')
    op.drop_column('user', 'product_id')