"""Phase 2 media API and service tests."""
import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from httpx import ASGITransport, AsyncClient
from app.core.config import Settings
from app.main import create_app
from app.services import video_service, audio_service, frame_service

@pytest.fixture
def app(tmp_path):
    return create_app(Settings(database_url=f"sqlite:///{tmp_path/'db.sqlite'}",upload_dir=tmp_path/'uploads',audio_dir=tmp_path/'audio',frames_dir=tmp_path/'frames',max_upload_bytes=100))

def mp4_bytes(): return b"0000ftyp"+b"0"*16

def call(app, method, url, **kwargs):
    import asyncio
    async def run():
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app),base_url="http://test") as c:
                return await c.request(method,url,**kwargs)
    return asyncio.run(run())

def test_upload_success_and_guest_association(app):
    r=call(app,"POST","/api/uploads",files={"file":("grandma.mp4",mp4_bytes(),"video/mp4")})
    assert r.status_code==201, r.text
    body=r.json(); assert body["size_bytes"]==24 and body["guest_id"]
    assert "storage_path" not in body
    assert (app.state.settings.upload_dir / f"{body['id']}.mp4").is_file()
    second=call(app,"POST","/api/uploads",data={"guest_id":body["guest_id"]},files={"file":("second.mp4",mp4_bytes(),"video/mp4")})
    assert second.status_code==201 and second.json()["guest_id"]==body["guest_id"] and second.json()["id"]!=body["id"]

def test_upload_invalid_type_and_signature(app):
    assert call(app,"POST","/api/uploads",files={"file":("x.txt",b"abc","text/plain")}).status_code==415
    assert call(app,"POST","/api/uploads",files={"file":("x.mp4",b"not a video","video/mp4")}).status_code==415

def test_upload_rejects_too_large_file(app):
    assert call(app,"POST","/api/uploads",files={"file":("x.mp4",b"0000ftyp"+b"x"*200,"video/mp4")}).status_code==413

def test_metadata_extraction_with_ffprobe_mock(tmp_path):
    path=tmp_path/"x.mp4"; path.write_bytes(b"x")
    result=SimpleNamespace(stdout=json.dumps({"format":{"duration":"12.5"},"streams":[{"codec_type":"video","width":640,"height":480,"avg_frame_rate":"30/1"},{"codec_type":"audio"}]}))
    with patch.object(video_service.subprocess,"run",return_value=result):
        meta=video_service.probe_video(path)
    assert (meta.duration_seconds,meta.width,meta.height,meta.frame_rate,meta.has_audio)==(12.5,640,480,30.0,True)

def test_missing_or_corrupt_video(tmp_path):
    with pytest.raises(video_service.MediaError): video_service.probe_video(tmp_path/"missing.mp4")
    path=tmp_path/"bad.mp4"; path.write_bytes(b"corrupt")
    with patch.object(video_service.subprocess,"run",side_effect=subprocess.CalledProcessError(1,"ffprobe")):
        with pytest.raises(video_service.MediaError): video_service.probe_video(path)
    with pytest.raises(video_service.MediaError): audio_service.extract_audio(path,tmp_path/"audio","job")
    with pytest.raises(video_service.MediaError): frame_service.sample_frames(path,tmp_path/"frames")

def test_audio_extraction_and_silent_video(tmp_path):
    video=tmp_path/"v.mp4"; video.write_bytes(b"v")
    ok=SimpleNamespace(returncode=0,stderr="")
    def mocked(command,**kwargs):
        if "null" in command: return ok
        Path(command[-1]).write_bytes(b"wav"); return SimpleNamespace()
    with patch.object(audio_service.subprocess,"run",side_effect=mocked):
        assert audio_service.extract_audio(video,tmp_path/"audio","job") == tmp_path/"audio"/"job.wav"
    with patch.object(audio_service.subprocess,"run",return_value=SimpleNamespace(returncode=1,stderr="Stream map '0:a:0' matches no streams")):
        assert audio_service.extract_audio(video,tmp_path/"audio","silent") is None

