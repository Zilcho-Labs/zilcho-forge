// Loads zilcho_forge/web/app.js in a fake browser and checks the waiting-page rules.
// Run by tests/test_web.py: node tests/web_logic_check.js <path to app.js>
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

function stub() {
  const f = function () {};
  return new Proxy(f, {
    get(_t, k) {
      if (k === "then") return undefined;
      if (k === Symbol.toPrimitive) return () => "";
      if (k === "children") return [];
      if (k === "length") return 0;
      return stub();
    },
    set() { return true; },
    apply() { return stub(); },
    construct() { return stub(); },
  });
}

const ctx = vm.createContext({
  document: stub(), window: stub(), history: stub(), matchMedia: () => stub(), URL,
  location: { hash: "" },
  fetch: () => Promise.reject(new Error("offline")),
  setTimeout: () => 0, clearTimeout: () => {}, console,
});
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx);

const calls = [];
ctx.post = async (path, body) => {
  calls.push([path, body]);
  if (ctx.__failFirst && !(body && body.force)) {
    throw new Error("The new video is not where it was left (it may have been renamed).");
  }
  return { ok: true };
};
ctx.refreshReview = async () => {};
ctx.refreshQueue = async () => {};
vm.runInContext('state.review = { ready: true, items: [] }', ctx);

