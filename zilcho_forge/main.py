from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, guard, hardware as hardware_mod, prefs, schedule, sysinfo
from .accounts import Accounts, AuthError
from .api import build_router, encoder_for
from .api_auth import build_auth_router
from .arr import ArrService
from .audio import AudioScan
from .autocheck import AutoCheck
from .compare import Comparer
from .config import Settings
from .db import Database
from .events import EventWatch
from .rules import RuleRunner
from .health import DamageCheck
from .jobqueue import JobQueue
from .notify import Notifier
from .review import ReviewService, configure_review_dir, review_status
from .samples import Sampler
from .services import HardwareCache, ScanManager
from .streaming import StreamWatch
from .subs import SubsService

APP_NAME = "Zilcho Forge Media"
WEB_DIR = Path(__file__).resolve().parent / "web"


def _restore_subs(db, subs, job_id) -> list[str]:
    job = db.job(job_id) if job_id is not None else None
    return subs.restored(job_id, Path(job.path)) if job else []


def connection_checks(arr, streams, subs) -> dict:
    return {**arr.checks(), **streams.checks(), **subs.checks()}


def create_app(settings: Settings, *, start_workers: bool = False,
               detect=hardware_mod.detect, system=sysinfo.read_system) -> FastAPI:
    # no automatic description pages: they would list every request to anyone
    app = FastAPI(title=APP_NAME, version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.settings = settings

    resolved = []
    for r in settings.library_roots:
        try:
            resolved.append(Path(r).resolve())
        except (OSError, RuntimeError, ValueError):
            resolved.append(Path(r))
    settings.library_roots = resolved
    configure_review_dir(settings)  # may raise ValueError with a plain message
    settings.config_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.config_dir / "forge.db")
    review_status(settings, db)  # first start: creates the waiting-folder marker
    app.state.accounts = Accounts(db, settings.config_dir)
    arr = ArrService(db)
    streams = StreamWatch(db)
    subs = SubsService(db, paused=lambda: queue.paused)

    def gate() -> str:
        """Why no job at all may start now. Single watched files are the queue's to skip."""
        return (schedule.waiting_reason(db)
                or ("" if prefs.load(db).convert_while_watching else streams.status()[0]))

    queue = JobQueue(db, settings, arr=arr, subs=subs, gate=gate, watching=streams)
    app.state.subs = subs
    app.state.streams = streams
    app.state.arr = arr
    app.state.db = db
    app.state.queue = queue
    app.state.hardware = HardwareCache(detect, system)
    app.state.review = ReviewService(db, settings, queue.startup_done,
                                     on_restored=lambda job_id: [
                                         *arr.restored(job_id), *_restore_subs(db, subs, job_id)])
    app.state.compare = Comparer(settings.temp_dir, app.state.review)
    app.state.compare.wipe()  # copies left from before a restart
    app.state.samples = Sampler(settings.temp_dir, db)
    app.state.samples.wipe()
    app.state.notify = Notifier(db, accounts=app.state.accounts.alert_entries)
    app.state.events = EventWatch(db, settings, app.state.notify,
                                  lambda: connection_checks(arr, streams, subs))
    app.state.damage = DamageCheck(db, settings, hold=lambda: schedule.waiting_reason(db))
    app.state.audio_scan = AudioScan(db, settings, hold=lambda: schedule.waiting_reason(db))
    app.state.scans = ScanManager(
        db, exclude=[settings.review_dir] if settings.review_dir else [])

    app.state.autocheck = AutoCheck(db, app.state.scans, lambda: list(settings.library_roots))
    app.state.rules = RuleRunner(
        db, settings, queue, app.state.scans,
        encoder_for=lambda *choice: encoder_for(app.state.hardware, *choice))

    @app.exception_handler(RequestValidationError)
    async def _bad_request(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "That request was not understood. Check the values and try again."},
                            status_code=400)

    @app.exception_handler(AuthError)
    async def _refused(request: Request, exc: AuthError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(Exception)
    async def _oops(request: Request, exc: Exception):
        return JSONResponse({"detail": "Something went wrong on the server. Try again."},
                            status_code=500)

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"name": APP_NAME, "version": __version__}

    app.include_router(build_router(app.state))
    app.include_router(build_auth_router(app.state))
    guard.install(app)

    @app.middleware("http")
    async def _revalidate_screen_files(request: Request, call_next):
        # without this a browser may keep using the previous version's files after an update
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    def screen(name: str) -> HTMLResponse:
        page = (WEB_DIR / name).read_text(encoding="utf-8")
        return HTMLResponse(page.replace("__VERSION__", __version__),
                            headers={"Cache-Control": "no-cache"})

    @app.get("/", include_in_schema=False)
    def index(request: Request):
        user = guard.authenticate(request)
        if user is None or user.must_change:
            return RedirectResponse("/signin", status_code=303)
        return screen("index.html")

    @app.get("/signin", include_in_schema=False)
    def sign_in_page() -> HTMLResponse:
        return screen("signin.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    if start_workers:
        if app.state.accounts.setup_needed():
            app.state.accounts.setup_code()  # into the log, ready for first sign-in
        queue.start()
        arr.start()
        subs.start()
        app.state.notify.start()
        app.state.events.start()
        app.state.rules.start()
        app.state.autocheck.start()

    return app
