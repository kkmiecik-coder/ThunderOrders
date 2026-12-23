"""Strona exclusive „sprzedaż samych POB-ów” (bez albumu i bez incl)

Revision ID: e7b3c9d2a6f1
Revises: d5a2e8c1f4b7
Create Date: 2026-12-23
"""
from alembic import op
import sqlalchemy as sa


revision = 'e7b3c9d2a6f1'
down_revision = 'd5a2e8c1f4b7'
branch_labels = None
depends_on = None


def upgrade():
    # 0 dla wszystkich istniejących stron = zachowanie bez zmian (cały album / samo incl).
    op.add_column('offer_pages', sa.Column(
        'pob_only', sa.Boolean(), nullable=False, server_default=sa.text('0')))


def downgrade():
    op.drop_column('offer_pages', 'pob_only')
