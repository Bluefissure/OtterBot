"""Establish the Alembic revision history before any application tables exist."""

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Only Alembic's version record changes at the baseline."""


def downgrade() -> None:
    """There are no application objects to remove."""
