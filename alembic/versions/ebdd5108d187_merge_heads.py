"""merge heads

Revision ID: ebdd5108d187
Revises: c4d5e6f7a8b9, e9f0a1b2c3d4
Create Date: 2027-01-02 12:54:22.579951

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "ebdd5108d187"
down_revision: str | Sequence[str] | None = ("c4d5e6f7a8b9", "e9f0a1b2c3d4")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
