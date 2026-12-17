"""Recipe generated from a cooking video."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, JSON, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class Recipe(Base):
    __tablename__ = "recipes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    job_id: Mapped[str | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), unique=True, nullable=True
    )
    guest_id: Mapped[int | None] = mapped_column(ForeignKey("guests.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    cook_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    ingredients: Mapped[list[dict]] = mapped_column(JSON, default=list, nullable=False)
    language: Mapped[str] = mapped_column(String(40), default="English", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    job: Mapped["Job | None"] = relationship(back_populates="recipe")
    guest: Mapped["Guest | None"] = relationship(back_populates="recipes")
    steps: Mapped[list["RecipeStep"]] = relationship(
        back_populates="recipe", cascade="all, delete-orphan", order_by="RecipeStep.position"
    )

    @property
    def guest_public_id(self) -> str | None:
        return self.guest.public_id if self.guest else None
