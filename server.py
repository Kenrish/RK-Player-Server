import os, subprocess, uuid, threading
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS

app = Flask( __name__, static_folder=".", static_url_path="" )
CORS( app )

OUT = os.path.join( os.path.dirname(__file__), "streams" )
os.makedirs( OUT, exist_ok="True")

# name, height, video bitrate, audio bitrate
LADDER = [
        ( "360p", 360, "800k", "96k" ),
        ( "720p", 720, "2800k", "128k" ),
        ( "1080p", 1080, "5000k", "192k" )
    ]

def transcode( src, out_dir ):
    cmd = [ "ffmpeg", "-y", "-i", src ]
    maps, var_map = [], []
    for i, ( name, h, vb, ab ) in enumerate(LADDER):
        maps += [
            "-map", "0:v:0", "-map", "0:a:0?",
            f"-filter:v:{i}", f"scale=-2:{h}",
            f"-c:v:{i}", "libx264", f"-b:v:{i}", vb,
            f"-maxrate:v:{i}", vb, f"-bufsize:v:{i}", str(int(vb[:-1]) * 2) + "k",
            f"-c:a:{i}", "aac", f"-b:a:{i}", ab,
            ]
        var_map.append(f"v:{i},a:{i},name:{name}")
    cmd += maps + [
        "-preset", "veryfast",
        "-g", "48", "-keyint_min", "48", "-sc_threshold", "0",
        "-f", "hls", "-hls_time", "4", "-hls_playlist_type", "vod",
        "-hls_flags", "independent_segments",
        "-master_pl_name", "master.m3u8",
        "-var_stream_map", " ".join(var_map),
        os.path.join(out_dir, "%v", "index.m3u8"),
        ]
    subprocess.run(cmd, check=True)
    open(os.path.join(out_dir, ".done"), "w").close()

@app.post("/upload")
def upload():
    f = request.files["video"]
    vid = uuid.uuid4().hex[:8]
    out_dir = os.path.join(OUT, vid)
    os.makedirs(out_dir)
    src = os.path.join(out_dir, "source" + os.path.splitext(f.filename)[1])
    f.save(src)
    threading.Thread(target=transcode, args=(src, out_dir), daemon=True).start()
    return jsonify(id=vid, url=f"/streams/{vid}/master.m3u8")

@app.get("/status/<vid>")
def status(vid):
    return jsonify(done=os.path.exists(os.path.join(OUT, vid, ".done")))

@app.get("/streams/<path:p>")
def streams(p):
    return send_from_directory(OUT, p)

@app.get("/")
def index():
    return app.send_static_file("index.html")

if __name__ == "__main__":
    app.run(port=8000)

