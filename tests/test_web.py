import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from zilcho_forge.config import Settings
from zilcho_forge.main import create_app

WEB = Path(__file__).resolve().parent.parent / "zilcho_forge" / "web"


@pytest.fixture
def client(tmp_path):
    app = create_app(Settings(config_dir=tmp_path / "c", temp_dir=tmp_path / "t", library_roots=[]))
    return TestClient(app)


def test_index_served_and_has_glow_classes(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "Zilcho Forge Media" in r.text
    css = client.get("/static/style.css")
    assert css.status_code == 200
    for cls in (".glow-blue", ".glow-green", ".glow-yellow", ".glow-red"):
        assert cls in css.text
    assert client.get("/static/app.js").status_code == 200


def test_api_routes_still_win_over_static(client):
    assert client.get("/api/health").status_code == 200


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_app_js_passes_node_check():
    out = subprocess.run(["node", "--check", str(WEB / "app.js")], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr


def test_no_external_urls_in_front_end():
    for name in ("index.html", "style.css", "app.js"):
        text = (WEB / name).read_text(encoding="utf-8")
        text = text.replace("http://www.w3.org/2000/svg", "")  # SVG namespace is not a request
        assert not re.search(r"https?://", text), name


def test_no_innerhtml_assignment():
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert not re.search(r"\.(inner|outer)HTML\s*(=|\+=)", js)
    assert "insertAdjacentHTML" not in js
    assert "document.write" not in js


def test_no_inline_handlers():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"\son[a-z]+\s*=", html)
    assert "<script>" not in html


class _Regions(HTMLParser):
    def __init__(self):
        super().__init__()
        self.labelled = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("header", "nav", "main", "aside", "section") and (a.get("aria-label") or a.get("aria-labelledby")):
            self.labelled.append(tag)


def test_html_has_aria_labelled_regions():
    p = _Regions()
    p.feed((WEB / "index.html").read_text(encoding="utf-8"))
    for tag in ("header", "nav", "main", "aside"):
        assert tag in p.labelled, tag


def test_tooltips_are_keyboard_reachable():
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert "data-tip" in js or "dataset.tip" in js
    assert "tabindex" in js.lower() or "tabIndex" in js
    assert 'role", "tooltip"' in js or "role=tooltip" in js


def _js_function(name):
    js = (WEB / "app.js").read_text(encoding="utf-8")
    start = js.index(f"async function {name}(")
    return js[start:js.index("\n}\n", start)]


def test_hardware_and_scan_polls_survive_errors():
    hw = _js_function("loadHardware")
    assert "catch" in hw and "setTimeout(loadHardware" in hw
    scan = _js_function("pollScan")
    assert "catch" in scan and "scanFails" in scan and "setTimeout(pollScan" in scan


def test_offline_banner_and_in_place_lists():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert "The server cannot be reached. Showing the last information received." in html
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert "syncList(" in js and "replaceChildren(...d." not in js


class _Tabs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.by_id = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.by_id[a["id"]] = (tag, a)


def _tabs():
    p = _Tabs()
    p.feed((WEB / "index.html").read_text(encoding="utf-8"))
    return p.by_id


def test_waiting_tab_markup_has_roles_and_aria():
    ids = _tabs()
    for tab, panel in (("tab-library", "panel-library"), ("tab-review", "panel-review")):
        assert ids[tab][1]["role"] == "tab"
        assert ids[tab][1]["aria-controls"] == panel
        assert ids[panel][1]["role"] == "tabpanel"
        assert ids[panel][1]["aria-labelledby"] == tab
    assert ids["tab-library"][1]["aria-selected"] == "true"
    assert ids["tab-review"][1]["aria-selected"] == "false"
    assert ids["tab-library"][1]["tabindex"] == "0" and ids["tab-review"][1]["tabindex"] == "-1"
    assert "hidden" in ids["panel-review"][1]
    assert ids["tab-review"][0] == "button"
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert 'role="tablist"' in html and "review-badge" in html
    assert "Nothing is waiting. After a conversion, old videos show up here" in html
    assert "No waiting folder is set up, so old videos are kept next to the new ones as .original" in html
    assert "Delete Selected" in html and "Select All" in html


def test_waiting_page_is_wired_to_the_api():
    js = (WEB / "app.js").read_text(encoding="utf-8")
    for needle in ('"/api/review"', '"/api/review/" + i.id + "/delete"', '"/api/review/delete"',
                   '"/api/review/" + item.id + "/restore"', '/api/review/reset-marker',
                   "#review", "ArrowRight", "Delete Anyway",
                   "I have checked the new video is safe in my library",
                   "Delete Original", "Restore Original",
                   "This permanently deletes the old video from the waiting folder",
                   "The old video goes back to the library and the new one is removed."):
        assert needle in js, needle
    assert "{ confirm: true }" in js


def test_restore_never_sends_force():
    js = (WEB / "app.js").read_text(encoding="utf-8")
    start = js.index("async function onReviewRestore(")
    body = js[start:js.index("\n}\n", start)]
    assert "force" not in body.replace("never sends force", "")
    assert "/restore" in body
    # force is only ever sent for delete
    for m in re.finditer(r"force: true", js):
        assert "/delete" in js[max(0, m.start() - 200):m.start()]


def test_library_text_explains_where_the_old_video_goes():
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert "moved to the waiting folder" in js
    assert "kept next to the new one as .original" in js
    assert "/api/settings" in js and "review_ready" in js
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert "original-note" in html


def test_health_page_scan_controls_and_switches_are_labelled():
    ids = _tabs()
    assert ids["tab-health"][1]["aria-controls"] == "panel-health"
    assert ids["panel-health"][1]["role"] == "tabpanel" and "hidden" in ids["panel-health"][1]
    for control in ("scan-pause", "scan-cancel", "damage-where", "damage-again", "damage-start",
                    "damage-pause", "damage-cancel", "report-sections", "savings-freed",
                    "savings-waiting", "opt-gpu-decode", "opt-quality"):
        assert control in ids, control
    js = (WEB / "app.js").read_text(encoding="utf-8")
    for tab in ("review", "settings", "history", "health"):  # each tab opens from its address
        assert f'location.hash === "#{tab}"' in js and f'h === "#{tab}-main"' in js, tab


def test_names_schedule_media_and_compare_controls_exist():
    ids = _tabs()
    for control in ("name-group", "name-id", "names-save", "relabel-show", "relabel-go",
                    "sched-on", "sched-grid", "sched-all", "sched-none", "sched-save",
                    "media-forms", "compare-dialog", "compare-slider", "compare-clip",
                    "clip-original", "clip-new", "compare-close"):
        assert control in ids, control
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert html.count("playsinline muted") == 4  # clips never start with sound
    assert "H265.ZilchoLabs" not in html


def test_rules_and_zilcho_subs_controls_exist():
    ids = _tabs()
    assert ids["tab-rules"][1]["aria-controls"] == "panel-rules"
    assert ids["panel-rules"][1]["role"] == "tabpanel" and "hidden" in ids["panel-rules"][1]
    for control in ("rules-add", "rules-save", "rules-run", "rules-free", "rules-list",
                    "subs-form", "subs-url", "subs-key", "subs-langs", "subs-test", "subs-pick"):
        assert control in ids, control
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert 'location.hash === "#rules"' in js and 'h === "#rules-main"' in js


def test_delete_original_option_is_gone():
    for name in ("index.html", "app.js"):
        text = (WEB / name).read_text(encoding="utf-8").lower()
        for phrase in ("delete-original", "delete_original", "delete the original",
                       "deleted right away"):
            assert phrase not in text, (name, phrase)


def test_conversion_options_are_labelled_controls():
    ids = _tabs()
    for control in ("speed-range", "quality-range", "pack-subs", "move-subs", "level-audio",
                    "boost-pick", "encoder-pick", "set-gpu", "set-codec", "set-speed",
                    "set-quality", "set-pack", "set-level", "set-boost", "set-audio-all",
                    "set-subs-all", "set-audio-clear", "set-subs-clear", "set-audio-every",
                    "set-subs-every", "opt-while-watching",
                    "now-watching", "now-list", "opt-auto-scan",
                    "hide-done", "hidden-note"):
        assert control in ids, control
    for control in ("set-audio-clear", "set-subs-clear", "set-audio-every",
                    "set-subs-every"):  # never saves the form by itself
        assert ids[control][1]["type"] == "button", control
    html = (WEB / "index.html").read_text(encoding="utf-8")
    for control in ("speed-range", "quality-range", "boost-pick", "encoder-pick"):
        assert f'for="{control}"' in html, control
    assert "Slower usually means a smaller file at the same quality." in html
    assert "Atmos" in html
    assert ids["tab-settings"][1]["aria-controls"] == "panel-settings"
    assert ids["panel-settings"][1]["role"] == "tabpanel" and "hidden" in ids["panel-settings"][1]
    js = (WEB / "app.js").read_text(encoding="utf-8")
    for needle in ('"/api/defaults"', '"/api/queue/tracks"', "aria-valuetext",
                   "not expected to get smaller", "has no speed setting"):
        assert needle in js, needle


def test_help_bubble_explains_graphics_choice_in_both_places():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    words = ("Graphics features work if your processor has built-in graphics, or the computer "
             "has a graphics card (and Forge is allowed to use it).")
    assert html.count(words) == 2
    assert html.count("Processor only: slower, but smaller files at similar quality.") == 2
    # beside the tick, not inside its label: tapping the "?" must not flip the tick
    row = html[html.index('id="set-gpu"'):]
    assert row.index("</label>") < row.index('class="tip"')
    js = (WEB / "app.js").read_text(encoding="utf-8")
    start = js.index("function upgradeTips(")
    tips = js[start:js.index("\n}\n", start)]
    assert '"click"' in tips and "preventDefault" in tips and "t.focus()" in tips


def test_sliders_have_step_marks_and_stay_stepped():
    ids = _tabs()
    html = (WEB / "index.html").read_text(encoding="utf-8")
    for name in ("speed", "quality"):
        assert ids[f"{name}-ticks"][1]["aria-hidden"] == "true"
    assert 'id="speed-range" min="0" max="4" step="1"' in html
    assert 'id="quality-range" min="14" max="36" step="1"' in html
    for word in ("Faster", "Slower", "Smaller file", "Better picture"):
        assert f"<span>{word}</span>" in html


def test_computer_and_recommendation_are_on_the_settings_page():
    ids = _tabs()
    for control in ("computer-list", "recommend", "recommend-text", "recommend-why",
                    "recommend-fill", "recommend-note"):
        assert control in ids, control
    js = (WEB / "app.js").read_text(encoding="utf-8")
    start = js.index("function fillRecommended(")
    fill = js[start:js.index("\n}\n", start)]
    assert "api(" not in fill and "post(" not in fill and "saveSettings" not in fill


def test_version_is_shown_and_screen_files_are_never_stale(client):
    from zilcho_forge import __version__
    page = client.get("/")
    assert f"Zilcho Forge Media v{__version__}" in page.text
    assert "__VERSION__" not in page.text
    assert page.headers["cache-control"] == "no-cache"
    for name in ("app.js", "style.css"):
        assert f"/static/{name}?v={__version__}" in page.text
        assert client.get(f"/static/{name}?v={__version__}").headers["cache-control"] == "no-cache"


def test_changelog_names_the_current_version():
    from zilcho_forge import __version__
    root = WEB.parent.parent
    assert f"## {__version__} (" in (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "CHANGELOG.md" in (root / "VERSIONING.md").read_text(encoding="utf-8")


def test_tabs_are_named_and_the_waiting_tab_stands_out_when_full():
    ids = _tabs()
    for tab, panel in (("tab-review", "panel-review"), ("tab-history", "panel-history")):
        assert ids[tab][1]["aria-controls"] == panel and ids[panel][1]["role"] == "tabpanel"
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert ">Waiting to Delete <span" in html and ">History</button>" in html
    assert "Waiting to delete" not in html
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert 'classList.toggle("attention"' in js and "Waiting to delete" not in js
    assert ".tab.attention" in (WEB / "style.css").read_text(encoding="utf-8")


def test_queue_controls_and_back_button_are_wired():
    ids = _tabs()
    for control in ("queue-clear-btn", "queue-all", "queue-top", "queue-up", "queue-down",
                    "queue-bottom", "queue-remove", "back-btn", "history-list"):
        assert control in ids, control
    js = (WEB / "app.js").read_text(encoding="utf-8")
    for needle in ('"/api/queue/move"', '"/api/queue/remove"', '"/api/queue/clear"',
                   '"/api/history"', "The file being converted now continues."):
        assert needle in js, needle


def test_renaming_and_connections_are_wired():
    ids = _tabs()
    for control in ("rename-pick", "unmonitor-pick", "set-rename", "set-unmonitor",
                    "conn-sonarr-url", "conn-sonarr-key", "conn-radarr-url", "conn-radarr-key"):
        assert control in ids, control
    for app in ("sonarr", "radarr"):
        assert ids[f"conn-{app}-key"][1]["type"] == "password"
    js = (WEB / "app.js").read_text(encoding="utf-8")
    for needle in ('"/api/connections"', '"/api/queue/preview"', '"/test"'):
        assert needle in js, needle


def test_waiting_polls_only_while_visible():
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert 'state.tab === "review"' in js and "refreshReviewSoon(10000)" in js
    assert "clearTimeout(reviewTimer)" in js


def test_index_still_served_with_waiting_tab(client):
    r = client.get("/")
    assert r.status_code == 200 and 'id="tab-review"' in r.text


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_waiting_page_logic_in_fake_browser():
    out = subprocess.run(["node", str(WEB.parent.parent / "tests" / "web_logic_check.js"),
                          str(WEB / "app.js")], capture_output=True, text=True)
    assert out.returncode == 0 and "ok" in out.stdout, out.stderr


def test_skip_links_and_texts():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert 'id="review-main"' in html and 'id="skip-link"' in html
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert "set aside as Missing" in js
    assert "when its file is back in the folder it was moved to" in js
    assert 'aria-busy' in js
    readme = (WEB.parent.parent / "README.md").read_text(encoding="utf-8")
    assert "-v <waiting folder>:/review" in readme
    assert "Always map the waiting folder to a real folder" in readme
    xml = (WEB.parent.parent / "unraid" / "zilcho-forge.xml").read_text(encoding="utf-8")
    assert "Always map the waiting folder to a real folder" in xml


def test_notification_controls_exist():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    for control in ("mail-form", "mail-host", "mail-port", "mail-user", "mail-password",
                    "mail-test", "notify-list", "notify-add"):
        assert f'id="{control}"' in html, control
    assert 'type="password" id="mail-password"' in html
    assert "create an app password in your Google account" in html


# ---- sign-in page ------------------------------------------------------------
@pytest.mark.real_sign_in
def test_signed_out_visitors_get_the_sign_in_page(client):
    r = client.get("/", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (303, "/signin")
    page = client.get("/signin")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert "__VERSION__" not in page.text and "signin.js?v=" in page.text
    for name in ("signin.js", "net.js"):
        assert client.get("/static/" + name).status_code == 200


@pytest.mark.real_sign_in
def test_a_temporary_password_keeps_you_on_the_sign_in_page(client):
    accounts = client.app.state.accounts
    client.post("/api/auth/setup", json={
        "code": accounts.setup_code(), "username": "boss", "password": "Super Secret!9"})
    assert client.get("/", follow_redirects=False).status_code == 200
    _, temp = accounts.add(accounts.people()[0], "sam", "Sam", "user")
    client.post("/api/auth/sign-in", json={"username": "sam", "password": temp})
    assert client.get("/", follow_redirects=False).status_code == 303


@pytest.mark.parametrize("name", ["signin.html", "signin.js", "net.js", "pwmeter.js"])
def test_sign_in_files_keep_the_front_end_rules(name):
    text = (WEB / name).read_text(encoding="utf-8")
    assert not re.search(r"https?://", text)
    assert not re.search(r"\.(inner|outer)HTML\s*(=|\+=)|insertAdjacentHTML|document\.write", text)
    assert not re.search(r"<[^>]*\son[a-z]+\s*=", text)


def test_every_sign_in_field_has_a_label():
    html = (WEB / "signin.html").read_text(encoding="utf-8")
    fields = re.findall(r'<input[^>]*\bid="([^"]+)"', html)
    assert fields
    for field in fields:
        assert f'for="{field}"' in html, field
    for wanted in ("username", "current-password", "new-password", "one-time-code"):
        assert f'autocomplete="{wanted}"' in html
    assert "Ask an admin to reset your password." in html


# ---- accounts and roles on the screen ---------------------------------------------
class _Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.by_id = {}

    def handle_starttag(self, tag, attrs):
        found = dict(attrs)
        if "id" in found:
            self.by_id[found["id"]] = found


ADMIN_ONLY = ["tab-rules", "tab-settings", "panel-rules", "panel-settings", "pause-btn",
              "queue-clear-btn", "queue-top", "queue-up", "queue-down", "queue-bottom",
              "scan-pause", "scan-cancel", "damage-controls", "review-delete-sel",
              "review-remove-sel", "review-select-all", "review-clear-sel", "review-reset-btn"]


def page_tags():
    tags = _Tags()
    tags.feed((WEB / "index.html").read_text(encoding="utf-8"))
    return tags.by_id


@pytest.mark.parametrize("name", ADMIN_ONLY)
def test_admin_controls_are_marked(name):
    assert "data-admin" in page_tags()[name], name


def test_users_keep_what_they_may_use():
    tags = page_tags()
    for name in ("tab-account", "panel-account", "queue-remove", "retry-btn", "scan-btn",
                 "try-btn", "start-btn"):
        assert "data-admin" not in tags[name], name
    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert "body.role-user [data-admin] { display: none !important; }" in css


def test_account_script(client):
    assert client.get("/static/account.js").status_code == 200
    text = (WEB / "account.js").read_text(encoding="utf-8")
    assert not re.search(r"https?://", text.replace("http://www.w3.org/2000/svg", ""))
    assert not re.search(r"\.(inner|outer)HTML\s*(=|\+=)|insertAdjacentHTML|document\.write", text)
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert "account.js?v=" in html
    ids = set(page_tags())
    used = set(re.findall(r'\$\("([a-z0-9-]+)"\)', text))
    assert used and used <= ids, used - ids


def test_every_account_field_has_a_label():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    for name in re.findall(r'<input[^>]*\bid="((?:me|people|new|address)-[a-z0-9-]+)"', html):
        labelled = f'for="{name}"' in html or re.search(
            r'<label[^>]*>(?:(?!</label>).)*id="' + name + '"', html, re.S)
        assert labelled, name


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_account_js_passes_node_check():
    for name in ("account.js", "signin.js", "net.js", "pwmeter.js"):
        out = subprocess.run(["node", "--check", str(WEB / name)], capture_output=True, text=True)
        assert out.returncode == 0, out.stderr


def test_password_meters_present_everywhere_a_password_is_chosen():
    signin = (WEB / "signin.html").read_text(encoding="utf-8")
    for meter in ("setup-meter", "change-meter", "reset-meter"):
        assert f'id="{meter}"' in signin, meter
    index = (WEB / "index.html").read_text(encoding="utf-8")
    assert 'id="me-pw-meter"' in index


def test_waiting_rows_keep_their_shape_for_users():
    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert "body.role-user .rv { grid-template-columns: minmax(0, 1fr) auto; }" in css


def test_now_watching_is_as_wide_as_the_rest_of_the_page():
    css = (WEB / "style.css").read_text(encoding="utf-8")
    rules = {line.split(" {")[0]: line for line in css.splitlines() if " {" in line}
    assert "max-width: 1500px" in rules[".topbar"]
    panel = rules[".now-watching"]
    assert "max-width: 1500px" in panel and "margin: 0 auto 14px" in panel


def test_about_and_licences_dialog_and_api(client):
    ids = _tabs()
    for control in ("about-btn", "about-dialog", "about-summary", "about-notices",
                    "about-license", "about-ffmpeg", "about-close"):
        assert control in ids, control
    r = client.get("/api/about")
    assert r.status_code == 200
    body = r.json()
    assert body["author"] == "Zilcho Labs"
    assert "GPL-3.0-or-later" in body["license"]
    assert "GNU GENERAL PUBLIC LICENSE" in body["license_text"]
    assert "FFmpeg 8.1.3" in body["notices_text"]


def test_compare_on_picture_slider_side_by_side_and_ui_polish():
    ids = _tabs()
    for control in ("compare-mode-slider", "compare-mode-side", "sample-mode-slider",
                    "sample-mode-side", "convert-summary", "convert-toggle", "convert-fields",
                    "folder-search", "queue-head-count", "settings-nav"):
        assert control in ids, control
    assert "hidden" in ids["convert-fields"][1]
    assert ids["compare-slider"][1]["class"] == "compare-overlay-slider"
    assert ids["sample-slider"][1]["class"] == "compare-overlay-slider"
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert html.count('class="compare-handle"') == 2
    assert html.count('class="legend-btn"') == 5
    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert ".compare-stage.side-by-side" in css
    assert ".compare-overlay-slider" in css
