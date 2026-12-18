"""Mocked AWS coverage for Phase 3 batch transcription."""
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from httpx import ASGITransport, AsyncClient
from app.core.config import Settings
from app.database.base import Base
from app.main import create_app
from app.models.guest import Guest
from app.models.job import Job
from app.models.transcript import Transcript
from app.models.upload import Upload
from app.services.aws_storage_service import StorageServiceError, upload_audio
from app.services.transcribe_service import (TranscriptionConfigurationError, build_language_parameters, parse_transcript)
from app.workers import transcription as worker


def test_s3_audio_upload_uses_wav_content_type(tmp_path):
    audio=tmp_path/"audio.wav"; audio.write_bytes(b"wav")
    client=SimpleNamespace(upload_file=lambda *args,**kwargs: calls.append((args,kwargs)))
    calls=[]
    assert upload_audio(client,audio,"bucket","audio/job/sample.wav")=="s3://bucket/audio/job/sample.wav"
    assert calls[0][1]["ExtraArgs"]=={"ContentType":"audio/wav"}
    with pytest.raises(StorageServiceError): upload_audio(client,tmp_path/"missing.wav","bucket","x")


def test_language_configuration_validation():
    assert build_language_parameters("explicit",("en-IN","hi-IN"),"te-IN")=={"LanguageCode":"te-IN"}
    assert build_language_parameters("identify",("hi-IN","te-IN"),None)=={"IdentifyLanguage":True,"LanguageOptions":["hi-IN","te-IN"]}
    assert build_language_parameters("identify_multiple",("en-IN","hi-IN","te-IN"),None)["IdentifyMultipleLanguages"] is True
    with pytest.raises(TranscriptionConfigurationError): build_language_parameters("unknown",(),None)
    with pytest.raises(TranscriptionConfigurationError): build_language_parameters("explicit",(),"xx-XX")
    with pytest.raises(TranscriptionConfigurationError): build_language_parameters("identify_multiple",("te-IN",),None)


def test_transcript_parsing_preserves_text_timestamps_confidence_and_languages():
    parsed=parse_transcript({"results":{"transcripts":[{"transcript":"Thoda sa ghee."}],"language_codes":[{"language_code":"hi-IN","duration_in_seconds":2.3}],"items":[{"type":"pronunciation","start_time":"0.1","end_time":"0.4","alternatives":[{"content":"Thoda","confidence":"0.97"}]},{"type":"pronunciation","start_time":"0.5","end_time":"0.8","alternatives":[{"content":"sa","confidence":"0.91"}]},{"type":"pronunciation","start_time":"0.9","end_time":"1.2","alternatives":[{"content":"ghee","confidence":"0.88"}]},{"type":"punctuation","alternatives":[{"content":"."}]}]}})
    assert parsed["text"]=="Thoda sa ghee."
    assert parsed["segments"][-1]=={"text":"ghee.","start_seconds":0.9,"end_seconds":1.2,"confidence":0.88,"language_code":None}
    assert parsed["detected_languages"][0]["language_code"]=="hi-IN"


def make_app(tmp_path, aws=True, seed_transcript=True):
    settings=Settings(database_url=f"sqlite:///{tmp_path/'phase3.db'}",audio_dir=tmp_path/"audio",aws_region="ap-south-1" if aws else None,aws_s3_bucket="test-bucket" if aws else None,transcribe_poll_interval_seconds=0.001,transcribe_timeout_seconds=10)
    app=create_app(settings)
    audio=settings.audio_dir/"source.wav"; audio.parent.mkdir(parents=True); audio.write_bytes(b"wav")
    import asyncio
    async def seed():
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest=Guest(display_name="Test"); db.add(guest); db.flush()
                upload=Upload(guest_id=guest.id,filename="family.mp4",content_type="video/mp4",size_bytes=10,storage_path=str(tmp_path/"video.mp4")); db.add(upload); db.flush()
                job=Job(upload_id=upload.id,status="completed",result={"audio_path":str(audio)}); db.add(job); db.flush()
                guest_id=guest.public_id
                item=Transcript(job_id=job.id,status="queued") if seed_transcript else None
                if item is not None: db.add(item)
                db.commit()
                return job.id,item.id if item is not None else None,guest_id
    job_id,transcript_id,guest_id=asyncio.run(seed())
    app.state.test_guest_id=guest_id
    ids=(job_id,transcript_id)
    return app,settings,ids

class FakeS3:
    def __init__(self, payload=None, error=None): self.payload=payload; self.error=error; self.uploads=[]
    def upload_file(self,*args,**kwargs):
        if self.error: raise self.error
        self.uploads.append((args,kwargs))
    def get_object(self,**kwargs): return {"Body":io.BytesIO(json.dumps(self.payload).encode())}

class FakeTranscribe:
    def __init__(self, status="COMPLETED", failure=None): self.start_args=None; self.status=status; self.failure=failure
    def start_transcription_job(self,**kwargs): self.start_args=kwargs; return {}
    def get_transcription_job(self,**kwargs):
        return {"TranscriptionJob":{"TranscriptionJobStatus":self.status,"FailureReason":self.failure,"LanguageCode":"hi-IN","IdentifiedLanguageScore":0.96}}


