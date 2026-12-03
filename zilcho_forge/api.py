"""JSON API routes. Errors are plain-words {"detail": "..."} with proper status codes."""
import json
import os
import threading
from collections import Counter
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StrictBool, ValidationError

from . import __version__, about, guard
from .db import FileRow
from . import health, naming, prefs, relabel, report, scanner, schedule
from .accounts import ADMINS_ONLY
from .arr import APPS, ArrError
from .compare import CompareError
from .estimate import Estimator
from .ffmpeg_cmd import quality_controls
from .notify import NotifyError
from .hardware import av1_note
from .sysinfo import recommend
from .jobqueue import JobOptions
from .langs import norm_lang
from .options import QUALITY_MAX, QUALITY_MIN, SPEEDS, ConvertOptions
from .review import RedoError, review_status
from .samples import SampleError
from .savings import QUALITY_FACTORS, savings_for_folder
from .status import folder_status
from .streaming import SERVERS, ServerError
from .subs import SubsError
from .tracks import find_sidecars, folder_entries

OUTSIDE = "That folder is outside your media library."
_ALIASES = {"h265": "hevc", "x265": "hevc", "avc": "h264", "x264": "h264"}
_TARGETS = ("hevc", "h264", "av1")
_QUEUE_CODECS = (*_TARGETS, "copy")
_CODEC_LABEL = {"h264": "H.264", "hevc": "H.265", "av1": "AV1"}
_MODES = ("fast", "smallest")
_JOB_LIMIT = 200
_HISTORY_LIMIT = 500
_MAX_JOB_IDS = 5000
_PREVIEW_EXAMPLES = 5
_MAX_PATHS = 5000
_MAX_FILES = 2000
_STALE = "Some of those files are no longer in your library. Run a scan and try again."
_DRI = Path("/dev/dri")
_MAX_LANGS = 200
_DEFAULTS_META = "defaults"
_BAD_CHOICE = "One of those choices is not available. Check the values and try again."
_NO_DELETE = ("Forge no longer deletes originals while converting. Old videos are removed only "
              "from the Waiting to Delete page. Reload this page and try again.")


class ScanRequest(BaseModel):
    path: str | None = None


class QueueRequest(BaseModel):
    paths: list[str]
    codec: str
    encoder: str
    delete_original: bool = False  # gone in 0.2; only False is accepted
    take_over: bool = False  # Try First: an admin replacing someone else's sample
    priority: int = Field(default=0, ge=-1000, le=1000)
    speed: str | None = None
    quality: str | None = None
    quality_value: int | None = Field(default=None, strict=True, ge=QUALITY_MIN, le=QUALITY_MAX)
    output_bit_depth: Literal[8, 10] | None = None
    audio_langs: list[str] | None = None
    sub_langs: list[str] | None = None
    pack_subtitles: StrictBool = False
    move_subtitles: StrictBool = False
    level_audio: StrictBool = False
    boost: str | None = None
    rename: StrictBool = False
    unmonitor: StrictBool = False
    subs: str | None = None


class MailRequest(BaseModel):
    host: str = ""
    port: int = 587
    username: str = ""
    password: str | None = None
    sender: str = ""


class RecipientRequest(BaseModel):
    id: str | None = None
    name: str
    kind: str
    address: str = ""
    enabled: StrictBool = True
    events: list[str] = []


class PreviewRequest(BaseModel):
    paths: list[str]
    codec: str
    output_bit_depth: Literal[8, 10] | None = None


class PreferencesRequest(BaseModel):
    gpu_decode: StrictBool = True
    quality_score: StrictBool = True
    release_group: str = Field(default=prefs.DEFAULT_GROUP, max_length=100)
    id_in_name: str = Field(default="off", max_length=20)
    convert_while_watching: StrictBool = False
    auto_scan: StrictBool = True


class SubsRequest(BaseModel):
    url: str = Field(default="", max_length=500)
    api_key: str | None = Field(default=None, max_length=200)
    languages: list[str] = Field(default_factory=lambda: ["eng"], max_length=20)


class RulesRequest(BaseModel):
    rules: list[dict] = Field(max_length=50)
    min_free_gb: float = 50


class RulePreviewRequest(BaseModel):
    rule: dict


class ClipRequest(BaseModel):
    index: int


class ScheduleRequest(BaseModel):
    enabled: StrictBool
    days: list[str]


class RelabelRequest(BaseModel):
    paths: list[str]


class DamageRequest(BaseModel):
    path: str | None = None  # None checks the whole library
    again: StrictBool = False


class ConnectionRequest(BaseModel):
    url: str = Field(max_length=500)
    api_key: str | None = Field(default=None, max_length=200)


class PathsRequest(BaseModel):
    paths: list[str]


class JobIdsRequest(BaseModel):
    ids: list[int]


class MoveRequest(BaseModel):
    ids: list[int]
    where: str
    before: int | None = None


class Defaults(BaseModel):
    """What the Convert box starts from (saved in the app database)."""
    use_gpu: StrictBool = True
    codec: str = "hevc"
    speed: str = "medium"
    quality: str = "balanced"
    audio_langs: list[str] | None = None  # None keeps every language
    sub_langs: list[str] | None = None
    pack_subtitles: StrictBool = False
    level_audio: StrictBool = False
    boost: str = "off"
    rename: StrictBool = True
    unmonitor: StrictBool = True
    subs: str = "off"


class ReviewDeleteRequest(BaseModel):
    force: bool = False


class ReviewDeleteManyRequest(BaseModel):
    ids: list[int]
    force: bool = False


class ReviewDismissManyRequest(BaseModel):
    ids: list[int]


class ReviewRestoreManyRequest(BaseModel):
    ids: list[int]


class ReviewLockRequest(BaseModel):
    locked: StrictBool


class ReviewRedoRequest(BaseModel):
    quality: str
    speed: str
    codec: str
    encoder: str
    quality_value: int | None = Field(default=None, strict=True, ge=QUALITY_MIN, le=QUALITY_MAX)
    output_bit_depth: Literal[8, 10] | None = None


class ReviewTestRequest(ReviewRedoRequest):
    index: int = Field(ge=0)


class ResetMarkerRequest(BaseModel):
    confirm: bool = False


_MAX_REVIEW_IDS = 500


