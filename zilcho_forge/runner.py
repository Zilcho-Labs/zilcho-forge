"""Run ffmpeg: argument list only, progress reporting, cancel and an optional time limit."""
import subprocess
import threading
import time
from dataclasses import dataclass

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class EncodeOutcome:
    returncode: int
    stderr: str
    cancelled: bool
    frames: int = 0         # frames reported by -progress
    seconds: float = 0.0    # how far into the video it got
    timed_out: bool = False


def run_ffmpeg(cmd, duration_s, on_progress=None, should_cancel=None,
               timeout: float | None = None, on_output=None) -> EncodeOutcome:
    """Run ffmpeg (argument list, no shell), report progress, honour cancel."""
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
    )
    err_lines: list[str] = []
    reached = {"frames": 0, "seconds": 0.0}

    def read_err():
        for line in proc.stderr:
            err_lines.append(line)
            del err_lines[:-200]

    def read_out():
        for line in proc.stdout:
            if on_output is not None:
                on_output(line)
            key, _, value = line.partition("=")
            if key not in ("frame", "out_time_us"):
                continue
            try:
                number = int(value)
            except ValueError:
                continue
            if key == "frame":
                reached["frames"] = number
                continue
            reached["seconds"] = number / 1_000_000
            if on_progress and duration_s and duration_s > 0:
                on_progress(max(0.0, min(1.0, reached["seconds"] / duration_s)))

    threads = [threading.Thread(target=read_err, daemon=True),
               threading.Thread(target=read_out, daemon=True)]
    for t in threads:
        t.start()
    cancelled = timed_out = False
    started = time.monotonic()
    last_poll = 0.0
    try:
        while proc.poll() is None:
            now = time.monotonic()
            if should_cancel and now - last_poll >= 1.0:
                last_poll = now
                if should_cancel():
                    cancelled = True
                    proc.kill()
                    break
            if timeout is not None and now - started > timeout:
                timed_out = True
                proc.kill()
                break
            time.sleep(0.05)
    finally:
        if proc.poll() is None and not (cancelled or timed_out):
            proc.kill()  # a callback raised: never leave ffmpeg running
    proc.wait()
    for t in threads:
        t.join(timeout=5)
    return EncodeOutcome(proc.returncode, "".join(err_lines), cancelled, reached["frames"],
                         reached["seconds"], timed_out)
