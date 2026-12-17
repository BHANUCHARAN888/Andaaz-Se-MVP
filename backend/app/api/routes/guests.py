"""Guest-first identity endpoints; the guest ID is an association key, not authentication."""
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from app.database.session import get_session
from app.models.guest import Guest
from app.schemas.guest import GuestCreate, GuestRead

router = APIRouter()

@router.post("/guests", response_model=GuestRead, status_code=status.HTTP_201_CREATED, tags=["guests"])
def create_guest(payload: GuestCreate, db: Session = Depends(get_session)) -> Guest:
    guest = Guest(display_name=payload.display_name.strip() if payload.display_name and payload.display_name.strip() else None)
    db.add(guest)
    db.commit()
    db.refresh(guest)
    return guest

@router.get("/guests/{guest_id}", response_model=GuestRead, tags=["guests"])
def get_guest(guest_id: UUID, db: Session = Depends(get_session)) -> Guest:
    guest = db.query(Guest).filter(Guest.public_id == str(guest_id)).one_or_none()
    if guest is None:
        raise HTTPException(404, "Guest was not found")
    return guest