def _codec(value: str, allowed: tuple[str, ...]) -> str:
    c = _ALIASES.get((value or "").strip().lower(), (value or "").strip().lower())
    if c not in allowed:
        names = ", ".join(_CODEC_LABEL.get(a, a) for a in allowed)
        raise HTTPException(400, f"That video format is not supported. Choose one of: {names}.")
    return c


def _languages(codes: list[str] | None) -> list[str] | None:
    """The codes in one spelling, without repeats. A word that is no language is refused,
    never quietly read as "unknown"."""
    if codes is None:
        return None
    if len(codes) > _MAX_LANGS:
        raise HTTPException(400, _BAD_CHOICE)
    out = []
    for code in codes:
        norm = norm_lang(code)
        if norm == "und" and code.strip().lower() != "und":
            raise HTTPException(400, _BAD_CHOICE)
        if norm not in out:
            out.append(norm)
    return out


def _options(**choices) -> ConvertOptions:
    for name in ("audio_langs", "sub_langs"):
        choices[name] = _languages(choices.get(name))
    try:
        return ConvertOptions(**{k: v for k, v in choices.items() if v is not None})
    except ValueError:
        raise HTTPException(400, _BAD_CHOICE) from None


def _checked_defaults(body: Defaults) -> dict:
    options = _options(**body.model_dump(exclude={"use_gpu", "codec"}))
    data = body.model_dump()
    data["codec"] = _codec(body.codec, _QUEUE_CODECS)
    data["audio_langs"] = None if options.audio_langs is None else list(options.audio_langs)
    data["sub_langs"] = None if options.sub_langs is None else list(options.sub_langs)
    return data


