"""Mocked Bedrock and local frame tests for Phase 4."""
import asyncio
import json
from pathlib import Path
from unittest.mock import patch
import cv2
import numpy as np
import pytest
from httpx import ASGITransport, AsyncClient
from app.core.config import Settings
from app.main import create_app
from app.models.guest import Guest
from app.models.job import Job
from app.models.upload import Upload
from app.models.visual_analysis import VisualAnalysis
from app.services.visual_analysis_service import (
    BedrockConfigurationError,
    FramePreparationError,
    VisualAnalysisError,
    analyze_frame,
    parse_observation,
    prepare_frame_image,
    select_frames,
    validate_bedrock_settings,
)
from app.workers import visual_analysis as worker
from app.services import aws_clients

VALID={"action":"grating carrots","visible_ingredients":["carrot"],"visual_state":"freshly grated carrot is visible","texture_changes":[],"visual_evidence":["orange shreds on the board"],"confidence":0.86,"uncertainty":None}


def write_image(path: Path, color: tuple[int,int,int], size=(96,72)) -> Path:
    path.parent.mkdir(parents=True,exist_ok=True)
    image=np.zeros((size[1],size[0],3),dtype=np.uint8); image[:]=color
    assert cv2.imwrite(str(path),image)
    return path



def test_bedrock_runtime_client_uses_configured_region(monkeypatch):
    calls=[]
    class Session:
        def __init__(self,region_name): calls.append(("region",region_name))
        def client(self,name): calls.append(("client",name)); return "runtime-client"
    monkeypatch.setattr(aws_clients.boto3,"Session",Session)
    assert aws_clients.create_bedrock_runtime_client("ap-south-1")=="runtime-client"
    assert calls==[("region","ap-south-1"),("client","bedrock-runtime")]

def test_bedrock_settings_validate_without_initializing_aws(tmp_path):
    settings=Settings(database_url=f"sqlite:///{tmp_path/'db.sqlite'}",aws_region="ap-south-1")
    validate_bedrock_settings(settings)
    with pytest.raises(BedrockConfigurationError,match="AWS_REGION"):
        validate_bedrock_settings(Settings())


def test_frame_selection_deduplicates_limits_and_preserves_source_timestamps(tmp_path):
    red=write_image(tmp_path/"0.jpg",(0,0,255)); red_copy=write_image(tmp_path/"1.jpg",(0,0,255))
    green=write_image(tmp_path/"2.jpg",(0,255,0)); blue=write_image(tmp_path/"3.jpg",(255,0,0)); white=write_image(tmp_path/"4.jpg",(255,255,255))
    frames=[{"timestamp_seconds":float(i*5),"path":str(path)} for i,path in enumerate([red,red_copy,green,blue,white])]
    selected=select_frames(frames,max_frames=2,min_gap_seconds=0,duplicate_threshold=0.01)
    assert len(selected)==2
    assert [frame["timestamp_seconds"] for frame in selected]==[0.0,20.0]
    assert selected[0]["path"]==str(red)


def test_frame_selection_respects_minimum_timestamp_gap(tmp_path):
    paths=[write_image(tmp_path/f"{i}.jpg",(i*60,0,255-i*60)) for i in range(3)]
    frames=[{"timestamp_seconds":float(i),"path":str(path)} for i,path in enumerate(paths)]
    assert [x["timestamp_seconds"] for x in select_frames(frames,max_frames=10,min_gap_seconds=2,duplicate_threshold=0)]==[0.0,2.0]


def test_image_preparation_resizes_and_limits_jpeg_payload(tmp_path):
    source=write_image(tmp_path/"large.jpg",(45,120,210),size=(2400,1600))
    payload=prepare_frame_image(source,max_dimension=640,max_bytes=12000)
    decoded=cv2.imdecode(np.frombuffer(payload,dtype=np.uint8),cv2.IMREAD_COLOR)
    assert len(payload)<=12000 and max(decoded.shape[:2])<=640
    assert payload[:2]==bytes((0xff,0xd8))