def test_background_job_uploads_submits_polls_and_persists_transcript(tmp_path):
    app,settings,(job_id,transcript_id)=make_app(tmp_path)
    try:
        s3=FakeS3({"results":{"transcripts":[{"transcript":"Ab doodh daalenge."}],"items":[{"type":"pronunciation","start_time":"1.25","end_time":"1.9","alternatives":[{"content":"Ab","confidence":"0.9"}]}]}})
        transcribe=FakeTranscribe()
        with patch.object(worker,"create_clients",return_value=(s3,transcribe)):
            worker.run_transcription(transcript_id,app.state.session_factory,settings)
        with app.state.session_factory() as db:
            result=db.get(Transcript,transcript_id)
            assert result.status=="completed"
            assert result.aws_job_id and result.text=="Ab doodh daalenge."
            assert result.segments[0]["start_seconds"]==1.25
            assert result.detected_languages[0]["language_code"]=="hi-IN"
        assert transcribe.start_args["Media"]["MediaFileUri"].startswith("s3://test-bucket/audio/")
        assert transcribe.start_args["IdentifyMultipleLanguages"] is True
        assert s3.uploads
    finally:
        app.state.engine.dispose()


def test_worker_persists_failed_s3_upload(tmp_path):
    app,settings,(job_id,transcript_id)=make_app(tmp_path)
    try:
        with patch.object(worker,"create_clients",return_value=(FakeS3(error=RuntimeError("AccessDenied")),FakeTranscribe())):
            worker.run_transcription(transcript_id,app.state.session_factory,settings)
        with app.state.session_factory() as db:
            result=db.get(Transcript,transcript_id)
            assert result.status=="failed" and "AccessDenied" in result.error_details
    finally:
        app.state.engine.dispose()


def test_api_prevents_duplicate_transcription_submission_and_can_retry_failure(tmp_path,monkeypatch):
    app,settings,(job_id,transcript_id)=make_app(tmp_path,seed_transcript=False)
    try:
        starts=[]
        s3=FakeS3({"results":{"transcripts":[{"transcript":"Namaskaram."}],"items":[]}})
        transcribe=FakeTranscribe()
        original=transcribe.start_transcription_job
        def track(**kwargs): starts.append(kwargs); return original(**kwargs)
        transcribe.start_transcription_job=track
        monkeypatch.setattr(worker,"create_clients",lambda region:(s3,transcribe))
        async def request(method,path,json_body=None):
            async with app.router.lifespan_context(app):
                async with AsyncClient(transport=ASGITransport(app=app),base_url="http://test") as client:
                    return await client.request(method,path,json=json_body)
        import asyncio
        first=asyncio.run(request("POST",f"/api/jobs/{job_id}/transcription?guest_id={app.state.test_guest_id}",{}))
        second=asyncio.run(request("POST",f"/api/jobs/{job_id}/transcription?guest_id={app.state.test_guest_id}",{}))
        assert first.status_code==202 and second.status_code==202
        assert first.json()["id"]==second.json()["id"] and len(starts)==1
        assert asyncio.run(request("GET",f"/api/jobs/{job_id}/transcription?guest_id={app.state.test_guest_id}")).json()["status"]=="completed"
    finally:
        app.state.engine.dispose()


def test_transcription_requires_aws_config_but_phase2_stays_available(tmp_path):
    app,settings,(job_id,transcript_id)=make_app(tmp_path,aws=False)
    try:
        async def request():
            async with app.router.lifespan_context(app):
                async with AsyncClient(transport=ASGITransport(app=app),base_url="http://test") as client:
                    return await client.post(f"/api/jobs/{job_id}/transcription",params={"guest_id":app.state.test_guest_id},json={})
        import asyncio
        response=asyncio.run(request())
        assert response.status_code==503 and "AWS_REGION" in response.json()["detail"]
    finally:
        app.state.engine.dispose()


def test_failed_transcription_can_be_explicitly_retried(tmp_path,monkeypatch):
    app,settings,(job_id,_)=make_app(tmp_path,seed_transcript=False)
    try:
        s3=FakeS3({"results":{"transcripts":[{"transcript":"Amma."}],"items":[]}})
        class SequenceTranscribe(FakeTranscribe):
            def __init__(self): super().__init__(); self.starts=[]; self.polls=0
            def start_transcription_job(self,**kwargs): self.starts.append(kwargs["TranscriptionJobName"]); return {}
            def get_transcription_job(self,**kwargs):
                self.polls+=1
                state="FAILED" if self.polls==1 else "COMPLETED"
                return {"TranscriptionJob":{"TranscriptionJobStatus":state,"FailureReason":"temporary service issue" if state=="FAILED" else None}}
        transcribe=SequenceTranscribe()
        monkeypatch.setattr(worker,"create_clients",lambda region:(s3,transcribe))
        async def request(body):
            async with app.router.lifespan_context(app):
                async with AsyncClient(transport=ASGITransport(app=app),base_url="http://test") as client:
                    return await client.post(f"/api/jobs/{job_id}/transcription",params={"guest_id":app.state.test_guest_id},json=body)
        import asyncio
        first=asyncio.run(request({}))
        async def fetch_status():
            async with app.router.lifespan_context(app):
                async with AsyncClient(transport=ASGITransport(app=app),base_url="http://test") as client:
                    return await client.get(f"/api/jobs/{job_id}/transcription",params={"guest_id":app.state.test_guest_id})
        assert asyncio.run(fetch_status()).json()["status"]=="failed"
        second=asyncio.run(request({"retry":True}))
        assert second.status_code==202
        assert asyncio.run(fetch_status()).json()["status"]=="completed"
        assert len(transcribe.starts)==2 and transcribe.starts[0]!=transcribe.starts[1]
    finally:
        app.state.engine.dispose()

