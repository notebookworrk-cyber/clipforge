"""Job orchestration: analysis and rendering on a small local worker pool.

One worker by default. On 8 GB of RAM a Faster-Whisper model plus an FFmpeg
encode already share the machine; running several at once caused paging in
testing, which is slower than queueing them.
"""

from __future__ import annotations

import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from . import audio, config, db, ffmpeg, hardware, highlights, ingest, reframe, render, subtitles, transcribe, util

logger = util.log("jobs")


class JobManager:
    def __init__(self) -> None:
        self._events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._executor: ThreadPoolExecutor | None = None
        self._workers = 0

    def _pool(self, workers: int) -> ThreadPoolExecutor:
        if self._executor is None or workers != self._workers:
            self._executor = ThreadPoolExecutor(max_workers=max(1, workers),
                                                thread_name_prefix="clipforge")
            self._workers = workers
        return self._executor

    # ------------------------------------------------------------------ enqueue
    def enqueue(self, project_id: str, kind: str, clip_id: str | None = None,
                params: dict | None = None) -> dict:
        settings = db.get_settings()
        workers = 1 if kind == "analyze" else int(settings.get("max_parallel_renders", 1))
        job_id = util.new_id("j")
        row = db.create_render(job_id, project_id, kind, clip_id, params or {})
        event = threading.Event()
        with self._lock:
            self._events[job_id] = event
        self._pool(workers).submit(self._run, job_id, event)
        return row

    def cancel(self, job_id: str) -> bool:
        row = db.get_render(job_id)
        if not row or row["status"] not in ("queued", "running"):
            return False
        db.request_cancel(job_id)
        with self._lock:
            event = self._events.get(job_id)
        if event:
            event.set()
        return True

    # ------------------------------------------------------------------ execute
    def _run(self, job_id: str, event: threading.Event) -> None:
        row = db.get_render(job_id)
        if not row:
            return
        project = db.get_project(row["project_id"])
        if not project:
            db.update_render(job_id, status="failed", error="Project no longer exists")
            return
        db.update_render(job_id, status="running", started=time.time(), stage="Starting")
        last_update = [0.0]

        def report(fraction: float, message: str) -> None:
            if event.is_set():
                raise ffmpeg.FFmpegError("Cancelled by user", "", -2)
            now = time.time()
            if now - last_update[0] < 0.4 and fraction < 0.999:
                return
            last_update[0] = now
            db.update_render(job_id, progress=round(util.clamp(fraction, 0, 1) * 100, 1),
                             stage=message)

        try:
            if row["kind"] == "analyze":
                self._analyze(job_id, project, event, report, row.get("params") or {})
            elif row["kind"] == "ingest":
                self._ingest(job_id, project, event, report, row.get("params") or {})
            elif row["kind"] in ("render", "preview"):
                self._render(job_id, project, event, report, row)
            else:
                raise ValueError(f"Unknown job kind {row['kind']}")
            db.update_render(job_id, status="done", progress=100.0, stage="Done",
                             finished=time.time(), error=None)
        except ffmpeg.FFmpegError as exc:
            if event.is_set() or exc.returncode == -2:
                db.update_render(job_id, status="cancelled", stage="Cancelled",
                                 finished=time.time())
            else:
                db.update_render(job_id, status="failed", stage="Failed",
                                 error=_short_error(exc), finished=time.time())
                logger.error("job %s failed: %s", job_id, exc)
        except Exception as exc:  # noqa: BLE001 - surface anything to the UI
            logger.error("job %s crashed:\n%s", job_id, traceback.format_exc())
            db.update_render(job_id, status="failed", stage="Failed",
                             error=_short_error(exc), finished=time.time())
        finally:
            with self._lock:
                self._events.pop(job_id, None)

    # ------------------------------------------------------------------ analyze
    def _ingest(self, job_id: str, project: dict, cancel: threading.Event,
                report: Callable[[float, str], None], params: dict) -> None:
        paths = config.Paths(project["id"]).ensure()
        source = Path(params.get("source_path") or project["source_path"])
        if not source.exists():
            raise ValueError(f"Source file does not exist: {source}")
        db.update_project(project["id"], stage="ingesting", error=None)
        result = ingest.ingest_file(
            project["id"], source, project["name"], cancel,
            lambda message, fraction: report(fraction, message),
        )
        db.update_project(project["id"], stage="ingested", info=result["info"])
        report(1.0, "Imported")

    def _analyze(self, job_id: str, project: dict, cancel: threading.Event,
                 report: Callable[[float, str], None], params: dict) -> None:
        project_id = project["id"]
        paths = config.Paths(project_id).ensure()
        settings = db.get_settings()
        info = project.get("info") or {}
        duration = float(info.get("duration") or 0)
        if duration <= 0:
            raise ValueError("Source duration is unknown; cannot analyse.")

        db.update_project(project_id, stage="transcribing", error=None)
        if not paths.audio.exists():
            ingest._extract_audio(paths, ffmpeg.probe(paths.source),
                                  cancel, lambda f, s: report(f * 0.05, "Extracting audio"))
        if not paths.proxy.exists():
            ingest._make_proxy(paths, ffmpeg.probe(paths.source), cancel,
                               lambda f, s: report(f * 0.05, "Building proxy"))

        transcript = project.get("transcript")
        if transcript and not params.get("force_transcript"):
            report(0.45, "Reusing saved transcript")
        else:
            transcript = transcribe.transcribe(
                paths.audio, duration, settings, cancel,
                lambda f, m: report(0.05 + f * 0.40, m),
            ).as_dict()
            util.write_json(paths.transcript, transcript)
            db.update_project(project_id, transcript=transcript)

        report(0.47, "Detecting pauses and scene changes")
        envelope = audio.rms_envelope(paths.audio)
        silences = audio.silences(paths.audio)
        report(0.55, "Detecting visual cuts")
        cuts = audio.scene_cuts(paths.proxy)
        report(0.62, "Scoring candidate clips")
        clips = highlights.generate_candidates(transcript, envelope, silences, cuts,
                                               duration, settings, seed=project_id)
        if not clips:
            raise ValueError("No candidate clips could be produced from this source.")
        db.replace_clips(project_id, clips)

        report(0.70, "Creating thumbnails")
        proxy = paths.proxy
        for index, clip in enumerate(clips):
            target = paths.renders / f"{clip['id']}-poster.jpg"
            try:
                at = min(clip["start"] + 0.5, max(0.0, duration - 0.2))
                ffmpeg.run(["-ss", f"{at:.2f}", "-i", proxy, "-frames:v", "1",
                            "-vf", "scale=480:-2", "-q:v", "4", target])
            except ffmpeg.FFmpegError as exc:
                logger.warning("poster failed: %s", exc)
            report(0.70 + 0.25 * (index + 1) / len(clips), "Creating thumbnails")

        analysis = {
            "generated": time.time(),
            "duration": duration,
            "silences": silences,
            "scene_cuts": cuts,
            "topics": highlights.top_keywords(transcript),
            "transcript_backend": transcript.get("backend"),
            "clip_count": len(clips),
            "settings": {k: settings[k] for k in (
                "clip_min_seconds", "clip_max_seconds", "clip_target_seconds",
                "max_candidates")},
        }
        util.write_json(paths.analysis, analysis)
        db.update_project(project_id, analysis=analysis, stage="ready",
                          warnings=_analysis_warnings(transcript, clips))
        report(1.0, "Ready")

    # ------------------------------------------------------------------ render
    def _render(self, job_id: str, project: dict, cancel: threading.Event,
                report: Callable[[float, str], None], job: dict) -> None:
        paths = config.Paths(project["id"]).ensure()
        params = job.get("params") or {}
        clip = db.get_clip(job["clip_id"]) if job.get("clip_id") else None
        if not clip and params.get("range"):
            start, end = params["range"]
            clip = {"id": util.new_id("c"), "start": float(start), "end": float(end),
                    "title": params.get("title", "Manual clip")}
        if not clip:
            raise ValueError("Render job has no clip.")
        transcript = project.get("transcript") or {}
        settings = db.get_settings()

        db.update_render(job_id, stage="Analysing framing")
        result = render.render_clip(
            project_id=project["id"],
            clip=clip,
            info=project.get("info") or ffmpeg.probe(paths.source).as_dict(),
            source=paths.source,
            preview_source=paths.proxy,
            aspect=params.get("aspect", "9:16"),
            preset_name=params.get("preset", "standard"),
            caption_style=params.get("caption_style", settings.get("caption_style", "bold-white")),
            caption_position=params.get("caption_position", "bottom"),
            burn_captions=bool(params.get("burn_captions", True)),
            reframe_mode=params.get("reframe_mode", settings.get("reframe_mode", "auto")),
            words=(transcript.get("words") or []) if params.get("burn_captions", True) else [],
            encoder=params.get("encoder", settings.get("encoder", "auto")),
            cancel=cancel,
            on_progress=report,
            force=bool(params.get("force")),
        )
        poster = paths.renders / f"{clip['id']}-render.jpg"
        render.make_clip_thumb(result.output, poster)
        db.update_render(job_id, output_path=str(result.output), progress=100.0,
                         stage="Done")
        if result.warnings:
            db.update_render(job_id, params={**params, "warnings": result.warnings})


def _short_error(exc: BaseException) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    if isinstance(exc, ffmpeg.FFmpegError) and exc.stderr:
        tail = [line for line in exc.stderr.splitlines() if line.strip()][-6:]
        if tail:
            text += "\n" + "\n".join(tail)
    return text[:2000]


def _analysis_warnings(transcript: dict, clips: list[dict]) -> list[str]:
    warnings: list[str] = []
    if transcript.get("backend") == "srt-import":
        warnings.append("Transcript came from imported subtitles; word timings are approximate.")
    if transcript.get("approximate_timing"):
        warnings.append("Caption highlight timing is estimated, not measured from audio.")
    if clips and all((c.get("payload") or {}).get("flags", {}).get("no_transcript") for c in clips):
        warnings.append("No transcript: clips were chosen from audio energy and visual cuts only.")
    return warnings


manager = JobManager()
