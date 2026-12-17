"""Anonymous guest record for associating local demo uploads and recipes."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class Guest(Base):
    __tablename__ = "guests"

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str | None] = mapped_column(String(36), unique=True, index=True, default=lambda: str(uuid4()), nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    uploads: Mapped[list["Upload"]] = relationship(back_populates="guest")
    recipes: Mapped[list["Recipe"]] = relationship(back_populates="guest")

    @property
    def guest_id(self) -> str | None:
        return self.public_id
