"""Extract mono 16 kHz PCM WAV audio for future transcription."""
from pathlib import Path
import subprocess
from app.services.video_service import MediaError

def extract_audio(video: Path, output_dir: Path, job_id: str, ffmpeg: str = "ffmpeg", has_audio: bool | None = None) -> Path | None:
    if not video.is_file(): raise MediaError("Uploaded video is missing")
    if has_audio is False: return None
    output_dir.mkdir(parents=True,exist_ok=True); output=output_dir/f"{job_id}.wav"
    try:
        if has_audio is None:
            probe=subprocess.run([ffmpeg,"-v","error","-i",str(video),"-map","0:a:0","-t","0.1","-f","null","-"],capture_output=True,text=True,timeout=30)
            if probe.returncode != 0:
                if "Stream map '0:a:0' matches no streams" in probe.stderr or "matches no streams" in probe.stderr: return None
                # ffmpeg versions use either wording for a missing audio stream
                if "does not contain any stream" in probe.stderr: return None
                raise MediaError("Could not inspect video audio stream")
        result=subprocess.run([ffmpeg,"-y","-v","error","-i",str(video),"-vn","-ac","1","-ar","16000","-c:a","pcm_s16le",str(output)],capture_output=True,text=True,check=True,timeout=600)
        return output
    except FileNotFoundError as exc: raise MediaError("ffmpeg was not found. Install FFmpeg and configure PATH.") from exc
    except subprocess.TimeoutExpired as exc: raise MediaError("Audio extraction timed out") from exc
    except subprocess.CalledProcessError as exc:
        output.unlink(missing_ok=True)
        if "matches no streams" in (exc.stderr or ""): return None
        raise MediaError("Audio extraction failed") from exc
