import os
import uuid
import shutil
from fastapi import FastAPI, HTTPException, Header, Query, BackgroundTasks
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import yt_dlp

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

API_SECRET = os.getenv("API_SECRET", "change_this_secret")
COOKIE_FILE_PATH = "/tmp/cookies.txt"


def sync_cookies_file():
    cookies_data = os.getenv("YOUTUBE_COOKIES", "").strip()
    if cookies_data:
        with open(COOKIE_FILE_PATH, "w", encoding="utf-8") as f:
            f.write(cookies_data + "\n")
        return COOKIE_FILE_PATH
    if os.path.exists("cookies.txt"):
        return "cookies.txt"
    return None


def get_base_ydl_opts():
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    cookie_path = sync_cookies_file()
    if cookie_path:
        opts["cookiefile"] = cookie_path
    return opts


class VideoRequest(BaseModel):
    url: str


def verify_secret(secret: str | None):
    if secret != API_SECRET:
        raise HTTPException(status_code=401, detail="Unauthorized")


@app.get("/")
def health():
    cookie_active = bool(sync_cookies_file())
    return {"status": "ok", "cookies_loaded": cookie_active}


@app.post("/info")
def get_info(req: VideoRequest, x_api_secret: str | None = Header(default=None)):
    verify_secret(x_api_secret)
    ydl_opts = get_base_ydl_opts()
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(req.url, download=False)
            heights = sorted(
                {f.get("height") for f in info.get("formats", []) if f.get("height") and f.get("vcodec") != "none"},
                reverse=True,
            )
            qualities = [{"id": f"{h}p", "label": f"MP4 {h}p"} for h in heights if h in (2160, 1440, 1080, 720, 480, 360)]
            if not qualities:
                qualities = [{"id": "best", "label": "Best Quality (MP4)"}]
            qualities.append({"id": "mp3", "label": "Audio Only (MP3)"})

            return {
                "title": info.get("title", "Video"),
                "thumbnail": info.get("thumbnail", ""),
                "duration": info.get("duration_string", ""),
                "qualities": qualities,
            }
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/download")
def download_video(
    background_tasks: BackgroundTasks,
    url: str = Query(...),
    quality: str = Query("best"),
    secret: str = Query(...),
):
    verify_secret(secret)
    job_dir = f"/tmp/{uuid.uuid4()}"
    os.makedirs(job_dir, exist_ok=True)

    out_tmpl = f"{job_dir}/%(title).60s.%(ext)s"
    ydl_opts = get_base_ydl_opts()
    ydl_opts["outtmpl"] = out_tmpl

    if quality == "mp3":
        ydl_opts.update({
            "format": "bestaudio/best",
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}],
        })
    elif quality.endswith("p") and quality[:-1].isdigit():
        h = quality[:-1]
        ydl_opts.update({
            "format": f"bestvideo[height<={h}]+bestaudio/best[height<={h}]/best",
            "merge_output_format": "mp4",
        })
    else:
        ydl_opts.update({
            "format": "bestvideo+bestaudio/best",
            "merge_output_format": "mp4",
        })

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([url])
        files = os.listdir(job_dir)
        if not files:
            raise Exception("File download failed")
        file_path = os.path.join(job_dir, files[0])
        background_tasks.add_task(shutil.rmtree, job_dir, True)
        return FileResponse(file_path, filename=files[0], media_type="application/octet-stream")
    except Exception as e:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail=str(e))