(async () => {
  // restore: confirmed, and never any force
  ctx.askReview = async () => ({ go: true, checked: true });
  await ctx.onReviewRestore({ id: 7, name: "a.mp4" });
  assert.deepStrictEqual(calls.map((c) => c[0]), ["/api/review/7/restore"]);
  assert.ok(!JSON.stringify(calls).includes("force"));

  // delete when the new video is missing: no force unless the box is ticked
  calls.length = 0;
  ctx.__failFirst = true;
  const answers = [{ go: true, checked: false }, { go: true, checked: false }];
  ctx.askReview = async () => answers.shift();
  await ctx.onReviewDelete([{ id: 3, name: "b.mp4" }]);
  assert.ok(!JSON.stringify(calls).includes("force"), "force sent without the tick");

  calls.length = 0;
  const ok = [{ go: true, checked: false }, { go: true, checked: true }];
  ctx.askReview = async () => ok.shift();
  await ctx.onReviewDelete([{ id: 3, name: "b.mp4" }]);
  assert.strictEqual(JSON.stringify(calls[0]), JSON.stringify(["/api/review/3/delete", {}]));
  assert.strictEqual(JSON.stringify(calls[1]), JSON.stringify(["/api/review/3/delete", { force: true }]));

  // cancelling the first confirm sends nothing
  calls.length = 0;
  ctx.askReview = async () => ({ go: false, checked: false });
  await ctx.onReviewDelete([{ id: 3, name: "b.mp4" }]);
  assert.strictEqual(calls.length, 0);
  // remove from list: only after a confirm, and only through the record-only address
  calls.length = 0;
  ctx.__failFirst = false;
  const gone = { id: 4, name: "c.mp4", status: "missing" };
  ctx.askReview = async () => ({ go: false, checked: false });
  await ctx.onReviewRemove([gone]);
  assert.strictEqual(calls.length, 0);
  ctx.askReview = async () => ({ go: true, checked: false });
  ctx.post = async (path, body) => { calls.push([path, body]); return { removed: 1, results: [{ id: 4, ok: true }] }; };
  await ctx.onReviewRemove([gone]);
  assert.strictEqual(JSON.stringify(calls), JSON.stringify([["/api/review/dismiss", { ids: [4] }]]));

  // missing rows can be ticked for removal, never for delete
  assert.strictEqual(ctx.reviewKind(gone), "remove");
  assert.strictEqual(ctx.reviewKind({ status: "waiting", held_present: true }), "waiting");
  assert.strictEqual(ctx.reviewKind({ status: "waiting", held_present: false }), "");

  calls.length = 0;
  vm.runInContext(`state.review.items = [
    { id: 1, status: "waiting", held_present: true, locked: true },
    { id: 2, status: "waiting", held_present: true, redo_status: "queued" },
    { id: 3, status: "waiting", held_present: true },
  ]`, ctx);
  ctx.post = async (path, body) => {
    calls.push([path, body]);
    return { deleted: 0, results: [{ id: 3, ok: false, reason: "The new video is missing." }] };
  };
  await ctx.onReviewDeleteAll();
  assert.strictEqual(JSON.stringify(calls), JSON.stringify([["/api/review/delete", { ids: [3] }]]));

  // values made inside the page have their own Array type, so compare them as text
  const same = (a, b) => assert.strictEqual(JSON.stringify(a), JSON.stringify(b));

  // speeds: only the offered steps, and the nearest one to what was asked for
  const hw = { ready: true, encoders: [
    { id: "cpu", speeds: ["veryfast", "fast", "medium", "slow", "veryslow"] },
    { id: "qsv", speeds: ["medium", "veryslow", "fast"] },
    { id: "vaapi", speeds: [] },
  ] };
  same(ctx.offeredSpeeds(hw, "qsv"), ["fast", "medium", "veryslow"]);
  same(ctx.offeredSpeeds(hw, "vaapi"), []);
  assert.strictEqual(ctx.offeredSpeeds(null, "cpu").length, 5);
  assert.strictEqual(ctx.nearestSpeed("veryfast", ["fast", "medium"]), "fast");
  assert.strictEqual(ctx.nearestSpeed("slow", ["fast", "medium", "veryslow"]), "medium");
  assert.strictEqual(ctx.nearestSpeed("veryslow", []), "medium");

  // languages
  const summary = {
    audio: [{ language: "eng", files: 2 }, { language: "jpn", files: 1 }],
    subtitles: [{ language: "eng", files: 2 }],
    subtitle_files: [{ language: "fre", files: 1 }], unscanned: 0,
  };
  same(ctx.languageRows(summary, false).subs.map((r) => r.language), ["eng"]);
  same(ctx.languageRows(summary, true).subs.map((r) => r.language), ["eng", "fre"]);
  const audio = ctx.languageRows(summary, false).audio;
  same(ctx.keepList(audio, null, {}, 0), { keep: null, dropped: [] });
  same(ctx.keepList(audio, ["eng"], {}, 0), { keep: ["eng"], dropped: ["jpn"] });
  same(ctx.keepList(audio, ["eng"], { jpn: true }, 0), { keep: null, dropped: [] });
  same(ctx.keepList(audio, null, { eng: false, jpn: false }, 0), { keep: [], dropped: ["eng", "jpn"] });
  // unchecked files: nothing may be dropped, because their languages cannot be shown
  same(ctx.keepList(audio, ["eng"], { jpn: false }, 3), { keep: null, dropped: [] });
  assert.strictEqual(ctx.langName("und"), "Unknown");
  assert.strictEqual(ctx.langName("fre"), "French");

  // dropping dragged jobs: before the target going up, after it going down
  const q = [1, 2, 3, 4];
  same(ctx.dropMove(q, [3], 1), { where: "before", before: 1 });
  same(ctx.dropMove(q, [1], 3), { where: "before", before: 4 });
  same(ctx.dropMove(q, [2], 4), { where: "bottom" });
  same(ctx.dropMove(q, [1, 2], 3), { where: "before", before: 4 });
  assert.strictEqual(ctx.dropMove(q, [2], 2), null);
  assert.strictEqual(ctx.dropMove(q, [2], 99), null);
  assert.strictEqual(ctx.historyText({ status: "cancelled" }), "Removed from the queue");
  assert.strictEqual(ctx.historyText({ status: "done", codec: "hevc", original: "waiting" }),
    "Converted to H.265 · Original waiting to be deleted");

  same(ctx.renameNotes({ renamed: 3, unchanged: 1, examples: [{ name: "a.mp4", new_name: "b.mkv" }] }),
    ["a.mp4 → b.mkv", "and 2 more.", "1 file keeps its name because the title cannot be read safely."]);

  // slider marks: one per step, ends included; a single step needs none
  same(ctx.tickFractions(5), [0, 0.25, 0.5, 0.75, 1]);
  same(ctx.tickFractions(3), [0, 0.5, 1]);
  same(ctx.tickFractions(1), []);

  // the computer, in plain words, saying what could not be read
  same(ctx.computerLines({ processor: "Intel i5-10400", threads: 8, graphics_checked: true,
    graphics: [{ maker: "Intel", name: null, usable: true }] }), [
    "Processor: Intel i5-10400 (8 threads).",
    "Graphics: Intel (the exact model name could not be read)."]);
  same(ctx.computerLines({ processor: null, threads: null, graphics_checked: false, graphics: [] }), [
    "Processor: its name could not be read.",
    "Graphics: could not be checked from inside the app."]);
  const none = ctx.computerLines({ processor: "x", threads: 1, graphics_checked: true, graphics: [] });
  assert.strictEqual(none[0], "Processor: x (1 thread).");
  assert.ok(none[1].startsWith("Graphics: none could be seen from inside the app."));
  const blocked = ctx.computerLines({ processor: "x", threads: 8, graphics_checked: true, graphics: [
    { maker: "AMD", name: null, usable: false }, { maker: "NVIDIA", name: "RTX 3080", usable: false },
    { maker: null, name: null, usable: true }] });
  assert.ok(blocked[1].endsWith("Forge has not been given access to it. Add /dev/dri to the container to use it."));
  assert.ok(blocked[2].startsWith("Graphics: NVIDIA RTX 3080.") && blocked[2].includes("NVIDIA runtime"));
  assert.strictEqual(blocked[3], "Graphics: a graphics device (its maker could not be recognised).");
  const virtual = ctx.computerLines({ processor: "x", threads: 8, graphics_checked: true,
    graphics: [{ maker: null, name: null, usable: false }] });
  assert.ok(!virtual[1].includes("/dev/dri"));
  same(ctx.computerLines(null), []);

  assert.strictEqual(ctx.recommendText({ use_gpu: true, codec: "hevc", speed: "medium", quality: "balanced" }),
    "Graphics chip or card, H.265, Medium speed, Balanced quality.");
  assert.strictEqual(ctx.recommendText({ use_gpu: false, codec: "h264", speed: "fast", quality: "balanced" }),
    "Processor only, H.264, Fast speed, Balanced quality.");

  // Start: the choices are sent, and nothing about deleting the original
  const made = {};
  const fake = (id) => made[id] || (made[id] = {
    id, value: "", checked: false, disabled: false, hidden: false, textContent: "", open: false,
    dataset: {}, options: [], returnValue: "go",
    replaceChildren() {}, append() {}, setAttribute() {}, showModal() {},
    addEventListener(_n, fn) { setImmediate(() => { this.returnValue = "go"; fn(); }); },
  });
  ctx.document = {
    getElementById: fake, querySelectorAll: () => [], body: fake("body"),
    createElement: () => fake("new" + Math.random()), createTextNode: (t) => ({ nodeType: 3, t }),
  };
  fake("codec-pick").value = "hevc";
  fake("pack-subs").checked = true;
  fake("move-subs").checked = true;
  fake("level-audio").checked = false;
  fake("boost-pick").value = "low";
  vm.runInContext('state.settings = { review_dir: "/review", review_ready: true };' +
    'state.defaults = Object.assign({}, state.defaults, { audio_langs: ["eng"] });' +
    'state.box = { speed: "slow", quality: "better", audio: {}, subs: {} }; state.hardware = null;', ctx);
  ctx.summarize = () => ({ count: 1, saved: 10, size: 100, codec: "hevc", it: { paths: ["/m/a.mkv"] } });
  ctx.matchMedia = () => ({ matches: false });
  ctx.refreshAll = async () => {};
  ctx.applyDefaults = () => {};
  ctx.toast = () => {};
  calls.length = 0;
  ctx.post = async (path, body) => {
    calls.push([path, body]);
    return path === "/api/queue/tracks" ? summary : { queued: 1, skipped: 0 };
  };
  await ctx.onStart();
  const sent = calls.find((c) => c[0] === "/api/queue")[1];
  same(sent, { paths: ["/m/a.mkv"], codec: "hevc", encoder: "cpu", priority: 0,
    speed: "slow", quality: "better", audio_langs: ["eng"], sub_langs: null,
    pack_subtitles: true, move_subtitles: true, level_audio: false, boost: "low", rename: false, unmonitor: false, subs: "off" });

  // the languages cannot be checked and some are meant to be left out: nothing is started
  calls.length = 0;
  ctx.post = async (path, body) => { calls.push([path, body]); throw new Error("offline"); };
  await ctx.onStart();
  same(calls.map((c) => c[0]), ["/api/queue/tracks"]);
  // stage labels, scores, scan text and short paths
  const stage = (s, codec) => ctx.jobStageText({ stage: s, codec }, "H.265", 40);
  same(stage("converting", "hevc"), "Converting to H.265: 40%");
  same(stage("", "hevc"), "Converting to H.265: 40%");
  same(stage("checking", "hevc"), "Checking the new video: 40%");
  same(stage("scoring", "hevc"), "Scoring the picture quality: 40%");
  same(stage("checking_audio", "copy"), "Checking audio volume: 40%");
  same(stage("saving", "copy"), "Saving to your library: 40%");
  same(stage("converting", "copy"), "Updating audio & tracks: 40%");
  same(ctx.qualityText({ quality: 95.6, quality_note: "Excellent" }), "Picture quality: Excellent (96 of 100)");
  same(ctx.qualityText({ quality: null, quality_note: "Not scored: HDR video" }), "Not scored: HDR video");
  same(ctx.qualityText({}), "");
  same(ctx.scanText({ paused: true, files: 1 }), "Scan paused: 1 file checked.");
  same(ctx.scanText({ files: 2, current: "/media/a/b.mkv" }), "Scanning: 2 files checked (b.mkv)");
  vm.runInContext('state.roots = ["/media"]', ctx);
  same(ctx.shortPath("/media/tv/a.mkv"), "tv/a.mkv");
  same(ctx.shortPath("/mediaX/a.mkv"), "/mediaX/a.mkv");
  same(ctx.damageText({ running: true, waiting: true, done: 1, total: 3 }), "Waiting for the current conversion to finish. 1 of 3 files done.");
  same(ctx.damageText({ running: false, checked: 0, problem_count: 0 }).trim(), "No files have been checked yet.");
  same(ctx.audioCheckText({ running: false, checked: 5, quiet_count: 2, threshold_lufs: -22 }), "5 files checked so far. 2 quiet videos found (below -22 LUFS).");
  // schedule grid, compare times and the queue's explanation
  const empty = Array(7).fill("0".repeat(24));
  const one = ctx.setHour(empty, 2, 0, true);
  same(one[2], "1" + "0".repeat(23));
  same(one[1], empty[1]);
  same(ctx.toggleDay(one, 2)[2], "1".repeat(24));
  same(ctx.toggleDay(ctx.toggleDay(one, 2), 2)[2], "0".repeat(24));
  same([ctx.hourLabel(0), ctx.hourLabel(12), ctx.hourLabel(23)], ["12 AM", "12 PM", "11 PM"]);
  same([ctx.momentText(5), ctx.momentText(605), ctx.momentText(3725)], ["0:05", "10:05", "1:02:05"]);
  same(ctx.queueStateText({ paused: false, waiting_reason: "Waiting: x.", server_warnings: ["Plex could not be reached."] }),
    "Waiting: x. Plex could not be reached.");
  same(ctx.queueStateText({}), "");
  same(ctx.damageText({ running: true, hold_reason: "Waiting for the schedule: starts today at 1:00 AM.", done: 0, total: 2 }),
    "Waiting for the schedule: starts today at 1:00 AM. 0 of 2 files done.");
  // widescreen labels, rule order and waiting text
  same([[3840, 1600], [1920, 800], [1920, 1080], [1280, 534], [720, 576], [640, 352]].map((s) => ctx.resolutionLabel(...s)),
    ["4K", "1080p", "1080p", "720p", "576p", "480p"]);
  same(ctx.moveRule(["a", "b", "c"], 2, -1), ["a", "c", "b"]);
  same(ctx.moveRule(["a", "b"], 0, -1), ["a", "b"]);
  same(ctx.newRule().enabled, false);
  same(ctx.newRule().wait_days, 7);
  same(ctx.waitingText({ subs: "first", subs_state: "waiting" }, "H.265"), "Waiting for subtitles from Zilcho Subs");
  same(ctx.waitingText({ subs: "first", subs_state: "failed" }, "H.265"), "Waiting to convert to H.265");
  // try first: only for exactly one video, and plain words about size
  const files = [{ path: "/m/a.mkv", video_codec: "h264" }, { path: "/m/b.mkv", video_codec: "unknown" }];
  same(ctx.tryPath(new Set(["/m/a.mkv"]), files), "/m/a.mkv");
  same([new Set(), new Set(["/m"]), new Set(["/m/b.mkv"]), new Set(["/m/a.mkv", "/m/b.mkv"])].map((s) => ctx.tryPath(s, files)), ["", "", "", ""]);
  same(ctx.sampleSaving(100, 120), "The new file may be bigger than this one.");
  assert.ok(ctx.sampleSaving(4e9, 1e9).endsWith("(75%)."));
  same(ctx.sampleScore({ quality: 94.6, rating: "Excellent" }), "Picture score of the samples: 95 out of 100 (Excellent).");
  same(ctx.sampleScore({ quality: null, rating: "" }), "");
  same([0, 1, 2].map((index) => ctx.sampleMomentText({ index }, 3)), ["Start", "Middle", "End"]);
  same(ctx.sampleMomentText({ index: 0 }, 1), "Whole video");
  // size estimate wording
  const sv = (o) => Object.assign({ saved_bytes: 2e9, low_saved: 1e9, high_saved: 3e9, based_on: 0, sampled: false }, o);
  assert.ok(/^Could save .+ to .+$/.test(ctx.savingsText(sv({}))));
  assert.ok(ctx.savingsText(sv({ low_saved: 2e9, high_saved: 2e9 })).startsWith("Could save about "));
  same(ctx.savingsText(sv({ saved_bytes: 0, low_saved: 0, high_saved: 0 })), "Nothing to save");
  same(ctx.savingsText(sv({ saved_bytes: 0, low_saved: 0, high_saved: 0, sampled: true })), "May not get smaller");
  same(ctx.basisText(sv({})), "Based on general guesses");
  same(ctx.basisText(sv({ based_on: 37 })), "Based on 37 of your own results");
  same(ctx.basisText(sv({ low_saved: 2e9, high_saved: 2e9, sampled: true })), "From your sample");
  // notifications: a saved service address is never put back on the page
  const saved = { id: "a1", kind: "service", service_label: "discord", email: "" };
  same(ctx.addressState(saved, "service").value, "");
  assert.ok(ctx.addressState(saved, "service").hint.startsWith("A discord address is saved."));
  same(ctx.addressState(saved, "service").type, "password");
  same(ctx.addressState({ id: "b", kind: "email", email: "a@b.com" }, "email").value, "a@b.com");
  same(ctx.addressState(saved, "email").value, "");
  same(ctx.recipientBody(null, { name: " Me ", kind: "email", address: " a@b.com ", enabled: true, events: ["space", "ready", "nonsense"] }),
    { id: null, name: "Me", kind: "email", address: "a@b.com", enabled: true, events: ["ready", "space"] });
  // Select All and Clear All tick or untick every language in their own list
  const ticks = [{ checked: true }, { checked: false }, { checked: true }];
  ctx.setTicks({ querySelectorAll: () => ticks }, false);
  same(ticks.map((t) => t.checked), [false, false, false]);
  ctx.setTicks({ querySelectorAll: () => ticks }, true);
  same(ticks.map((t) => t.checked), [true, true, true]);
  // a job holding back the swap says so instead of a percentage
  same(ctx.jobStageText({ stage: "waiting" }, "H.265", 0),
    "New video ready. Waiting for playback to stop before replacing the file");
  // now watching: a title, the server and whether it is paused
  same(ctx.nowLine({ title: "Heat (1995)", server: "Jellyfin", paused: false }),
    ["\u25b6 Heat (1995)", "Jellyfin \u00b7 playing"]);
  same(ctx.nowLine({ title: "", server: "Plex", paused: true }),
    ["\u23f8 Something (the server did not say which file)", "Plex \u00b7 paused"]);
  same(ctx.waitingText({ watched: true, codec: "hevc" }, "H.265"),
    "Being watched. It keeps its place and converts after playback stops");
  // hide completed: only what is entirely in the chosen format goes
  const view = {
    folders: [{ path: "a", status: "green" }, { path: "b", status: "blue" }, { path: "c", status: "grey" },
      { path: "d", status: "yellow" }, { path: "e", status: "red" }],
    files: [{ path: "f", status: "green" }, { path: "g", status: "grey" }],
  };
  const all = ctx.shownItems(view, false);
  same([all.folders.length, all.files.length, all.hidden], [5, 2, ""]);
  const some = ctx.shownItems(view, true);
  same(some.folders.map((f) => f.path), ["b", "c", "d", "e"]);
  same(some.files.map((f) => f.path), ["g"]);
  same(some.hidden, "1 completed folder and 1 completed file hidden");
  same(ctx.shownItems({ folders: [{ path: "a", status: "green" }, { path: "z", status: "green" }], files: [] }, true).hidden,
    "2 completed folders hidden");
  // folder search and colour legend filters
  const named = {
    folders: [{ path: "/m/Star Wars", name: "Star Wars", status: "blue" }, { path: "/m/Heat", name: "Heat", status: "red" }],
    files: [{ path: "/m/Star.mkv", name: "Star.mkv", status: "blue" }],
  };
  same(ctx.shownItems(named, false, "star", "").folders.map((f) => f.name), ["Star Wars"]);
  same(ctx.shownItems(named, false, "", "red").folders.map((f) => f.name), ["Heat"]);
  same(ctx.shownItems(named, false, "", "red").files, []);
  // users: no Rules or Settings, and only their own jobs can be picked
  const user = { id: 2, role: "user" }, admin = { id: 1, role: "admin" };
  same(["library", "review", "history", "health", "rules", "settings", "account"].map((t) => ctx.allowedTab(t, user)),
    [true, true, true, true, false, false, true]);
  assert.ok(ctx.allowedTab("settings", admin) && ctx.allowedTab("rules", { role: "super" }));
  vm.runInContext('state.me = { id: 2, role: "user" }', ctx);
  assert.strictEqual(ctx.jobPickable({ status: "queued", mine: true }), true);
  assert.strictEqual(ctx.jobPickable({ status: "queued", mine: false }), false);
  assert.strictEqual(ctx.jobPickable({ status: "running", mine: true }), false);
  assert.strictEqual(ctx.addedBy({ added_by: "Ann", mine: false }), "Added by Ann");
  assert.strictEqual(ctx.addedBy({ added_by: "Me", mine: true }), "Added by you");
  assert.strictEqual(ctx.addedBy({ added_by: "", mine: false }), "");
  vm.runInContext('state.me = { id: 1, role: "admin" }', ctx);
  assert.strictEqual(ctx.jobPickable({ status: "queued", mine: false }), true);

  // a user following a link to an admin page lands on the library, with no folder asked for
  const replaced = [];
  vm.runInContext('state.me = { id: 2, role: "user" }', ctx);
  ctx.location = { hash: "#settings" };
  ctx.history = { replaceState: (a, b, to) => { replaced.push(to); ctx.location.hash = ""; } };
  const asked = [];
  ctx.navigateSpy = asked;
  ctx.fetch = (path) => { asked.push(path); return Promise.reject(new Error("offline")); };
  ctx.loadFromHash();
  same(replaced, ["#"]);
  assert.ok(!asked.some((p) => String(p).includes("settings")), "asked for a folder called settings");
  vm.runInContext('state.me = { id: 1, role: "admin" }', ctx);

  // a sign-in that has ended: go to the sign-in page, once, however many requests fail
  const went = [];
  ctx.location = { hash: "", get href() { return ""; }, set href(v) { went.push(v); } };
  const refusal = (status, body) => () => Promise.resolve(
    { ok: false, status, json: () => Promise.resolve(body) });
  ctx.fetch = refusal(403, { detail: "Only an admin can do that." });
  await assert.rejects(() => ctx.api("/api/rules"), /Only an admin/);
  same(went, []);
  ctx.fetch = refusal(401, { detail: "Sign in to continue.", reason: "signed-out" });
  await assert.rejects(() => ctx.api("/api/queue"), /Sign in to continue/);
  ctx.fetch = refusal(403, { detail: "Choose a new password to continue.", reason: "change-password" });
  await assert.rejects(() => ctx.api("/api/queue"));
  same(went, ["/signin"]);

  // 1.3.0 history filters, search, selection bar label and companion link
  const hist = [
    { id: 1, name: "Movie A.mkv", status: "done", repair_note: "" },
    { id: 2, name: "Movie B.mkv", status: "done", repair_note: "Recovered audio tail" },
    { id: 3, name: "Show C.mkv", status: "failed", reason: "Broken stream" },
    { id: 4, name: "Show D.mkv", status: "cancelled" },
  ];
  same(ctx.filterHistory(hist, "all", "").map((j) => j.id), [1, 2, 3, 4]);
  same(ctx.filterHistory(hist, "done", "").map((j) => j.id), [1, 2]);
  same(ctx.filterHistory(hist, "repaired", "").map((j) => j.id), [2]);
  same(ctx.filterHistory(hist, "failed", "").map((j) => j.id), [3]);
  same(ctx.filterHistory(hist, "cancelled", "").map((j) => j.id), [4]);
  same(ctx.filterHistory(hist, "all", "broken").map((j) => j.id), [3]);
  same(ctx.filterHistory(hist, "done", "movie b").map((j) => j.id), [2]);
  assert.strictEqual(ctx.selectionLabel(new Set(["/a", "/b"]), { folders: [{ path: "/a" }, { path: "/b" }], files: [] }), "2 folders selected");
  assert.strictEqual(ctx.selectionLabel(new Set(["/f1"]), { folders: [], files: [{ path: "/f1" }] }), "1 file selected");
  assert.strictEqual(ctx.selectionLabel(new Set(["/a", "/f1"]), { folders: [{ path: "/a" }], files: [{ path: "/f1" }] }), "2 items selected");
  assert.strictEqual(ctx.companionHref("192.168.1.10:8765"), "http:" + "//192.168.1.10:8765/");
  assert.strictEqual(ctx.companionHref("subs.local:8765"), "http:" + "//subs.local:8765/");
  assert.strictEqual(ctx.companionHref("javascript:alert(1)"), "");
  assert.strictEqual(ctx.companionHref(""), "");
  console.log("ok");
})().catch((e) => { console.error(e); process.exit(1); });
