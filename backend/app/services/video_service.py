"""Local video validation and ffprobe metadata extraction."""
from dataclasses import dataclass
from pathlib import Path
import json
import subprocess

@dataclass(frozen=True)
class VideoMetadata:
    duration_seconds: float | None
    width: int | None
    height: int | None
    frame_rate: float | None
    has_audio: bool

class MediaError(ValueError):
    pass

def _rate(value: str | None) -> float | None:
    if not value or value in {"0/0", "N/A"}: return None
    try:
        a,b=value.split("/"); return float(a)/float(b) if float(b) else None
    except (ValueError, ZeroDivisionError):
        try: return float(value)
        except ValueError: return None

def probe_video(path: Path, ffprobe: str = "ffprobe", timeout: int = 30) -> VideoMetadata:
    if not path.is_file(): raise MediaError("Uploaded video is missing")
    command=[ffprobe,"-v","error","-show_entries","format=duration:stream=codec_type,width,height,avg_frame_rate","-of","json",str(path)]
    try:
        result=subprocess.run(command,capture_output=True,text=True,check=True,timeout=timeout)
        payload=json.loads(result.stdout)
    except FileNotFoundError as exc: raise MediaError("ffprobe was not found. Install FFmpeg and configure PATH.") from exc
    except (subprocess.SubprocessError, json.JSONDecodeError) as exc: raise MediaError("Video is corrupt or could not be read by ffprobe") from exc
    streams=payload.get("streams",[]); video=next((x for x in streams if x.get("codec_type")=="video"),None)
    if not video: raise MediaError("File does not contain a readable video stream")
    try: duration=float(payload.get("format",{}).get("duration"))
    except (TypeError,ValueError): duration=None
    return VideoMetadata(duration,video.get("width"),video.get("height"),_rate(video.get("avg_frame_rate")),any(x.get("codec_type")=="audio" for x in streams))
