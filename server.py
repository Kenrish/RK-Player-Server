import json, os, re, shutil, subprocess, threading, uuid
from flask import Flask, abort, jsonify, request, send_from_directory
from flask_cors import CORS

app = Flask(__name__, static_folder=None)  # never serve this repo's own files

OUT = os.environ.get("DATA_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "streams")
os.makedirs(OUT, exist_ok=True)

# Comma separated site origins, e.g. https://rkplayer.netlify.app
# ORIGINS = [o.strip().rstrip("/") for o in os.environ.get(
#     "ALLOWED_ORIGINS", "http://localhost:5500,http://127.0.0.1:5500").split(",") if o.strip()]
# CORS(app, origins=ORIGINS)

ORIGINS = [o.strip().rstrip("/") for o in os.environ.get(
    "ALLOWED_ORIGINS", "*").split(",") if o.strip()]
CORS(app, origins=ORIGINS)

app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("MAX_UPLOAD_MB", "200")) * 1024 * 1024
UPLOAD_KEY = os.environ.get("UPLOAD_KEY")
HEIGHTS = [int(h) for h in os.environ.get("HEIGHTS", "360,720,1080").split(",")]
EXTENSIONS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"}
BITRATES = {360: ("800k", "96k"), 720: ("2800k", "128k"), 1080: ("5000k", "192k")}
ONE_AT_A_TIME = threading.Semaphore(1)

# Firestore is optional: used only when the service account JSON is provided
db = None
if os.environ.get("FIREBASE_SERVICE_ACCOUNT"):
    import firebase_admin
    from firebase_admin import credentials, firestore
    cred = credentials.Certificate(json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"]))
    firebase_admin.initialize_app(cred)
    db = firestore.client()


def set_status(vid, state, error=None):
    data = {"state": state, "error": error}
    path = os.path.join(OUT, vid, "status.json")
    with open(path + ".tmp", "w") as fh:
        json.dump(data, fh)
    os.replace(path + ".tmp", path)
    if db:
        try:
            db.collection("videos").document(vid).set(data, merge=True)
        except Exception:
            app.logger.exception("Firestore write failed")


def probe(src):
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,height", "-of", "json", src],
        capture_output=True, text=True, check=True)
    streams = json.loads(res.stdout)["streams"]
    height = next(s["height"] for s in streams if s["codec_type"] == "video")
    return height, any(s["codec_type"] == "audio" for s in streams)


def transcode(src, out_dir):
    height, has_audio = probe(src)
    # skip renditions larger than the source, but always keep the smallest
    heights = [h for h in HEIGHTS if h <= height] or [min(HEIGHTS)]
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", src]
    var_map = []
    for i, h in enumerate(heights):
        vb, ab = BITRATES[h]
        name = f"{h}p"
        os.makedirs(os.path.join(out_dir, name), exist_ok=True)
        cmd += ["-map", "0:v:0", f"-filter:v:{i}", f"scale=-2:{h}",
                f"-c:v:{i}", "libx264", f"-b:v:{i}", vb, f"-maxrate:v:{i}", vb,
                f"-bufsize:v:{i}", f"{int(vb[:-1]) * 2}k"]
        entry = f"v:{i}"
        if has_audio:
            cmd += ["-map", "0:a:0", f"-c:a:{i}", "aac", f"-b:a:{i}", ab]
            entry += f",a:{i}"
        var_map.append(f"{entry},name:{name}")
    cmd += ["-preset", "veryfast", "-pix_fmt", "yuv420p", "-sc_threshold", "0",
            "-force_key_frames", "expr:gte(t,n_forced*4)",
            "-f", "hls", "-hls_time", "4", "-hls_playlist_type", "vod",
            "-hls_flags", "independent_segments",
            "-master_pl_name", "master.m3u8",
            "-var_stream_map", " ".join(var_map),
            os.path.join(out_dir, "%v", "index.m3u8")]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def job(vid, src, out_dir):
    with ONE_AT_A_TIME:
        try:
            set_status(vid, "processing")
            transcode(src, out_dir)
            set_status(vid, "done")
        except Exception as e:
            app.logger.error("Transcode failed: %s", getattr(e, "stderr", e))
            set_status(vid, "error", "Could not convert this video")
        finally:
            if os.path.exists(src):
                os.remove(src)


# Jobs cut off by a restart would otherwise stay "processing" forever
for old in os.listdir(OUT):
    try:
        with open(os.path.join(OUT, old, "status.json")) as fh:
            if json.load(fh)["state"] in ("queued", "processing"):
                set_status(old, "error", "Server restarted, upload again")
    except (OSError, ValueError, KeyError):
        pass


@app.post("/upload")
def upload():
    if UPLOAD_KEY and request.headers.get("X-Upload-Key") != UPLOAD_KEY:
        return jsonify(error="Wrong upload key"), 401
    f = request.files.get("video")
    ext = os.path.splitext(f.filename or "")[1].lower() if f else ""
    if ext not in EXTENSIONS:
        return jsonify(error="Send a video file"), 400
    vid = uuid.uuid4().hex
    out_dir = os.path.join(OUT, vid)
    os.makedirs(out_dir)
    src = os.path.join(out_dir, "source" + ext)
    try:
        f.save(src)
        set_status(vid, "queued")
    except OSError:
        shutil.rmtree(out_dir, ignore_errors=True)
        return jsonify(error="Server storage failed"), 500
    threading.Thread(target=job, args=(vid, src, out_dir), daemon=True).start()
    return jsonify(id=vid, url=f"/streams/{vid}/master.m3u8")


@app.get("/status/<vid>")
def status(vid):
    if not re.fullmatch(r"[0-9a-f]{32}", vid):
        abort(404)
    try:
        with open(os.path.join(OUT, vid, "status.json")) as fh:
            data = json.load(fh)
    except OSError:
        abort(404)
    return jsonify(done=data["state"] == "done", **data)


@app.get("/streams/<path:p>")
def streams(p):
    if not p.endswith((".m3u8", ".ts")):
        abort(404)
    return send_from_directory(OUT, p)


@app.get("/")
def health():
    return jsonify(ok=True)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
