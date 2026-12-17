"""Bounded OpenCV frame sampling with source timestamps."""
from dataclasses import dataclass
from pathlib import Path
from app.services.video_service import MediaError

@dataclass(frozen=True)
class SampledFrame:
    timestamp_seconds: float
    path: str

def sample_frames(video: Path, output_dir: Path, interval_seconds: float = 5.0, max_frames: int = 120) -> list[SampledFrame]:
    if not video.is_file(): raise MediaError("Uploaded video is missing")
    if interval_seconds <= 0 or max_frames < 1: raise ValueError("Frame sampling limits must be positive")
    try: import cv2
    except ImportError as exc: raise MediaError("OpenCV is not installed") from exc
    capture=cv2.VideoCapture(str(video))
    if not capture.isOpened(): capture.release(); raise MediaError("Video could not be opened for frame sampling")
    output_dir.mkdir(parents=True,exist_ok=True); frames=[]
    try:
        fps=capture.get(cv2.CAP_PROP_FPS) or 0
        count=capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        duration=count/fps if fps > 0 else 0
        times=[]; t=0.0
        while len(times)<max_frames and (duration <= 0 or t < duration):
            times.append(t); t+=interval_seconds
        for index,timestamp in enumerate(times):
            capture.set(cv2.CAP_PROP_POS_MSEC,timestamp*1000)
            ok,frame=capture.read()
            if not ok: break
            target=output_dir/f"frame_{index:04d}_{timestamp:.3f}s.jpg"
            if not cv2.imwrite(str(target),frame): raise MediaError("Could not save sampled video frame")
            frames.append(SampledFrame(timestamp,str(target)))
    finally: capture.release()
    return frames
