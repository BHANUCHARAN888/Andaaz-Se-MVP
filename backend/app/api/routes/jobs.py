"""Asynchronous local preprocessing job endpoints."""
from uuid import uuid4
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session
from app.database.session import get_session
from app.models.job import Job, JobStatus
from app.models.upload import Upload
from app.schemas.job import JobCreate, JobRead
from app.workers.preprocessing import run_preprocessing

router=APIRouter()

@router.post("/jobs",response_model=JobRead,status_code=status.HTTP_202_ACCEPTED,tags=["jobs"])
def create_job(payload: JobCreate,request: Request,db: Session=Depends(get_session)) -> Job:
    upload=db.get(Upload,payload.upload_id)
    if upload is None: raise HTTPException(404,"Upload was not found")
    job=Job(id=str(uuid4()),upload_id=upload.id,status=JobStatus.QUEUED.value)
    db.add(job); db.commit(); db.refresh(job)
    request.app.state.executor.submit(run_preprocessing,job.id,request.app.state.session_factory,request.app.state.settings)
    return job

@router.get("/jobs/{job_id}",response_model=JobRead,tags=["jobs"])
def get_job(job_id: str,db: Session=Depends(get_session)) -> Job:
    job=db.get(Job,job_id)
    if job is None: raise HTTPException(404,"Job was not found")
    return job