def test_frame_sampling_with_fake_opencv(tmp_path,monkeypatch):
    video=tmp_path/"v.mp4"; video.write_bytes(b"v")
    class Capture:
        def isOpened(self): return True
        def get(self,key): return 2 if key==1 else 10
        def set(self,*args): pass
        def read(self): return True,b"frame"
        def release(self): pass
    fake=SimpleNamespace(VideoCapture=lambda _:Capture(),CAP_PROP_FPS=1,CAP_PROP_FRAME_COUNT=2,CAP_PROP_POS_MSEC=3,imwrite=lambda path,frame: Path(path).write_bytes(b"jpg")>0)
    monkeypatch.setitem(__import__('sys').modules,'cv2',fake)
    frames=frame_service.sample_frames(video,tmp_path/"frames",interval_seconds=2,max_frames=3)
    assert [x.timestamp_seconds for x in frames]==[0.0,2.0,4.0]

def test_job_creation_status_tracking_and_failure(app,monkeypatch,tmp_path):
    from app.workers import preprocessing
    monkeypatch.setattr(preprocessing,"probe_video",lambda *a: (_ for _ in ()).throw(video_service.MediaError("corrupt video")))
    uploaded=call(app,"POST","/api/uploads",files={"file":("x.mp4",mp4_bytes(),"video/mp4")}).json()
    created=call(app,"POST","/api/jobs",json={"upload_id":uploaded["id"]})
    assert created.status_code==202
    job=created.json()
    # executor has finished by shutdown at the end of request lifespan
    status=call(app,"GET",f"/api/jobs/{job['id']}")
    assert status.status_code==200 and status.json()["status"]=="failed"
    assert "corrupt video" in status.json()["error_message"]


def test_job_completes_local_preprocessing_only(app,monkeypatch):
    from app.workers import preprocessing
    from app.services.video_service import VideoMetadata
    monkeypatch.setattr(preprocessing,"probe_video",lambda *a: VideoMetadata(10.0,640,480,30.0,True))
    def fake_audio(video, directory, job_id, *args):
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{job_id}.wav"
        path.write_bytes(b"audio fixture")
        return path
    def fake_frames(video, directory, *args):
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "frame.jpg"
        path.write_bytes(b"frame fixture")
        return [frame_service.SampledFrame(0.0, str(path))]
    monkeypatch.setattr(preprocessing, "extract_audio", fake_audio)
    monkeypatch.setattr(preprocessing, "sample_frames", fake_frames)
    uploaded=call(app,"POST","/api/uploads",files={"file":("x.mp4",mp4_bytes(),"video/mp4")}).json()
    job=call(app,"POST","/api/jobs",json={"upload_id":uploaded["id"]}).json()
    result=call(app,"GET",f"/api/jobs/{job['id']}").json()
    assert result["status"]=="completed"
    assert result["result"]["preprocessing_only"] is True
    assert "No transcription" in result["result"]["notice"]
    assert result["result"]["frames"][0]["timestamp_seconds"]==0.0


def test_audio_uses_probe_metadata_without_second_probe(tmp_path, monkeypatch):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fixture")
    commands = []
    def run(command, **kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(audio_service.subprocess, "run", run)
    assert audio_service.extract_audio(video, tmp_path / "audio", "job", "ffmpeg", True) == tmp_path / "audio" / "job.wav"
    assert len(commands) == 1 and "pcm_s16le" in commands[0]
    assert audio_service.extract_audio(video, tmp_path / "silent", "job", "ffmpeg", False) is None
    assert len(commands) == 1
    assert not (tmp_path / "silent").exists()


def test_upload_reuses_multipart_stream(app, monkeypatch):
    from app.api.routes import uploads
    inspected = []
    original_inspect = uploads._inspect_upload
    original_storage = uploads.create_video_storage
    def inspect(source):
        inspected.append(source)
        return original_inspect(source)
    def storage(settings):
        delegate = original_storage(settings)
        class RecordingStorage:
            def save(self, source, *args, **kwargs):
                assert source is inspected[0]
                assert source.tell() == 0
                return delegate.save(source, *args, **kwargs)
        return RecordingStorage()
    monkeypatch.setattr(uploads, "_inspect_upload", inspect)
    monkeypatch.setattr(uploads, "create_video_storage", storage)
    response = call(app, "POST", "/api/uploads", files={"file": ("x.mp4", mp4_bytes(), "video/mp4")})
    assert response.status_code == 201
    assert response.json()["size_bytes"] == len(mp4_bytes())