def _language_counts(counts: Counter) -> list[dict]:
    return [{"language": lang, "files": n}
            for lang, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def _device_for(encoder_id: str) -> str | None:
    if encoder_id not in ("qsv", "vaapi") or not _DRI.is_dir():
        return None
    render = sorted(_DRI.glob("renderD*"))
    return str(render[0]) if render else None


def encoder_for(hw, choice: str, codec: str, options: ConvertOptions):
    """The converter a rule uses: (id, device, options), or None when this server cannot make
    the format (or its hardware is still being checked)."""
    if codec == "copy":
        return "cpu", None, replace(options, speed="medium", quality="balanced")
    if not hw.ready:
        return None
    usable = [e for e in hw.encoders if e.available and codec in e.codecs]
    chips = [e for e in usable if e.id != "cpu"] if choice == "gpu" else []
    chosen = next(iter(chips), None) or next((e for e in usable if e.id == "cpu"), None)
    if chosen is None:
        return None
    if options.speed != "medium" and options.speed not in chosen.speeds:
        options = replace(options, speed="medium")
    return chosen.id, _device_for(chosen.id), options


def build_router(state) -> APIRouter:
    """Routes bound to app.state (settings, db, queue, hardware, scans)."""
    router = APIRouter(prefix="/api")
    settings = state.settings

    def roots() -> list[Path]:
        out = []
        for r in settings.library_roots:
            try:
                out.append(Path(r).resolve())
            except (OSError, RuntimeError, ValueError):
                continue
        return out

    def inside_library(raw: str) -> bool:
        """True when a stored row path still resolves (links followed) inside a root."""
        try:
            p = Path(raw).resolve()
        except (OSError, RuntimeError, ValueError):
            return False
        return any(p == r or p.is_relative_to(r) for r in roots())

    def in_review(p: Path) -> bool:
        """The waiting folder is never browsable or scannable, even inside a library root."""
        review = settings.review_dir
        if not review:
            return False
        try:
            r = Path(review).resolve()
        except (OSError, RuntimeError, ValueError):
            return False
        return p == r or p.is_relative_to(r)

    def safe_path(raw: str) -> Path:
        """Resolve a client path and require it to sit inside a library root."""
        if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
            raise HTTPException(400, OUTSIDE)
        if not Path(raw).is_absolute():
            raise HTTPException(400, OUTSIDE)
        try:
            p = Path(raw).resolve()
        except (OSError, RuntimeError, ValueError):
            raise HTTPException(400, OUTSIDE) from None
        for root in roots():
            if p == root or p.is_relative_to(root):
                if in_review(p):
                    raise HTTPException(400, OUTSIDE)
                return p
        raise HTTPException(400, OUTSIDE)

    # ---- settings / hardware -------------------------------------------
    @router.get("/settings")
    def get_settings() -> dict:
        return {
            "library_roots": [r.as_posix() for r in roots()],
            "max_jobs": settings.max_jobs,
            "threads": settings.threads,
            "review_dir": settings.review_dir.as_posix() if settings.review_dir else None,
            "review_ready": bool(settings.review_ready),
            "review_warning": settings.review_warning,
            "version": __version__,
        }

    @router.get("/hardware")
    def get_hardware() -> dict:
        hw = state.hardware
        ready = hw.ready
        encoders = hw.encoders
        system = hw.system if ready else None
        best = next((e for e in encoders if e.id != "cpu" and e.available and "hevc" in e.codecs), None)
        if best is None:
            best = next((e for e in encoders if e.id == "cpu"), None)
        return {
            "ready": ready,
            "encoders": [asdict(e) for e in encoders],
            "quality_controls": quality_controls(),
            "av1_note": av1_note(encoders) if ready else "",
            "system": system,
            "recommendation": recommend(encoders, system) if system else None,
            "recommended": {"encoder_id": best.id if best else "cpu", "codec": "hevc"},
        }

    @router.get("/preferences")
    def get_preferences() -> dict:
        return asdict(prefs.load(state.db))

    @router.put("/preferences")
    def put_preferences(body: PreferencesRequest) -> dict:
        data = body.model_dump(exclude_unset=True)  # what was not sent stays as it is
        if "release_group" in data:
            data["release_group"] = data["release_group"].strip()
            if not prefs.valid_group(data["release_group"]):
                raise HTTPException(400, "The release group can use up to 30 letters and "
                                         "numbers, with no spaces.")
        if data.get("id_in_name", "off") not in prefs.ID_STYLES:
            raise HTTPException(400, _BAD_CHOICE)
        return asdict(prefs.save(state.db, replace(prefs.load(state.db), **data)))

    # ---- schedule -----------------------------------------------------------
    def schedule_state(saved: schedule.Schedule) -> dict:
        now = datetime.now().astimezone()
        return {"enabled": saved.enabled, "days": list(saved.days),
                "server_time": now.strftime("%A %I:%M %p").replace(" 0", " "),
                "time_zone": now.tzname() or ""}

    @router.get("/schedule")
    def get_schedule() -> dict:
        return schedule_state(schedule.load(state.db))

    @router.put("/schedule")
    def put_schedule(body: ScheduleRequest) -> dict:
        if not schedule.valid_days(body.days):
            raise HTTPException(400, _BAD_CHOICE)
        return schedule_state(schedule.save(
            state.db, schedule.Schedule(body.enabled, tuple(body.days))))

    # ---- media servers -----------------------------------------------------
    def known_server(kind: str) -> str:
        if kind not in SERVERS:
            raise HTTPException(404, "That connection is not known.")
        return kind

    @router.get("/media-servers")
    def get_media_servers() -> dict:
        return state.streams.connections()

    @router.put("/media-servers/{kind}")
    def put_media_server(kind: str, req: ConnectionRequest) -> dict:
        try:
            state.streams.save(known_server(kind), req.url, req.api_key)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return state.streams.connections()[kind]

    @router.post("/media-servers/{kind}/test")
    def test_media_server(kind: str, req: ConnectionRequest) -> dict:
        try:
            return {"ok": True,
                    "message": state.streams.test(known_server(kind), req.url, req.api_key)}
        except (ValueError, ServerError) as e:
            raise HTTPException(400, str(e)) from None

    @router.get("/now-watching")
    def now_watching(request: Request) -> dict:
        view = state.streams.look()
        files = [f for f in state.db.paths_matching(*view.named()) if view.watching(f)]
        # titles are for admins; users only see which library files are being watched
        return {"items": view.items if request.state.user.is_admin else [], "files": files}

    # ---- Zilcho Subs ------------------------------------------------------
    @router.get("/subs")
    def get_subs(request: Request) -> dict:
        found = state.subs.connection()
        # users only need to know whether it is there; the address is for admins
        return found if request.state.user.is_admin else {**found, "url": ""}

    @router.put("/subs")
    def put_subs(req: SubsRequest) -> dict:
        try:
            state.subs.save(req.url, req.api_key, req.languages)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return state.subs.connection()

    @router.post("/subs/test")
    def test_subs(req: SubsRequest) -> dict:
        try:
            return {"ok": True, "message": state.subs.test(req.url, req.api_key)}
        except (ValueError, SubsError) as e:
            raise HTTPException(400, str(e)) from None

    # ---- rules ----------------------------------------------------------------
    def ruled(fn):
        try:
            return fn()
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    def check_rule_folders(rules: list[dict]) -> None:
        for rule in rules:
            if rule.get("folder"):
                safe_path(str(rule["folder"]))
            if rule.get("subs", "off") != "off" and rule.get("enabled") \
                    and not state.subs.configured():
                raise HTTPException(400, "Connect Zilcho Subs before switching on a rule "
                                         "that asks for subtitles.")
            for name in ("audio_langs", "sub_langs"):
                rule[name] = _languages(rule.get(name))

    @router.get("/rules")
    def get_rules() -> dict:
        return state.rules.state()

    @router.put("/rules")
    def put_rules(req: RulesRequest) -> dict:
        check_rule_folders(req.rules)
        ruled(lambda: state.rules.save(req.rules, req.min_free_gb))
        return state.rules.state()

    @router.post("/rules/preview")
    def preview_rule(req: RulePreviewRequest) -> dict:
        check_rule_folders([req.rule])
        return ruled(lambda: state.rules.preview(req.rule))

    @router.post("/rules/run", status_code=202)
    def run_rules() -> dict:
        threading.Thread(target=state.rules.run, name="forge-rules-now", daemon=True).start()
        return {"started": True}

    # ---- rename earlier files ---------------------------------------------
    @router.get("/relabel")
    def relabel_preview() -> dict:
        found = relabel.plan(state.db, roots())
        return {"count": len(found), "files": found[:_MAX_PATHS]}

    @router.post("/relabel")
    def relabel_apply(req: RelabelRequest) -> dict:
        if not req.paths or len(req.paths) > _MAX_PATHS:
            raise HTTPException(400, "Choose the files to rename.")
        return relabel.apply(state.db, settings, req.paths, state.arr)

    # ---- Sonarr and Radarr -----------------------------------------------
    def known_app(app: str) -> str:
        if app not in APPS:
            raise HTTPException(404, "That connection is not known.")
        return app

    @router.get("/connections")
    def get_connections(request: Request) -> dict:
        found = state.arr.connections()
        if not request.state.user.is_admin:
            found = {app: {**saved, "url": ""} for app, saved in found.items()}
        return {**found, **state.arr.status()}

    @router.put("/connections/{app}")
    def put_connection(app: str, req: ConnectionRequest) -> dict:
        try:
            state.arr.save(known_app(app), req.url, req.api_key)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return state.arr.connections()[app]

    @router.post("/connections/{app}/test")
    def test_connection(app: str, req: ConnectionRequest) -> dict:
        try:
            return {"ok": True, "message": state.arr.test(known_app(app), req.url, req.api_key)}
        except (ValueError, ArrError) as e:
            raise HTTPException(400, str(e)) from None

    # ---- folders -------------------------------------------------------
    def viewer(target: str, mode: str, quality: str, speed: str | None):
        """The savings figure for any set of rows, as this view asks for it."""
        estimator = Estimator(state.db.size_results())

        def sampled(r: FileRow) -> int | None:
            return state.samples.sampled(r.path, target, mode == "fast", speed, quality)

        return lambda rows: savings_for_folder(rows, target, mode, quality, estimator, speed,
                                               sampled)

    def file_warnings(r: FileRow, target: str, sv) -> list[str]:
        out = []
        if (target != "copy" and r.video_codec not in ("unknown", target)
                and r.state != "failed" and r.size_bytes > 0):
            if sv.saved_bytes < 0.1 * sv.current_bytes:
                out.append("Converting this is not expected to make it smaller (it may already be "
                           "in a small format). The new file could even be bigger.")
        if r.dolby_vision:
            out.append("This is Dolby Vision video. Converting it may lose the Dolby Vision layer.")
        if r.nlink > 1:
            out.append("This file has a hard link, so the original may keep using disk space "
                       "after it is converted.")
        return out

    def folder_entry(name: str, path: Path, rows: list[FileRow], target: str,
                     figure) -> dict:
        sv = figure(rows)
        return {
            "name": name,
            "path": path.as_posix(),
            "status": folder_status(rows, target),
            "files": len(rows),
            "converted": sum(1 for r in rows if r.state != "failed" and r.video_codec == target),
            "size_bytes": sv.current_bytes,
            "savings": asdict(sv),
        }

    def file_entry(r: FileRow, target: str, figure) -> dict:
        sv = figure([r])
        return {
            "name": Path(r.path).name,
            "path": r.path,
            "video_codec": r.video_codec,
            "size_bytes": r.size_bytes,
            "state": r.state,
            "status": folder_status([r], target),
            "width": r.width,
            "height": r.height,
            "bit_depth": r.bit_depth,
            "hdr": r.hdr,
            "dolby_vision": r.dolby_vision,
            "hardlinked": r.nlink > 1,
            "duration_s": r.duration_s,
            "savings": asdict(sv),
            "fail_reason": r.fail_reason,
            "warnings": file_warnings(r, target, sv),
        }

    @router.get("/folders")
    def get_folders(path: str | None = None, target: str = "hevc", mode: str = "smallest",
                    quality: str = "balanced",
                    speed: str | None = None) -> dict:
        target = _codec(target, _TARGETS)
        if mode not in _MODES:
            raise HTTPException(400, "Mode must be fast or smallest.")
        if quality not in QUALITY_FACTORS:
            raise HTTPException(400, _BAD_CHOICE)
        if speed is not None and speed not in SPEEDS:
            raise HTTPException(400, _BAD_CHOICE)
        figure = viewer(target, mode, quality, speed)
        db = state.db
        if path is None or path == "":
            folders = [folder_entry(r.name or r.as_posix(), r, db.files_under(r, with_tracks=False),
                                    target, figure) for r in roots()]
            return {"path": None, "parent": None, "folders": folders, "files": [],
                    "total_files": 0, "truncated": False}

        here = safe_path(path)
        if not here.is_dir():
            raise HTTPException(404, "That folder was not found.")
        base = here.as_posix().rstrip("/")
        if not in_review(here):
            scanner.refresh_folder(here, db)  # what arrived since the last scan
        rows = db.files_under(here, with_tracks=False)
        direct: list[FileRow] = []
        by_child: dict[str, list[FileRow]] = {}
        for r in rows:
            rel = r.path[len(base):].lstrip("/")
            if "/" in rel:
                by_child.setdefault(rel.split("/", 1)[0], []).append(r)
            else:
                direct.append(r)

        folders = []
        try:
            entries = sorted(os.scandir(here), key=lambda e: e.name.lower())
        except OSError:
            raise HTTPException(404, "That folder could not be read.") from None
        for e in entries:
            try:
                if e.name.startswith(".") or not e.is_dir():
                    continue
                child = Path(e.path).resolve()
            except OSError:
                continue
            if not any(child == r or child.is_relative_to(r) for r in roots()):
                continue  # a link that leads out of the library is never shown
            if in_review(child):
                continue  # the waiting folder is never listed
            folders.append(folder_entry(e.name, here / e.name, by_child.get(e.name, []), target,
                                        figure))

        shown = sorted(direct, key=lambda r: r.path.lower())[:_MAX_FILES]
        parent = None if any(here == r for r in roots()) else here.parent.as_posix()
        return {
            "path": here.as_posix(),
            "parent": parent,
            "folders": folders,
            "files": [file_entry(r, target, figure) for r in shown],
            "total_files": len(direct),
            "truncated": len(direct) > _MAX_FILES,
        }

    # ---- scan ----------------------------------------------------------
    @router.post("/scan", status_code=202)
    def start_scan(body: ScanRequest | None = None) -> dict:
        if body is not None and body.path:
            target = safe_path(body.path)
            if not target.is_dir():
                raise HTTPException(404, "That folder was not found.")
            todo = [target]
        else:
            todo = roots()
        if not state.scans.start(todo):
            raise HTTPException(409, "A scan is already running.")
        return state.scans.progress()

    @router.get("/scan")
    def scan_progress() -> dict:
        return state.scans.progress()

    def control(target, action: str, nothing: str) -> dict:
        if action not in ("pause", "resume", "cancel"):
            raise HTTPException(404, "That action is not known.")
        if not getattr(target, action)():
            raise HTTPException(409, nothing)
        return target.progress()

    @router.post("/scan/{action}")
    def scan_control(action: str) -> dict:
        return control(state.scans, action, "No scan is running.")

    # ---- library health -------------------------------------------------
    @router.get("/health-report")
    def health_report() -> dict:
        chosen = get_defaults()
        return health.report(state.db, roots(), chosen["audio_langs"], chosen["sub_langs"])

    def damage_state() -> dict:
        return {**state.damage.progress(), **state.damage.results()}

    @router.get("/damage-check")
    def damage_progress() -> dict:
        return damage_state()

    @router.post("/damage-check", status_code=202)
    def damage_start(body: DamageRequest | None = None) -> dict:
        body = body or DamageRequest()
        if body.path:
            target = safe_path(body.path)
            if not target.is_dir() and state.db.get(target) is None:
                raise HTTPException(404, "That folder was not found.")
            todo = [target]
        else:
            todo = roots()
        if not state.damage.start(todo, body.again):
            raise HTTPException(409, "A damage check is already running.")
        return damage_state()

    @router.post("/damage-check/{action}")
    def damage_control(action: str) -> dict:
        control(state.damage, action, "No damage check is running.")
        return damage_state()

    def audio_check_state() -> dict:
        return {**state.audio_scan.progress(), **state.audio_scan.results()}

    @router.get("/audio-check")
    def audio_check_progress() -> dict:
        return audio_check_state()

    @router.post("/audio-check", status_code=202)
    def audio_check_start(body: DamageRequest | None = None) -> dict:
        body = body or DamageRequest()
        if body.path:
            target = safe_path(body.path)
            if not target.is_dir() and state.db.get(target) is None:
                raise HTTPException(404, "That folder was not found.")
            todo = [target]
        else:
            todo = roots()
        if not state.audio_scan.start(todo, body.again):
            raise HTTPException(409, "An audio volume scan is already running.")
        return audio_check_state()

    @router.post("/audio-check/{action}")
    def audio_check_control(action: str) -> dict:
        control(state.audio_scan, action, "No audio volume scan is running.")
        return audio_check_state()

    @router.get("/savings")
    def get_savings() -> dict:
        return report.savings(state.db, roots())

    # ---- stats / queue -------------------------------------------------
    @router.get("/stats")
    def get_stats() -> dict:
        return state.queue.stats()

    def own_only(request: Request) -> int | None:
        """The account whose jobs alone may be changed; None for admins (every job)."""
        user = request.state.user
        return None if user.is_admin else user.id

    def job_dict(j, user) -> dict:
        return {
            "added_by": j.user_name, "mine": j.user_id == user.id,
            "id": j.id, "path": j.path, "name": Path(j.path).name, "codec": j.codec,
            "encoder": j.encoder_id,
            "priority": j.priority, "status": j.status, "progress": j.progress,
            "stage": j.stage, "quality": j.quality, "quality_note": j.quality_note,
            "audio_note": j.audio_note,
            "repair_note": j.repair_note,
            "redo": j.redo_item_id is not None,
            "subs": j.options.subs, "subs_state": j.subs_state,
            "reason": j.reason, "warnings": j.warnings, "bytes_saved": j.bytes_saved,
            "detail": j.detail if j.status == "failed" and (user.is_admin or j.user_id == user.id) else "",
            "original_size": j.original_size, "new_size": j.new_size,
            "created_at": j.created_at, "started_at": j.started_at,
            "finished_at": j.finished_at,
        }

    @router.get("/queue")
    def get_queue(request: Request) -> dict:
        jobs = state.db.queue_jobs(_JOB_LIMIT)
        queued = state.db.count_jobs("queued")
        view = state.streams.recent()
        return {"paused": state.queue.paused,
                "jobs": [{**job_dict(j, request.state.user),
                          "watched": bool(view and j.status == "queued" and view.watching(j.path))}
                         for j in jobs],
                "queued_total": queued,
                "waiting_reason": state.queue.waiting_reason if queued else "",
                # only while something waits: an old warning would otherwise stay forever
                "server_warnings": state.streams.last()[1]
                if queued or any(j.status == "running" and j.stage == "waiting" for j in jobs)
                else []}

    @router.get("/history")
    def get_history(request: Request) -> dict:
        jobs = state.db.history_jobs(_HISTORY_LIMIT)
        held = state.db.review_status_by_job([j.id for j in jobs])

        def original(j) -> str:
            """Where the old video went: a waiting-list status, "kept", or "" if unknown."""
            if j.id in held:
                return held[j.id]
            return "kept" if any(".original" in w for w in j.warnings) else ""

        return {"jobs": [{**job_dict(j, request.state.user), "original": original(j)}
                         for j in jobs],
                "total": state.db.count_history()}

    def job_ids(ids: list[int]) -> list[int]:
        if not ids:
            raise HTTPException(400, "Choose at least one item.")
        if len(ids) > _MAX_JOB_IDS:
            raise HTTPException(400, f"Too many items at once. Send at most {_MAX_JOB_IDS}.")
        return ids

    @router.post("/queue/remove")
    def queue_remove(req: JobIdsRequest, request: Request) -> dict:
        return {"removed": state.queue.remove(job_ids(req.ids), only_user=own_only(request))}

    @router.post("/queue/clear")
    def queue_clear() -> dict:
        return {"removed": state.queue.clear()}

    @router.post("/queue/move")
    def queue_move(req: MoveRequest) -> dict:
        ids = job_ids(req.ids)
        if req.where == "before" and req.before is None:
            raise HTTPException(400, "That move was not understood.")
        try:
            state.queue.move(ids, req.where, req.before)
        except ValueError:
            raise HTTPException(400, "That move was not understood.") from None
        return {"ok": True}

    def check_encoder(encoder_id: str, codec: str) -> None:
        hw = state.hardware
        if not hw.ready:
            if encoder_id == "cpu":
                return  # the processor is always there; no need to wait for detection
            raise HTTPException(409, "Still checking your hardware. Try again in a moment.")
        encoders = hw.encoders
        enc = next((e for e in encoders if e.id == encoder_id), None)
        if enc is None:
            raise HTTPException(400, "That encoder is not known. Choose the processor or an available graphics chip.")
        if not enc.available:
            raise HTTPException(400, f"{enc.label} cannot be used on this server. {enc.reason}".strip())
        if codec == "copy" or codec in enc.codecs:
            return
        cpu = next((e for e in encoders if e.id == "cpu"), None)
        who = "the processor" if enc.id == "cpu" else "the graphics chip"
        alts = [c for c in ("hevc", "h264") if c in enc.codecs and c != codec]
        parts = [_CODEC_LABEL[alts[0]]] if alts else []
        if enc.id != "cpu" and cpu and cpu.available and codec in cpu.codecs:
            parts.append("the processor")
        tail = f" Choose {' or '.join(parts)}." if parts else ""
        raise HTTPException(400, f"Your server cannot make {_CODEC_LABEL.get(codec, codec)} with {who}.{tail}")

    # ---- saved defaults ------------------------------------------------
    @router.get("/defaults")
    def get_defaults() -> dict:
        text = state.db.get_meta(_DEFAULTS_META)
        if text:
            try:
                return _checked_defaults(Defaults(**json.loads(text)))
            except (ValueError, TypeError, ValidationError, HTTPException):
                pass  # unusable saved choices: start from the recommended ones
        return Defaults().model_dump()

    @router.put("/defaults")
    def put_defaults(body: Defaults) -> dict:
        data = _checked_defaults(body)
        state.db.set_meta(_DEFAULTS_META, json.dumps(data))
        return data

    # ---- adding to the queue -------------------------------------------
    def selection(paths: list[str]) -> list[Path]:
        if not paths:
            raise HTTPException(400, "Choose at least one folder or file.")
        if len(paths) > _MAX_PATHS:
            raise HTTPException(400, f"Too many items at once. Send at most {_MAX_PATHS} at a time.")
        return [safe_path(p) for p in paths]

    def selected_rows(resolved: list[Path]) -> dict[str, FileRow]:
        rows: dict[str, FileRow] = {}
        for p in resolved:
            if p.is_dir():
                for r in state.db.files_under(p):
                    rows.setdefault(r.path, r)
            else:
                r = state.db.get(p)
                if r is None:
                    raise HTTPException(400, "That file is not in your library yet. Run a scan first.")
                rows.setdefault(r.path, r)
        return rows

    @router.post("/queue/tracks")
    def queue_tracks(req: PathsRequest) -> dict:
        """The audio and subtitle languages in a selection, counted in files."""
        rows = selected_rows(selection(req.paths))
        audio, subtitles, loose = Counter(), Counter(), Counter()
        unscanned = 0
        folders = {}  # each folder is read once, however many of its videos are selected
        for r in rows.values():
            if r.video_codec == "unknown" or not inside_library(r.path):
                continue  # never queued
            if r.tracks is None:
                unscanned += 1
            else:
                audio.update({t.language for t in r.tracks if t.kind == "audio"})
                subtitles.update({t.language for t in r.tracks if t.kind == "subtitle"})
            video = Path(r.path)
            if video.parent not in folders:
                folders[video.parent] = folder_entries(video.parent)
            loose.update({s.language
                          for s in find_sidecars(video, folders[video.parent])})
        return {"audio": _language_counts(audio), "subtitles": _language_counts(subtitles),
                "subtitle_files": _language_counts(loose), "unscanned": unscanned}

    @router.post("/queue/preview")
    def queue_preview(req: PreviewRequest) -> dict:
        """The names a conversion would give, for the confirm box. Changes nothing."""
        codec = _codec(req.codec, _QUEUE_CODECS)
        examples, renamed, unchanged = [], 0, 0
        for r in selected_rows(selection(req.paths)).values():
            if not needs_conversion(r, codec, req.output_bit_depth):
                continue
            old = Path(r.path)
            stem = naming.new_stem(old.stem, r.width, r.height,
                                   r.video_codec if codec == "copy" else codec,
                                   prefs.load(state.db).release_group)
            if stem is None:
                unchanged += 1
                continue
            renamed += 1
            if len(examples) < _PREVIEW_EXAMPLES:
                examples.append({"name": old.name, "new_name": stem + ".mkv"})
        return {"renamed": renamed, "unchanged": unchanged, "examples": examples}

    def check_speed(options: ConvertOptions, encoder_id: str, codec: str) -> ConvertOptions:
        if codec == "copy":  # the picture is not re-made
            return replace(options, speed="medium", quality="balanced", quality_value=None,
                           output_bit_depth=None)
        if options.speed == "medium":
            return options
        hw = state.hardware
        # before detection finishes only the processor gets this far, and it has every speed
        offered = SPEEDS if not hw.ready else next(
            e.speeds for e in hw.encoders if e.id == encoder_id)
        if options.speed in offered:
            return options
        if encoder_id == "vaapi":  # it has no speed setting at all
            return replace(options, speed="medium")
        raise HTTPException(400, "That speed is not available here. Choose another speed.")

    def check_depth(options: ConvertOptions, encoder_id: str, codec: str) -> None:
        if options.output_bit_depth != 10 or codec == "copy":
            return
        hw = state.hardware
        if not hw.ready:
            raise HTTPException(409, "Forge is still checking 10-bit encoder support. Try again shortly.")
        if not any(e.id == encoder_id and codec in e.ten_bit_codecs for e in hw.encoders):
            raise HTTPException(400, "The selected encoder and format did not pass Forge’s 10-bit test.")

    def needs_conversion(row: FileRow, codec: str, depth: int | None) -> bool:
        return row.video_codec != "unknown" and (codec == "copy" or row.video_codec != codec
                                                 or depth is not None and row.bit_depth != depth)

    def checked_request(req: QueueRequest) -> tuple[str, list[Path], str, ConvertOptions]:
        """The format, paths, converter and choices of a conversion or sample, all allowed."""
        if req.delete_original:
            raise HTTPException(400, _NO_DELETE)
        codec = _codec(req.codec, _QUEUE_CODECS)
        resolved = selection(req.paths)
        options = _options(**req.model_dump(
            include={"speed", "quality", "quality_value", "output_bit_depth", "audio_langs", "sub_langs", "pack_subtitles",
                     "move_subtitles", "level_audio", "boost", "rename", "unmonitor", "subs"}))
        encoder_id = (req.encoder or "").strip().lower()
        check_encoder(encoder_id, codec)
        check_depth(options, encoder_id, codec)
        options = check_speed(options, encoder_id, codec)
        return codec, resolved, encoder_id, options

    @router.post("/queue")
    def post_queue(req: QueueRequest, request: Request) -> dict:
        user = request.state.user
        codec, resolved, encoder_id, options = checked_request(req)
        if options.subs != "off" and not state.subs.configured():
            raise HTTPException(400, "Connect Zilcho Subs in Settings before asking for "
                                     "subtitles.")
        if options.move_subtitles:
            ready, why = review_status(settings, state.db)
            if ready != "ready":
                raise HTTPException(400, "Subtitle files can only be moved when the waiting "
                                         f"folder is working. {why}".strip())

        rows = selected_rows(resolved)
        todo = [r for r in rows.values()
                if needs_conversion(r, codec, options.output_bit_depth) and inside_library(r.path)]
        try:
            ids = state.queue.enqueue(
                [Path(r.path) for r in todo],
                JobOptions(codec=codec, encoder_id=encoder_id,
                           device=_device_for(encoder_id), convert=options),
                priority=req.priority if user.is_admin else 0,  # reordering is for admins
                user_id=user.id, user_name=user.name) if todo else []
        except ValueError:
            raise HTTPException(409, _STALE) from None
        return {"queued": len(ids), "skipped": len(rows) - len(ids), "job_ids": ids}

    @router.post("/queue/pause")
    def pause() -> dict:
        state.queue.pause()
        return {"paused": True}

    @router.post("/queue/resume")
    def resume() -> dict:
        state.queue.resume()
        return {"paused": False}

    @router.post("/queue/retry")
    def retry(request: Request) -> dict:
        return {"retried": state.queue.retry_failed(only_user=own_only(request))}

    @router.post("/queue/{job_id}/cancel")
    def cancel(job_id: int, request: Request) -> dict:
        job = state.db.job(job_id)
        if job is None:
            raise HTTPException(404, "That job was not found.")
        if own_only(request) not in (None, job.user_id):
            raise HTTPException(403, ADMINS_ONLY)
        state.queue.cancel(job_id)
        return {"cancelled": job_id}

    # ---- waiting to be deleted ------------------------------------------
    def review_error(res) -> HTTPException:
        status = {"not_found": 404, "status": 409}.get(res.code, 409)
        return HTTPException(status, res.reason)

    def check_ids(ids: list[int]) -> list[int]:
        if not ids:
            raise HTTPException(400, "Choose at least one video.")
        if len(ids) > _MAX_REVIEW_IDS:
            raise HTTPException(400, f"Too many videos at once. Send at most {_MAX_REVIEW_IDS} "
                                     "at a time.")
        return list(dict.fromkeys(ids))

    @router.get("/review")
    def get_review() -> dict:
        data = state.review.list_items()
        items = []
        for i in data["items"]:
            item = state.db.review_item(i["id"])
            job = state.db.job(item.job_id) if item and item.job_id is not None else None
            items.append({
                "quality": job.quality if job else None,
                "quality_note": job.quality_note if job else "",
                "audio_note": job.audio_note if job else "",
                "repair_note": job.repair_note if job else "",
                "id": i["id"], "name": i["name"], "source_path": i["source_path"],
                "size_original": i["original_size"], "size_new": i["new_size"],
                "saved": 0 if i["linked"] else i["original_size"] - i["new_size"],
                "created_at": i["created_at"],
                "status": i["status"], "note": i["note"],
                "held_present": i["held_present"], "new_present": i["new_present"],
                "linked": i["linked"],
                "locked": i["locked"], "redo_status": i["redo_status"],
                "redo_settings": {
                    "codec": job.codec if job and job.codec in _TARGETS else "hevc",
                    "encoder": job.encoder_id if job and job.codec in _TARGETS else "cpu",
                    "quality": job.options.quality if job else "balanced",
                    "quality_value": job.options.quality_value if job else None,
                    "output_bit_depth": job.options.output_bit_depth if job else None,
                    "speed": job.options.speed if job else "medium",
                },
            })
        untracked = data["untracked_files"]
        noun = "file" if untracked == 1 else "files"
        return {"configured": settings.review_dir is not None,
                "ready": bool(settings.review_ready) and data["ready"],
                "warning": settings.review_warning or data["warning"],
                "dir": settings.review_dir.as_posix() if settings.review_dir else None,
                "items": items, "count": data["count"], "bytes_waiting": data["bytes_waiting"],
                "untracked_files": untracked,
                "untracked_note": (
                    f"Forge has no active review entry for {untracked} {noun} in the waiting folder. "
                    "Those files are left in place." if untracked else "")}

    @router.post("/review/reset-marker")
    def review_reset_marker(req: ResetMarkerRequest | None = None) -> dict:
        res = state.review.reset_marker(bool(req and req.confirm))
        if not res.ok:
            raise review_error(res)
        return {"ok": True, "reason": res.reason}

    @router.post("/review/delete")
    def review_delete_many(req: ReviewDeleteManyRequest) -> dict:
        ids = check_ids(req.ids)
        for item_id in ids:
            state.compare.close(item_id)  # lets go of the file before it is deleted
        results = state.review.delete_many(ids, req.force)
        return {"deleted": sum(1 for r in results if r.ok),
                "results": [{"id": i, "ok": r.ok, "reason": r.reason}
                            for i, r in zip(ids, results)]}

    @router.post("/review/dismiss")
    def review_dismiss_many(req: ReviewDismissManyRequest) -> dict:
        ids = check_ids(req.ids)
        results = state.review.dismiss_many(ids)
        return {"removed": sum(1 for r in results if r.ok),
                "results": [{"id": i, "ok": r.ok, "reason": r.reason}
                            for i, r in zip(ids, results)]}

    @router.post("/review/restore")
    def review_restore_many(req: ReviewRestoreManyRequest) -> dict:
        ids = check_ids(req.ids)
        for item_id in ids:
            state.compare.close(item_id)
        results = state.review.restore_many(ids)
        return {"restored": sum(1 for r in results if r.ok),
                "results": [{"id": i, "ok": r.ok, "reason": r.reason}
                            for i, r in zip(ids, results)]}

    # ---- notifications ----------------------------------------------------
    def notifying(fn):
        try:
            return fn()
        except NotifyError as e:
            raise HTTPException(400, str(e)) from None

    @router.get("/notifications")
    def get_notifications() -> dict:
        return state.notify.settings()

    @router.put("/notifications/email")
    def put_mail(body: MailRequest, request: Request) -> dict:
        guard.require_super(request)
        notifying(lambda: state.notify.save_email(
            body.host, body.port, body.username, body.password, body.sender))
        return state.notify.settings()

    @router.post("/notifications/email/test")
    def test_mail() -> dict:
        return {"message": notifying(state.notify.test_email)}

    @router.put("/notifications/recipients")
    def put_recipient(body: RecipientRequest) -> dict:
        notifying(lambda: state.notify.save_recipient(body.model_dump()))
        return state.notify.settings()

    @router.delete("/notifications/recipients/{number}")
    def delete_recipient(number: str) -> dict:
        state.notify.remove(number)
        return state.notify.settings()

    @router.post("/notifications/recipients/{number}/test")
    def test_recipient(number: str) -> dict:
        return {"message": notifying(lambda: state.notify.test(number))}

    # ---- try first ------------------------------------------------------
    def sampling(fn):
        try:
            return fn()
        except SampleError as e:
            raise HTTPException(409, str(e)) from None

    @router.post("/samples")
    def sample_start(req: QueueRequest, request: Request) -> dict:
        user = request.state.user
        codec, resolved, encoder_id, options = checked_request(req)
        rows = selected_rows(resolved)
        row = next(iter(rows.values()), None)
        if (len(resolved) != 1 or resolved[0].is_dir() or row is None
                or row.video_codec == "unknown" or not inside_library(row.path)):
            raise HTTPException(400, "Choose one video to try.")
        notes = []
        if state.queue.stats()["jobs_running"]:
            notes.append("A conversion is running, so both will be slower.")
        playing = state.streams.status()[0]
        if playing:
            # the queue's "Waiting: something is playing on X." without the waiting
            notes.append("S" + playing.removeprefix("Waiting: s") + " A sample may affect it.")
        number = sampling(lambda: state.samples.start(
            Path(row.path), codec, encoder_id, _device_for(encoder_id), options,
            state.settings.threads, owner=user.id, owner_name=user.name,
            may_take=user.is_admin and req.take_over))
        return {"id": number, "notes": notes}

    def theirs(number: int, user) -> bool:
        """False for another person's sample (admins may see and close any)."""
        return user.is_admin or state.samples.owner(number) in (None, user.id)

    def own_sample(number: int, request: Request) -> None:
        user = request.state.user
        if not theirs(number, user):
            raise HTTPException(404, "That sample was not found.")
        state.samples.touch(number, user.id)

    @router.get("/samples")
    def sample_state(request: Request) -> dict:
        number = state.samples.current_id()
        if number is None or not theirs(number, request.state.user):
            return {"sample": None}
        state.samples.touch(number, request.state.user.id)
        return {"sample": state.samples.state()}

    @router.post("/samples/{number}/cancel")
    def sample_cancel(number: int, request: Request) -> dict:
        own_sample(number, request)
        state.samples.cancel(number)
        return {"ok": True}

    @router.delete("/samples/{number}")
    def sample_close(number: int, request: Request) -> dict:
        own_sample(number, request)
        state.samples.close(number)
        return {"ok": True}

    @router.post("/samples/{number}/clip")
    def sample_clip(number: int, req: ClipRequest, request: Request) -> dict:
        own_sample(number, request)
        sampling(lambda: state.samples.clip(number, req.index))
        return {"ok": True}

    @router.get("/samples/{number}/compare/{index}/{name}")
    def sample_file(number: int, index: int, name: str, request: Request):
        own_sample(number, request)
        side, _, kind = name.partition(".")
        found = sampling(lambda: state.samples.compare_path(number, index, side, kind))
        return FileResponse(found, headers={"Cache-Control": "no-store"},
                            media_type="image/png" if kind == "png" else "video/mp4")

    # ---- compare old and new -------------------------------------------
    def comparing(fn):
        try:
            return fn()
        except CompareError as e:
            raise HTTPException(409, str(e)) from None

    @router.post("/review/{item_id}/compare")
    def compare_open(item_id: int) -> dict:
        return comparing(lambda: state.compare.open(item_id))

    @router.delete("/review/{item_id}/compare")
    def compare_close(item_id: int) -> dict:
        state.compare.close(item_id)
        return {"ok": True}

    @router.post("/review/{item_id}/clip")
    def compare_clip(item_id: int, req: ClipRequest) -> dict:
        comparing(lambda: state.compare.clip(item_id, req.index))
        return {"ok": True}

    @router.get("/review/{item_id}/compare/{index}/{name}")
    def compare_file(item_id: int, index: int, name: str):
        side, _, kind = name.partition(".")
        found = comparing(lambda: state.compare.path(item_id, index, side, kind))
        return FileResponse(found, headers={"Cache-Control": "no-store"},
                            media_type="image/png" if kind == "png" else "video/mp4")

    @router.post("/review/{item_id}/dismiss")
    def review_dismiss(item_id: int) -> dict:
        res = state.review.dismiss(item_id)
        if not res.ok:
            raise review_error(res)
        return {"id": item_id, "ok": True, "reason": res.reason}

    @router.post("/review/{item_id}/lock")
    def review_lock(item_id: int, req: ReviewLockRequest) -> dict:
        res = state.review.set_locked(item_id, req.locked)
        if not res.ok:
            raise review_error(res)
        return {"id": item_id, "locked": req.locked}

    def checked_review_video(req: ReviewRedoRequest) -> JobOptions:
        codec = _codec(req.codec, _TARGETS)
        encoder_id = req.encoder.strip().lower()
        check_encoder(encoder_id, codec)
        video = check_speed(_options(speed=req.speed, quality=req.quality,
                                     quality_value=req.quality_value,
                                     output_bit_depth=req.output_bit_depth), encoder_id, codec)
        check_depth(video, encoder_id, codec)
        return JobOptions(codec, encoder_id, _device_for(encoder_id), video)

    @router.post("/review/{item_id}/test-encode")
    def review_test(item_id: int, req: ReviewTestRequest) -> dict:
        video = checked_review_video(req)
        preview_id = comparing(lambda: state.compare.preview(item_id, req.index, video.codec,
                                                              video.encoder_id, video.device,
                                                              video.convert, state.settings.threads))
        return {"id": preview_id, "index": req.index}

    @router.get("/review/{item_id}/test-encode")
    def review_test_state(item_id: int) -> dict:
        return comparing(lambda: state.compare.preview_state(item_id))

    @router.post("/review/{item_id}/redo")
    def review_redo(item_id: int, req: ReviewRedoRequest, request: Request) -> dict:
        video = checked_review_video(req)

        def enqueue(item):
            previous = state.db.job(item.job_id) if item.job_id is not None else None
            stored = previous.options if previous else ConvertOptions()
            if previous and stored.subs == "first":
                keep = stored.sub_langs
                if keep is not None:
                    keep = tuple(dict.fromkeys((*keep, *state.subs.languages())))
                stored = replace(stored, pack_subtitles=True, sub_langs=keep)
            options = replace(stored, quality=video.convert.quality, speed=video.convert.speed,
                              quality_value=video.convert.quality_value,
                              output_bit_depth=video.convert.output_bit_depth,
                              rename=False, unmonitor=False, move_subtitles=False, subs="off")
            user = request.state.user
            return state.queue.enqueue_redo(
                item, replace(video, convert=options),
                user.id, user.name)

        try:
            job_id = state.review.queue_redo(item_id, enqueue)
        except (RedoError, OSError) as e:
            raise HTTPException(409, str(e)) from None
        return {"job_id": job_id}

    @router.post("/review/{item_id}/delete")
    def review_delete(item_id: int, req: ReviewDeleteRequest | None = None) -> dict:
        state.compare.close(item_id)
        res = state.review.delete(item_id, bool(req and req.force))
        if not res.ok:
            raise review_error(res)
        return {"id": item_id, "ok": True, "reason": res.reason}

    @router.post("/review/{item_id}/restore")
    def review_restore(item_id: int) -> dict:
        state.compare.close(item_id)
        res = state.review.restore(item_id)
        if not res.ok:
            raise review_error(res)
        return {"id": item_id, "ok": True, "reason": res.reason}

    @router.get("/about")
    def about_info() -> dict[str, str]:
        return about.info()

    return router
