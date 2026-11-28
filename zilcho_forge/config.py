import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Settings:
    config_dir: Path
    temp_dir: Path
    library_roots: list[Path] = field(default_factory=list)
    max_jobs: int = 1
    threads: int = 2
    review_dir: Path | None = None      # the "waiting to be deleted" folder (REVIEW_DIR)
    review_ready: bool = False          # runtime: set at start-up once the folder is usable
    review_warning: str = ""            # runtime: plain reason when it is not usable
    review_require_mount: bool = False  # REVIEW_REQUIRE_MOUNT: refuse a folder in the container layer


def _positive_int(env: Mapping[str, str], name: str, default: str) -> int:
    raw = env.get(name, default)
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ValueError(f"{name} must be a whole number of 1 or more (got {raw!r}).") from None
    if value < 1:
        raise ValueError(f"{name} must be a whole number of 1 or more (got {raw!r}).")
    return value


def _affinity() -> int:
    if hasattr(os, "sched_getaffinity"):  # honours Unraid's CPU pinning
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


def _quota(cgroup: Path) -> float:
    """CPUs allowed by Docker's --cpus limit, or 0 when there is none."""
    for files in (("cpu.max",), ("cpu/cpu.cfs_quota_us", "cpu/cpu.cfs_period_us")):
        try:
            values = " ".join((cgroup / f).read_text() for f in files).split()
            quota, period = int(values[0]), int(values[1])
        except (OSError, ValueError, IndexError):
            continue
        if quota > 0 and period > 0:
            return quota / period
    return 0


def available_cpus(cgroup: Path = Path("/sys/fs/cgroup"), affinity=_affinity) -> int:
    """How many processor threads this container may really use."""
    count = max(1, affinity())
    quota = _quota(Path(cgroup))
    return max(1, min(count, math.ceil(quota))) if quota else count


def _threads(env: Mapping[str, str], max_jobs: int) -> int:
    """THREADS per job; empty, 0 or "auto" shares every available thread between the jobs."""
    if str(env.get("THREADS", "")).strip().lower() in ("", "0", "auto"):
        return max(1, available_cpus() // max_jobs)
    return _positive_int(env, "THREADS", "1")


def split_roots(value: str, sep: str | None = None) -> list[Path]:
    """Split LIBRARY_ROOTS on the OS path separator (os.pathsep: ';' on Windows, ':' on
    Linux/Docker). Empty entries are dropped."""
    sep = sep or os.pathsep
    return [Path(p) for p in value.split(sep) if p]


def load_settings(env: Mapping[str, str]) -> Settings:
    roots = split_roots(env.get("LIBRARY_ROOTS", ""))
    review_raw = (env.get("REVIEW_DIR") or "").strip()
    max_jobs = _positive_int(env, "MAX_JOBS", "1")
    return Settings(
        config_dir=Path(env.get("CONFIG_DIR", "/config")),
        temp_dir=Path(env.get("TEMP_DIR", "/temp")),
        library_roots=roots,
        max_jobs=max_jobs,
        threads=_threads(env, max_jobs),
        review_dir=Path(review_raw) if review_raw else None,
        review_require_mount=str(env.get("REVIEW_REQUIRE_MOUNT", "")).strip().lower()
        in ("1", "true", "yes", "on"),
    )
