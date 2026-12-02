"""Gender for Allbirds rows: `inventory_items.gender` (MEN / WOMEN / empty). Changes no row.

A new, empty, nullable column. Check constraints: only 'MEN' or 'WOMEN' (or empty), and only on Allbirds (Part 1) rows;
Part 2 rows always stay empty. Values are filled later through recorded changes in the app (gender import from the
recount map, Manage edits, sheet uploads). All SQL is written out here (not imported from app code), so this migration
never changes once released.

Numbered 0004a (after 0004, like 0001a): it goes to production before the receiving migrations 0005-0008, which branch
from 0004 in parallel. A merge migration on the receiving branch joins the two lines later.

Revision ID: 0004a
Revises: 0004
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0004a'
down_revision: Union[str, None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("inventory_items", sa.Column("gender", sa.String(length=10), nullable=True))
    op.create_check_constraint("ck_inventory_items_gender_values", "inventory_items",
                               "gender IS NULL OR gender IN ('MEN', 'WOMEN')")
    op.create_check_constraint("ck_inventory_items_gender_part1_only", "inventory_items",
                               "gender IS NULL OR warehouse_part = 'PART_1'")


def downgrade() -> None:
    set_rows = op.get_bind().execute(sa.text("SELECT count(*) FROM inventory_items WHERE gender IS NOT NULL")).scalar()
    if set_rows:
        raise RuntimeError(f"Downgrade 0004a refused: {set_rows} rows have a gender. Nothing changed.")
    op.drop_constraint("ck_inventory_items_gender_part1_only", "inventory_items", type_="check")
    op.drop_constraint("ck_inventory_items_gender_values", "inventory_items", type_="check")
    op.drop_column("inventory_items", "gender")