def test_image_preparation_rejects_corrupt_and_oversized_source(tmp_path):
    corrupt=tmp_path/"broken.jpg"; corrupt.write_bytes(b"not an image")
    with pytest.raises(FramePreparationError): prepare_frame_image(corrupt)
    source=write_image(tmp_path/"frame.jpg",(1,2,3))
    with pytest.raises(FramePreparationError,match="safe source"):
        prepare_frame_image(source,max_source_bytes=1)
    jpeg=bytearray(source.read_bytes())
    sof=next(index for index in range(len(jpeg)-1) if jpeg[index]==0xff and jpeg[index+1] in {0xc0,0xc1,0xc2,0xc3})
    jpeg[sof+5:sof+7]=(30000).to_bytes(2,"big")
    jpeg[sof+7:sof+9]=(30000).to_bytes(2,"big")
    dangerous=tmp_path/"huge-dimensions.jpg"; dangerous.write_bytes(jpeg)
    with pytest.raises(FramePreparationError,match="pixel limit"):
        prepare_frame_image(dangerous)


def test_structured_visual_observation_schema_and_parsing():
    parsed=parse_observation("```json\n"+json.dumps(VALID)+"\n```")
    assert parsed.action=="grating carrots" and parsed.confidence==0.86
    with pytest.raises(VisualAnalysisError): parse_observation('{"action":"x"}')


class FakeBedrock:
    def __init__(self, response=None, error=None): self.response=response or {"output":{"message":{"content":[{"text":json.dumps(VALID)}]}}}; self.error=error; self.calls=[]
    def converse(self,**kwargs):
        self.calls.append(kwargs)
        if self.error: raise self.error
        return self.response


def test_bedrock_converse_receives_jpeg_bytes_and_configured_model():
    client=FakeBedrock(); image=b"\xff\xd8example"
    result=analyze_frame(client,model_id="apac.amazon.nova-lite-v1:0",image_bytes=image,timestamp_seconds=12.5)
    call=client.calls[0]
    assert call["modelId"]=="apac.amazon.nova-lite-v1:0"
    image_block=call["messages"][0]["content"][1]["image"]
    assert image_block["format"]=="jpeg" and image_block["source"]["bytes"]==image
    assert "12.500 seconds" in call["messages"][0]["content"][0]["text"]
    assert result.action=="grating carrots"


def make_app(tmp_path, *, with_analysis=False, model_error=None):
    frame_root=tmp_path/"frames"; image_path=write_image(frame_root/"job-frames"/"frame.jpg",(30,160,240))
    settings=Settings(database_url=f"sqlite:///{tmp_path/'phase4.sqlite'}",frames_dir=frame_root,aws_region="ap-south-1",aws_bedrock_model_id="apac.amazon.nova-lite-v1:0",aws_bedrock_max_frames=2,aws_bedrock_min_frame_gap_seconds=0)
    app=create_app(settings)
    async def seed():
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest=Guest(display_name="test"); db.add(guest); db.flush()
                upload=Upload(guest_id=guest.id,filename="cooking.mp4",content_type="video/mp4",size_bytes=5,storage_path=str(tmp_path/"video.mp4")); db.add(upload); db.flush()
                job=Job(upload_id=upload.id,status="completed",result={"frames":[{"timestamp_seconds":7.25,"path":str(image_path)}]}); db.add(job); db.flush()
                analysis=VisualAnalysis(job_id=job.id,status="queued",model_id=settings.aws_bedrock_model_id) if with_analysis else None
                if analysis: db.add(analysis)
                db.commit(); return job.id,analysis.id if analysis else None,guest.public_id
    job_id,analysis_id,guest_id=asyncio.run(seed())
    app.state.test_guest_id=guest_id
    return app,settings,job_id,analysis_id


