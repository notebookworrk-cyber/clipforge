"""Command line entry point.

    python -m clipforge                 launch the local app
    python -m clipforge --doctor        print hardware / model readiness
    python -m clipforge --download-model
    python -m clipforge --analyze FILE  run the pipeline headless
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import config, db, ffmpeg, hardware, jobs, transcribe, util


def doctor() -> int:
    print("ClipForge environment")
    print("---------------------")
    try:
        ff, fp = ffmpeg.locate()
        print(f"ffmpeg     : {ff}")
        print(f"ffprobe    : {fp}")
    except ffmpeg.FFmpegError as exc:
        print(f"ffmpeg     : MISSING ({exc})")
    profile = hardware.detect(force=True)
    print(f"cpu        : {profile.cpu} ({profile.logical_cores} threads)")
    print(f"ram        : {profile.ram_gb} GB")
    print(f"gpus       : {', '.join(profile.gpus) or 'unknown'}")
    print(f"encoder    : {profile.chosen}")
    for test in profile.encoders:
        state = f"{test['fps']:>6.1f} fps" if test["ok"] else "unavailable"
        print(f"  {test['name']:<11} {state}")
        if not test["ok"] and test["error"]:
            print(f"    {test['error'].splitlines()[-1][:110]}")
    print(f"backends   : {json.dumps(transcribe.available_backends())}")
    print(f"data       : {config.DATA_DIR}")
    print(f"models     : {config.MODELS_DIR}")
    return 0


def download_model(name: str) -> int:
    from faster_whisper import WhisperModel
    print(f"Downloading / loading '{name}' into {config.MODELS_DIR} ...")
    started = time.time()
    WhisperModel(name, device="cpu", compute_type="int8",
                 download_root=str(config.MODELS_DIR))
    print(f"Ready in {time.time() - started:.1f}s")
    return 0


def analyze(path: Path, name: str | None = None) -> int:
    db.init()
    project_id = util.new_id("p")
    db.create_project(project_id, name or path.stem, str(path.resolve()), {})
    print("importing...")
    job = jobs.manager.enqueue(project_id, "ingest",
                               params={"source_path": str(path.resolve())})
    _wait(job["id"])
    print("analysing...")
    job = jobs.manager.enqueue(project_id, "analyze", params={})
    _wait(job["id"])
    project = db.get_project(project_id)
    clips = db.get_clips(project_id)
    print(f"\n{len(clips)} candidates for {project['name']} ({project['stage']}):")
    for clip in clips:
        print(f"  {clip['score']:5.1f}  {util.fmt_time(clip['start'])} -> "
              f"{util.fmt_time(clip['end'])}  {clip['title']}")
        print(f"         {clip['reason']}")
    return 0


def _wait(job_id: str) -> None:
    while True:
        job = db.get_render(job_id)
        if not job:
            raise SystemExit("job vanished")
        if job["status"] in ("done", "failed", "cancelled", "interrupted"):
            if job["status"] != "done":
                print(f"\n{job['status']}: {job.get('error') or job.get('stage')}")
                raise SystemExit(1)
            return
        print(f"\r  {job.get('stage') or ''} {job.get('progress', 0):.0f}%   ", end="")
        time.sleep(0.5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="clipforge", description="Local Opus Clip alternative")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--doctor", action="store_true", help="print environment readiness")
    parser.add_argument("--download-model", nargs="?", const="base.en", metavar="NAME")
    parser.add_argument("--analyze", metavar="FILE", help="headless analyse one video")
    args = parser.parse_args(argv)

    if args.doctor:
        return doctor()
    if args.download_model:
        return download_model(args.download_model)
    if args.analyze:
        return analyze(Path(args.analyze))

    from . import server
    httpd = server.serve(args.port, open_browser=not args.no_browser)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
