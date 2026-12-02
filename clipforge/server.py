"""Local HTTP API + static UI on 127.0.0.1.

No framework: the whole server is stdlib. That keeps installation to "python +
ffmpeg" and the memory footprint small enough to leave headroom for encoding.
It binds to loopback only; there is no remote access and no telemetry.
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import threading
import time
import traceback
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import config, db, ffmpeg, hardware, jobs, subtitles, transcribe, util

logger = util.log("server")
MAX_UPLOAD = 12 * 1024 ** 3


def _json(handler: BaseHTTPRequestHandler, payload: Any, status: int = 200) -> None:
    blob = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(blob)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(blob)


def _error(handler: BaseHTTPRequestHandler, message: str, status: int = 400) -> None:
    _json(handler, {"error": message}, status)


def _body(handler: BaseHTTPRequestHandler) -> bytes:
    length = int(handler.headers.get("Content-Length") or 0)
    if length > MAX_UPLOAD:
        raise ValueError("Request body is too large.")
    chunks = []
    remaining = length
    while remaining > 0:
        chunk = handler.rfile.read(min(remaining, 1 << 20))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _body_json(handler: BaseHTTPRequestHandler) -> dict:
    raw = _body(handler)
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid JSON body: {exc}") from exc


def _stream_file(handler: BaseHTTPRequestHandler, path: Path, content_type: str | None = None,
                 download: bool = False) -> None:
    if not path.exists() or not path.is_file():
        _error(handler, "File not found", 404)
        return
    size = path.stat().st_size
    ctype = content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    range_header = handler.headers.get("Range")
    start, end = 0, size - 1
    status = HTTPStatus.OK
    if range_header:
        match = re.match(r"bytes=(\d*)-(\d*)", range_header)
        if match:
            if match.group(1):
                start = int(match.group(1))
            if match.group(2):
                end = min(int(match.group(2)), size - 1)
            if start > end or start >= size:
                handler.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                handler.send_header("Content-Range", f"bytes */{size}")
                handler.end_headers()
                return
            status = HTTPStatus.PARTIAL_CONTENT

    handler.send_response(status)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("Content-Length", str(end - start + 1))
    if status == HTTPStatus.PARTIAL_CONTENT:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    if download:
        handler.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
    handler.send_header("Cache-Control", "no-cache")
    handler.end_headers()
    with open(path, "rb") as fh:
        fh.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            chunk = fh.read(min(remaining, 1 << 20))
            if not chunk:
                break
            try:
                handler.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                break
            remaining -= len(chunk)


def _project_payload(project: dict) -> dict:
    paths = config.Paths(project["id"]).ensure()
    transcript = project.get("transcript") or {}
    clips = db.get_clips(project["id"])
    return {
        "id": project["id"],
        "name": project["name"],
        "stage": project["stage"],
        "error": project.get("error"),
        "info": project.get("info") or {},
        "warnings": project.get("warnings") or [],
        "created": project["created"],
        "updated": project["updated"],
        "analysis": project.get("analysis") or {},
        "has_transcript": bool(transcript.get("words")),
        "transcript": {
            "backend": transcript.get("backend"),
            "model": transcript.get("model"),
            "language": transcript.get("language"),
            "approximate_timing": transcript.get("approximate_timing", False),
            "text": transcript.get("text", ""),
            "word_count": len(transcript.get("words") or []),
            "segments": transcript.get("segments") or [],
        },
        "media": {
            "proxy": f"/api/projects/{project['id']}/video?kind=proxy",
            "thumb": (f"/api/projects/{project['id']}/thumb"
                      if config.Paths(project["id"]).thumb.exists() else None),
        },
        "clips": [_clip_payload(project["id"], clip) for clip in clips],
        "renders": db.list_renders(20, project["id"]),
    }


def _clip_payload(project_id: str, clip: dict) -> dict:
    paths = config.Paths(project_id)
    poster = paths.renders / f"{clip['id']}-poster.jpg"
    rendered = paths.renders / f"{clip['id']}-render.jpg"
    return {
        **{k: clip[k] for k in ("id", "start", "end", "title", "reason", "score", "selected")},
        "duration": round(clip["end"] - clip["start"], 2),
        "payload": clip.get("payload") or {},
        "poster": (f"/api/clips/{clip['id']}/poster?kind=render" if rendered.exists()
                   else f"/api/clips/{clip['id']}/poster"),
        "rendered": _latest_render_for(project_id, clip["id"]),
    }


def _latest_render_for(project_id: str, clip_id: str) -> dict | None:
    for row in db.list_renders(20, project_id):
        if row.get("clip_id") == clip_id and row["kind"] == "render" and row["status"] == "done":
            return {"id": row["id"], "url": f"/api/renders/{row['id']}/file",
                    "output": row.get("output_path"), "finished": row.get("finished")}
    return None


def _render_params(body: dict) -> dict:
    """Shared render options for single-clip and batch requests."""
    return {
        "aspect": body.get("aspect", "9:16"),
        "preset": body.get("preset", "standard"),
        "caption_style": body.get("caption_style", "bold-white"),
        "caption_position": body.get("caption_position", "bottom"),
        "burn_captions": bool(body.get("burn_captions", True)),
        "reframe_mode": body.get("reframe_mode", "auto"),
        "encoder": body.get("encoder", "auto"),
        "force": bool(body.get("force")),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "ClipForge/0.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # quieter console
        logger.debug("%s - %s", self.address_string(), fmt % args)

    # ------------------------------------------------------------------ routing
    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if path.startswith("/api/"):
                self._api(method, path, query)
            else:
                self._static(path)
        except ValueError as exc:
            _error(self, str(exc), 400)
        except FileNotFoundError as exc:
            _error(self, str(exc), 404)
        except Exception as exc:  # noqa: BLE001
            logger.error("request failed: %s\n%s", exc, traceback.format_exc())
            _error(self, f"Internal error: {exc}", 500)

    # ------------------------------------------------------------------ API
    def _api(self, method: str, path: str, query: dict) -> None:
        if method == "GET" and path == "/api/health":
            return _json(self, {"ok": True, "version": __import__("clipforge").__version__,
                                "time": time.time()})
        if method == "GET" and path == "/api/hardware":
            profile = hardware.detect(force=query.get("force", ["0"])[0] == "1")
            return _json(self, profile.as_dict())
        if method == "GET" and path == "/api/settings":
            return _json(self, {"settings": db.get_settings(),
                                "backends": transcribe.available_backends(),
                                "presets": {k: v.__dict__ for k, v in config.PRESETS.items()},
                                "styles": {k: v["label"] for k, v in subtitles.STYLES.items()}})
        if method == "PUT" and path == "/api/settings":
            return _json(self, {"settings": db.set_settings(_body_json(self))})
        if method == "GET" and path == "/api/projects":
            return _json(self, {"projects": [
                {"id": p["id"], "name": p["name"], "stage": p["stage"],
                 "duration": (p.get("info") or {}).get("duration"),
                 "updated": p["updated"],
                 # Omit the URL when there is no poster, so the UI shows its
                 # placeholder instead of logging a 404 for every import that
                 # has not reached the thumbnail step.
                 "thumb": (f"/api/projects/{p['id']}/thumb"
                           if config.Paths(p["id"]).thumb.exists() else None)}
                for p in db.list_projects()
            ]})
        if method == "POST" and path == "/api/projects":
            return self._create_project(_body_json(self))
        if method == "PUT" and path == "/api/projects/upload":
            return self._upload(query)

        match = re.fullmatch(r"/api/projects/([a-zA-Z0-9]+)(/.*)?", path)
        if match:
            project_id, rest = match.group(1), match.group(2) or ""
            project = db.get_project(project_id)
            if not project:
                return _error(self, "Project not found", 404)
            return self._project_route(method, project, rest, query)

        match = re.fullmatch(r"/api/clips/([a-zA-Z0-9]+)(/.*)?", path)
        if match:
            return self._clip_route(method, match.group(1), match.group(2) or "", query)

        match = re.fullmatch(r"/api/jobs/([a-zA-Z0-9]+)(/cancel|/retry)?", path)
        if match:
            job_id, action = match.group(1), match.group(2)
            if method == "POST" and action == "/cancel":
                return _json(self, {"cancelled": jobs.manager.cancel(job_id)})
            if method == "POST" and action == "/retry":
                previous = db.get_render(job_id)
                if not previous:
                    return _error(self, "Job not found", 404)
                if previous["status"] in ("queued", "running"):
                    return _error(self, "Job is still active.", 409)
                queued = jobs.manager.enqueue(previous["project_id"], previous["kind"],
                                              previous.get("clip_id"),
                                              params=previous.get("params") or {})
                return _json(self, {"job": queued}, 202)
            job = db.get_render(job_id)
            return _json(self, job or {}, 200 if job else 404)

        if method == "GET" and path == "/api/jobs":
            project = query.get("project", [None])[0]
            return _json(self, {"jobs": db.list_renders(60, project)})

        match = re.fullmatch(r"/api/renders/([a-zA-Z0-9]+)/file", path)
        if match and method == "GET":
            job = db.get_render(match.group(1))
            if not job or not job.get("output_path"):
                return _error(self, "Render not ready", 404)
            return _stream_file(self, Path(job["output_path"]), "video/mp4",
                                download=query.get("download", ["0"])[0] == "1")

        return _error(self, f"Unknown endpoint {method} {path}", 404)

    def _create_project(self, body: dict) -> None:
        raw = (body.get("path") or "").strip().strip('"')
        if not raw:
            return _error(self, "Provide a local file path or upload a file.")
        source = Path(raw).expanduser()
        if not source.is_file():
            return _error(self, f"File not found: {source}")
        name = body.get("name") or source.stem
        project_id = util.new_id("p")
        db.create_project(project_id, name, str(source.resolve()), {})
        job = jobs.manager.enqueue(project_id, "ingest", params={
            "source_path": str(source.resolve()), "name": name})
        _json(self, {"project": db.get_project(project_id), "job": job}, 201)

    def _upload(self, query: dict) -> None:
        name = (query.get("name") or ["upload.mp4"])[0]
        safe = util.safe_stem(name, "upload") + Path(name).suffix.lower()[:8]
        target = config.DATA_DIR / "uploads" / f"{util.new_id()}-{safe}"
        target.parent.mkdir(parents=True, exist_ok=True)
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return _error(self, "Empty upload")
        if length > MAX_UPLOAD:
            return _error(self, "File is larger than the 12 GB import limit.")
        remaining = length
        with open(target, "wb") as fh:
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 4 << 20))
                if not chunk:
                    break
                fh.write(chunk)
                remaining -= len(chunk)
        if remaining > 0:
            target.unlink(missing_ok=True)
            return _error(self, "Upload was interrupted.")
        project_id = util.new_id("p")
        db.create_project(project_id, Path(name).stem, str(target), {})
        job = jobs.manager.enqueue(project_id, "ingest", params={
            "source_path": str(target), "name": Path(name).stem})
        _json(self, {"project": db.get_project(project_id), "job": job}, 201)

    def _project_route(self, method: str, project: dict, rest: str, query: dict) -> None:
        project_id = project["id"]
        paths = config.Paths(project_id).ensure()
        if method == "GET" and rest == "":
            return _json(self, _project_payload(project))
        if method == "DELETE" and rest == "":
            db.delete_project(project_id)
            shutil.rmtree(paths.base, ignore_errors=True)
            return _json(self, {"deleted": project_id})
        if method == "GET" and rest == "/video":
            kind = query.get("kind", ["proxy"])[0]
            target = paths.proxy if kind == "proxy" and paths.proxy.exists() else paths.source
            return _stream_file(self, target, "video/mp4")
        if method == "GET" and rest == "/thumb":
            return _stream_file(self, paths.thumb, "image/jpeg")
        if method == "GET" and rest == "/transcript":
            return _json(self, project.get("transcript") or {})
        if method == "GET" and rest == "/words":
            transcript = project.get("transcript") or {}
            try:
                start = float(query.get("start", ["0"])[0])
                end = float(query.get("end", ["1e9"])[0])
            except ValueError:
                return _error(self, "start/end must be numbers.")
            words = [word for word in transcript.get("words") or []
                     if word.get("e", 0) > start and word.get("s", 0) < end]
            return _json(self, {"start": start, "end": end, "words": words})
        if method == "POST" and rest == "/analyze":
            body = _body_json(self)
            job = jobs.manager.enqueue(project_id, "analyze", params={
                "force_transcript": bool(body.get("force_transcript"))})
            return _json(self, {"job": job})
        if method == "POST" and rest == "/subtitles":
            raw = _body(self)
            target = paths.base / "import.srt"
            target.write_bytes(raw)
            duration = float((project.get("info") or {}).get("duration") or 0)
            transcript = transcribe.import_subtitles(target, duration).as_dict()
            util.write_json(paths.transcript, transcript)
            db.update_project(project_id, transcript=transcript)
            job = jobs.manager.enqueue(project_id, "analyze",
                                       params={"force_transcript": False})
            return _json(self, {"job": job, "segments": len(transcript["segments"])})
        if method == "POST" and rest == "/render-selected":
            body = _body_json(self)
            selected = [clip for clip in db.get_clips(project_id) if clip["selected"]]
            if not selected:
                return _error(self, "No clips are selected.")
            params = _render_params(body)
            queued = [jobs.manager.enqueue(project_id, "render", clip["id"],
                                           params=params) for clip in selected]
            return _json(self, {"count": len(queued),
                                "jobs": [job["id"] for job in queued]}, 202)
        if method == "POST" and rest == "/clips":
            body = _body_json(self)
            start = float(body.get("start", 0))
            end = float(body.get("end", 0))
            duration = float((project.get("info") or {}).get("duration") or 0)
            if end - start < 3 or end > duration + 0.5:
                return _error(self, "Clip range is invalid.")
            clips = db.get_clips(project_id)
            clips.append({
                "id": util.new_id("c"), "start": start, "end": end,
                "title": body.get("title") or f"Manual clip {len(clips) + 1}",
                "reason": "Added manually", "score": 0.0, "selected": True,
                "payload": {"manual": True},
            })
            db.replace_clips(project_id, clips)
            return _json(self, _project_payload(db.get_project(project_id)))
        return _error(self, f"Unknown project route {method} {rest}", 404)

    def _clip_route(self, method: str, clip_id: str, rest: str, query: dict) -> None:
        clip = db.get_clip(clip_id)
        if not clip:
            return _error(self, "Clip not found", 404)
        if method == "PATCH" and rest == "":
            body = _body_json(self)
            fields = {k: body[k] for k in ("start", "end", "title", "selected") if k in body}
            if "start" in fields and "end" in fields and fields["end"] <= fields["start"]:
                return _error(self, "End must be after start.")
            return _json(self, db.update_clip(clip_id, **fields) or {})
        if method == "POST" and rest == "/render":
            job = jobs.manager.enqueue(clip["project_id"], "render", clip_id,
                                       params=_render_params(_body_json(self)))
            return _json(self, {"job": job})
        if method == "GET" and rest == "/poster":
            paths = config.Paths(clip["project_id"])
            kind = query.get("kind", ["poster"])[0]
            target = (paths.renders / f"{clip_id}-render.jpg" if kind == "render"
                      else paths.renders / f"{clip_id}-poster.jpg")
            if not target.exists():
                return _error(self, "Poster not ready", 404)
            return _stream_file(self, target, "image/jpeg")
        if method == "GET" and rest in ("/subtitles.srt", "/subtitles.vtt"):
            project = db.get_project(clip["project_id"])
            transcript = (project or {}).get("transcript") or {}
            words = subtitles.clip_words(transcript.get("words") or [],
                                         clip["start"], clip["end"])
            if not words:
                return _error(self, "No transcript for this clip", 404)
            if rest.endswith(".srt"):
                text, ctype, ext = subtitles.build_srt(words), "text/plain; charset=utf-8", "srt"
            else:
                text, ctype, ext = subtitles.build_vtt(words), "text/vtt; charset=utf-8", "vtt"
            blob = text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Disposition",
                             f'attachment; filename="{clip["id"]}.{ext}"')
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)
            return
        return _error(self, f"Unknown clip route {method} {rest}", 404)

    # ------------------------------------------------------------------ static
    def _static(self, path: str) -> None:
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        target = (config.WEB_DIR / rel).resolve()
        if not str(target).startswith(str(config.WEB_DIR.resolve())) or not target.is_file():
            return _error(self, "Not found", 404)
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.suffix == ".js":
            ctype = "text/javascript; charset=utf-8"
        return _stream_file(self, target, ctype)


def serve(port: int = 8765, open_browser: bool = True) -> ThreadingHTTPServer:
    db.init()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    logger.info("ClipForge listening on %s", url)
    if open_browser:
        threading.Timer(0.8, lambda: __import__("webbrowser").open(url)).start()
    return server