def test_background_worker_persists_observation_and_original_timestamp(tmp_path,monkeypatch):
    app,settings,job_id,analysis_id=make_app(tmp_path,with_analysis=True)
    client=FakeBedrock()
    monkeypatch.setattr(worker,"create_bedrock_runtime_client",lambda region:client)
    worker.run_visual_analysis(analysis_id,app.state.session_factory,settings)
    with app.state.session_factory() as db:
        result=db.get(VisualAnalysis,analysis_id)
        assert result.status=="completed" and result.model_id==settings.aws_bedrock_model_id
        assert result.observations[0]["timestamp_seconds"]==7.25
        assert result.observations[0]["frame_path"].endswith("frame.jpg")
        assert result.observations[0]["observation"]["action"]=="grating carrots"
    assert len(client.calls)==1
    app.state.engine.dispose()


def test_background_worker_persists_bedrock_failure_for_retry(tmp_path,monkeypatch):
    app,settings,job_id,analysis_id=make_app(tmp_path,with_analysis=True)
    monkeypatch.setattr(worker,"create_bedrock_runtime_client",lambda region:FakeBedrock(error=BedrockConfigurationError("model access denied")))
    worker.run_visual_analysis(analysis_id,app.state.session_factory,settings)
    with app.state.session_factory() as db:
        result=db.get(VisualAnalysis,analysis_id)
        assert result.status=="failed" and "model access denied" in result.error_details
    app.state.engine.dispose()


def test_visual_analysis_api_prevents_duplicates_and_supports_failed_retry(tmp_path,monkeypatch):
    app,settings,job_id,_=make_app(tmp_path)
    calls=[]
    class FirstFailsThenWorks(FakeBedrock):
        def converse(self,**kwargs):
            calls.append(kwargs)
            if len(calls)==1: raise BedrockConfigurationError("temporary model access error")
            return super().converse(**kwargs)
    client=FirstFailsThenWorks(); monkeypatch.setattr(worker,"create_bedrock_runtime_client",lambda region:client)
    async def send(method,path,body=None):
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app),base_url="http://test") as http:
                return await http.request(method,path,json=body)
    first=asyncio.run(send("POST",f"/api/jobs/{job_id}/visual-analysis?guest_id={app.state.test_guest_id}",{}))
    second=asyncio.run(send("POST",f"/api/jobs/{job_id}/visual-analysis?guest_id={app.state.test_guest_id}",{}))
    assert first.status_code==202 and first.json()["id"]==second.json()["id"]
    async def inspect_result():
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app),base_url="http://test") as http:
                return await http.get(f"/api/jobs/{job_id}/visual-analysis",params={"guest_id":app.state.test_guest_id})
    failed=asyncio.run(inspect_result())
    assert failed.json()["status"]=="failed" and len(calls)==1
    retry=asyncio.run(send("POST",f"/api/jobs/{job_id}/visual-analysis?guest_id={app.state.test_guest_id}",{"retry":True}))
    completed=asyncio.run(inspect_result())
    assert retry.status_code==202 and completed.json()["status"]=="completed" and len(calls)==2
    app.state.engine.dispose()


def test_missing_bedrock_config_does_not_affect_existing_job_api(tmp_path):
    settings=Settings(database_url=f"sqlite:///{tmp_path/'no-bedrock.sqlite'}")
    app=create_app(settings)
    async def exercise():
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest=Guest(display_name="test"); db.add(guest); db.flush()
                upload=Upload(guest_id=guest.id,filename="cooking.mp4",content_type="video/mp4",size_bytes=3,storage_path=str(tmp_path/"video.mp4")); db.add(upload); db.flush()
                job=Job(upload_id=upload.id,status="completed",result={"frames":[{"timestamp_seconds":0,"path":"unused"}]}); db.add(job); db.commit(); job_id=job.id; guest_id=guest.public_id
            async with AsyncClient(transport=ASGITransport(app=app),base_url="http://test") as http:
                response=await http.post(f"/api/jobs/{job_id}/visual-analysis",params={"guest_id":guest_id},json={})
                existing=await http.get(f"/api/jobs/{job_id}")
                return response,existing
    response,existing=asyncio.run(exercise())
    assert response.status_code==503 and "AWS_REGION" in response.json()["detail"]
    assert existing.status_code==200
    app.state.engine.dispose()
