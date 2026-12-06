// Zilcho Forge Media front end. Plain JavaScript, no libraries, no network except our own /api.
// File and folder names are untrusted: everything is built with createElement/textContent.

const $ = (id) => document.getElementById(id);
const SVG_NS = "http://www.w3.org/2000/svg";

const CODEC_LABEL = { h264: "H.264", hevc: "H.265", av1: "AV1", copy: "Audio & tracks only (keep video)" };
const STATUS_LABEL = {
  grey: "Not converted", blue: "Partly converted", green: "All converted",
  yellow: "Waiting", red: "Problem",
};
const STATUS_CLASS = { grey: "grey", blue: "glow-blue", green: "glow-green", yellow: "glow-yellow", red: "glow-red" };

const TIPS = {
  dolby: "Some 4K discs carry an extra hidden picture layer for Dolby Vision TVs. Converting drops that extra layer; the normal HDR picture stays when the file has one.",
  hardlink: "This file is linked to another copy, so deleting it will not free space until the other copy is gone.",
  hdr: "HDR gives brighter highlights and richer colour on a TV that supports it. Converting to H.265 or AV1 keeps it.",
  review: "After a conversion your new video stays in your library and the old one is moved to the waiting folder, outside the folders your media server looks at. Test the new video in your own time. Select Delete Original when you are satisfied with it.",
  missing: "Missing means the old video is not in the waiting folder right now. The drive may be disconnected or unmounted. It comes back to Waiting by itself when its file is back in the folder it was moved to. Forge never marks anything deleted for you.",
  force: "Normally Forge checks that the new video is still in your library and plays properly before it deletes the old one. If it cannot find the new video, it stops. Delete Anyway skips that check, so only use it when you have looked yourself and the new video is safe.",
  savings: "An estimate from how bulky each video is, adjusted by your own conversions and samples as they build up. Use Try First for a closer figure on one video. The real number appears once a file is converted.",
};

const SPEEDS = ["veryfast", "fast", "medium", "slow", "veryslow"];
const SPEED_LABEL = { veryfast: "Very fast", fast: "Fast", medium: "Medium", slow: "Slow", veryslow: "Very slow" };
const QUALITIES = ["smallest", "smaller", "balanced", "better", "best"];
const QUALITY_LABEL = { smallest: "Smallest file", smaller: "Smaller", balanced: "Balanced (recommended)", better: "Better", best: "Best" };
const BOOST_LABEL = { auto: "auto-boost if quiet", low: "a little louder", medium: "louder", high: "much louder" };

// Names for the language codes the server sends; anything else is looked up by the browser.
const LANG_NAMES = {
  und: "Unknown", eng: "English", jpn: "Japanese", fre: "French", ger: "German", spa: "Spanish",
  ita: "Italian", por: "Portuguese", dut: "Dutch", rus: "Russian", chi: "Chinese", kor: "Korean",
  ara: "Arabic", hin: "Hindi", swe: "Swedish", nor: "Norwegian", nob: "Norwegian Bokmål",
  dan: "Danish", fin: "Finnish", pol: "Polish", cze: "Czech", slo: "Slovak", slv: "Slovenian",
  hun: "Hungarian", gre: "Greek", tur: "Turkish", heb: "Hebrew", tha: "Thai", vie: "Vietnamese",
  ind: "Indonesian", may: "Malay", ukr: "Ukrainian", rum: "Romanian", bul: "Bulgarian",
  hrv: "Croatian", srp: "Serbian", ice: "Icelandic", per: "Persian", est: "Estonian",
  lav: "Latvian", lit: "Lithuanian", cat: "Catalan", baq: "Basque", glg: "Galician",
  wel: "Welsh", alb: "Albanian", arm: "Armenian", geo: "Georgian", mac: "Macedonian",
  bur: "Burmese", tib: "Tibetan", mao: "Maori", yue: "Cantonese", cmn: "Mandarin",
  fil: "Filipino", mul: "Several languages", zxx: "No language",
};

// Used until the saved choices arrive: keeps every track and changes nothing extra.
const PLAIN_DEFAULTS = {
  use_gpu: true, codec: "hevc", speed: "medium", quality: "balanced", audio_langs: null,
  sub_langs: null, pack_subtitles: false, level_audio: false, boost: "off",
  rename: false, unmonitor: false,
};
const ARR = { sonarr: "Sonarr", radarr: "Radarr" };

const state = {
  me: null,  // who is signed in
  defaults: PLAIN_DEFAULTS,
  // this batch's choices; the language entries are only the ticks changed by hand
  box: { speed: "medium", quality: "balanced", audio: {}, subs: {} },
  tracks: null,        // { key, data, error } for the current selection
  starting: false,
  settingsToken: 0,
  roots: [],
  path: null,          // null = top of the library
  data: null,          // last /api/folders response for the current path
  rootData: null,      // last /api/folders response for the top, for the library total
  selected: new Set(),
  selectingFolders: false,
  hardware: null,
  queue: { paused: false, jobs: [] },
  stats: null,
  queueSel: new Set(), drag: null,
  prevActive: new Set(),
  scan: { running: false },
  loadToken: 0,
  settingsLoaded: false,
  tab: "library",
  settings: { review_dir: null, review_ready: false, review_warning: "" },
  review: null,        // last /api/review response
  reviewSel: new Set(),
  reviewNotes: new Map(),
  reviewToken: 0,
  reviewStarting: false,
  reviewBusy: false,
  filterQuery: "",
  filterStatus: "",
  historyData: null,
  historyFilter: "all",
  historyQuery: "",
};

const COMPARE_MODE_KEY = "forge.compare_mode";
const CONVERT_OPEN_KEY = "forge.convert_open";
const FILTER_LABEL = { grey: "Grey", blue: "Blue", green: "Green", yellow: "Yellow", red: "Red" };

// ---------- small helpers ----------

function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : String(v));
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    n.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return n;
}

function svgEl(tag, attrs) {
  const n = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
  return n;
}

function fmtBytes(b) {
  b = Number(b) || 0;
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let i = 0;
  while (b >= 1000 && i < units.length - 1) { b /= 1000; i++; }
  return (i === 0 ? String(Math.round(b)) : b.toFixed(b >= 100 ? 0 : 1)) + " " + units[i];
}

function plural(n, one, many) { return n === 1 ? one : many; }

let tipSeq = 0;
// Turn any [data-tip] element into a hover-and-keyboard info bubble.
function upgradeTips(root) {
  for (const t of (root || document).querySelectorAll("[data-tip]")) {
    if (t.dataset.tipReady) continue;
    t.dataset.tipReady = "1";
    const id = "tip-" + (++tipSeq);
    const bubble = el("span", { class: "tip-bubble", id, text: t.dataset.tip });
    bubble.setAttribute("role", "tooltip");
    if (!t.hasAttribute("tabindex")) t.setAttribute("tabindex", "0");
    t.setAttribute("aria-describedby", id);
    if (!t.hasAttribute("aria-label") && t.textContent.trim() === "?") t.setAttribute("aria-label", "More information");
    t.append(bubble);
    const place = () => {
      t.classList.remove("tip-down");
      bubble.style.setProperty("--shift", "0px");
      let r = bubble.getBoundingClientRect();
      if (r.top < 8 && t.getBoundingClientRect().bottom + r.height + 16 <= window.innerHeight) {
        t.classList.add("tip-down");
        r = bubble.getBoundingClientRect();
      }
      const m = 8;
      let shift = 0;
      if (r.left < m) shift = m - r.left;
      else if (r.right > window.innerWidth - m) shift = window.innerWidth - m - r.right;
      bubble.style.setProperty("--shift", shift + "px");
    };
    t.addEventListener("mouseenter", place);
    t.addEventListener("focus", place);
    t.addEventListener("keydown", (e) => { if (e.key === "Escape") t.blur(); });
    // a tap opens the bubble, and never also presses whatever the "?" sits in
    t.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); t.focus(); });
  }
}

function tip(text, label) {
  const t = el("span", { class: "tip", "data-tip": text, text: "?" });
  if (label) t.setAttribute("aria-label", label);
  return t;
}

function toast(message, kind) {
  const t = el("div", { class: "toast " + (kind || "") }, message);
  $("toasts").append(t);
  setTimeout(() => t.remove(), kind === "error" ? 8000 : 4500);
}

let leaving = false;
// The sign-in has ended (or a new password is needed): leave, once.
function goSignIn() {
  if (leaving) return;
  leaving = true;
  location.href = "/signin";
}

async function api(path, opts) {
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    throw new Error("Cannot reach Zilcho Forge Media. Check that the server is running.");
  }
  let body = null;
  try { body = await res.json(); } catch (e) { /* not JSON */ }
  if (res.status === 401 || (res.status === 403 && body && body.reason === "change-password")) goSignIn();
  if (!res.ok) {
    let msg = body && typeof body.detail === "string" ? body.detail : "";
    if (!msg) msg = "Something went wrong (error " + res.status + "). Try again.";
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return body;
}

function post(path, body) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

async function guarded(fn) {
  try { return await fn(); } catch (e) { toast(e.message, "error"); return undefined; }
}

// ---------- hardware and options ----------

function viewTarget() {
  const v = $("codec-pick").value;
  return v === "copy" ? "hevc" : v;
}

function langName(code) {
  if (LANG_NAMES[code]) return LANG_NAMES[code];
  try {
    const name = new Intl.DisplayNames(["en"], { type: "language" }).of(code);
    if (name && name !== code) return name;
  } catch (e) { /* the browser does not know it */ }
  return String(code).toUpperCase();
}

// Speed steps the encoder offers, slowest last. Empty means it has no speed setting.
function offeredSpeeds(hw, encoderId) {
  const enc = hw && hw.ready ? hw.encoders.find((e) => e.id === encoderId) : null;
  if (!enc) return SPEEDS.slice();
  const has = enc.speeds || [];
  return SPEEDS.filter((s) => has.includes(s) || (s === "medium" && has.length > 0));
}

function nearestSpeed(wanted, offered) {
  const mid = SPEEDS.indexOf("medium");
  const far = (s) => Math.abs(SPEEDS.indexOf(s) - SPEEDS.indexOf(wanted));
  const sorted = offered.slice().sort((a, b) => far(a) - far(b)
    || Math.abs(SPEEDS.indexOf(a) - mid) - Math.abs(SPEEDS.indexOf(b) - mid));
  return sorted[0] || "medium";
}

// The languages to show. Loose subtitle files only count when they are going to be packed.
function languageRows(summary, pack) {
  const audio = summary.audio.map((r) => ({ language: r.language, files: r.files, loose: 0 }));
  const subs = new Map(summary.subtitles.map((r) => [r.language, { language: r.language, files: r.files, loose: 0 }]));
  if (pack) {
    for (const r of summary.subtitle_files) {
      const row = subs.get(r.language) || { language: r.language, files: 0, loose: 0 };
      row.loose = r.files;
      subs.set(r.language, row);
    }
  }
  return { audio, subs: [...subs.values()] };
}

function isTicked(saved, changed, language) {
  if (Object.prototype.hasOwnProperty.call(changed, language)) return changed[language];
  return saved === null || saved.includes(language);
}

// What to ask the server to keep: null means every language. While some files have not been
// checked their languages cannot be shown, so nothing is left out.
function keepList(rows, saved, changed, unscanned) {
  const dropped = unscanned ? [] : rows.filter((r) => !isTicked(saved, changed, r.language)).map((r) => r.language);
  if (!dropped.length) return { keep: null, dropped };
  return { keep: rows.map((r) => r.language).filter((l) => !dropped.includes(l)), dropped };
}

function speedMode() {
  // The mode that matches the encoder we will really use, so estimates match.
  const enc = encoderFor(currentCodec());
  return enc && enc.id !== "cpu" ? "fast" : "smallest";
}

function currentCodec() { return $("codec-pick").value; }

function encoderFor(codec) {
  // Returns {id} or null if nothing can make this codec.
  const hw = state.hardware;
  if (codec === "copy") return { id: "cpu" };
  if (!hw || !hw.ready) return { id: "cpu" };
  const cpu = hw.encoders.find((e) => e.id === "cpu");
  const gpu = hw.encoders.find((e) => e.id !== "cpu" && e.available && e.codecs.includes(codec));
  const cpuOk = cpu && cpu.available && cpu.codecs.includes(codec);
  if (!state.defaults.use_gpu) return cpuOk ? { id: "cpu" } : null;  // the processor only
  if (gpu && cpuOk) return { id: $("encoder-pick").value === "cpu" ? "cpu" : gpu.id };
  if (gpu) return { id: gpu.id };
  if (cpuOk) return { id: "cpu" };
  return null;
}

function updateOptions() {
  const hw = state.hardware;
  const pick = $("codec-pick");
  const ready = !!(hw && hw.ready);
  $("hw-banner").hidden = ready;
  for (const opt of pick.options) {
    if (opt.value === "copy") continue;
    const base = { hevc: "H.265 (recommended)", h264: "H.264", av1: "AV1" }[opt.value];
    const ok = !ready || encoderFor(opt.value) !== null;
    opt.disabled = !ok;
    opt.textContent = ok ? base : base + " (not available here)";
  }
  if (pick.selectedOptions[0] && pick.selectedOptions[0].disabled) pick.value = "hevc";

  const note = $("codec-note");
  note.replaceChildren();
  if (ready && encoderFor("av1") === null && hw.av1_note) {
    note.append("AV1 is not available here. ", tip(hw.av1_note, "Why AV1 is not available"));
    upgradeTips(note);
  }

  const codec = pick.value;
  let both = false;
  if (ready && codec !== "copy" && state.defaults.use_gpu) {
    const cpu = hw.encoders.find((e) => e.id === "cpu");
    const gpu = hw.encoders.find((e) => e.id !== "cpu" && e.available && e.codecs.includes(codec));
    both = !!(gpu && cpu && cpu.available && cpu.codecs.includes(codec));
  }
  $("encoder-field").hidden = !both;
  renderChoices();
}

// The speed and quality that will really be used.
function chosenSpeed() {
  const codec = currentCodec();
  const enc = encoderFor(codec);
  if (codec === "copy" || !enc) return "medium";
  return nearestSpeed(state.box.speed, offeredSpeeds(state.hardware, enc.id));
}

function qualityControl(codec, encoder) {
  return state.hardware?.quality_controls?.[encoder || "cpu"]?.[codec];
}

function qualityNumber(control, preset, value) { return value ?? control?.presets[preset] ?? 22; }
function qualityTextValue(control, value) { return (control?.metric || "Quality") + " " + value; }

function setDepthChoices(id, codec, encoder, selected) {
  const input = $(id);
  const available = !!state.hardware?.encoders?.find((e) => e.id === encoder)?.ten_bit_codecs?.includes(codec);
  input.querySelector('option[value="10"]').disabled = !available;
  const wanted = selected ?? input.value;
  input.value = String(wanted) === "10" && !available ? "" : String(wanted);
}

function requestedDepth() {
  const value = $("output-depth").value;
  return currentCodec() === "copy" || !value ? undefined : Number(value);
}

function chosenQuality() {
  const codec = currentCodec();
  const control = qualityControl(codec, encoderFor(codec)?.id);
  if (codec === "copy") return "balanced";
  if (!control || state.box.qualityValue == null) return state.box.quality;
  return QUALITIES.reduce((closest, name) =>
    Math.abs(control.presets[name] - state.box.qualityValue) < Math.abs(control.presets[closest] - state.box.qualityValue)
      ? name : closest, "balanced");
}

// Where each step's mark sits along a slider, from 0 (left) to 1 (right).
function tickFractions(count) {
  return count > 1 ? Array.from({ length: count }, (_, i) => i / (count - 1)) : [];
}

function setRange(input, output, ticks, index, last, label, first = 0, marks = last - first + 1) {
  ticks.replaceChildren(...tickFractions(marks).map((f) => {
    const mark = el("span");
    mark.style.setProperty("--p", String(f));
    return mark;
  }));
  input.min = String(first);
  input.max = String(last);
  input.value = String(index);
  input.setAttribute("aria-valuetext", label);
  output.textContent = label;
}

function renderConvertSummary() {
  const box = $("convert-summary");
  if (!box) return;
  const codec = currentCodec();
  const parts = [CODEC_LABEL[codec] || codec];
  if (codec !== "copy") {
    const enc = encoderFor(codec);
    const encName = enc && enc.id !== "cpu" ? enc.label : "Processor";
    parts.push(encName);
    const offered = enc ? offeredSpeeds(state.hardware, enc.id) : SPEEDS.slice();
    if (offered.length > 1) parts.push(SPEED_LABEL[chosenSpeed()] || chosenSpeed());
    const control = qualityControl(codec, enc?.id);
    parts.push(qualityTextValue(control, qualityNumber(control, state.box.quality, state.box.qualityValue)));
    if (requestedDepth()) parts.push(requestedDepth() + "-bit");
  }
  const extras = [];
  if ($("rename-pick").checked) extras.push("Rename");
  if ($("pack-subs").checked) extras.push("Pack subtitles");
  if ($("level-audio").checked || $("boost-pick").value !== "off") extras.push("Sound");
  if ($("subs-pick").value !== "off") extras.push("Subtitles");
  if (extras.length) parts.push("+ " + extras.join(", "));
  box.textContent = parts.join(" · ");
}

function renderChoices() {
  const codec = currentCodec();
  const enc = encoderFor(codec);
  const copy = codec === "copy";
  $("speed-field").hidden = copy;
  $("quality-field").hidden = copy;
  $("depth-field").hidden = copy;
  if (copy) { renderConvertSummary(); return; }
  setDepthChoices("output-depth", codec, enc?.id);
  const offered = enc ? offeredSpeeds(state.hardware, enc.id) : SPEEDS.slice();
  const slider = offered.length > 1;
  for (const id of ["speed-slider", "speed-value", "speed-hint"]) $(id).hidden = !slider;
  const note = $("speed-note");
  note.hidden = slider;
  note.textContent = slider ? "" : (offered.length
    ? "This graphics chip works at " + SPEED_LABEL[offered[0]] + " speed only."
    : "This graphics chip has no speed setting.");
  if (slider) {
    const speed = chosenSpeed();
    setRange($("speed-range"), $("speed-value"), $("speed-ticks"), offered.indexOf(speed), offered.length - 1, SPEED_LABEL[speed]);
  }
  const control = qualityControl(codec, enc?.id);
  const number = qualityNumber(control, state.box.quality, state.box.qualityValue);
  setRange($("quality-range"), $("quality-value"), $("quality-ticks"), number,
    control?.max ?? 36, qualityTextValue(control, number), control?.min ?? 14, 12);
  renderConvertSummary();
}

// Put the Convert box back to the saved choices.
function applyDefaults() {
  const d = state.defaults;
  $("codec-pick").value = d.codec;
  $("encoder-pick").value = d.use_gpu ? "gpu" : "cpu";
  $("pack-subs").checked = d.pack_subtitles;
  $("move-subs").checked = false;
  $("level-audio").checked = d.level_audio;
  $("boost-pick").value = d.boost;
  $("rename-pick").checked = !!d.rename;
  $("unmonitor-pick").checked = !!d.unmonitor;
  $("subs-pick").value = d.subs || "off";
  state.box = { speed: d.speed, quality: d.quality, audio: {}, subs: {} };
  $("output-depth").value = "";
  updateOptions();
  renderMore();
}

// ---------- languages, subtitles and sound ----------

function wantsFewerLanguages() {
  const d = state.defaults;
  return d.audio_langs !== null || d.sub_langs !== null
    || Object.values(state.box.audio).includes(false) || Object.values(state.box.subs).includes(false);
}

function moveBlocked() {
  if (!$("pack-subs").checked) return "To use this, first tick Pack subtitle files into the video.";
  if (!waitingReady()) return "Not available: the waiting folder is not ready here, so loose subtitle files stay where they are.";
  return "";
}

function langCheck(kind, row, disabled) {
  const saved = kind === "audio" ? state.defaults.audio_langs : state.defaults.sub_langs;
  const input = el("input", { type: "checkbox", "data-lang": row.language });
  input.checked = disabled || isTicked(saved, state.box[kind], row.language);
  input.disabled = disabled;
  input.addEventListener("change", () => { state.box[kind][row.language] = input.checked; renderMoreNotes(); });
  const counts = [];
  if (row.files) counts.push(row.files + " " + plural(row.files, "video", "videos"));
  if (row.loose) counts.push("loose files beside " + row.loose + " " + plural(row.loose, "video", "videos"));
  return el("label", { class: "check" }, input, el("span", null, langName(row.language) + " (" + counts.join(", ") + ")"));
}

function renderMore() {
  const data = state.tracks && state.tracks.data;
  const rows = data ? languageRows(data, $("pack-subs").checked) : { audio: [], subs: [] };
  for (const kind of ["audio", "subs"]) {
    const box = $(kind + "-lang-list");
    box.replaceChildren(...rows[kind].map((r) => langCheck(kind, r, data.unscanned > 0)));
    if (data && !rows[kind].length) box.append(el("p", { class: "field-note", text: "None found here." }));
  }
  renderMoreNotes();
}

function renderMoreNotes() {
  const t = state.tracks;
  const data = t && t.data;
  let note = "";
  if (t && t.error) note = "Could not check the languages. " + t.error;
  else if (!data) note = "Checking which languages are here...";
  else if (data.unscanned) {
    note = data.unscanned + " " + plural(data.unscanned, "file has", "files have") + " not been checked for languages yet, so every language is kept. Press Scan library, then choose here.";
  } else {
    const rows = languageRows(data, $("pack-subs").checked).audio;
    if (rows.length && keepList(rows, state.defaults.audio_langs, state.box.audio, 0).keep?.length === 0) {
      note = "A video that would have no sound left keeps all of its sound.";
    }
  }
  $("lang-note").textContent = note;
  const why = moveBlocked();
  $("move-subs").disabled = !!why;
  if (why) $("move-subs").checked = false;
  $("move-reason").textContent = why;
  const on = [];
  if (wantsFewerLanguages()) on.push("chosen languages only");
  if ($("pack-subs").checked) on.push("packing subtitle files");
  if ($("level-audio").checked) on.push("evening out sound");
  if ($("boost-pick").value === "auto") on.push("auto volume boost");
  else if ($("boost-pick").value !== "off") on.push("louder sound");
  $("more-summary").textContent = on.length ? "(on: " + on.join(", ") + ")" : "";
}

// Ask for the languages of the current selection, only while the section is open.
async function ensureTracks() {
  if (!$("more-options").open) return;
  const paths = currentItems().paths;
  const key = JSON.stringify(paths);
  if (state.tracks && state.tracks.key === key) return;
  const entry = state.tracks = { key, data: null, error: "" };
  if (!paths.length) entry.data = { audio: [], subtitles: [], subtitle_files: [], unscanned: 0 };
  renderMore();
  if (!paths.length) return;
  try { entry.data = await post("/api/queue/tracks", { paths }); }
  catch (e) { entry.error = e.message; }
  if (state.tracks === entry) renderMore();
}

let hwErrors = 0;
async function loadHardware() {
  let delay = 2000;
  try {
    const hw = await api("/api/hardware");
    hwErrors = 0;
    state.hardware = hw;
    updateOptions();
    renderHardwareList();
    if (hw.ready) {
      guarded(() => refreshFolder(true));
      return;
    }
  } catch (e) {
    hwErrors += 1;
    if (hwErrors >= 3) delay = 10000; // back off, but never give up
  }
  setTimeout(loadHardware, delay);
}

function renderHardwareList() {
  const hw = state.hardware;
  const list = $("hw-list");
  list.replaceChildren();
  $("settings-hw-wait").hidden = !!(hw && hw.ready);
  if (!hw) return;
  for (const e of hw.encoders) {
    const codecs = e.codecs.length ? "Can make: " + e.codecs.map((c) => CODEC_LABEL[c] || c).join(", ") : "";
    list.append(el("li", { class: "hw " + (e.available ? "ok" : "no") },
      el("span", { class: "hw-mark", "aria-hidden": "true", text: e.available ? "✓" : "✗" }),
      el("span", { class: "hw-name" }, e.label, el("span", { class: "sr-only" }, e.available ? " (available)" : " (not available)")),
      el("span", { class: "hw-reason" }, [e.reason, e.available ? codecs : ""].filter(Boolean).join(" "))));
  }
  $("av1-note").textContent = hw.av1_note || "";
  $("computer-list").replaceChildren(...computerLines(hw.system).map((text) => el("li", { text })));
  const r = hw.recommendation;
  $("recommend").hidden = !r;
  if (r) {
    $("recommend-text").textContent = recommendText(r);
    $("recommend-why").textContent = r.why;
  }
}

// What was found, one sentence per line, saying plainly what could not be read.
function computerLines(system) {
  if (!system) return [];
  const t = system.threads;
  const threads = t ? " (" + t + " " + plural(t, "thread", "threads") + ")" : "";
  const lines = [system.processor ? "Processor: " + system.processor + threads + "."
    : "Processor: its name could not be read" + threads + "."];
  for (const g of system.graphics) {
    let text;
    if (g.name) text = (g.maker && !g.name.startsWith(g.maker) ? g.maker + " " : "") + g.name + ".";
    else if (g.maker) text = g.maker + " (the exact model name could not be read).";
    else text = "a graphics device (its maker could not be recognised).";
    if (!g.usable && g.maker) {  // an unknown one may only be a virtual screen
      text += " Forge has not been given access to it. " + (g.maker === "NVIDIA"
        ? "Add the NVIDIA runtime to the container to use it." : "Add /dev/dri to the container to use it.");
    }
    lines.push("Graphics: " + text);
  }
  if (!system.graphics.length) {
    lines.push(system.graphics_checked
      ? "Graphics: none could be seen from inside the app. If your computer has built-in graphics or a graphics card, give the app's container access to it."
      : "Graphics: could not be checked from inside the app.");
  }
  return lines;
}

function recommendText(r) {
  return (r.use_gpu ? "Graphics chip or card" : "Processor only") + ", " + CODEC_LABEL[r.codec] + ", " +
    SPEED_LABEL[r.speed] + " speed, " + QUALITY_LABEL[r.quality].replace(" (recommended)", "") + " quality.";
}

// Put the suggestion into the settings form. Nothing is kept until the owner presses Save.
function fillRecommended() {
  const r = state.hardware && state.hardware.recommendation;
  if (!r) return;
  if ($("set-save").disabled) {
    $("recommend-note").textContent = "Your settings are still loading. Try again in a moment.";
    return;
  }
  $("set-gpu").checked = r.use_gpu;
  $("set-codec").value = r.codec;
  $("set-speed").value = r.speed;
  $("set-quality").value = r.quality;
  $("recommend-note").textContent = "Filled in under Choices for new conversions. Press Save to keep them.";
}

// ---------- settings page ----------

function settingsLanguages(kind, saved, found) {
  const codes = [...new Set([...found, ...(saved || []), "und"])];
  codes.sort((a, b) => (a === "und") - (b === "und") || langName(a).localeCompare(langName(b)));
  $("set-" + kind + "-all").checked = saved === null;
  $("set-" + kind + "-pick").hidden = saved === null;
  $("set-" + kind + "-list").replaceChildren(...codes.map((code) => {
    const input = el("input", { type: "checkbox", "data-lang": code });
    input.checked = saved === null || saved.includes(code);
    return el("label", { class: "check" }, input, el("span", { text: langName(code) }));
  }));
}

// Tick or untick every box in a list. Nothing is saved until Save is pressed.
function setTicks(list, on) {
  for (const input of list.querySelectorAll("input")) input.checked = on;
}

function fillSettings(d, found) {
  $("set-gpu").checked = d.use_gpu;
  $("set-codec").value = d.codec;
  $("set-speed").value = d.speed;
  $("set-quality").value = d.quality;
  $("set-pack").checked = d.pack_subtitles;
  $("set-level").checked = d.level_audio;
  $("set-subs-mode").value = d.subs || "off";
  $("set-boost").value = d.boost;
  $("set-rename").checked = !!d.rename;
  $("set-unmonitor").checked = !!d.unmonitor;
  const codes = (rows) => (rows || []).map((r) => r.language);
  settingsLanguages("audio", d.audio_langs, found ? codes(found.audio) : []);
  settingsLanguages("subs", d.sub_langs, found ? [...codes(found.subtitles), ...codes(found.subtitle_files)] : []);
}

function readSettings() {
  const langs = (kind) => ($("set-" + kind + "-all").checked ? null
    : [...$("set-" + kind + "-list").querySelectorAll("input")].filter((i) => i.checked).map((i) => i.dataset.lang));
  return {
    use_gpu: $("set-gpu").checked, codec: $("set-codec").value, speed: $("set-speed").value,
    quality: $("set-quality").value, audio_langs: langs("audio"), sub_langs: langs("subs"),
    pack_subtitles: $("set-pack").checked, level_audio: $("set-level").checked, boost: $("set-boost").value,
    rename: $("set-rename").checked, unmonitor: $("set-unmonitor").checked,
    subs: $("set-subs-mode").value,
  };
}

async function loadSettingsPage() {
  const token = ++state.settingsToken;
  $("set-save").disabled = true;  // never save over choices that have not been shown yet
  $("recommend-note").textContent = "";
  $("set-lang-note").textContent = "Loading...";
  renderHardwareList();
  guarded(loadConnections);
  guarded(loadNotifications);
  guarded(loadOptions);
  guarded(loadMedia);
  guarded(loadSubs);
  guarded(async () => showSchedule(await api("/api/schedule")));
  $("sched-note").textContent = "";
  clearRelabel();
  const [s, d] = await Promise.all([api("/api/settings"), api("/api/defaults")]);
  const found = s.library_roots.length
    ? await post("/api/queue/tracks", { paths: s.library_roots }).catch(() => null) : null;
  if (token !== state.settingsToken) return;
  const roots = $("settings-roots");
  roots.replaceChildren();
  if (!s.library_roots.length) roots.append(el("li", { text: "No library folders are set up yet." }));
  for (const r of s.library_roots) roots.append(el("li", { text: r }));
  $("settings-misc").textContent =
    "Version " + s.version + ". Converting " + s.max_jobs + " " + plural(s.max_jobs, "file", "files") +
    " at a time, using " + s.threads + " processor " + plural(s.threads, "thread", "threads") + ".";
  fillSettings(d, found);
  $("set-lang-note").textContent = !found
    ? "The languages in your library could not be listed, so only saved ones are shown."
    : (found.unscanned ? "Some files have not been checked for languages yet. Press Scan library to see every language." : "");
  $("set-save").disabled = false;
}

async function saveSettings() {
  const saved = await api("/api/defaults", {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(readSettings()),
  });
  state.defaults = saved;
  $("recommend-note").textContent = "";
  applyDefaults();
  toast("Saved. New conversions start from these choices.", "ok");
}

const OPTION_BOXES = { gpu_decode: "opt-gpu-decode", quality_score: "opt-quality" };

function showOptions(values) {
  for (const [key, id] of Object.entries(OPTION_BOXES)) {
    $(id).checked = !!values[key];
    $(id).disabled = false;
  }
}

async function loadOptions() {
  $("options-note").textContent = "";
  const saved = await api("/api/preferences");
  showOptions(saved);
  $("names-note").textContent = "";
  showNames(saved);
  $("watching-note").textContent = "";
  showWatching(saved);
  $("auto-scan-note").textContent = "";
  showAutoScan(saved);
}

function showWatching(values) {
  $("opt-while-watching").checked = !!values.convert_while_watching;
  $("opt-while-watching").disabled = false;
}

function showAutoScan(values) {
  $("opt-auto-scan").checked = !!values.auto_scan;
  $("opt-auto-scan").disabled = false;
}

async function saveAutoScan() {
  try {
    showAutoScan(await putJson("/api/preferences", { auto_scan: $("opt-auto-scan").checked }));
    $("auto-scan-note").textContent = "Saved.";
  } catch (e) {
    await loadOptions().catch(() => {});
    $("auto-scan-note").textContent = e.message;
  }
}

async function saveWatching() {
  try {
    showWatching(await putJson("/api/preferences", { convert_while_watching: $("opt-while-watching").checked }));
    $("watching-note").textContent = "Saved.";
  } catch (e) {
    await loadOptions().catch(() => {});
    $("watching-note").textContent = e.message;
  }
}

async function saveOptions() {
  const body = Object.fromEntries(Object.entries(OPTION_BOXES).map(([key, id]) => [key, $(id).checked]));
  try {
    showOptions(await api("/api/preferences", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }));
    $("options-note").textContent = "Saved.";
  } catch (e) {
    $("options-note").textContent = e.message;
    await loadOptions().catch(() => {});
  }
}

// ---------- names, schedule and media servers ----------

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const MEDIA = { jellyfin: "Jellyfin", emby: "Emby", plex: "Plex" };

function putJson(path, body) {
  return api(path, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

function showNames(p) {
  $("name-group").value = p.release_group || "";
  $("name-id").value = p.id_in_name || "off";
  $("names-save").disabled = false;
}

async function saveNames() {
  try {
    showNames(await putJson("/api/preferences", { release_group: $("name-group").value.trim(), id_in_name: $("name-id").value }));
    $("names-note").textContent = "Saved. New conversions use these.";
    clearRelabel();
  } catch (e) { $("names-note").textContent = e.message; }
}

function clearRelabel() {
  state.relabel = [];
  $("relabel-list").replaceChildren();
  $("relabel-go").hidden = true;
  $("relabel-note").textContent = "";
}

async function showRelabel() {
  clearRelabel();
  const found = await api("/api/relabel");
  state.relabel = found.files.map((f) => f.path);
  $("relabel-list").replaceChildren(...found.files.map((f) => textRow(f.name, "New name: " + f.new_name)));
  $("relabel-go").hidden = found.count === 0;
  $("relabel-go").textContent = "Rename " + found.files.length + " " + plural(found.files.length, "File", "Files");
  $("relabel-note").textContent = found.count ? "Nothing is changed until you confirm." : "No files need renaming.";
}

async function runRelabel() {
  const paths = state.relabel || [];
  const answer = await askReview({
    title: "Rename " + paths.length + " " + plural(paths.length, "file", "files") + "?",
    text: "Matching subtitle and information files are renamed too, and Sonarr and Radarr are asked to rescan. Restore Original still works.",
    more: "Your media server may treat a renamed video as new.",
    goLabel: "Rename",
  });
  if (!answer.go) return;
  $("relabel-go").disabled = true;
  try {
    const r = await post("/api/relabel", { paths });
    clearRelabel();
    $("relabel-note").textContent = "Renamed " + r.renamed + " " + plural(r.renamed, "file", "files") + ".";
    $("relabel-list").replaceChildren(...r.warnings.map((w) => textRow(w)));
    await refreshFolder(true).catch(() => {});
  } finally { $("relabel-go").disabled = false; }
}

// The week as 7 strings of 24 marks. Hours run down the page, days across.
function setHour(days, day, hour, on) {
  return days.map((d, i) => i === day ? d.slice(0, hour) + (on ? "1" : "0") + d.slice(hour + 1) : d);
}

function toggleDay(days, day) {
  const on = days[day].includes("0");
  return days.map((d, i) => i === day ? (on ? "1" : "0").repeat(24) : d);
}

function hourLabel(h) { return (h % 12 || 12) + (h < 12 ? " AM" : " PM"); }

function paintSchedule() {
  const days = state.schedule.days;
  for (const cell of $("sched-grid").querySelectorAll("[data-hour]")) {
    cell.setAttribute("aria-pressed", days[Number(cell.dataset.day)][Number(cell.dataset.hour)] === "1" ? "true" : "false");
  }
}

function buildSchedule() {
  const parts = [el("span", { class: "week-corner" })];
  DAYS.forEach((name, day) => parts.push(el("button", { type: "button", class: "week-day", "aria-label": "Switch all of " + name, onclick: () => changeSchedule(toggleDay(state.schedule.days, day)) }, name.slice(0, 3))));
  for (let h = 0; h < 24; h++) {
    parts.push(el("span", { class: "week-hour", text: hourLabel(h) }));
    DAYS.forEach((name, day) => parts.push(el("button", { type: "button", class: "week-cell", "data-day": day, "data-hour": h, "aria-label": name + " " + hourLabel(h),
      onclick: () => changeSchedule(setHour(state.schedule.days, day, h, state.schedule.days[day][h] !== "1")) })));
  }
  $("sched-grid").replaceChildren(...parts);
}

function changeSchedule(days) {
  state.schedule.days = days;
  paintSchedule();
  $("sched-note").textContent = "Not saved yet.";
}

function showSchedule(s) {
  state.schedule = { enabled: s.enabled, days: s.days };
  $("sched-on").checked = s.enabled;
  $("sched-time").textContent = "Times use your server's clock. It is now " + s.server_time + " " + s.time_zone + " there.";
  if (!$("sched-grid").children.length) buildSchedule();
  paintSchedule();
  $("sched-save").disabled = false;
}

async function saveSchedule() {
  try {
    showSchedule(await putJson("/api/schedule", { enabled: $("sched-on").checked, days: state.schedule.days }));
    $("sched-note").textContent = $("sched-on").checked && state.schedule.days.every((d) => !d.includes("1"))
      ? "Saved. No hours are marked, so nothing new will start." : "Saved.";
  } catch (e) { $("sched-note").textContent = e.message; }
}

function mediaForm(kind) {
  const id = "media-" + kind;
  const field = (suffix, label, attrs) => el("div", { class: "field" }, el("label", { for: id + suffix, text: label }), el("input", Object.assign({ id: id + suffix, autocomplete: "off", spellcheck: "false" }, attrs)));
  const body = () => ({ url: $(id + "-url").value.trim(), api_key: $(id + "-key").value.trim() || null });
  const run = async (fn) => {
    $(id + "-status").textContent = "Please wait...";
    try { $(id + "-status").textContent = await fn(); } catch (e) { $(id + "-status").textContent = e.message; }
  };
  const port = kind === "plex" ? "32400" : "8096";
  const form = el("form", { class: "connection", id }, el("h3", { text: MEDIA[kind] }),
    field("-url", "Address", { type: "text", inputmode: "url", placeholder: "192.168.1.10:" + port }),
    field("-key", kind === "plex" ? "Plex token" : "API key", { type: "password", autocomplete: "new-password" }),
    el("p", { class: "field-note", id: id + "-hint" }),
    el("div", { class: "conn-actions" },
      el("button", { type: "button", class: "btn btn-small", onclick: () => run(async () => (await post("/api/media-servers/" + kind + "/test", body())).message) }, "Test Connection"),
      el("button", { type: "submit", class: "btn btn-small btn-primary" }, "Save"),
      el("button", { type: "button", class: "btn btn-small btn-danger", id: id + "-remove", onclick: () => run(async () => { await putJson("/api/media-servers/" + kind, { url: "" }); await loadMedia(); return "Removed."; }) }, "Remove")),
    el("p", { class: "field-note", id: id + "-status", role: "status" }));
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    run(async () => {
      const sent = body();
      await putJson("/api/media-servers/" + kind, sent);
      await loadMedia();
      return sent.url ? "Saved. Use Test Connection to check it." : "Removed.";
    });
  });
  return form;
}

async function loadMedia() {
  const saved = await api("/api/media-servers");
  if (!$("media-forms").children.length) $("media-forms").replaceChildren(...Object.keys(MEDIA).map(mediaForm));
  for (const kind of Object.keys(MEDIA)) {
    const s = saved[kind] || { url: "", has_key: false };
    $("media-" + kind + "-url").value = s.url;
    $("media-" + kind + "-key").value = "";
    $("media-" + kind + "-hint").textContent = s.has_key ? "A key is saved. Leave this empty to keep it." : "";
    $("media-" + kind + "-remove").hidden = !s.has_key;
  }
}

function wireExtras() {
  $("names-form").addEventListener("submit", (e) => { e.preventDefault(); saveNames(); });
  $("relabel-show").addEventListener("click", () => guarded(showRelabel));
  $("relabel-go").addEventListener("click", () => guarded(runRelabel));
  $("sched-all").addEventListener("click", () => { if (state.schedule) changeSchedule(DAYS.map(() => "1".repeat(24))); });
  $("sched-none").addEventListener("click", () => { if (state.schedule) changeSchedule(DAYS.map(() => "0".repeat(24))); });
  $("sched-on").addEventListener("change", () => { $("sched-note").textContent = "Not saved yet."; });
  $("sched-save").addEventListener("click", saveSchedule);
}

// ---------- Zilcho Subs ----------

const COMMON_LANGS = ["eng", "spa", "fre", "ger", "ita", "por", "dut", "jpn", "kor", "chi", "rus", "ara", "hin", "swe", "pol", "tur"];

function resolutionLabel(width, height) {
  if (width >= 3200 || height >= 1800) return "4K";
  if (width >= 1800 || height >= 1000) return "1080p";
  if (width >= 1200 || height >= 700) return "720p";
  return height >= 540 ? "576p" : "480p";
}

function langBoxes(chosen, onChange) {
  return [...new Set([...COMMON_LANGS, ...chosen])].map((code) => {
    const box = el("input", { type: "checkbox", value: code, onchange: onChange });
    box.checked = chosen.includes(code);
    return el("label", { class: "check" }, box, el("span", { text: langName(code) }));
  });
}

function ticked(container) {
  return [...container.querySelectorAll("input:checked")].map((b) => b.value);
}

function companionHref(raw) {
  const s = (raw || "").trim();
  if (!s) return "";
  try {
    const hasHttp = /^https?:/i.test(s) && s.includes("//");
    const hostPort = /^[a-z0-9.-]+:\d+([/?#]|$)/i.test(s);
    if (!hasHttp && !hostPort && /^[a-z][a-z0-9+.-]*:/i.test(s)) return "";
    const u = new URL(hasHttp ? s : "http:" + "//" + s);
    return u.protocol === "http:" || u.protocol === "https:" ? u.href : "";
  } catch (e) { return ""; }
}

function showSubs(c) {
  state.subs = c;
  $("subs-url").value = c.url;
  $("subs-key").value = "";
  $("subs-hint").textContent = c.has_key ? "A key is saved. Leave this empty to keep it." : "";
  $("subs-remove").hidden = !c.has_key;
  $("subs-langs").replaceChildren(...langBoxes(c.languages, null));
  $("subs-field").hidden = !c.has_key;
  const link = $("subs-open-link");
  const href = companionHref(c.url);
  if (link) {
    link.hidden = !href;
    if (href) link.href = href; else link.removeAttribute("href");
  }
}

async function loadSubs() { showSubs(await api("/api/subs")); }

function wireSubs() {
  const body = () => ({ url: $("subs-url").value.trim(), api_key: $("subs-key").value.trim() || null, languages: ticked($("subs-langs")) });
  const run = async (fn) => {
    $("subs-status").textContent = "Please wait...";
    try { $("subs-status").textContent = await fn(); } catch (e) { $("subs-status").textContent = e.message; }
  };
  $("subs-test").addEventListener("click", () => run(async () => (await post("/api/subs/test", body())).message));
  $("subs-form").addEventListener("submit", (e) => {
    e.preventDefault();
    run(async () => {
      const sent = body();
      showSubs(await putJson("/api/subs", sent));
      return sent.url ? "Saved. Use Test Connection to check it." : "Saved.";
    });
  });
  $("subs-remove").addEventListener("click", () => run(async () => {
    showSubs(await putJson("/api/subs", { url: "", languages: ticked($("subs-langs")) }));
    return "Removed.";
  }));
}

// ---------- rules ----------

const RULE_FORMATS = [["h264", "H.264"], ["hevc", "H.265"], ["av1", "AV1"], ["mpeg2video", "MPEG-2"], ["mpeg4", "MPEG-4"], ["vc1", "VC-1"], ["other", "Other"]];
const SUBS_CHOICES = [["off", "Do not request"], ["now", "Convert now, add a subtitle file"], ["first", "Create first, put inside the video"]];

function newRule() {
  return { name: "New rule", enabled: false, folder: "", min_gb: 0, formats: [], wait_days: 7, include_existing: false, codec: "hevc", encoder: "gpu", speed: "medium", quality: "balanced", audio_langs: null, sub_langs: null, pack_subtitles: false, level_audio: false, boost: "off", rename: true, unmonitor: true, subs: "off" };
}

function moveRule(rules, index, by) {
  const to = index + by;
  if (to < 0 || to >= rules.length) return rules;
  const out = rules.slice();
  out.splice(to, 0, out.splice(index, 1)[0]);
  return out;
}

function ruleDate(seconds) {
  return seconds ? "Waits until " + fmtDate(seconds) : "Ready now";
}

function rulesChanged() {
  $("rules-save").disabled = false;
  $("rules-note").textContent = "Not saved yet.";
}

function ruleCard(rule, index) {
  const id = (suffix) => "rule-" + index + "-" + suffix;
  const set = (key, value) => { rule[key] = value; rulesChanged(); };
  const choice = (key, label, options, value, parse) => {
    const select = el("select", { id: id(key), onchange: (e) => set(key, parse ? parse(e.target.value) : e.target.value) }, options.map(([v, t]) => el("option", { value: v, text: t })));
    select.value = value;
    return el("div", { class: "field" }, el("label", { for: id(key), text: label }), select);
  };
  const typed = (key, label, attrs, parse) => {
    const input = el("input", Object.assign({ id: id(key), oninput: (e) => set(key, parse ? parse(e.target.value) : e.target.value) }, attrs));
    input.value = rule[key];
    return el("div", { class: "field" }, el("label", { for: id(key), text: label }), input);
  };
  const flag = (key, label) => {
    const box = el("input", { type: "checkbox", onchange: (e) => set(key, e.target.checked) });
    box.checked = !!rule[key];
    return el("label", { class: "check" }, box, el("span", { text: label }));
  };
  const langs = (key, label) => {
    const holder = el("div", { class: "lang-list" });
    holder.append(...langBoxes(rule[key] || [], () => { const found = ticked(holder); set(key, found.length ? found : null); }));
    return el("details", null, el("summary", { text: label + " (none ticked keeps every language)" }), holder);
  };
  const formats = el("div", { class: "lang-list" }, RULE_FORMATS.map(([value, text]) => {
    const box = el("input", { type: "checkbox", value, onchange: () => set("formats", ticked(formats)) });
    box.checked = rule.formats.includes(value);
    return el("label", { class: "check" }, box, el("span", { text }));
  }));
  const folders = [["", "Whole library"], ...state.ruleFolders];
  if (rule.folder && !folders.some((f) => f[0] === rule.folder)) folders.push([rule.folder, shortPath(rule.folder)]);
  const preview = el("ul", { class: "rows" });
  const previewNote = el("p", { class: "field-note", role: "status" });
  const reorder = (by) => { state.rules = moveRule(state.rules, index, by); rulesChanged(); drawRules(); };
  return el("form", { class: "glass settings-box rule", onsubmit: (e) => e.preventDefault() },
    flag("enabled", "Rule is on"),
    typed("name", "Name", { type: "text", maxlength: "60" }),
    el("h3", { text: "When a new file matches" }),
    choice("folder", "Folder", folders, rule.folder),
    typed("min_gb", "At least this big (GB, 0 for any size)", { type: "number", min: "0", step: "0.1" }, Number),
    el("fieldset", { class: "langs" }, el("legend", { text: "Current format (none ticked means any)" }), formats),
    typed("wait_days", "Waiting period in days", { type: "number", min: "0", max: "365", step: "1" }, Number),
    flag("include_existing", "Include files already in the library"),
    el("h3", { text: "Then convert it" }),
    choice("codec", "Convert to", [["hevc", "H.265"], ["h264", "H.264"], ["av1", "AV1"], ["copy", "Audio & tracks only (keep video)"]], rule.codec),
    choice("encoder", "Convert with", [["gpu", "Graphics chip when it can"], ["cpu", "Processor"]], rule.encoder),
    choice("speed", "Speed", SPEEDS.map((s) => [s, SPEED_LABEL[s]]), rule.speed),
    choice("quality", "Quality", QUALITIES.map((q) => [q, QUALITY_LABEL[q]]), rule.quality),
    langs("audio_langs", "Audio languages to keep"),
    langs("sub_langs", "Subtitle languages to keep"),
    choice("subs", "Missing subtitles (Zilcho Subs)", SUBS_CHOICES, rule.subs),
    flag("pack_subtitles", "Pack subtitle files into the video"),
    flag("level_audio", "Even out volume"),
    choice("boost", "Volume boost", [["off", "Off"], ["auto", "Auto (boost quiet audio)"], ["low", "Low"], ["medium", "Medium"], ["high", "High"]], rule.boost),
    flag("rename", "Rename converted files"),
    flag("unmonitor", "Stop Sonarr and Radarr monitoring converted files"),
    el("div", { class: "conn-actions" },
      el("button", { type: "button", class: "btn btn-small", onclick: () => guarded(async () => {
        previewNote.textContent = "Looking...";
        try {
          const found = await post("/api/rules/preview", { rule });
          previewNote.textContent = found.count + " " + plural(found.count, "file", "files") + " would be queued. " + found.matching_in_library + " in the library match the folder, size and format.";
          preview.replaceChildren(...found.files.map((f) => textRow(shortPath(f.path), fmtBytes(f.size) + " · " + ruleDate(f.from))));
        } catch (e) { previewNote.textContent = e.message; }
      }) }, "Preview Matches"),
      el("button", { type: "button", class: "btn btn-small", onclick: () => reorder(-1) }, "Move Up"),
      el("button", { type: "button", class: "btn btn-small", onclick: () => reorder(1) }, "Move Down"),
      el("button", { type: "button", class: "btn btn-small btn-danger", onclick: () => { state.rules.splice(index, 1); rulesChanged(); drawRules(); } }, "Remove Rule")),
    previewNote, preview);
}

function drawRules() {
  $("rules-list").replaceChildren(...state.rules.map(ruleCard));
  $("rules-empty").hidden = state.rules.length > 0;
}

function showRulesState(r) {
  const parts = [];
  if (r.message) parts.push(r.message);
  parts.push(r.last_run ? "Last looked for new files on " + fmtDate(r.last_run) + ". Forge looks every hour while a rule is on." : "Forge looks for new files every hour while a rule is on.");
  $("rules-status").textContent = parts.join(" ");
}

async function loadRulesPage() {
  const [r] = await Promise.all([api("/api/rules"), loadSubs().catch(() => {})]);
  const folders = [];
  for (const root of state.roots || []) {
    const d = await api("/api/folders?path=" + encodeURIComponent(root)).catch(() => null);
    for (const f of d ? d.folders : []) folders.push([f.path, f.name]);
  }
  state.ruleFolders = folders;
  state.rules = r.rules;
  $("rules-free").value = r.min_free_gb;
  $("rules-save").disabled = true;
  $("rules-note").textContent = "";
  showRulesState(r);
  drawRules();
}

async function saveRules() {
  try {
    const r = await putJson("/api/rules", { rules: state.rules, min_free_gb: Number($("rules-free").value) || 0 });
    state.rules = r.rules;
    $("rules-save").disabled = true;
    $("rules-note").textContent = "Saved.";
    showRulesState(r);
    drawRules();
  } catch (e) { $("rules-note").textContent = e.message; }
}

function wireRules() {
  $("rules-add").addEventListener("click", () => { if (!state.rules) return; state.rules.push(newRule()); rulesChanged(); drawRules(); });
  $("rules-save").addEventListener("click", saveRules);
  $("rules-free").addEventListener("input", rulesChanged);
  $("rules-run").addEventListener("click", () => guarded(async () => {
    await post("/api/rules/run");
    $("rules-note").textContent = "Scanning the library, then queuing what is due. Only saved rules are used.";
    await pollScan();
  }));
}

// ---------- compare ----------

function readCompareMode() {
  try { return localStorage.getItem(COMPARE_MODE_KEY) === "side" ? "side" : "slider"; } catch (e) { return "slider"; }
}

// One set of pictures, slider and clips; `ids` are its elements and `base` its address.
function makeViewer(ids) {
  const v = { base: null, index: 0, token: 0, hdr: false, mode: "slider" };
  v.sides = ["original", "new"];
  v.url = (name) => v.base + "/compare/" + v.index + "/" + name + "?t=" + v.token;
  v.slide = () => {
    const at = Math.max(0, Math.min(100, Number($(ids.slider).value)));
    // the original is on top and shows from the left edge up to the slider
    $(ids.original).style.clipPath = v.mode === "side" ? "" : "inset(0 " + (100 - at) + "% 0 0)";
    $(ids.line).style.left = at + "%";
  };
  v.setAt = (pct) => {
    const clamped = Math.max(0, Math.min(100, Math.round(pct)));
    $(ids.slider).value = String(clamped);
    v.slide();
  };
  v.setMode = (mode, remember) => {
    v.mode = mode === "side" ? "side" : "slider";
    $(ids.stage).classList.toggle("side-by-side", v.mode === "side");
    if (ids.modeSlider) $(ids.modeSlider).setAttribute("aria-pressed", v.mode === "slider" ? "true" : "false");
    if (ids.modeSide) $(ids.modeSide).setAttribute("aria-pressed", v.mode === "side" ? "true" : "false");
    v.slide();
    if (remember) {
      try { localStorage.setItem(COMPARE_MODE_KEY, v.mode); } catch (e) { /* not remembered */ }
    }
  };
  v.clearClips = () => {
    for (const id of [ids.clipOriginal, ids.clipNew]) { $(id).pause(); $(id).removeAttribute("src"); $(id).load(); }
    $(ids.clips).hidden = true;
  };
  v.show = (index) => {
    v.index = index;
    v.token += 1;
    const token = v.token;
    v.clearClips();
    for (const b of $(ids.moments).children) b.setAttribute("aria-pressed", Number(b.dataset.index) === index ? "true" : "false");
    $(ids.note).textContent = "Preparing the pictures...";
    $(ids.stage).hidden = true;
    let left = 2;
    for (const [index, id] of [ids.original, ids.newer].entries()) {
      const img = $(id);
      img.onload = () => {
        if (token !== v.token || --left) return;
        $(ids.stage).hidden = false;
        v.slide();
        $(ids.note).textContent = v.hdr ? "HDR video: the colours shown here are only approximate." : "";
      };
      img.onerror = () => { if (token === v.token) $(ids.note).textContent = "These pictures could not be prepared."; };
      img.src = v.url(v.sides[index] + ".png");
    }
  };
  v.reset = () => {
    $(ids.moments).replaceChildren();
    $(ids.stage).hidden = true;
    v.clearClips();
    $(ids.clipButton).disabled = true;
    $(ids.slider).value = "50";
    v.setMode(readCompareMode(), false);
  };
  v.ready = (base, found, label) => {
    v.base = base;
    v.hdr = found.hdr;
    $(ids.moments).replaceChildren(...found.moments.map((m) => el("button", { type: "button", class: "btn btn-small", "data-index": m.index, onclick: () => v.show(m.index) }, label(m, found.moments.length))));
    $(ids.clipButton).disabled = false;
    v.show(Math.floor(found.moments.length / 2));
  };
  v.makeClips = async () => {
    const { base, index, token } = v;
    $(ids.clipButton).disabled = true;
    $(ids.note).textContent = "Making the clips. This can take a minute...";
    try {
      await post(base + "/clip", { index });
      if (token !== v.token) return;
      $(ids.clipOriginal).muted = true;
      $(ids.clipNew).muted = true;
      $(ids.clipOriginal).src = v.url(v.sides[0] + ".mp4");
      $(ids.clipNew).src = v.url(v.sides[1] + ".mp4");
      $(ids.clips).hidden = false;
      $(ids.note).textContent = "";
    } catch (e) { $(ids.note).textContent = e.message; }
    finally { $(ids.clipButton).disabled = false; }
  };
  v.playBoth = () => {
    const a = $(ids.clipOriginal), b = $(ids.clipNew);
    b.currentTime = a.currentTime = 0;
    a.play();
    b.play();
  };
  v.stop = () => {
    v.base = null;
    v.token += 1;
    v.clearClips();
    for (const id of [ids.original, ids.newer]) $(id).removeAttribute("src");
  };
  v.wire = () => {
    const stage = $(ids.stage);
    const pointToPct = (e) => {
      const rect = stage.getBoundingClientRect();
      return rect.width > 0 ? ((e.clientX - rect.left) / rect.width) * 100 : 50;
    };
    let dragging = false;
    stage.addEventListener("pointerdown", (e) => {
      if (v.mode === "side") return;
      dragging = true;
      if (stage.setPointerCapture) stage.setPointerCapture(e.pointerId);
      v.setAt(pointToPct(e));
    });
    stage.addEventListener("pointermove", (e) => {
      if (!dragging || v.mode === "side") return;
      v.setAt(pointToPct(e));
    });
    const endDrag = () => { dragging = false; };
    stage.addEventListener("pointerup", endDrag);
    stage.addEventListener("pointercancel", endDrag);
    $(ids.slider).addEventListener("input", v.slide);
    if (ids.modeSlider) $(ids.modeSlider).addEventListener("click", () => v.setMode("slider", true));
    if (ids.modeSide) $(ids.modeSide).addEventListener("click", () => v.setMode("side", true));
    $(ids.clipButton).addEventListener("click", v.makeClips);
    $(ids.both).addEventListener("click", v.playBoth);
  };
  return v;
}

const compare = { item: null, generation: 0, tested: null, draft: null, testing: false, viewer: makeViewer({
  slider: "compare-slider", original: "compare-original", newer: "compare-new", line: "compare-line",
  moments: "compare-moments", note: "compare-note", stage: "compare-stage", clips: "compare-clips",
  clipOriginal: "clip-original", clipNew: "clip-new", clipButton: "compare-clip", both: "clip-both",
  modeSlider: "compare-mode-slider", modeSide: "compare-mode-side",
}) };

function momentText(seconds) {
  const s = Math.round(seconds);
  const two = (n) => String(n).padStart(2, "0");
  return (s >= 3600 ? Math.floor(s / 3600) + ":" + two(Math.floor(s / 60) % 60) : Math.floor(s / 60)) + ":" + two(s % 60);
}

async function openCompare(item) {
  compare.item = item.id;
  const generation = ++compare.generation;
  compare.tested = compare.draft = null;
  compare.testing = false;
  $("compare-redo").disabled = true;
  updateComparePair(false);
  $("compare-name").textContent = item.name;
  compare.viewer.reset();
  $("compare-note").textContent = "Preparing...";
  $("compare-dialog").showModal();
  try {
    const found = await post("/api/review/" + item.id + "/compare");
    if (compare.generation !== generation) return;
    compare.viewer.ready("/api/review/" + item.id, found, (m) => momentText(m.seconds));
    $("compare-redo").disabled = !canRedo(item);
  } catch (e) { $("compare-note").textContent = e.message; }
}

function closedCompare() {
  const item = compare.item;
  compare.item = null;
  compare.generation += 1;
  compare.viewer.stop();
  // removes the temporary copies; the server also clears them when it starts
  if (item !== null) api("/api/review/" + item + "/compare", { method: "DELETE" }).catch(() => {});
}

function updateComparePair(useTest) {
  const viewer = compare.viewer;
  const labels = useTest ? ["Current encode", "Test encode"] : ["Original", "Current encode"];
  viewer.sides = useTest ? ["new", "test"] : ["original", "new"];
  $("compare-left-label").textContent = $("compare-left-clip-label").textContent = labels[0];
  $("compare-right-label").textContent = $("compare-right-clip-label").textContent = labels[1];
  $("compare-original").alt = labels[0] + " at this moment";
  $("compare-new").alt = labels[1] + " at this moment";
  $("compare-slider").setAttribute("aria-label", "Compare " + labels[0] + " on the left with " + labels[1] + " on the right");
  $("compare-pairs").hidden = !compare.tested;
  $("compare-use-test").hidden = !useTest;
  $("compare-test-result").hidden = !useTest;
  if (useTest) {
    const { body, seconds, bytes } = compare.tested;
    const control = qualityControl(body.codec, body.encoder);
    $("compare-test-result").textContent = qualityTextValue(control, body.quality_value)
      + (body.output_bit_depth ? " · " + body.output_bit_depth + "-bit" : "")
      + " · " + SPEED_LABEL[body.speed] + " · " + seconds + " s to encode · " + fmtBytes(bytes) + " test clip";
  }
  $("compare-original-pair").setAttribute("aria-pressed", String(!useTest));
  $("compare-test-pair").setAttribute("aria-pressed", String(useTest));
  const index = useTest ? compare.tested.index : viewer.index;
  for (const button of $("compare-moments").children) {
    button.disabled = useTest && Number(button.dataset.index) !== index;
  }
  if (viewer.base) viewer.show(index);
}

function wireCompare() {
  compare.viewer.wire();
  $("compare-close").addEventListener("click", () => $("compare-dialog").close());
  $("compare-redo").addEventListener("click", () => {
    const item = state.review?.items.find((i) => i.id === compare.item);
    if (!item || !canRedo(item)) return;
    openReviewRedo(item, true);
  });
  $("compare-original-pair").addEventListener("click", () => updateComparePair(false));
  $("compare-test-pair").addEventListener("click", () => updateComparePair(true));
  $("compare-use-test").addEventListener("click", queueTestedRedo);
  $("compare-dialog").addEventListener("close", closedCompare);
}

// ---------- try first ----------

const sample = { id: null, body: null, timer: null, shown: false, viewer: makeViewer({
  slider: "sample-slider", original: "sample-original", newer: "sample-new", line: "sample-line",
  moments: "sample-moments", note: "sample-picture-note", stage: "sample-stage", clips: "sample-clips",
  clipOriginal: "sample-clip-original", clipNew: "sample-clip-new", clipButton: "sample-clip", both: "sample-both",
  modeSlider: "sample-mode-slider", modeSide: "sample-mode-side",
}) };

// The one selected video, or "" when anything else (or nothing) is selected.
function tryPath(selected, files) {
  if (selected.size !== 1) return "";
  const path = selected.values().next().value;
  return (files || []).some((f) => f.path === path && f.video_codec !== "unknown") ? path : "";
}

function sampleSaving(now, expected) {
  if (expected >= now) return "The new file may be bigger than this one.";
  return "Saving: about " + fmtBytes(now - expected) + " (" + Math.round(100 * (now - expected) / now) + "%).";
}

function sampleScore(s) {
  if (s.quality !== null && s.quality !== undefined) return "Picture score of the samples: " + Math.round(s.quality) + " out of 100 (" + s.rating + ").";
  return s.rating || "";
}

function sampleMomentText(m, count) {
  if (count === 1) return "Whole video";
  return ["Start", "Middle", "End"][m.index] || String(m.index + 1);
}

function showSample(s) {
  const running = s.status === "running", ready = s.status === "ready";
  $("sample-progress").hidden = !running;
  $("sample-progress").value = Math.round(100 * s.progress);
  $("sample-cancel").hidden = !running;
  $("sample-change").hidden = running;
  $("sample-convert").hidden = !ready;
  $("sample-result").hidden = !ready;
  $("sample-note").textContent = running ? "Making the samples. This can take a few minutes..." : s.status === "cancelled" ? "Cancelled." : s.reason;
  if (!ready || sample.shown) return;
  sample.shown = true;
  $("sample-now").textContent = fmtBytes(s.current_size);
  $("sample-expected").textContent = "About " + fmtBytes(s.expected_size);
  $("sample-saving").textContent = sampleSaving(s.current_size, s.expected_size);
  $("sample-score").textContent = sampleScore(s);
  const audioEl = $("sample-audio");
  audioEl.textContent = s.audio_note || "";
  audioEl.hidden = !s.audio_note;
  sample.viewer.ready("/api/samples/" + s.id, s, sampleMomentText);
}

async function pollSample() {
  const id = sample.id;
  if (id === null) return;
  let found = null, answered = false;
  try { found = (await api("/api/samples")).sample; answered = true; }
  catch (e) { $("sample-note").textContent = e.message; }
  if (sample.id !== id) return;
  // gone: it was replaced by a sample this person may not see
  if (answered && !found) found = { status: "failed", reason: "Another sample was started.", progress: 0 };
  if (found && found.id !== id) found = { status: "failed", reason: "Another sample was started.", progress: 0 };
  if (found) showSample(found);
  if (!found || found.status === "running" || found.status === "ready") sample.timer = setTimeout(pollSample, found && found.status === "ready" ? 5000 : 1000);
}

// Start a sample. An admin may take over from someone else, after saying so.
async function startSample(body) {
  try { return await post("/api/samples", body); }
  catch (e) {
    if (!(e.status === 409 && /is using Try First/.test(e.message) && isAdmin())) throw e;
    const answer = await askReview({
      title: "Take over Try First?", text: e.message,
      more: "Their sample is closed. Conversions are not affected.", goLabel: "Take Over",
    });
    if (!answer.go) return null;
    return post("/api/samples", Object.assign({}, body, { take_over: true }));
  }
}

async function onTry() {
  const codec = $("codec-pick").value;
  const enc = encoderFor(codec);
  const path = tryPath(state.selected, state.data && state.data.files);
  if (!path) return;
  if (!enc) { toast("Nothing here can make that format. Pick another one.", "error"); return; }
  let summary = null;
  try { summary = await post("/api/queue/tracks", { paths: [path] }); }
  catch (e) { if (wantsFewerLanguages()) { toast("Could not check the languages, so nothing was started. " + e.message, "error"); return; } }
  const body = Object.assign({ paths: [path], codec, encoder: enc.id, priority: 0 }, batchChoices(summary).body);
  const started = await guarded(() => startSample(body));
  if (!started) return;
  sample.id = started.id;
  sample.body = body;
  sample.shown = false;
  $("sample-name").textContent = path.split("/").pop();
  $("sample-notes").replaceChildren(...started.notes.map((text) => el("li", { class: "warn-note", text })));
  sample.viewer.reset();
  showSample({ status: "running", progress: 0, reason: "" });
  $("sample-dialog").showModal();
  pollSample();
}

function closedSample() {
  const id = sample.id;
  sample.id = null;
  clearTimeout(sample.timer);
  sample.viewer.stop();
  // stops the work and removes the temporary copies
  if (id !== null) api("/api/samples/" + id, { method: "DELETE" }).catch(() => {});
}

async function convertSample() {
  const r = await guarded(() => post("/api/queue", sample.body));
  if (!r) return;
  $("sample-dialog").close();
  toast(r.queued ? "Added to the queue." : "Nothing new to add.", r.queued ? "ok" : "");
  state.selected.clear();
  if (r.queued) applyDefaults();
  await guarded(() => refreshAll());
  if (r.queued && matchMedia("(max-width: 900px)").matches) setDrawer(true);
}

function wireSample() {
  sample.viewer.wire();
  $("try-btn").addEventListener("click", onTry);
  $("sample-cancel").addEventListener("click", () => guarded(() => post("/api/samples/" + sample.id + "/cancel")));
  // the choices on the page are untouched, so closing is all "Change Settings" needs
  for (const id of ["sample-change", "sample-close"]) $(id).addEventListener("click", () => $("sample-dialog").close());
  $("sample-convert").addEventListener("click", convertSample);
  $("sample-dialog").addEventListener("close", closedSample);
}

// ---------- notifications ----------

const NOTIFY_EVENTS = [
  ["ready", "Files ready to check"], ["failed", "A conversion failed"], ["finished", "The queue finished"],
  ["space", "Drive low on space"], ["connection", "A connection stopped working"],
];

// What the address box starts with. A saved service address is never sent to the page.
function addressState(p, kind) {
  const same = p.id && p.kind === kind;
  if (kind === "email") return { type: "text", label: "Email address", value: same ? p.email : "", hint: "" };
  return {
    type: "password", label: "Service address", value: "",
    hint: (same ? "A " + p.service_label + " address is saved. Leave this empty to keep it. " : "")
      + "Examples: ntfy://your-topic or discord://id/token. Texts usually need a paid service.",
  };
}

function recipientBody(id, form) {
  return {
    id, name: form.name.trim(), kind: form.kind, address: form.address.trim(), enabled: form.enabled,
    events: NOTIFY_EVENTS.map(([key]) => key).filter((key) => form.events.includes(key)),
  };
}

let notifyCards = 0;

function recipientCard(person) {
  let p = person || { id: null, name: "", kind: "email", email: "", enabled: true, events: NOTIFY_EVENTS.map(([k]) => k), last_result: "" };
  const n = "notify-" + (notifyCards += 1);
  const name = el("input", { type: "text", id: n + "-name", maxlength: "60", autocomplete: "off" });
  const kind = el("select", { id: n + "-kind" }, el("option", { value: "email", text: "Email" }), el("option", { value: "service", text: "Another service" }));
  const address = el("input", { id: n + "-address", autocomplete: "off", spellcheck: "false" });
  const addressLabel = el("label", { for: n + "-address" });
  const hint = el("p", { class: "field-note" });
  const on = el("input", { type: "checkbox" });
  const boxes = NOTIFY_EVENTS.map(([key, label]) => {
    const box = el("input", { type: "checkbox", value: key });
    return el("label", { class: "check" }, box, el("span", { text: label }));
  });
  const status = el("p", { class: "field-note", role: "status" });
  const showAddress = () => {
    const a = addressState(p, kind.value);
    address.type = a.type;
    address.value = a.value;
    addressLabel.textContent = a.label;
    hint.textContent = a.hint;
  };
  const show = () => {
    name.value = p.name;
    kind.value = p.kind;
    on.checked = p.enabled;
    for (const b of boxes) b.querySelector("input").checked = p.events.includes(b.querySelector("input").value);
    status.textContent = p.last_result || "";
    showAddress();
  };
  // saving answers with every entry; this card takes its own (a new one is the last)
  const save = async () => {
    const body = recipientBody(p.id, { name: name.value, kind: kind.value, address: address.value, enabled: on.checked, events: boxes.map((b) => b.querySelector("input")).filter((i) => i.checked).map((i) => i.value) });
    const saved = await putJson("/api/notifications/recipients", body);
    p = saved.recipients.find((r) => r.id === p.id) || saved.recipients[saved.recipients.length - 1];
    show();
  };
  const run = async (fn) => {
    status.textContent = "Working...";
    try { status.textContent = await fn(); } catch (e) { status.textContent = e.message; }
  };
  const card = el("form", { class: "connection notify-card", onsubmit: (e) => { e.preventDefault(); run(async () => { await save(); return "Saved."; }); } },
    el("div", { class: "field" }, el("label", { for: n + "-name", text: "Name" }), name),
    el("div", { class: "field" }, el("label", { for: n + "-kind", text: "Send by" }), kind),
    el("div", { class: "field" }, addressLabel, address, hint),
    el("div", { class: "notify-events", role: "group", "aria-label": "Tell about" }, boxes),
    el("label", { class: "check" }, on, el("span", { text: "Switched on" })),
    el("div", { class: "conn-actions" },
      el("button", { type: "submit", class: "btn btn-primary btn-small", text: "Save" }),
      el("button", { type: "button", class: "btn btn-small", text: "Send Test", onclick: () => run(async () => { await save(); return (await post("/api/notifications/recipients/" + p.id + "/test")).message; }) }),
      el("button", { type: "button", class: "btn btn-small btn-danger", text: "Remove", onclick: () => run(async () => { if (p.id) await api("/api/notifications/recipients/" + p.id, { method: "DELETE" }); card.remove(); return ""; }) })),
    status);
  kind.addEventListener("change", showAddress);
  show();
  return card;
}

function showMail(email) {
  $("mail-host").value = email.host;
  $("mail-port").value = String(email.port);
  $("mail-user").value = email.username;
  $("mail-from").value = email.from;
  $("mail-password").value = "";
  $("mail-password").placeholder = email.has_password ? "Saved. Leave empty to keep it." : "";
}

async function loadNotifications() {
  const found = await api("/api/notifications");
  showMail(found.email);
  $("notify-list").replaceChildren(...found.recipients.map(recipientCard));
}

async function saveMail() {
  const saved = await putJson("/api/notifications/email", {
    host: $("mail-host").value.trim(), port: Number($("mail-port").value) || 587,
    username: $("mail-user").value.trim(), password: $("mail-password").value, sender: $("mail-from").value.trim(),
  });
  showMail(saved.email);
}

function wireNotifications() {
  const run = async (fn) => {
    $("mail-status").textContent = "Working...";
    try { $("mail-status").textContent = await fn(); } catch (e) { $("mail-status").textContent = e.message; }
  };
  $("mail-form").addEventListener("submit", (e) => { e.preventDefault(); run(async () => { await saveMail(); return "Saved."; }); });
  $("mail-test").addEventListener("click", () => run(async () => { await saveMail(); return (await post("/api/notifications/email/test")).message; }));
  $("notify-add").addEventListener("click", () => $("notify-list").append(recipientCard(null)));
}

// ---------- Sonarr and Radarr ----------

function renderConnections(c) {
  state.connections = c;
  for (const app of Object.keys(ARR)) {
    const saved = c[app] || { url: "", has_key: false };
    $("conn-" + app + "-url").value = saved.url;
    $("conn-" + app + "-key").value = "";
    $("conn-" + app + "-hint").textContent = saved.has_key ? "A key is saved. Leave this empty to keep it." : "";
    $("conn-" + app + "-remove").hidden = !saved.has_key;
  }
  const n = c.pending || 0;
  $("conn-pending").textContent = n ? n + " " + plural(n, "update is", "updates are") + " waiting to be sent. Forge tries again every minute." : "";
  $("unmonitor-row").hidden = !Object.keys(ARR).some((app) => c[app] && c[app].has_key);
}

async function loadConnections() { renderConnections(await api("/api/connections")); }

function connectionBody(app) {
  return { url: $("conn-" + app + "-url").value.trim(), api_key: $("conn-" + app + "-key").value.trim() || null };
}

// Runs a connection button and shows the outcome right under it.
async function connectionAction(app, fn) {
  const status = $("conn-" + app + "-status");
  status.textContent = "Please wait...";
  try { status.textContent = await fn(); }
  catch (e) { status.textContent = e.message; }
}

function wireConnections() {
  for (const app of Object.keys(ARR)) {
    const put = (body) => api("/api/connections/" + app, {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    $("conn-" + app + "-test").addEventListener("click", () => connectionAction(app, async () =>
      (await post("/api/connections/" + app + "/test", connectionBody(app))).message));
    $("conn-" + app).addEventListener("submit", (e) => {
      e.preventDefault();
      connectionAction(app, async () => {
        const body = connectionBody(app);
        await put(body);
        await loadConnections();
        return body.url ? "Saved. Use Test Connection to check it." : "Removed.";
      });
    });
    $("conn-" + app + "-remove").addEventListener("click", () => connectionAction(app, async () => {
      await put({ url: "" });
      await loadConnections();
      return "Removed.";
    }));
  }
}

// The new names a batch would get, as lines for the confirm box.
function renameNotes(preview) {
  if (!preview) return ["Files are renamed after conversion where the title can be read safely."];
  const lines = preview.examples.map((x) => x.name + " → " + x.new_name);
  const rest = preview.renamed - preview.examples.length;
  if (rest > 0) lines.push("and " + rest + " more.");
  if (preview.unchanged) lines.push(preview.unchanged + " " + plural(preview.unchanged, "file keeps its name", "files keep their names") + " because the title cannot be read safely.");
  return lines;
}

// ---------- folder view ----------

// Update a list in place: keep rows whose signature is unchanged, rebuild only changed rows,
// and give keyboard focus back to the same button if its row was rebuilt.
function syncList(container, items, keyFn, sigFn, build) {
  const active = document.activeElement;
  let focusKey = null, focusAct = null;
  if (active && container.contains(active)) {
    const row = active.closest("[data-key]");
    if (row) { focusKey = row.dataset.key; focusAct = active.dataset.action || null; }
  }
  const old = new Map([...container.children].map((c) => [c.dataset.key, c]));
  let prev = null;
  for (const it of items) {
    const k = String(keyFn(it));
    const sig = sigFn(it);
    let n = old.get(k);
    old.delete(k);
    if (!n || n.dataset.sig !== sig) {
      const fresh = build(it);
      fresh.dataset.key = k;
      fresh.dataset.sig = sig;
      if (n) n.replaceWith(fresh);
      n = fresh;
    }
    const want = prev ? prev.nextSibling : container.firstChild;
    if (n !== want) container.insertBefore(n, want);
    prev = n;
  }
  for (const n of old.values()) n.remove();
  if (focusKey !== null && !container.contains(document.activeElement)) {
    const row = [...container.children].find((c) => c.dataset.key === focusKey);
    if (row) {
      const t = (focusAct && row.querySelector('[data-action="' + focusAct + '"]')) || row.querySelector("button, input");
      if (t) t.focus();
    }
  }
}

function folderIcon() {
  const svg = svgEl("svg", { class: "folder-svg", viewBox: "0 0 96 80", "aria-hidden": "true", focusable: "false" });
  svg.append(
    svgEl("path", { d: "M6 14a8 8 0 0 1 8-8h22l9 10h37a8 8 0 0 1 8 8v8H6z", fill: "var(--folder-dark)" }),
    svgEl("rect", { x: "4", y: "24", width: "88", height: "50", rx: "9", fill: "var(--folder)" }),
    svgEl("rect", { x: "4", y: "24", width: "88", height: "14", rx: "7", fill: "#fff", opacity: "0.16" }));
  return svg;
}

// "Could save about 2 GB to 3 GB", or one figure when there is no real range.
function savingsText(sv) {
  if (sv && sv.sampled && !(sv.saved_bytes > 0)) return "May not get smaller";
  if (!sv || !(sv.high_saved > 0 || sv.saved_bytes > 0)) return "Nothing to save";
  const low = fmtBytes(sv.low_saved || 0), high = fmtBytes(sv.high_saved || sv.saved_bytes);
  return "Could save " + (low === high ? "about " + high : low + " to " + high);
}

function basisText(sv) {
  if (!sv || !(sv.high_saved > 0 || sv.saved_bytes > 0 || sv.sampled)) return "";
  if (sv.sampled && sv.low_saved === sv.high_saved) return "From your sample";
  const n = sv.based_on || 0;
  if (!n) return "Based on general guesses";
  return "Based on " + n + " of your own " + plural(n, "result", "results");
}

function savingsBadge(sv, files) {
  if (!files) return el("span", { class: "badge none", text: "No videos here" });
  const text = savingsText(sv);
  return el("span", { class: text.startsWith("Could") ? "badge" : "badge none", text });
}

function statusLine(status, files) {
  const cls = STATUS_CLASS[status] || "grey";
  const label = files === 0 ? "No videos found" : (STATUS_LABEL[status] || STATUS_LABEL.grey);
  return el("span", { class: "card-status" }, el("span", { class: "dot " + cls, "aria-hidden": "true" }), label);
}

function pickBox(path, name, onChange) {
  const input = el("input", { type: "checkbox", "data-action": "pick", "aria-label": "Select " + name });
  input.checked = state.selected.has(path);
  input.addEventListener("change", () => {
    if (input.checked) state.selected.add(path); else state.selected.delete(path);
    onChange(input.checked);
    updateSelectionUi();
  });
  return el("label", { class: "pick" }, input);
}

function folderCardSignature(folder) {
  return JSON.stringify(folder) + state.selected.has(folder.path) + state.selectingFolders;
}

function folderCard(f) {
  const cls = STATUS_CLASS[f.status] || "grey";
  const selected = state.selected.has(f.path);
  const selecting = state.selectingFolders;
  const card = el("div", { class: "card " + cls + (selected ? " selected" : ""), role: "listitem", "data-path": f.path });
  const info = el("span", { class: "card-info" },
    el("span", { class: "card-name", text: f.name }),
    statusLine(f.status, f.files),
    savingsBadge(f.savings, f.files),
    el("span", { class: "card-meta", text: f.files ? basisText(f.savings) : "" }),
    el("span", { class: "card-meta", text: f.files ? f.files + " " + plural(f.files, "file", "files") + ", " + f.converted + " done, " + fmtBytes(f.size_bytes) : "" }));
  const label = selecting ? "Select " + f.name : "Open folder " + f.name;
  const action = el("button", {
    type: "button", class: "card-open", "data-action": "open",
    "aria-label": label + ". " + (f.files === 0 ? "No videos found" : STATUS_LABEL[f.status] || STATUS_LABEL.grey) + ". " + (f.files ? savingsText(f.savings) : "Nothing to save"),
    "aria-pressed": selecting ? String(selected) : null,
    onclick: () => {
      if (!selecting) { navigate(f.path); return; }
      const picked = !state.selected.has(f.path);
      if (picked) state.selected.add(f.path); else state.selected.delete(f.path);
      card.classList.toggle("selected", picked);
      action.setAttribute("aria-pressed", String(picked));
      card.dataset.sig = folderCardSignature(f);
      updateSelectionUi();
    },
  }, selecting && el("span", { class: "folder-check", "aria-hidden": "true", text: "✓" }), folderIcon(), info);
  card.append(action);
  return card;
}

function codecLabel(c) { return CODEC_LABEL[c] || (c && c !== "unknown" ? c.toUpperCase() : "Unknown format"); }

// ---------- what is being watched ----------

const WATCH_EVERY_MS = 20000;
const watching = { files: new Set(), sig: "" };

function nowLine(item) {
  return [(item.paused ? "\u23f8 " : "\u25b6 ") + (item.title || "Something (the server did not say which file)"),
    item.server + " \u00b7 " + (item.paused ? "paused" : "playing")];
}

function showWatchingNow(data) {
  const sig = JSON.stringify(data);
  if (sig === watching.sig) return;
  watching.sig = sig;
  watching.files = new Set(data.files);
  $("now-watching").hidden = data.items.length === 0;
  $("now-list").replaceChildren(...data.items.map((i) => textRow(...nowLine(i))));
  upgradeTips($("now-watching"));
  renderFolder();
}

async function pollWatching() {
  try {
    if (state.tab === "library" && !document.hidden) showWatchingNow(await api("/api/now-watching"));
  } catch (e) { /* the next round tries again */ }
  setTimeout(pollWatching, WATCH_EVERY_MS);
}

function fileRow(f) {
  const cls = STATUS_CLASS[f.status] || "grey";
  const row = el("li", { class: "file" + (state.selected.has(f.path) ? " selected" : "") });
  const pick = pickBox(f.path, f.name, (on) => row.classList.toggle("selected", on));
  const chips = [el("span", { class: "chip", text: codecLabel(f.video_codec) })];
  if (watching.files.has(f.path)) chips.unshift(el("span", { class: "chip warn" }, "\u25b6 Being watched"));
  if (f.width && f.height) chips.push(el("span", { class: "chip", text: resolutionLabel(f.width, f.height) }));
  if (f.hdr) chips.push(el("span", { class: "chip" }, "HDR", tip(TIPS.hdr, "About HDR")));
  if (f.dolby_vision) chips.push(el("span", { class: "chip warn" }, "⚠ Dolby Vision", tip(TIPS.dolby, "About Dolby Vision")));
  if (f.hardlinked) chips.push(el("span", { class: "chip warn" }, "⚠ Linked copy", tip(TIPS.hardlink, "About linked files")));
  const basis = basisText(f.savings);
  const sv = savingsText(f.savings) + (basis === "From your sample" ? " (from your sample)" : "");
  row.append(pick,
    el("div", { class: "file-main" },
      el("span", { class: "file-name", text: f.name }),
      el("span", { class: "file-line" }, chips)),
    el("div", { class: "file-side" },
      el("span", { class: "file-status" }, el("span", { class: "dot " + cls, "aria-hidden": "true" }), STATUS_LABEL[f.status] || STATUS_LABEL.grey),
      el("span", { text: fmtBytes(f.size_bytes) }),
      el("span", null, sv, " ", tip(TIPS.savings, "About the estimate"))));
  if (f.status === "red" && f.fail_reason) row.append(el("span", { class: "file-reason", text: "Problem: " + f.fail_reason }));
  return row;
}

// ---------- hide completed ----------

const HIDE_KEY = "forge-hide-done";

function readHideDone() {
  try { return localStorage.getItem(HIDE_KEY) === "1"; } catch (e) { return false; }
}

// What to show. "Completed" is green: every video already in the chosen format.
function shownItems(data, hide, query = "", status = "") {
  const q = String(query || "").trim().toLowerCase();
  const open = (x) => !hide || x.status !== "green";
  const match = (x) => open(x) && (!status || x.status === status)
    && (!q || String(x.name || x.path || "").toLowerCase().includes(q));
  const folders = data.folders.filter(match), files = data.files.filter(match);
  if (!q && !status) {
    const gone = [[data.folders.length - folders.length, "folder"], [data.files.length - files.length, "file"]]
      .filter(([n]) => n).map(([n, what]) => n + " completed " + plural(n, what, what + "s"));
    return { folders, files, hidden: gone.length ? gone.join(" and ") + " hidden" : "" };
  }
  const bits = [];
  if (status) bits.push("colour: " + (FILTER_LABEL[status] || status));
  if (q) bits.push('matching "' + query.trim() + '"');
  if (hide) bits.push("completed hidden");
  const counts = [];
  if (data.folders.length) counts.push(folders.length + " of " + data.folders.length + " " + plural(data.folders.length, "folder", "folders"));
  if (data.files.length) counts.push(files.length + " of " + data.files.length + " " + plural(data.files.length, "file", "files"));
  return { folders, files, hidden: "Showing " + (counts.join(", ") || "0 items") + " (" + bits.join(", ") + ")" };
}

// Tracks can be cleaned up in any format, so nothing counts as completed then.
function visibleNow() {
  return shownItems(state.data, $("hide-done").checked && $("codec-pick").value !== "copy"
    && !requestedDepth(), state.filterQuery, state.filterStatus);
}

function renderFolder() {
  const d = state.data;
  if (!d) return;
  const grid = $("folder-grid");
  $("hide-done").disabled = $("codec-pick").value === "copy" || !!requestedDepth();
  const shown = visibleNow();
  // a hidden item must never be acted on
  const visible = new Set([...shown.folders, ...shown.files].map((x) => x.path));
  for (const x of [...d.folders, ...d.files]) if (!visible.has(x.path)) state.selected.delete(x.path);
  $("hidden-note").hidden = !shown.hidden;
  $("hidden-note").textContent = shown.hidden;
  const selSig = (p) => (state.selected.has(p) ? "1" : "0");
  syncList(grid, shown.folders, (f) => f.path, folderCardSignature, folderCard);
  const empty = $("folders-empty");
  empty.hidden = shown.folders.length > 0;
  if (d.folders.length && !shown.folders.length) {
    empty.textContent = (state.filterQuery || state.filterStatus)
      ? "No folders match your current filter."
      : "Every folder here is completed and hidden.";
  } else if (!d.folders.length) {
    empty.textContent = d.path === null
      ? "No media folders were found. Ask whoever set up this app to check the media folder setting. Press Scan library after adding videos."
      : "There are no folders inside this one.";
  }
  const fs = $("files-section");
  fs.hidden = d.path === null || (shown.files.length === 0);
  syncList($("file-list"), shown.files, (f) => f.path, (f) => JSON.stringify(f) + selSig(f.path) + watching.files.has(f.path), fileRow);
  const more = $("files-more");
  more.hidden = !d.truncated;
  if (d.truncated) more.textContent = "Showing the first " + d.files.length + " of " + d.total_files + " files in this folder.";
  upgradeTips(document.getElementById("main"));
  renderCrumbs();
  $("back-btn").hidden = d.path === null;
  updateSelectionUi();
}

function renderCrumbs() {
  const nav = $("crumbs");
  const sig = String(state.path) + "|" + state.roots.join("|");
  if (nav.dataset.sig === sig) return;
  nav.dataset.sig = sig;
  nav.replaceChildren();
  const atTop = state.path === null;
  nav.append(el("button", { type: "button", class: "crumb", "aria-current": atTop ? "page" : null, onclick: () => !atTop && navigate(null) }, "Library"));
  if (atTop) return;
  const root = state.roots.filter((r) => state.path === r || state.path.startsWith(r + "/")).sort((a, b) => b.length - a.length)[0];
  let cur;
  const parts = [];
  if (root) {
    cur = root;
    parts.push({ name: root.split("/").filter(Boolean).pop() || root, path: root });
    for (const seg of state.path.slice(root.length).split("/").filter(Boolean)) {
      cur = cur.replace(/\/$/, "") + "/" + seg;
      parts.push({ name: seg, path: cur });
    }
  } else {
    parts.push({ name: state.path.split("/").filter(Boolean).pop() || state.path, path: state.path });
  }
  parts.forEach((p, i) => {
    const last = i === parts.length - 1;
    nav.append(el("span", { class: "sep", "aria-hidden": "true", text: "›" }),
      el("button", { type: "button", class: "crumb", "aria-current": last ? "page" : null, onclick: () => !last && navigate(p.path) }, p.name));
  });
}

function folderUrl(path) {
  const q = new URLSearchParams({ target: viewTarget(), mode: speedMode(), quality: chosenQuality(), speed: chosenSpeed() });
  if (path) q.set("path", path);
  return "/api/folders?" + q.toString();
}

async function refreshFolder(keepSelection) {
  const token = ++state.loadToken;
  const [data, top] = await Promise.all([
    api(folderUrl(state.path)),
    state.path === null ? null : api(folderUrl(null)).catch(() => null),
  ]);
  if (token !== state.loadToken) return;
  state.data = data;
  state.rootData = state.path === null ? data : top;
  if (!keepSelection) state.selected.clear();
  else {
    const here = new Set([...data.folders.map((f) => f.path), ...data.files.map((f) => f.path)]);
    for (const p of [...state.selected]) if (!here.has(p)) state.selected.delete(p);
  }
  state.tracks = null;  // files may have changed, so ask for the languages again
  renderFolder();
  renderLibraryTotal();
}

function renderLibraryTotal() {
  const d = state.rootData;
  if (!d) return;
  const total = d.folders.reduce((n, f) => n + ((f.savings && f.savings.saved_bytes) || 0), 0);
  $("stat-library").textContent = fmtBytes(total);
}

function navigate(path) {
  if (state.filterQuery) {
    state.filterQuery = "";
    if ($("folder-search")) $("folder-search").value = "";
  }
  const h = path ? "#" + encodeURIComponent(path) : "#";
  if (location.hash === h || (!path && location.hash === "")) { loadFromHash(); return; }
  location.hash = h;
}

let lastRoute = "#";
function loadFromHash() {
  const wanted = location.hash.slice(1);
  if (ADMIN_TABS.includes(wanted) && !allowedTab(wanted, state.me)) history.replaceState(null, "", "#");
  const h = location.hash;
  if (h === "#main" || h === "#review-main" || h === "#settings-main" || h === "#history-main" || h === "#health-main" || h === "#rules-main" || h === "#account-main") {
    // A skip link: put the real route back in the address bar and move focus. Never reload or blank.
    history.replaceState(null, "", lastRoute);
    const t = $(h.slice(1));
    if (t && !t.closest("[hidden]")) t.focus();
    return;
  }
  lastRoute = h || "#";
  if (location.hash === "#review") { setTab("review"); return; }
  if (location.hash === "#settings" && allowedTab("settings", state.me)) { setTab("settings"); return; }
  if (location.hash === "#history") { setTab("history"); return; }
  if (location.hash === "#health") { setTab("health"); return; }
  if (location.hash === "#rules" && allowedTab("rules", state.me)) { setTab("rules"); return; }
  if (location.hash === "#account") { setTab("account"); return; }
  setTab("library");
  let p = null;
  try { p = location.hash.length > 1 ? decodeURIComponent(location.hash.slice(1)) : null; } catch (e) { p = null; }
  state.path = p;
  state.selected.clear();
  state.selectingFolders = false;
  guarded(async () => {
    try { await refreshFolder(false); }
    catch (e) {
      if (state.path !== null) { state.path = null; history.replaceState(null, "", "#"); await refreshFolder(false); }
      throw e;
    }
  });
}

// ---------- selection and Start ----------

function currentItems() {
  const d = state.data;
  if (!d) return { folders: [], files: [], paths: [], selectedMode: false };
  if (state.selected.size) {
    return {
      folders: d.folders.filter((f) => state.selected.has(f.path)),
      files: d.files.filter((f) => state.selected.has(f.path)),
      paths: [...state.selected], selectedMode: true,
    };
  }
  return { folders: d.folders, files: d.files, paths: d.path === null ? d.folders.map((f) => f.path) : [d.path], selectedMode: false };
}

function summarize() {
  const codec = $("codec-pick").value;
  const target = viewTarget();
  const depth = requestedDepth();
  const it = currentItems();
  let count = 0, saved = 0, size = 0;
  for (const f of it.folders) {
    count += codec === "copy" || depth ? f.files : Math.max(0, f.files - f.converted);
    saved += (f.savings && f.savings.saved_bytes) || 0;
    size += (f.savings && f.savings.current_bytes) || 0;
  }
  for (const f of it.files) {
    if (f.video_codec === "unknown") continue;
    if (codec === "copy" || f.video_codec !== target || (depth && f.bit_depth !== depth)) {
      count += 1;
      saved += (f.savings && f.savings.saved_bytes) || 0;
      size += (f.savings && f.savings.current_bytes) || 0;
    }
  }
  return { count, saved, size, codec, it };
}

function waitingReady() { return !!(state.settings.review_dir && state.settings.review_ready); }

// What happens to the old video, in plain words, for the Convert box and the confirm box.
function originalPolicy() {
  if (waitingReady()) {
    return "The old video is moved to the waiting folder so you can test the new one. You delete it later from the Waiting to Delete tab.";
  }
  return "The old video is kept next to the new one as .original.";
}

function setTipText(t, text) {
  t.dataset.tip = text;
  const b = t.querySelector(".tip-bubble");
  if (b) b.textContent = text;
}

function updateOriginalNote() {
  $("original-note").textContent = originalPolicy();
  renderMoreNotes();  // moving subtitle files depends on the waiting folder too
}

function describe(s) {
  const origin = waitingReady() ? "old videos moved to the waiting folder to test" : "old videos kept as .original";
  if (s.codec === "copy") {
    return "Clean up streams in about " + s.count + " " + plural(s.count, "file", "files") + " (the picture is not re-made), " + origin;
  }
  const depth = requestedDepth();
  if (depth) return "Convert eligible videos to " + CODEC_LABEL[s.codec] + " " + depth + "-bit, " + origin;
  return "Convert about " + s.count + " " + plural(s.count, "file", "files") + " to " + CODEC_LABEL[s.codec] +
    (s.saved > 0 ? ", about " + fmtBytes(s.saved) + " saved" : "") + ", " + origin;
}

function selectionLabel(selected, data) {
  const n = selected.size;
  if (!n) return "0 selected";
  if (!data) return n + " selected";
  const folderPaths = new Set((data.folders || []).map((f) => f.path));
  let folders = 0, files = 0;
  for (const p of selected) {
    if (folderPaths.has(p)) folders++; else files++;
  }
  if (folders && !files) return folders + " " + plural(folders, "folder", "folders") + " selected";
  if (files && !folders) return files + " " + plural(files, "file", "files") + " selected";
  return n + " items selected";
}

function updateSelectBar() {
  const bar = $("select-bar");
  if (!bar) return;
  const d = state.data;
  const show = state.tab === "library" && !!d && state.selected.size > 0;
  bar.hidden = !show;
  if (show) {
    $("select-bar-count").textContent = selectionLabel(state.selected, d);
    $("select-bar-start").disabled = state.starting;
    $("select-bar-try").hidden = !tryPath(state.selected, d.files);
  }
  if (document.body && document.body.classList) document.body.classList.toggle("has-select-bar", show);
  if (document.documentElement && document.documentElement.style && document.documentElement.style.setProperty) {
    document.documentElement.style.setProperty("--select-bar-h", show ? (bar.offsetHeight || 68) + "px" : "0px");
  }
}

function updateSelectionUi() {
  const n = state.selected.size;
  $("clear-sel-btn").hidden = n === 0;
  const d = state.data;
  const selectFolders = $("select-folders-btn");
  selectFolders.hidden = !d || !d.folders.length;
  selectFolders.textContent = state.selectingFolders ? "Done Selecting" : "Select Folders";
  $("folder-select-note").hidden = !state.selectingFolders;
  $("select-all-btn").hidden = !d || !d.folders.length;
  if (!d) { $("start-note").textContent = ""; updateSelectBar(); return; }
  const where = n ? n + " selected" : (d.path === null ? "the whole library" : "this folder");
  $("start-note").textContent = "Will act on " + where + ".";
  $("start-btn").disabled = state.starting;
  $("try-btn").hidden = !tryPath(state.selected, d.files);
  updateSelectBar();
  ensureTracks();
}

// The choices sent with a batch. `summary` is the languages of what is being converted.
function batchChoices(summary) {
  const pack = $("pack-subs").checked;
  const rows = summary ? languageRows(summary, pack) : { audio: [], subs: [] };
  const unscanned = summary ? summary.unscanned : 0;
  const audio = keepList(rows.audio, state.defaults.audio_langs, state.box.audio, unscanned);
  const subs = keepList(rows.subs, state.defaults.sub_langs, state.box.subs, unscanned);
  return {
    body: {
      speed: chosenSpeed(), quality: chosenQuality(),
      quality_value: currentCodec() === "copy" ? undefined : state.box.qualityValue,
      output_bit_depth: requestedDepth(),
      audio_langs: audio.keep, sub_langs: subs.keep,
      pack_subtitles: pack, move_subtitles: pack && waitingReady() && $("move-subs").checked,
      level_audio: $("level-audio").checked, boost: $("boost-pick").value,
      rename: $("rename-pick").checked,
      unmonitor: !$("unmonitor-row").hidden && $("unmonitor-pick").checked,
      subs: ($("subs-field").hidden ? "" : $("subs-pick").value) || "off",
    },
    dropped: { audio: audio.dropped, subs: subs.dropped },
    unscanned,
  };
}

function choiceNotes(c, codec, encoderId) {
  const b = c.body;
  const notes = [];
  if (codec !== "copy") {
    const speed = offeredSpeeds(state.hardware, encoderId).length ? "Speed: " + SPEED_LABEL[b.speed] + ". " : "";
    const control = qualityControl(codec, encoderId);
    notes.push(speed + "Picture quality: " + qualityTextValue(control, qualityNumber(control, b.quality, b.quality_value)) + ".");
    if (b.output_bit_depth) notes.push("Output bit depth: " + b.output_bit_depth + "-bit.");
  }
  const left = [];
  if (c.dropped.audio.length) left.push("audio in " + c.dropped.audio.map(langName).join(", "));
  if (c.dropped.subs.length) left.push("subtitles in " + c.dropped.subs.map(langName).join(", "));
  if (left.length) {
    notes.push("Left out of the new videos: " + left.join("; ") + ". The old videos still have them.");
    if (b.audio_langs && !b.audio_langs.length) notes.push("A video that would have no sound left keeps all of its sound.");
  }
  if (c.unscanned && wantsFewerLanguages()) {
    notes.push("Every language is kept, because " + c.unscanned + " " + plural(c.unscanned, "file has", "files have") + " not been checked for languages yet. Cancel and press Scan library if you want to leave some out.");
  }
  if (b.subs === "now") notes.push("Missing subtitles are requested from Zilcho Subs after each video is converted.");
  if (b.subs === "first") notes.push("Each video waits until Zilcho Subs has made its missing subtitles, then they are put inside it.");
  if (b.pack_subtitles) {
    notes.push("Subtitle files beside a video are packed into it. " + (b.move_subtitles
      ? "The loose files then move to the waiting folder with the old video."
      : "The loose files stay where they are."));
  }
  const sound = [];
  if (b.level_audio) sound.push("loud and quiet scenes evened out");
  if (BOOST_LABEL[b.boost]) sound.push(BOOST_LABEL[b.boost]);
  if (sound.length) notes.push("An extra sound track is added (" + sound.join(", ") + ") and plays first. The original sound stays.");
  return notes;
}

async function onStart() {
  if (state.starting) return;
  state.starting = true;
  $("start-btn").disabled = true;
  try { await startBatch(); }
  finally {
    state.starting = false;
    $("start-btn").disabled = false;
  }
}

async function startBatch() {
  const codec = $("codec-pick").value;
  const enc = encoderFor(codec);
  if (!enc) { toast("Nothing here can make that format. Pick another one.", "error"); return; }
  const s = summarize();
  if (s.count === 0) { toast("Everything here is already in that format. Nothing to do.", "ok"); return; }
  if (!s.it.paths.length) { toast("Choose a folder first.", "error"); return; }
  let summary = null;
  try { summary = await post("/api/queue/tracks", { paths: s.it.paths }); }
  catch (e) {
    // without the list, what would be left out cannot be shown, so do not guess
    if (wantsFewerLanguages()) { toast("Could not check the languages, so nothing was started. " + e.message, "error"); return; }
  }
  const choices = batchChoices(summary);
  const dlg = $("confirm-dialog");
  $("confirm-text").textContent = describe(s) + ".";
  const notes = $("confirm-notes");
  notes.replaceChildren();
  notes.append(el("li", { text: originalPolicy() }));
  if (codec !== "copy" && s.saved < 0.1 * s.size) {
    notes.append(el("li", { class: "warn-note", text: "⚠ These videos are not expected to get smaller. They may already be in a small format, and the new files could even be bigger. Cancel if you only want to save space." }));
  }
  for (const text of choiceNotes(choices, codec, enc.id)) notes.append(el("li", { text }));
  if (choices.body.rename) {
    const preview = await post("/api/queue/preview", { paths: s.it.paths, codec, output_bit_depth: requestedDepth() }).catch(() => null);
    notes.append(el("li", {}, "New file names:", el("ul", { class: "rename-preview" }, renameNotes(preview).map((text) => el("li", { text })))));
  }
  if (choices.body.unmonitor) notes.append(el("li", { text: "Sonarr and Radarr will stop monitoring these files." }));
  if (codec !== "copy") {
    const hw = state.hardware;
    const e = hw && hw.ready ? hw.encoders.find((x) => x.id === enc.id) : null;
    const who = enc.id === "cpu" ? "the processor" : "graphics";
    const how = enc.id === "cpu" ? "slower, smaller files." : "faster, slightly larger files.";
    notes.append(el("li", { text: "Converted with " + who + (e ? " (" + e.label + ")" : "") + ": " + how }));
    notes.append(el("li", { text: "Dolby Vision's extra layer is dropped; the normal HDR picture stays when the file has one." }));
  }
  notes.append(el("li", { text: "Files linked to other copies will not free space until those copies are gone." }));
  notes.append(el("li", { text: "The numbers above are estimates." }));
  const choice = await new Promise((resolve) => {
    dlg.addEventListener("close", () => resolve(dlg.returnValue), { once: true });
    dlg.returnValue = "cancel";
    dlg.showModal();
  });
  if (choice !== "go") return;
  const r = await guarded(() => post("/api/queue", Object.assign(
    { paths: s.it.paths, codec, encoder: enc.id, priority: 0 }, choices.body)));
  if (!r) return;
  const skip = r.skipped ? " (" + r.skipped + " skipped: already done or not videos)" : "";
  toast(r.queued ? "Added " + r.queued + " " + plural(r.queued, "file", "files") + " to the queue" + skip + "." : "Nothing new to add" + skip + ".", r.queued ? "ok" : "");
  state.selected.clear();
  if (r.queued) applyDefaults();  // the changes were for that batch only
  await guarded(() => refreshAll());
  if (r.queued && matchMedia("(max-width: 900px)").matches) setDrawer(true);
}

// ---------- who may do what ----------

const ADMIN_TABS = ["rules", "settings"];

function allowedTab(name, me) {
  return !me || me.role !== "user" || !ADMIN_TABS.includes(name);
}

// The server enforces every rule; this only keeps unusable buttons off the page.
function isAdmin() { return !state.me || state.me.role !== "user"; }

// Where password links go is for the super admin to decide.
function lockSuperOnly(role) {
  const locked = role !== "super";
  for (const box of document.querySelectorAll("fieldset[data-super]")) box.disabled = locked;
  for (const note of document.querySelectorAll(".super-note")) note.hidden = !locked;
}

function mayChange(j) { return isAdmin() || !!j.mine; }

function addedBy(j) {
  if (!j.added_by) return "";
  return "Added by " + (j.mine ? "you" : j.added_by);
}

// ---------- queue and stats ----------

function jobIsActive(j) { return j.status === "queued" || j.status === "running"; }

// Anything but the file being converted can be selected, if it is yours to change.
function jobPickable(j) { return j.status !== "running" && mayChange(j); }

// The move to ask for when `dragged` jobs are dropped on the waiting job `target`.
function dropMove(queued, dragged, target) {
  if (dragged.includes(target) || !queued.includes(target)) return null;
  const rest = queued.filter((id) => !dragged.includes(id));
  const downward = queued.indexOf(target) > Math.min(...dragged.map((id) => queued.indexOf(id)));
  if (!downward) return { where: "before", before: target };
  const next = rest[rest.indexOf(target) + 1];
  return next === undefined ? { where: "bottom" } : { where: "before", before: next };
}

function waitingText(j, label) {
  if (j.watched) return "Being watched. It keeps its place and converts after playback stops";
  const subtitles = j.subs === "first" && j.subs_state !== "done" && j.subs_state !== "failed";
  return subtitles ? "Waiting for subtitles from Zilcho Subs" : "Waiting to convert to " + label;
}

function jobNode(j) {
  const running = j.status === "running";
  const top = el("div", { class: "job-top" });
  if (jobPickable(j)) {
    const box = el("input", { type: "checkbox", "data-action": "pick", "aria-label": "Select " + j.name });
    box.checked = state.queueSel.has(j.id);
    box.addEventListener("change", () => {
      if (box.checked) state.queueSel.add(j.id); else state.queueSel.delete(j.id);
      updateQueueBar();
    });
    top.append(el("label", { class: "job-pick" }, box));
  }
  top.append(
    el("span", { class: "dot " + (j.status === "failed" ? "glow-red" : jobIsActive(j) ? "glow-yellow" : "grey"), "aria-hidden": "true" }),
    el("span", { class: "job-name", text: j.name }));
  if (jobIsActive(j) && mayChange(j)) {
    top.append(el("button", { type: "button", class: "btn btn-danger", "data-action": "cancel", "aria-label": "Cancel " + j.name, onclick: () => cancelJob(j.id) }, "Cancel"));
  }
  const node = el("li", { class: "job", "data-id": j.id }, top);
  const pct = Math.round(Math.max(0, Math.min(1, j.progress || 0)) * 100);
  if (running) {
    const bar = el("div", { class: "bar", role: "progressbar", "aria-label": "Progress for " + j.name, "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": pct }, el("span"));
    bar.firstChild.style.width = pct + "%";
    node.append(bar);
  }
  let info = "", cls = "job-info";
  const label = CODEC_LABEL[j.codec] || j.codec;
  if (running) info = jobStageText(j, label, pct);
  else if (j.status === "queued") info = waitingText(j, label);
  else if (j.status === "failed") { info = "Problem: " + (j.reason || "it did not finish."); cls += " bad"; }
  else if (j.status === "cancelled") info = "Cancelled";
  node.append(el("span", { class: cls, text: info }));
  if (j.redo) node.append(el("span", { class: "job-info", text: "Redo from held original" }));
  if (j.status === "failed" && j.detail) node.append(failureDetails(j.detail));
  if (addedBy(j)) node.append(el("span", { class: "job-info", text: addedBy(j) }));
  if (j.warnings && j.warnings.length) for (const w of [].concat(j.warnings)) node.append(el("span", { class: "job-info", text: "⚠ " + w }));
  if (j.status === "queued" && isAdmin()) {
    node.draggable = true;
    node.addEventListener("dragstart", (e) => {
      state.drag = j.id;
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", String(j.id));
    });
    node.addEventListener("dragover", (e) => { if (state.drag !== null) e.preventDefault(); });
    node.addEventListener("drop", (e) => { e.preventDefault(); onDrop(j.id); });
    node.addEventListener("dragend", () => { state.drag = null; renderQueue(); });
  }
  return node;
}

function cancelJob(id) {
  guarded(async () => { await post("/api/queue/" + id + "/cancel"); await refreshQueue(); });
}

function queuedIds() {
  return state.queue.jobs.filter((j) => j.status === "queued").map((j) => j.id);
}

function onDrop(target) {
  const dragged = state.drag;
  state.drag = null;
  if (dragged === null) return;
  const queued = queuedIds();
  const ids = state.queueSel.has(dragged) ? queued.filter((id) => state.queueSel.has(id)) : [dragged];
  const move = dropMove(queued, ids, target);
  if (!move) return;
  queueAction(() => post("/api/queue/move", Object.assign({ ids }, move)));
}

function queueAction(fn) {
  return guarded(async () => {
    try { await fn(); } finally { await refreshQueue(); }
  });
}

function moveSelected(where) {
  const ids = queuedIds().filter((id) => state.queueSel.has(id));
  if (ids.length) queueAction(() => post("/api/queue/move", { ids, where }));
}

function removeSelected() {
  const ids = [...state.queueSel];
  if (!ids.length) return;
  queueAction(async () => {
    const r = await post("/api/queue/remove", { ids });
    state.queueSel.clear();
    toast("Removed " + r.removed + " " + plural(r.removed, "item", "items") + " from the queue.", "ok");
  });
}

async function onClearQueue() {
  const answer = await askReview({
    title: "Clear the queue?",
    text: "All waiting, failed and cancelled items are removed from the queue and listed in History. The file being converted now continues.",
    more: "No video files are changed.",
    goLabel: "Clear Queue",
  });
  if (!answer.go) return;
  await queueAction(async () => {
    const r = await post("/api/queue/clear");
    state.queueSel.clear();
    toast("Removed " + r.removed + " " + plural(r.removed, "item", "items") + " from the queue.", "ok");
  });
}

function updateQueueBar() {
  const jobs = state.queue.jobs.filter(jobPickable);
  const n = jobs.filter((j) => state.queueSel.has(j.id)).length;
  $("queue-bar").hidden = jobs.length === 0;
  $("queue-clear-btn").hidden = jobs.length === 0;
  $("queue-moves").hidden = n === 0;
  $("queue-all").checked = n > 0 && n === jobs.length;
  $("queue-all").indeterminate = n > 0 && n < jobs.length;
  $("queue-all-label").textContent = n ? n + " selected" : "Select all";
  const waiting = queuedIds().some((id) => state.queueSel.has(id));
  for (const id of ["queue-top", "queue-up", "queue-down", "queue-bottom"]) $(id).disabled = !waiting;
}

function queueStateText(q) {
  const first = q.paused ? "The queue is paused. A file that is already converting will finish." : (q.waiting_reason || "");
  return [first, ...(q.server_warnings || [])].filter(Boolean).join(" ");
}

function renderQueue() {
  const q = state.queue;
  if (state.drag !== null) return;  // never redraw under a drag in progress
  const known = new Set(q.jobs.filter(jobPickable).map((j) => j.id));
  for (const id of [...state.queueSel]) if (!known.has(id)) state.queueSel.delete(id);
  // the server sends them in run order: converting, waiting, then problems
  syncList($("job-list"), q.jobs, (j) => j.id,
    (j) => JSON.stringify([j.status, j.stage, j.progress, j.reason, j.detail, j.warnings, j.codec, j.subs_state, j.mine, j.added_by, j.watched, state.queueSel.has(j.id)]), jobNode);
  const waiting = queuedIds().length;
  const total = q.queued_total || waiting;
  const more = $("queue-more");
  more.hidden = total <= waiting;
  more.textContent = total > waiting ? "Showing the next " + waiting + " of " + total + " waiting files." : "";
  $("queue-empty").hidden = q.jobs.length > 0;
  const runningCount = q.jobs.filter((j) => j.status === "running").length;
  $("queue-count").textContent = String(total + runningCount);
  const headPill = $("queue-head-count");
  if (headPill) {
    const bits = [];
    if (runningCount) bits.push(runningCount + " converting");
    if (total) bits.push(total + " waiting");
    headPill.hidden = !bits.length;
    headPill.textContent = bits.join(" · ");
  }
  $("pause-btn").textContent = q.paused ? "Resume" : "Pause";
  $("pause-btn").setAttribute("aria-pressed", q.paused ? "true" : "false");
  $("retry-btn").hidden = !q.jobs.some((j) => j.status === "failed" && mayChange(j));
  $("queue-state").textContent = queueStateText(q);
  updateQueueBar();
  document.body.classList.toggle("converting", q.jobs.some((j) => j.status === "running") && !q.paused);
}

// ---------- stages, scores and short paths ----------

const STAGE_TEXT = {
  checking_audio: "Checking audio volume",
  checking: "Checking the new video", scoring: "Scoring the picture quality",
  saving: "Saving to your library",
};

function jobStageText(j, label, pct) {
  if (j.stage === "waiting") return "New video ready. Waiting for playback to stop before replacing the file";
  const what = STAGE_TEXT[j.stage] || (j.codec === "copy" ? "Updating audio & tracks" : "Converting to " + label);
  return what + ": " + pct + "%";
}

function qualityText(item) {
  if (item.quality === null || item.quality === undefined) return item.quality_note || "";
  return "Picture quality: " + item.quality_note + " (" + Math.round(item.quality) + " of 100)";
}

// A library path without the library folder in front, which is easier to read.
function shortPath(path) {
  const root = (state.roots || []).find((r) => path.startsWith(r.replace(/\/+$/, "") + "/"));
  return root ? path.slice(root.replace(/\/+$/, "").length + 1) : path;
}

function setBar(id, fraction) {
  const pct = Math.round(Math.max(0, Math.min(1, fraction || 0)) * 100);
  $(id).firstElementChild.style.width = pct + "%";
  $(id).setAttribute("aria-valuenow", String(pct));
}

function textRow(name, ...notes) {
  return el("li", { class: "row" }, el("span", { class: "row-name", text: name }),
    notes.filter(Boolean).map((n) => el("span", { class: "job-info", text: n })));
}

// ---------- library health ----------

const REPORT_SECTIONS = [
  ["unreadable", "Files that could not be read"], ["no_audio", "Videos with no sound"],
  ["missing_audio", "Missing your audio languages"], ["missing_subtitles", "Missing your subtitle languages"],
];

let damageTimer = null;
let audioCheckTimer = null;
const audioSel = new Set();

function moreNote(shown, count) {
  return count > shown ? el("p", { class: "field-note", text: "Showing " + shown + " of " + count + "." }) : null;
}

function reportSection(title, count, rows, shown) {
  return el("details", null, el("summary", { text: title + ": " + count }),
    el("ul", { class: "rows" }, rows), moreNote(shown, count));
}

function renderReport(r) {
  const parts = REPORT_SECTIONS.map(([key, title]) => reportSection(title, r[key].count,
    r[key].files.map((f) => textRow(shortPath(f.path),
      key === "missing_audio" || key === "missing_subtitles" ? (f.note ? "Has: " + f.note.split(", ").map(langName).join(", ") : "Has none") : f.note)),
    r[key].files.length));
  parts.push(reportSection("Possible duplicates", r.duplicates.count,
    r.duplicates.groups.map((g) => el("li", { class: "row" }, el("span", { class: "row-name", text: g.name }),
      g.files.map((f) => el("span", { class: "job-info", text: shortPath(f.path) + " (" + fmtBytes(f.size) + ")" })))),
    r.duplicates.groups.length));
  parts.push(reportSection("Video formats", r.formats.length,
    r.formats.map((f) => textRow(codecLabel(f.format), f.files + " " + plural(f.files, "file", "files") + ", " + fmtBytes(f.bytes))),
    r.formats.length));
  $("report-sections").replaceChildren(...parts);
  const notes = [r.total ? r.total + " " + plural(r.total, "video", "videos") + " in your library." : "No videos yet. Press Scan Library first."];
  if (r.unscanned) notes.push(r.unscanned + " " + plural(r.unscanned, "video has", "videos have") + " not been checked for languages. Scan the library to include them.");
  if (!r.languages.audio.length || !r.languages.subtitles.length) notes.push("Missing languages are checked for the languages you choose to keep in Settings.");
  $("report-summary").textContent = notes.join(" ");
}

function damageText(d) {
  if (d.running) {
    const at = d.done + " of " + d.total + " files";
    if (d.paused) return "Paused at " + at + "." + (d.file_progress > 0 && d.file_progress < 1 ? " The current file finishes first." : "");
    if (d.waiting) return "Waiting for the current conversion to finish. " + at + " done.";
    if (d.hold_reason) return d.hold_reason + " " + at + " done.";
    return "Checking " + at + (d.current ? ": " + shortPath(d.current) : "");
  }
  const found = d.problem_count ? d.problem_count + " " + plural(d.problem_count, "file has", "files have") + " problems." : (d.checked ? "No problems found." : "");
  const checked = d.checked ? d.checked + " " + plural(d.checked, "file", "files") + " checked so far. " : "No files have been checked yet. ";
  return (d.cancelled ? "Check cancelled. " : "") + checked + found;
}

function renderDamage(d) {
  $("damage-running").hidden = !d.running;
  $("damage-start").hidden = d.running;
  $("damage-pause").hidden = $("damage-cancel").hidden = !d.running;
  $("damage-pause").textContent = d.paused ? "Resume" : "Pause";
  $("damage-where").disabled = $("damage-again").disabled = !!d.running;
  if (d.running) {
    setBar("damage-bar", d.total ? d.done / d.total : 0);
    setBar("damage-file-bar", d.file_progress);
  }
  $("damage-text").textContent = damageText(d);
  state.damage = d;
  syncList($("damage-list"), d.problems, (p) => p.path, (p) => JSON.stringify(p), (p) => textRow(shortPath(p.path),
    p.result === "unplayable" ? "Could not be played through" : "Played through, with errors reported", p.detail));
}

async function pollDamage() {
  clearTimeout(damageTimer);
  try { renderDamage(await api("/api/damage-check")); setOffline(false); } catch (e) { setOffline(true); }
  if (state.tab === "health") damageTimer = setTimeout(pollDamage, state.damage && state.damage.running ? 2000 : 10000);
}

function damageAction(path, body) {
  return guarded(async () => { try { await post(path, body); } finally { await pollDamage(); } });
}

function audioCheckText(d) {
  if (d.running) {
    const at = d.done + " of " + d.total + " files";
    if (d.paused) return "Paused at " + at + "." + (d.file_progress > 0 && d.file_progress < 1 ? " The current file finishes first." : "");
    if (d.waiting) return "Waiting for the current conversion to finish. " + at + " done.";
    if (d.hold_reason) return d.hold_reason + " " + at + " done.";
    return "Checking audio " + at + (d.current ? ": " + shortPath(d.current) : "");
  }
  const found = d.quiet_count
    ? d.quiet_count + " quiet " + plural(d.quiet_count, "video", "videos") + " found (below " + d.threshold_lufs + " LUFS)."
    : (d.checked ? "No quiet audio found." : "");
  const checked = d.checked ? d.checked + " " + plural(d.checked, "file", "files") + " checked so far. " : "No files have been checked yet. ";
  return (d.cancelled ? "Check cancelled. " : "") + checked + found;
}

function updateAudioBar() {
  const files = (state.audioCheck && state.audioCheck.quiet_files) || [];
  const valid = new Set(files.map((f) => f.path));
  for (const p of [...audioSel]) if (!valid.has(p)) audioSel.delete(p);
  $("audio-check-actions").hidden = files.length === 0;
  $("audio-sel-clear").hidden = audioSel.size === 0;
  const b = $("audio-boost-sel");
  b.disabled = audioSel.size === 0;
  b.textContent = audioSel.size ? "Boost Selected (" + audioSel.size + ")" : "Boost Selected";
}

function audioQuietRow(f) {
  const checked = audioSel.has(f.path);
  const box = el("input", { type: "checkbox", "aria-label": "Select " + shortPath(f.path) });
  box.checked = checked;
  box.addEventListener("change", () => {
    if (box.checked) audioSel.add(f.path); else audioSel.delete(f.path);
    row.classList.toggle("selected", box.checked);
    updateAudioBar();
  });
  const gain = Number(f.recommended_gain || 0);
  const gainStr = Number.isInteger(gain) ? String(gain) : gain.toFixed(1);
  const detail = Number(f.lufs).toFixed(1) + " LUFS · suggested boost +" + gainStr + " dB";
  const row = el("li", { class: "row audio-row" + (checked ? " selected" : "") },
    el("label", { class: "audio-pick" }, box, el("span", { class: "row-name", text: shortPath(f.path) })),
    el("span", { class: "job-info", text: detail }));
  return row;
}

function renderAudioCheck(d) {
  $("audio-check-running").hidden = !d.running;
  $("audio-check-start").hidden = d.running;
  $("audio-check-pause").hidden = $("audio-check-cancel").hidden = !d.running;
  $("audio-check-pause").textContent = d.paused ? "Resume" : "Pause";
  $("audio-check-where").disabled = $("audio-check-again").disabled = !!d.running;
  if (d.running) {
    setBar("audio-check-bar", d.total ? d.done / d.total : 0);
    setBar("audio-check-file-bar", d.file_progress);
  }
  $("audio-check-text").textContent = audioCheckText(d);
  state.audioCheck = d;
  syncList($("audio-check-list"), d.quiet_files || [], (f) => f.path,
    (f) => JSON.stringify([f, audioSel.has(f.path)]), audioQuietRow);
  updateAudioBar();
}

async function pollAudioCheck() {
  clearTimeout(audioCheckTimer);
  try { renderAudioCheck(await api("/api/audio-check")); setOffline(false); } catch (e) { setOffline(true); }
  if (state.tab === "health") audioCheckTimer = setTimeout(pollAudioCheck, state.audioCheck && state.audioCheck.running ? 2000 : 10000);
}

function audioCheckAction(path, body) {
  return guarded(async () => { try { await post(path, body); } finally { await pollAudioCheck(); } });
}

async function onBoostQuietSelected() {
  const paths = [...audioSel];
  if (!paths.length) return;
  const levelAudio = !!($("audio-boost-level") && $("audio-boost-level").checked);
  await guarded(async () => {
    const r = await post("/api/queue", {
      paths,
      codec: "copy",
      encoder: "cpu",
      boost: "auto",
      level_audio: levelAudio,
      rename: false,
      unmonitor: false,
    });
    audioSel.clear();
    updateAudioBar();
    for (const box of $("audio-check-list").querySelectorAll('input[type="checkbox"]')) box.checked = false;
    for (const row of $("audio-check-list").children) row.classList.remove("selected");
    const msg = r.queued
      ? "Queued " + r.queued + " " + plural(r.queued, "video", "videos") + " for auto audio boost" + (levelAudio ? " & volume leveling" : "") + " (video untouched)."
      : "Those videos are already queued.";
    toast(msg, r.queued ? "ok" : "");
    refreshQueue().catch(() => {});
  });
}

// The whole library, the folder open on the Library page, and each top folder.
async function fillDamageChoices() {
  const options = [["", "Whole library"]];
  if (state.path) options.push([state.path, "Folder open on the Library page: " + shortPath(state.path)]);
  for (const root of state.roots || []) {
    const d = await api("/api/folders?path=" + encodeURIComponent(root)).catch(() => null);
    for (const f of d ? d.folders : []) if (f.path !== state.path) options.push([f.path, f.name]);
  }
  for (const id of ["damage-where", "audio-check-where"]) {
    const select = $(id);
    if (!select) continue;
    const chosen = select.value;
    select.replaceChildren(...options.map(([value, text]) => el("option", { value, text })));
    if (options.some((o) => o[0] === chosen)) select.value = chosen;
  }
}

async function loadHealthPage() {
  $("report-summary").textContent = "Preparing the report...";
  guarded(fillDamageChoices);
  pollDamage();
  pollAudioCheck();
  renderReport(await api("/api/health-report"));
}

function wireHealth() {
  $("damage-start").addEventListener("click", () => damageAction("/api/damage-check",
    { path: $("damage-where").value || null, again: $("damage-again").checked }));
  $("damage-pause").addEventListener("click", () => damageAction("/api/damage-check/" + (state.damage && state.damage.paused ? "resume" : "pause")));
  $("damage-cancel").addEventListener("click", () => damageAction("/api/damage-check/cancel"));
  $("audio-check-start").addEventListener("click", () => audioCheckAction("/api/audio-check",
    { path: $("audio-check-where").value || null, again: $("audio-check-again").checked }));
  $("audio-check-pause").addEventListener("click", () => audioCheckAction("/api/audio-check/" + (state.audioCheck && state.audioCheck.paused ? "resume" : "pause")));
  $("audio-check-cancel").addEventListener("click", () => audioCheckAction("/api/audio-check/cancel"));
  $("audio-sel-all").addEventListener("click", () => {
    for (const f of (state.audioCheck && state.audioCheck.quiet_files) || []) audioSel.add(f.path);
    for (const row of $("audio-check-list").children) {
      const box = row.querySelector('input[type="checkbox"]');
      if (box) { box.checked = true; row.classList.add("selected"); }
    }
    updateAudioBar();
  });
  $("audio-sel-clear").addEventListener("click", () => {
    audioSel.clear();
    for (const row of $("audio-check-list").children) {
      const box = row.querySelector('input[type="checkbox"]');
      if (box) box.checked = false;
      row.classList.remove("selected");
    }
    updateAudioBar();
  });
  $("audio-boost-sel").addEventListener("click", onBoostQuietSelected);
}

// ---------- savings ----------

function monthName(text) {
  const [y, m] = String(text).split("-").map(Number);
  return new Date(y, m - 1, 1).toLocaleDateString(undefined, { year: "numeric", month: "long" });
}

function renderSavings(s) {
  $("savings").hidden = !s.freed && !s.waiting;
  $("savings-freed").textContent = fmtBytes(s.freed);
  $("savings-waiting").textContent = fmtBytes(s.waiting);
  $("savings-groups").replaceChildren(...s.groups.map((g) => textRow(g.name,
    [g.freed ? fmtBytes(g.freed) + " saved" : "", g.waiting ? fmtBytes(g.waiting) + " waiting to be freed" : ""].filter(Boolean).join(" · "),
    g.files + " " + plural(g.files, "video", "videos"))));
  $("savings-groups-more").hidden = s.group_count <= s.groups.length;
  $("savings-groups-more").textContent = "Showing the largest " + s.groups.length + " of " + s.group_count + ".";
  $("savings-months").replaceChildren(...s.months.map((m) => textRow(monthName(m.month), fmtBytes(m.freed) + " saved")));
  $("savings-months-empty").hidden = s.months.length > 0;
}

// ---------- history ----------

const ORIGINAL_LABEL = {
  waiting: "Original waiting to be deleted", deleted: "Original deleted", restored: "Original restored",
  missing: "Original missing from the waiting folder", dismissed: "Original removed from the waiting list",
  superseded: "Replaced by a newer conversion", kept: "Original kept beside the new file",
};

function historyText(j) {
  if (j.status === "failed") return "Failed: " + (j.reason || "it did not finish.");
  if (j.status === "cancelled") return "Removed from the queue";
  const parts = ["Converted to " + (CODEC_LABEL[j.codec] || j.codec)];
  if (j.codec === "copy") parts[0] = j.reason === "No audio boost needed." ? "Audio checked" : "Audio & tracks updated";
  if (j.original_size > 0 && j.new_size > 0 && j.reason !== "No audio boost needed.") parts.push(fmtBytes(j.original_size) + " → " + fmtBytes(j.new_size));
  if (ORIGINAL_LABEL[j.original]) parts.push(ORIGINAL_LABEL[j.original]);
  return parts.join(" · ");
}

function failureDetails(detail) {
  return el("details", { class: "job-info job-details" },
    el("summary", {}, "Technical details"),
    el("pre", { text: detail }));
}

function historyNode(j) {
  const date = fmtDate(j.finished_at || j.created_at);
  const repaired = j.status === "done" && j.repair_note;
  const colour = j.status === "failed" ? "glow-red" : repaired ? "glow-purple" : j.status === "done" ? "glow-green" : "grey";
  const node = el("li", { class: "job", "data-id": j.id },
    el("div", { class: "job-top" },
      el("span", { class: "dot " + colour, "aria-hidden": "true" }),
      el("span", { class: "job-name", text: j.name }),
      el("span", { class: "job-info", text: date })),
    el("span", { class: "job-info" + (j.status === "failed" ? " bad" : ""), text: historyText(j) }));
  if (j.status === "failed" && j.detail) node.append(failureDetails(j.detail));
  if (addedBy(j)) node.append(el("span", { class: "job-info", text: addedBy(j) }));
  if (j.status === "done" && qualityText(j)) node.append(el("span", { class: "job-info", text: qualityText(j) }));
  if (j.status === "done" && j.audio_note) node.append(el("span", { class: "job-info", text: j.audio_note }));
  if (repaired) node.append(repairNote(j.repair_note));
  // the line above already says where the original is, which may since have changed
  for (const w of [].concat(j.warnings || []).filter((w) => !/in your waiting folder;/.test(w))) node.append(el("span", { class: "job-info", text: "⚠ " + w }));
  return node;
}

const HISTORY_GROUPS = [
  ["all", "All", () => true],
  ["done", "Done", (j) => j.status === "done"],
  ["repaired", "Repaired", (j) => j.status === "done" && !!j.repair_note],
  ["failed", "Failed", (j) => j.status === "failed"],
  ["cancelled", "Removed", (j) => j.status === "cancelled"],
];

function filterHistory(jobs, group, query) {
  const entry = HISTORY_GROUPS.find((g) => g[0] === group) || HISTORY_GROUPS[0];
  const q = (query || "").trim().toLowerCase();
  return (jobs || []).filter((j) => {
    if (!entry[2](j)) return false;
    if (!q) return true;
    return [j.name, j.reason, j.repair_note, j.added_by].some((s) => s && String(s).toLowerCase().includes(q));
  });
}

function renderHistory() {
  const d = state.historyData;
  if (!d) return;
  const box = $("history-filter");
  if (box) {
    box.replaceChildren();
    for (const [key, label, test] of HISTORY_GROUPS) {
      const count = d.jobs.filter(test).length;
      if (key !== "all" && !count && state.historyFilter !== key) continue;
      const b = el("button", {
        type: "button",
        class: "btn btn-small history-chip" + (state.historyFilter === key ? " active" : ""),
        "aria-pressed": state.historyFilter === key ? "true" : "false",
        text: key === "all" ? label + " (" + d.jobs.length + ")" : label + " (" + count + ")",
      });
      b.addEventListener("click", () => { state.historyFilter = key; renderHistory(); });
      box.append(b);
    }
  }
  const shown = filterHistory(d.jobs, state.historyFilter, state.historyQuery);
  syncList($("history-list"), shown, (j) => j.id, (j) => JSON.stringify([j.status, j.reason, j.detail, j.repair_note, j.original, j.warnings, j.mine, j.added_by]), historyNode);
  const empty = $("history-empty");
  empty.hidden = shown.length > 0;
  empty.textContent = d.jobs.length
    ? "No history items match your current filter."
    : "Finished conversions and items removed from the queue are listed here.";
  const base = d.total > d.jobs.length
    ? "Showing the newest " + d.jobs.length + " of " + d.total + " items."
    : (d.total ? d.total + " " + plural(d.total, "item", "items") : "");
  const filtered = state.historyFilter !== "all" || state.historyQuery.trim();
  $("history-summary").textContent = filtered && d.jobs.length
    ? "Showing " + shown.length + " of " + d.jobs.length + " loaded " + plural(d.jobs.length, "item", "items") + "."
    : base;
}

async function refreshHistory() {
  guarded(async () => renderSavings(await api("/api/savings")));
  state.historyData = await api("/api/history");
  renderHistory();
}

function renderStats() {
  const s = state.stats;
  if (!s) return;
  $("stat-converted").textContent = String(s.files_done);
  $("stat-saved").textContent = fmtBytes(s.bytes_saved_total);
  $("stat-waiting").textContent = String(s.jobs_queued + s.jobs_running);
}

function setOffline(off) { $("offline-banner").hidden = !off; }

async function refreshQueue() {
  const [q, s] = await Promise.all([api("/api/queue"), api("/api/stats")]);
  setOffline(false);
  state.queue = q;
  state.stats = s;
  renderQueue();
  renderStats();
  if (state.tab !== "review") renderBadge(waitingCount(s));
  const nowActive = new Set(q.jobs.filter(jobIsActive).map((j) => j.id));
  let finished = false;
  for (const id of state.prevActive) if (!nowActive.has(id)) finished = true;
  const changed = finished || nowActive.size !== state.prevActive.size;
  state.prevActive = nowActive;
  schedulePoll();
  if (changed) await refreshFolder(true).catch(() => {});
  if (changed && state.tab === "history") await refreshHistory().catch(() => {});
}

async function refreshAll() {
  await Promise.all([refreshQueue(), refreshFolder(true)]);
}

let pollTimer = null;
function schedulePoll() {
  clearTimeout(pollTimer);
  if (state.tab === "review") return; // the Waiting page does its own polling
  const busy = state.prevActive.size > 0;
  pollTimer = setTimeout(async () => {
    try { await refreshQueue(); } catch (e) { setOffline(true); schedulePoll(); /* retry quietly */ }
  }, busy ? 2000 : 10000);
}

// ---------- scan ----------

let scanTimer = null;
let scanFails = 0;
async function pollScan() {
  clearTimeout(scanTimer);
  let p;
  try { p = await api("/api/scan"); scanFails = 0; } catch (e) {
    scanFails += 1;
    if (scanFails >= 5) {
      scanFails = 0;
      state.scan = { running: false };
      $("scan-progress").hidden = true;
      $("scan-btn").disabled = false;
      toast("Lost touch with the scan. Check that the server is running, then press Scan library again.", "error");
      return;
    }
    scanTimer = setTimeout(pollScan, 2000);
    return;
  }
  const was = state.scan.running;
  state.scan = p;
  const box = $("scan-progress");
  box.hidden = !p.running;
  $("scan-btn").disabled = !!p.running;
  if (p.running) {
    $("scan-text").textContent = scanText(p);
    $("scan-pause").textContent = p.paused ? "Resume" : "Pause";
    $("scan-bar").classList.toggle("still", !!p.paused);
    scanTimer = setTimeout(pollScan, 1000);
  } else if (was) {
    if (p.cancelled) toast("Scan cancelled after " + p.files + " " + plural(p.files, "file", "files") + ". The next scan skips files already read.");
    else toast("Scan finished: " + p.files + " " + plural(p.files, "file", "files") + " checked" + (p.errors ? ", " + p.errors + " could not be read" : "") + ".", p.errors ? "" : "ok");
    if (state.tab === "health") guarded(loadHealthPage);
    await guarded(() => refreshAll());
  }
}

function scanText(p) {
  const count = p.files + " " + plural(p.files, "file", "files") + " checked";
  if (p.paused) return "Scan paused: " + count + ".";
  const cur = p.current ? p.current.split("/").filter(Boolean).pop() : "";
  return "Scanning: " + count + (cur ? " (" + cur + ")" : "");
}

function scanAction(action) {
  return guarded(async () => { try { await post("/api/scan/" + action); } finally { await pollScan(); } });
}

async function onScan() {
  const r = await guarded(() => post("/api/scan"));
  if (r) { state.scan = { running: true }; await pollScan(); }
}

// ---------- drawer (phones) ----------

function setDrawer(open) {
  $("queue-panel").classList.toggle("open", open);
  $("queue-toggle").setAttribute("aria-expanded", open ? "true" : "false");
  document.body.classList.toggle("queue-open", open);
}

// ---------- tabs ----------

const TAB_IDS = ["library", "review", "history", "health", "rules", "settings", "account"];

function waitingCount(stats) {
  const n = stats ? Number(stats.files_waiting_delete) : 0;
  return n > 0 ? n : 0;
}

function renderBadge(n) {
  const b = $("review-badge");
  b.hidden = !n;
  b.textContent = String(n);
  $("tab-review").classList.toggle("attention", n > 0);  // stands out while files need a decision
  $("tab-review").setAttribute("aria-label", n ? "Waiting to Delete, " + n + " " + plural(n, "video", "videos") + " waiting" : "Waiting to Delete");
}

function setTab(name) {
  const was = state.tab;
  state.tab = name;
  for (const id of TAB_IDS) {
    const on = id === name;
    const t = $("tab-" + id);
    t.setAttribute("aria-selected", on ? "true" : "false");
    t.tabIndex = on ? 0 : -1;
    $("panel-" + id).hidden = !on;
  }
  $("legend-row").hidden = name !== "library";
  updateSelectBar();
  if (name === "history") guarded(refreshHistory);
  if (name === "health") guarded(loadHealthPage); else { clearTimeout(damageTimer); clearTimeout(audioCheckTimer); }
  if (name === "rules") guarded(loadRulesPage);
  if (name === "review") {
    clearTimeout(pollTimer);
    $("skip-link").textContent = "Skip to waiting videos";
    $("skip-link").setAttribute("href", "#review-main");
    refreshReviewSoon(0);
  } else {
    clearTimeout(reviewTimer);
    state.reviewToken += 1;
    const skip = { settings: ["Skip to settings", "#settings-main"], history: ["Skip to history", "#history-main"], health: ["Skip to library health", "#health-main"], rules: ["Skip to rules", "#rules-main"], account: ["Skip to my account", "#account-main"] }[name]
      || ["Skip to folders", "#main"];
    $("skip-link").textContent = skip[0];
    $("skip-link").setAttribute("href", skip[1]);
    if (was === "review") {
      guarded(() => refreshAll());
      schedulePoll();
    }
  }
  if (name === "settings") guarded(loadSettingsPage);
}

function goTab(name) {
  const h = name !== "library" ? "#" + name : (state.path ? "#" + encodeURIComponent(state.path) : "#");
  if (location.hash === h || (h === "#" && location.hash === "")) { loadFromHash(); return; }
  location.hash = h;
}

function wireTabs() {
  TAB_IDS.forEach((id) => {
    const t = $("tab-" + id);
    t.addEventListener("click", () => goTab(id));
    t.addEventListener("keydown", (e) => {
      // arrows move among the tabs this person has
      const mine = TAB_IDS.filter((name) => allowedTab(name, state.me));
      const tabs = mine.map((name) => $("tab-" + name));
      const i = mine.indexOf(id);
      let j = null;
      if (e.key === "ArrowRight") j = (i + 1) % tabs.length;
      else if (e.key === "ArrowLeft") j = (i + tabs.length - 1) % tabs.length;
      else if (e.key === "Home") j = 0;
      else if (e.key === "End") j = tabs.length - 1;
      if (j === null) return;
      e.preventDefault();
      tabs[j].focus();
      goTab(mine[j]);
    });
  });
}

// ---------- waiting to be deleted ----------

const NEW_MISSING_RE = /not where it was left/i;
const MARKER_RE = /looks empty or different|did not put there/i;

let reviewTimer = null;
function refreshReviewSoon(ms) {
  clearTimeout(reviewTimer);
  reviewTimer = setTimeout(() => {
    if (state.tab === "review" && !document.hidden) refreshReview();
  }, ms);
}

function reviewAvailable(i) {
  return !!(state.review && state.review.ready && i.status === "waiting" && i.held_present);
}

function reviewRestorable(i) { return reviewAvailable(i) && !i.redo_status; }
function reviewDeletable(i) { return reviewRestorable(i) && !i.locked; }
function canRedo(i) { return reviewRestorable(i) && i.new_present; }

// A Missing row can only be taken off the list; no file is touched.
function reviewRemovable(i) { return i.status === "missing"; }

// What a ticked row would be used for. A tick is dropped when this changes.
function reviewKind(i) { return reviewRestorable(i) ? "waiting" : reviewRemovable(i) ? "remove" : ""; }

async function refreshReview() {
  const token = ++state.reviewToken;
  let data;
  try {
    data = await api("/api/review");
  } catch (e) {
    if (token !== state.reviewToken) return;
    if (e.status === 409) {
      state.reviewStarting = true;
      setOffline(false);
      renderReview();
    } else {
      setOffline(true);
    }
    if (state.tab === "review") refreshReviewSoon(e.status === 409 ? 3000 : 10000);
    return;
  }
  if (token !== state.reviewToken) return;
  state.reviewStarting = false;
  setOffline(false);
  const before = new Map((state.review ? state.review.items : []).map((i) => [i.id, reviewKind(i)]));
  state.review = data;
  state.settings = { review_dir: data.configured ? data.dir : null, review_ready: !!data.ready, review_warning: data.warning || "" };
  updateOriginalNote();
  const known = new Set(data.items.map((i) => i.id));
  for (const i of data.items) {
    if (!reviewKind(i) || (before.has(i.id) && before.get(i.id) !== reviewKind(i))) state.reviewSel.delete(i.id);
  }
  for (const id of [...state.reviewSel]) if (!known.has(id)) state.reviewSel.delete(id);
  for (const id of [...state.reviewNotes.keys()]) if (!known.has(id)) state.reviewNotes.delete(id);
  renderReview();
  if (state.tab === "review") refreshReviewSoon(10000);
}

function fmtDate(ts) {
  const d = new Date(Number(ts) * 1000);
  if (isNaN(d.getTime())) return "";
  return d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

function reviewChip(i, ready) {
  if (!ready) return { label: "Not checked", cls: "chip warn", mark: "?" };
  if (i.status === "missing") return { label: "Missing", cls: "chip bad", mark: "✗" };
  return { label: "Waiting", cls: "chip ok", mark: "●" };
}

function repairNote(note) {
  return el("span", { class: "repair-note" },
    el("strong", { class: "chip repaired", text: "Completed with a fix" }),
    el("span", { text: note }));
}

function reviewRow(i) {
  const ready = !!(state.review && state.review.ready);
  const can = reviewDeletable(i);
  const row = el("li", { class: "rv" + (i.repair_note ? " repaired" : "") + (state.reviewSel.has(i.id) ? " selected" : ""), "data-id": i.id });
  const input = el("input", { type: "checkbox", "data-action": "pick", "aria-label": "Select " + i.name });
  input.checked = state.reviewSel.has(i.id);
  input.disabled = !reviewKind(i);
  input.addEventListener("change", () => {
    if (input.checked) state.reviewSel.add(i.id); else state.reviewSel.delete(i.id);
    row.classList.toggle("selected", input.checked);
    updateReviewBar();
  });
  const chip = reviewChip(i, ready);
  const chips = [el("span", { class: chip.cls }, el("span", { "aria-hidden": "true" }, chip.mark), chip.label)];
  if (i.locked) chips.push(el("span", { class: "chip" }, "Locked"));
  if (i.redo_status) chips.push(el("span", { class: "chip warn" }, i.redo_status === "queued" ? "Redo queued" : "Redo in progress"));
  if (i.status === "missing") chips.push(tip(TIPS.missing, "Why a video can be missing"));
  if (ready && i.status === "waiting" && !i.new_present) chips.push(el("span", { class: "chip warn" }, "⚠ New video not found"));
  if (i.linked) chips.push(el("span", { class: "chip warn" }, "⚠ Linked copy"), tip(TIPS.hardlink, "About linked files"));
  const extraSize = i.size_new - i.size_original;
  const saves = i.saved > 0 ? "saves " + fmtBytes(i.saved)
    : extraSize > 0 ? "No space saved · " + fmtBytes(extraSize) + " larger" : "No space saved";
  const moved = fmtDate(i.created_at);
  const main = el("div", { class: "rv-main" },
    el("span", { class: "rv-name", text: i.name }),
    el("span", { class: "rv-sizes" + (i.saved <= 0 ? " no-savings" : "") }, fmtBytes(i.size_original) + " → " + fmtBytes(i.size_new) + ", ", el("strong", { text: saves })),
    el("span", { class: "rv-line" }, moved ? "Moved " + moved : "", chips));
  const score = qualityText(i);
  if (score) main.append(el("span", { class: "rv-line" + (i.quality_note === "Take a look" ? " look" : ""), text: score }));
  if (i.audio_note) main.append(el("span", { class: "rv-line", text: i.audio_note }));
  if (i.repair_note) main.append(repairNote(i.repair_note));
  const msg = state.reviewNotes.get(i.id) || i.note;
  if (msg) main.append(el("span", { class: "rv-msg", role: "note", text: msg }));
  const actions = el("div", { class: "rv-actions" }, reviewRemovable(i)
    ? el("button", { type: "button", class: "btn", "data-admin": "", "data-action": "remove", "data-can": "1", "aria-label": "Remove from list: " + i.name, onclick: () => onReviewRemove([i]) }, "Remove From List")
    : [
      el("button", { type: "button", class: "btn btn-danger", "data-admin": "", "data-action": "delete", "data-can": can ? "1" : "0", disabled: !can, "aria-label": "Delete original: " + i.name, onclick: () => onReviewDelete([i]) }, "Delete Original"),
      el("button", { type: "button", class: "btn", "data-action": "compare", "data-can": reviewAvailable(i) && i.new_present ? "1" : "0", "aria-label": "Compare: " + i.name, onclick: () => openCompare(i) }, "Compare"),
      el("button", { type: "button", class: "btn", "data-admin": "", "data-action": "redo", "data-can": canRedo(i) ? "1" : "0", "aria-label": "Redo from original: " + i.name, onclick: () => openReviewRedo(i) }, "Redo"),
      el("button", { type: "button", class: "btn", "data-admin": "", "data-action": "restore", "data-can": reviewRestorable(i) ? "1" : "0", "aria-label": "Restore original: " + i.name, onclick: () => onReviewRestore(i) }, "Restore Original"),
      el("button", { type: "button", class: "btn review-lock", "data-admin": "", "data-action": "lock", "data-can": reviewAvailable(i) ? "1" : "0", "aria-label": "Protect original from deletion: " + i.name, "aria-pressed": String(!!i.locked), title: i.locked ? "Unlock original" : "Lock original", onclick: () => onReviewLock(i) }, el("span", { "aria-hidden": "true" }, i.locked ? "🔒" : "🔓")),
    ]);
  row.append(el("label", { class: "pick", "data-admin": "" }, input), main, actions);
  return row;
}

function renderReview() {
  const d = state.review;
  $("review-starting").hidden = !state.reviewStarting;
  if (!d) {
    $("review-summary").textContent = state.reviewStarting ? "" : "Loading...";
    return;
  }
  renderBadge(d.count);
  $("review-off").hidden = d.configured;
  const warn = d.configured && !d.ready && d.warning ? d.warning : "";
  $("review-warning-box").hidden = !warn;
  $("review-warning").textContent = warn;
  $("review-reset-btn").hidden = !(warn && MARKER_RE.test(warn));
  const un = $("review-untracked");
  un.hidden = !d.untracked_note;
  un.textContent = d.untracked_note || "";

  const n = d.count;
  $("review-summary").textContent = n
    ? n + " " + plural(n, "video is", "videos are") + " waiting to be deleted, " + fmtBytes(d.bytes_waiting) + " will be freed."
    : "";
  syncList($("review-list"), d.items, (i) => i.id,
    (i) => JSON.stringify([i, state.reviewNotes.get(i.id) || "", d.ready]), reviewRow);
  setReviewBusy(state.reviewBusy);
  $("review-empty").hidden = d.items.length > 0 || !d.configured || !d.ready;
  $("review-bar").hidden = d.items.length === 0;
  upgradeTips($("panel-review"));
  updateReviewBar();
}

// While a request is running every row button is off, so nothing can be clicked twice.
function setReviewBusy(busy) {
  $("review-list").setAttribute("aria-busy", busy ? "true" : "false");
  for (const b of $("review-list").querySelectorAll("button")) b.disabled = busy || b.dataset.can !== "1";
}

function updateReviewBar() {
  const d = state.review;
  $("review-clear-sel").hidden = state.reviewSel.size === 0;
  $("review-select-all").hidden = !d || !d.items.some(reviewKind);
  const n = selectedReview(reviewDeletable).length;
  const restores = selectedReview(reviewRestorable).length;
  const rs = $("review-restore-sel");
  rs.disabled = restores === 0 || state.reviewBusy;
  rs.textContent = restores ? "Restore Selected (" + restores + ")" : "Restore Selected";
  const b = $("review-delete-sel");
  b.disabled = n === 0 || state.reviewBusy;
  b.textContent = n ? "Delete Selected (" + n + ")" : "Delete Selected";
  const all = d ? d.items.filter(reviewDeletable).length : 0;
  const bulk = $("review-delete-all");
  bulk.disabled = !all || state.reviewBusy;
  bulk.textContent = "Delete All Unlocked" + (all ? " (" + all + ")" : "");
  const m = selectedReview(reviewRemovable).length;
  const r = $("review-remove-sel");
  r.hidden = !d || !d.items.some(reviewRemovable);
  r.disabled = m === 0 || state.reviewBusy;
  r.textContent = m ? "Remove Selected From List (" + m + ")" : "Remove Selected From List";
}

function selectedReview(test) {
  return (state.review ? state.review.items : []).filter((i) => state.reviewSel.has(i.id) && test(i));
}

function onReviewLock(item) {
  return reviewAction(() => post("/api/review/" + item.id + "/lock", { locked: !item.locked }));
}

function setRedoChoices(id, choices, selected) {
  const input = $(id);
  input.replaceChildren(...choices.map(([value, label]) => el("option", { value, text: label })));
  input.value = choices.some(([value]) => value === selected) ? selected : choices[0][0];
}

function updateRedoSpeed(wanted) {
  const speeds = offeredSpeeds(state.hardware, $("review-redo-encoder").value);
  setRedoChoices("review-redo-speed", (speeds.length ? speeds : ["medium"])
    .map((speed) => [speed, SPEED_LABEL[speed]]), nearestSpeed(wanted, speeds));
  $("review-redo-speed-field").hidden = speeds.length < 2;
}

function updateRedoEncoders(encoder, speed) {
  const codec = $("review-redo-codec").value;
  const hw = state.hardware;
  const choices = hw?.ready ? hw.encoders.filter((e) => e.available && e.codecs.includes(codec))
    .map((e) => [e.id, e.label]) : [["cpu", "Processor"]];
  $("review-redo-submit").disabled = choices.length === 0;
  $("review-redo-test").disabled = choices.length === 0;
  setRedoChoices("review-redo-encoder", choices.length ? choices : [["", "No encoder available"]], encoder);
  setDepthChoices("review-redo-depth", codec, $("review-redo-encoder").value);
  updateRedoSpeed(speed);
}

function updateRedoQuality() {
  const slider = $("review-redo-quality");
  const control = qualityControl($("review-redo-codec").value, $("review-redo-encoder").value);
  const label = qualityTextValue(control, Number(slider.value));
  slider.setAttribute("aria-valuetext", label);
  $("review-redo-value").textContent = label;
}

function resetRedoQuality(saved) {
  const slider = $("review-redo-quality");
  const control = qualityControl($("review-redo-codec").value, $("review-redo-encoder").value);
  slider.min = String(control?.min ?? 14);
  slider.max = String(control?.max ?? 36);
  slider.value = String(qualityNumber(control, saved?.quality || "balanced", saved?.quality_value));
  updateRedoQuality();
}

function openReviewRedo(item, fromCompare = false) {
  const saved = (fromCompare ? compare.draft : null) || item.redo_settings;
  $("review-redo-form").dataset.id = item.id;
  $("review-redo-test").hidden = !fromCompare;
  $("review-redo-name").textContent = item.name;
  $("review-redo-error").hidden = true;
  setRedoChoices("review-redo-codec", ["hevc", "h264", "av1"].map((c) => [c, CODEC_LABEL[c]]), saved.codec);
  updateRedoEncoders(saved.encoder, saved.speed);
  setDepthChoices("review-redo-depth", $("review-redo-codec").value,
    $("review-redo-encoder").value, saved.output_bit_depth ?? "");
  resetRedoQuality(saved);
  $("review-redo-dialog").showModal();
}

async function submitReviewRedo(event) {
  event.preventDefault();
  const id = Number(event.currentTarget.dataset.id);
  const button = $("review-redo-submit");
  if (button.disabled) return;
  const body = {
    codec: $("review-redo-codec").value, encoder: $("review-redo-encoder").value,
    speed: $("review-redo-speed").value, quality: "balanced",
    quality_value: Number($("review-redo-quality").value),
    output_bit_depth: Number($("review-redo-depth").value) || null,
  };
  if (event.submitter === $("review-redo-test") && !$("review-redo-test").hidden) {
    $("review-redo-dialog").close();
    await runReviewTest(id, body);
    return;
  }
  button.disabled = true;
  try {
    await post("/api/review/" + id + "/redo", body);
    $("review-redo-dialog").close();
    if (compare.item === id) $("compare-dialog").close();
    toast("Redo added to the queue.", "ok");
    await refreshReview();
    refreshQueue().catch(() => {});
  } catch (e) {
    $("review-redo-error").textContent = e.message;
    $("review-redo-error").hidden = false;
  } finally {
    button.disabled = !$("review-redo-encoder").value;
  }
}

async function runReviewTest(id, body) {
  if (compare.testing || compare.item !== id) return;
  const generation = compare.generation;
  const index = compare.viewer.index;
  compare.draft = body;
  compare.testing = true;
  for (const id of ["compare-redo", "compare-use-test", "compare-test-pair", "compare-original-pair", "compare-clip"]) $(id).disabled = true;
  for (const button of $("compare-moments").children) button.disabled = true;
  $("compare-note").textContent = "Encoding up to 10 seconds from the held original…";
  try {
    const url = "/api/review/" + id + "/test-encode";
    const started = await post(url, { ...body, index });
    let result;
    do {
      await new Promise((resolve) => setTimeout(resolve, 750));
      if (generation !== compare.generation) return;
      result = await api(url);
      if (result.id !== started.id) throw new Error("This comparison changed. Run the test again.");
    } while (result.status === "running");
    if (generation !== compare.generation) return;
    if (result.status !== "ready") throw new Error(result.reason);
    compare.tested = { index, body, seconds: result.seconds, bytes: result.bytes };
    updateComparePair(true);
  } catch (e) {
    if (generation !== compare.generation) return;
    updateComparePair(compare.viewer.sides[1] === "test");
    toast(e.message, "error");
  } finally {
    if (generation === compare.generation) {
      compare.testing = false;
      for (const id of ["compare-redo", "compare-use-test", "compare-test-pair", "compare-original-pair", "compare-clip"]) $(id).disabled = false;
    }
  }
}

async function queueTestedRedo() {
  if (!compare.tested || compare.testing) return;
  const id = compare.item;
  const button = $("compare-use-test");
  button.disabled = true;
  try {
    await post("/api/review/" + id + "/redo", compare.tested.body);
    if (compare.item === id) $("compare-dialog").close();
    toast("Redo with the tested settings added to the queue.", "ok");
    await refreshReview();
    refreshQueue().catch(() => {});
  } catch (e) {
    toast(e.message, "error");
  } finally {
    button.disabled = false;
  }
}

const REMOVE_TEXT = "This only takes the line off this list. No files are deleted, moved or changed. If the old video turns up again later, Forge will no longer manage it, so you would have to copy or delete it by hand.";

async function onReviewRemove(items) {
  if (!items.length || state.reviewBusy) return;
  const many = items.length > 1;
  const first = await askReview({
    title: many ? "Remove " + items.length + " videos from the list?" : "Remove from the list?",
    text: REMOVE_TEXT,
    more: many ? "" : items[0].name,
    goLabel: "Remove From List",
  });
  if (!first.go) return;
  await reviewAction(async () => {
    for (const i of items) state.reviewNotes.delete(i.id);
    const r = await post("/api/review/dismiss", { ids: items.map((i) => i.id) });
    const failed = r.results.filter((x) => !x.ok);
    for (const res of failed) state.reviewNotes.set(res.id, res.reason);
    for (const i of items) state.reviewSel.delete(i.id);
    if (failed.length) toast(failed.length + " " + plural(failed.length, "line was", "lines were") + " not removed. " + failed[0].reason, "error");
    if (r.removed) toast(r.removed + " " + plural(r.removed, "line was", "lines were") + " removed from the list. No files were touched.", "ok");
  });
}

// One dialog for every question on this page. Resolves {go, checked}.
function askReview(o) {
  const dlg = $("review-dialog");
  $("review-dialog-h").textContent = o.title;
  $("review-dialog-text").textContent = o.text;
  $("review-dialog-more").textContent = o.more || "";
  $("review-dialog-more").hidden = !o.more;
  const row = $("review-dialog-check-row");
  const box = $("review-dialog-check");
  row.hidden = !o.checkLabel;
  box.checked = false;
  $("review-dialog-check-label").textContent = o.checkLabel || "";
  const t = $("review-dialog-tip");
  t.hidden = !o.checkTip;
  if (o.checkTip) { setTipText(t, o.checkTip); upgradeTips(dlg); }
  const go = $("review-dialog-go");
  go.textContent = o.goLabel;
  go.className = "btn " + (o.danger ? "btn-danger btn-danger-fill" : "btn-primary");
  go.disabled = !!o.checkLabel;
  const onTick = () => { go.disabled = !box.checked; };
  box.addEventListener("change", onTick);
  $("review-dialog-cancel").textContent = o.cancelLabel || "Not yet";
  return new Promise((resolve) => {
    dlg.addEventListener("close", () => {
      box.removeEventListener("change", onTick);
      resolve({ go: dlg.returnValue === "go", checked: box.checked });
    }, { once: true });
    dlg.returnValue = "cancel";
    dlg.showModal();
  });
}

const DELETE_TEXT = "This permanently deletes the old video from the waiting folder. Only do this after you have watched the new video and are satisfied with it. This cannot be undone.";
const RESTORE_TEXT = "The old video goes back to the library and the new one is removed.";

async function reviewAction(fn) {
  state.reviewBusy = true;
  setReviewBusy(true);
  updateReviewBar();
  try { await fn(); }
  catch (e) { toast(e.message, "error"); }
  finally {
    state.reviewBusy = false;
    setReviewBusy(false);
    await refreshReview();
    if (state.tab === "review" && (!document.activeElement || document.activeElement === document.body)) $("panel-review").focus();
    refreshQueue().catch(() => {});
  }
}

// The second, explicit confirm when the new video is not where it was left.
async function forceFlow(items, message) {
  const names = items.map((i) => i.name);
  const more = items.length > 1
    ? items.length + " videos: " + names.slice(0, 5).join(", ") + (names.length > 5 ? ", and " + (names.length - 5) + " more." : ".")
    : names[0];
  const r = await askReview({
    title: "The new video was not found",
    text: message, more,
    checkLabel: "I have checked the new video is safe in my library",
    checkTip: TIPS.force,
    goLabel: "Delete Anyway", cancelLabel: "Keep Waiting", danger: true,
  });
  return r.go && r.checked;
}

async function onReviewDelete(items) {
  if (!items.length || state.reviewBusy) return;
  const many = items.length > 1;
  const first = await askReview({
    title: many ? "Delete " + items.length + " originals?" : "Delete Original?",
    text: DELETE_TEXT,
    more: many ? "" : items[0].name,
    goLabel: many ? "Delete " + items.length + " Originals" : "Delete Original", danger: true,
  });
  if (!first.go) return;
  await reviewAction(async () => {
    for (const i of items) state.reviewNotes.delete(i.id);
    const blocked = [];
    let deleted = 0;
    if (!many) {
      const i = items[0];
      try {
        await post("/api/review/" + i.id + "/delete", {});
        deleted = 1;
      } catch (e) {
        if (NEW_MISSING_RE.test(e.message)) blocked.push({ item: i, message: e.message });
        else { state.reviewNotes.set(i.id, e.message); throw e; }
      }
    } else {
      const r = await post("/api/review/delete", { ids: items.map((i) => i.id) });
      deleted = r.deleted;
      const byId = new Map(items.map((i) => [i.id, i]));
      const failed = [];
      for (const res of r.results) {
        if (res.ok) continue;
        if (NEW_MISSING_RE.test(res.reason)) blocked.push({ item: byId.get(res.id), message: res.reason });
        else { state.reviewNotes.set(res.id, res.reason); failed.push(res.reason); }
      }
      if (failed.length) toast(failed.length + " " + plural(failed.length, "video was", "videos were") + " not deleted. " + failed[0], "error");
    }
    for (const i of items) state.reviewSel.delete(i.id);
    if (deleted) toast(deleted + " old " + plural(deleted, "video was", "videos were") + " deleted.", "ok");
    if (!blocked.length) return;
    if (await forceFlow(blocked.map((b) => b.item), blocked[0].message)) {
      const ids = blocked.map((b) => b.item.id);
      if (ids.length === 1) {
        await post("/api/review/" + ids[0] + "/delete", { force: true });
        toast("The old video was deleted.", "ok");
      } else {
        const r = await post("/api/review/delete", { ids, force: true });
        const bad = r.results.filter((x) => !x.ok);
        for (const res of bad) state.reviewNotes.set(res.id, res.reason);
        toast(r.deleted + " old " + plural(r.deleted, "video was", "videos were") + " deleted" + (bad.length ? ", " + bad.length + " could not be deleted" : "") + ".", bad.length ? "error" : "ok");
      }
    } else {
      for (const b of blocked) state.reviewNotes.set(b.item.id, b.message);
    }
  });
}

async function onReviewDeleteAll() {
  const items = state.review?.items.filter(reviewDeletable) || [];
  if (!items.length || state.reviewBusy) return;
  const count = items.length;
  const confirmed = await askReview({
    title: "Delete " + count + " unlocked " + plural(count, "original?", "originals?"),
    text: "Forge permanently deletes unlocked originals whose converted copies pass a safety check. Locked originals and originals in use for a redo stay in Waiting to Delete.",
    goLabel: "Delete All Unlocked", danger: true,
  });
  if (!confirmed.go) return;
  await reviewAction(async () => {
    let deleted = 0;
    let skipped = 0;
    const ids = items.map((i) => i.id);
    for (let start = 0; start < ids.length; start += 500) {
      const response = await post("/api/review/delete", { ids: ids.slice(start, start + 500) });
      deleted += response.deleted;
      for (const result of response.results) {
        state.reviewSel.delete(result.id);
        if (result.ok) state.reviewNotes.delete(result.id);
        else { state.reviewNotes.set(result.id, result.reason); skipped++; }
      }
    }
    if (deleted) toast(deleted + " " + plural(deleted, "original deleted.", "originals deleted."), "ok");
    if (skipped) toast(skipped + " " + plural(skipped, "original was kept.", "originals were kept."), "error");
  });
}

async function onReviewRestore(item) {
  if (state.reviewBusy) return;
  const r = await askReview({ title: "Restore the original?", text: RESTORE_TEXT, more: item.name, goLabel: "Restore Original" });
  if (!r.go) return;
  await reviewAction(async () => {
    state.reviewNotes.delete(item.id);
    try {
      await post("/api/review/" + item.id + "/restore");  // restore never sends force
    } catch (e) {
      state.reviewNotes.set(item.id, e.message);
      throw e;
    }
    toast("The old video is back in your library.", "ok");
  });
}

async function onReviewRestoreMany(items) {
  if (!items.length || state.reviewBusy) return;
  if (items.length === 1) return onReviewRestore(items[0]);
  const names = items.map((i) => i.name);
  const more = names.slice(0, 5).join(", ") + (names.length > 5 ? ", and " + (names.length - 5) + " more." : ".");
  const first = await askReview({
    title: "Restore " + items.length + " originals?",
    text: "The selected old videos go back to the library and their new copies are removed.",
    more,
    goLabel: "Restore " + items.length + " Originals",
  });
  if (!first.go) return;
  await reviewAction(async () => {
    for (const i of items) state.reviewNotes.delete(i.id);
    const r = await post("/api/review/restore", { ids: items.map((i) => i.id) });
    const failed = r.results.filter((x) => !x.ok);
    for (const res of failed) state.reviewNotes.set(res.id, res.reason);
    for (const i of items) state.reviewSel.delete(i.id);
    if (failed.length) toast(failed.length + " " + plural(failed.length, "video was", "videos were") + " not restored. " + failed[0].reason, "error");
    if (r.restored) toast(r.restored + " old " + plural(r.restored, "video is", "videos are") + " back in your library.", "ok");
  });
}

async function onResetMarker() {
  if (state.reviewBusy) return;
  const r = await askReview({
    title: "Re-check the waiting folder?",
    text: "This re-checks the waiting folder and accepts it as the right one. Nothing is deleted or moved. But every video that is waiting right now is set aside as Missing, and cannot be deleted or put back from this app until the old folder is back.",
    more: "Forge only adds its own small marker file. Do this only if you chose this folder on purpose.",
    goLabel: "Re-check the folder",
  });
  if (!r.go) return;
  await reviewAction(async () => {
    await post("/api/review/reset-marker", { confirm: true });
    toast("The waiting folder is set up.", "ok");
  });
}

function wireReview() {
  wireTabs();
  $("panel-review").tabIndex = -1;
  $("review-select-all").addEventListener("click", () => {
    if (!state.review) return;
    for (const i of state.review.items) if (reviewKind(i)) state.reviewSel.add(i.id);
    for (const row of $("review-list").children) {
      const box = row.querySelector('input[type="checkbox"]');
      if (box && !box.disabled) { box.checked = true; row.classList.add("selected"); }
    }
    updateReviewBar();
  });
  $("review-clear-sel").addEventListener("click", () => {
    state.reviewSel.clear();
    for (const row of $("review-list").children) {
      const box = row.querySelector('input[type="checkbox"]');
      if (box) box.checked = false;
      row.classList.remove("selected");
    }
    updateReviewBar();
  });
  $("review-restore-sel").addEventListener("click", () => onReviewRestoreMany(selectedReview(reviewRestorable)));
  $("review-delete-sel").addEventListener("click", () => onReviewDelete(selectedReview(reviewDeletable)));
  $("review-delete-all").addEventListener("click", onReviewDeleteAll);
  $("review-redo-form").addEventListener("submit", submitReviewRedo);
  $("review-redo-cancel").addEventListener("click", () => $("review-redo-dialog").close());
  $("review-redo-quality").addEventListener("input", updateRedoQuality);
  $("review-redo-codec").addEventListener("change", () => {
    updateRedoEncoders($("review-redo-encoder").value, $("review-redo-speed").value);
    resetRedoQuality();
  });
  $("review-redo-encoder").addEventListener("change", () => {
    updateRedoSpeed($("review-redo-speed").value);
    setDepthChoices("review-redo-depth", $("review-redo-codec").value, $("review-redo-encoder").value);
    resetRedoQuality();
  });
  $("review-remove-sel").addEventListener("click", () => onReviewRemove(selectedReview(reviewRemovable)));
  $("review-reset-btn").addEventListener("click", onResetMarker);
  document.addEventListener("visibilitychange", () => {
    if (state.tab === "review" && !document.hidden) refreshReviewSoon(0);
  });
}

// ---------- start up ----------

function wireAbout() {
  const dlg = $("about-dialog");
  let loaded = false;
  $("about-btn").addEventListener("click", async () => {
    dlg.showModal();
    if (loaded) return;
    try {
      const info = await api("/api/about");
      $("about-version").textContent = info.name + " v" + info.version + " · " + info.author;
      $("about-summary").textContent = info.summary;
      $("about-notices").textContent = info.notices_text;
      $("about-license").textContent = info.license_text;
      $("about-ffmpeg").textContent = [info.ffmpeg_version, info.ffmpeg_license].filter(Boolean).join("\n\n");
      loaded = true;
    } catch (e) {
      $("about-summary").textContent = e.message || "Could not load licence details.";
    }
  });
  $("about-close").addEventListener("click", () => dlg.close());
}

function wireUiPolish() {
  const fields = $("convert-fields");
  const toggle = $("convert-toggle");
  const setOpen = (open, remember) => {
    fields.hidden = !open;
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    toggle.textContent = open ? "Hide Options" : "Conversion Options";
    if (remember) {
      try { localStorage.setItem(CONVERT_OPEN_KEY, open ? "1" : "0"); } catch (e) { /* ignore */ }
    }
  };
  let savedOpen = false;
  try { savedOpen = localStorage.getItem(CONVERT_OPEN_KEY) === "1"; } catch (e) { savedOpen = false; }
  setOpen(savedOpen, false);
  toggle.addEventListener("click", () => setOpen(fields.hidden, true));
  for (const id of ["rename-pick", "unmonitor-pick", "subs-pick", "pack-subs", "level-audio", "boost-pick"]) {
    $(id).addEventListener("change", renderConvertSummary);
  }

  $("folder-search").addEventListener("input", () => {
    state.filterQuery = $("folder-search").value;
    renderFolder();
  });

  const legendBtns = Array.from(document.querySelectorAll(".legend-btn") || []);
  for (const btn of legendBtns) {
    btn.addEventListener("click", () => {
      const wanted = btn.dataset.status || "";
      state.filterStatus = state.filterStatus === wanted ? "" : wanted;
      for (const b of legendBtns) b.setAttribute("aria-pressed", b.dataset.status === state.filterStatus ? "true" : "false");
      renderFolder();
    });
  }

  const navBtns = Array.from(document.querySelectorAll("#settings-nav button[data-group]") || []);
  const cards = Array.from(document.querySelectorAll("#settings-main > .settings-box[data-group]") || []);
  for (const btn of navBtns) {
    btn.addEventListener("click", () => {
      const group = btn.dataset.group || "all";
      for (const b of navBtns) b.setAttribute("aria-pressed", b === btn ? "true" : "false");
      for (const card of cards) card.hidden = group !== "all" && card.dataset.group !== group;
    });
  }

  const histSearch = $("history-search");
  if (histSearch) {
    histSearch.addEventListener("input", () => {
      state.historyQuery = histSearch.value;
      renderHistory();
    });
  }

  const barStart = $("select-bar-start");
  if (barStart) barStart.addEventListener("click", () => $("start-btn").click());
  const barTry = $("select-bar-try");
  if (barTry) barTry.addEventListener("click", () => $("try-btn").click());
  const barClear = $("select-bar-clear");
  if (barClear) barClear.addEventListener("click", () => { state.selected.clear(); state.selectingFolders = false; renderFolder(); });
}

function wireJumpToTop() {
  const button = $("jump-to-top");
  const update = () => {
    button.hidden = window.scrollY <= document.documentElement.clientHeight;
    if (button.hidden && document.activeElement === button) $("tab-" + state.tab).focus({ preventScroll: true });
    updateSelectBar();
  };
  button.addEventListener("click", () => {
    $("tab-" + state.tab).focus({ preventScroll: true });
    window.scrollTo({ top: 0, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
  });
  window.addEventListener("scroll", update, { passive: true });
  window.addEventListener("resize", update);
  update();
}

function wire() {
  wireAbout();
  wireUiPolish();
  wireJumpToTop();
  $("scan-btn").addEventListener("click", onScan);
  $("scan-pause").addEventListener("click", () => scanAction(state.scan.paused ? "resume" : "pause"));
  $("scan-cancel").addEventListener("click", () => scanAction("cancel"));
  for (const id of ["opt-gpu-decode", "opt-quality"]) $(id).addEventListener("change", saveOptions);
  $("opt-while-watching").addEventListener("change", saveWatching);
  $("opt-auto-scan").addEventListener("change", saveAutoScan);
  wireHealth();
  wireExtras();
  wireCompare();
  wireSample();
  wireSubs();
  wireNotifications();
  wireRules();
  $("start-btn").addEventListener("click", onStart);
  $("codec-pick").addEventListener("change", () => { updateOptions(); guarded(() => refreshFolder(true)); });
  $("encoder-pick").addEventListener("change", () => { renderChoices(); guarded(() => refreshFolder(true)); });
  $("speed-range").addEventListener("input", () => {
    const enc = encoderFor(currentCodec());
    const offered = offeredSpeeds(state.hardware, enc ? enc.id : "cpu");
    state.box.speed = offered[Number($("speed-range").value)] || "medium";
    renderChoices();
  });
  $("quality-range").addEventListener("input", () => {
    state.box.qualityValue = Number($("quality-range").value);
    renderChoices();
  });
  for (const id of ["speed-range", "quality-range"]) $(id).addEventListener("change", () => guarded(() => refreshFolder(true)));
  $("output-depth").addEventListener("change", () => {
    renderConvertSummary();
    renderFolder();
  });
  $("more-options").addEventListener("toggle", () => {
    if (state.tracks && state.tracks.error) state.tracks = null;  // try again
    ensureTracks();
  });
  $("pack-subs").addEventListener("change", renderMore);
  for (const id of ["move-subs", "level-audio", "boost-pick"]) $(id).addEventListener("change", renderMoreNotes);
  for (const kind of ["audio", "subs"]) {
    $("set-" + kind + "-all").addEventListener("change", () => { $("set-" + kind + "-pick").hidden = $("set-" + kind + "-all").checked; });
    $("set-" + kind + "-every").addEventListener("click", () => setTicks($("set-" + kind + "-list"), true));
    $("set-" + kind + "-clear").addEventListener("click", () => setTicks($("set-" + kind + "-list"), false));
  }
  wireConnections();
  $("defaults-form").addEventListener("submit", (e) => { e.preventDefault(); guarded(saveSettings); });
  $("recommend-fill").addEventListener("click", fillRecommended);
  // phones keep the "?" focused after a tap elsewhere, so close it ourselves
  document.addEventListener("pointerdown", (e) => {
    const open = document.activeElement;
    if (open && open.classList && open.classList.contains("tip") && !open.contains(e.target)) open.blur();
  });
  $("select-folders-btn").addEventListener("click", () => {
    state.selectingFolders = !state.selectingFolders;
    renderFolder();
  });
  $("select-all-btn").addEventListener("click", () => {
    if (!state.data) return;
    const shown = visibleNow();
    state.selectingFolders = shown.folders.length > 0;
    for (const x of [...shown.folders, ...shown.files]) state.selected.add(x.path);
    renderFolder();
  });
  $("hide-done").checked = readHideDone();
  $("hide-done").addEventListener("change", () => {
    try { localStorage.setItem(HIDE_KEY, $("hide-done").checked ? "1" : "0"); } catch (e) { /* not remembered */ }
    renderFolder();
  });
  $("clear-sel-btn").addEventListener("click", () => { state.selected.clear(); renderFolder(); });
  $("pause-btn").addEventListener("click", () => guarded(async () => {
    await post(state.queue.paused ? "/api/queue/resume" : "/api/queue/pause");
    await refreshQueue();
  }));
  $("retry-btn").addEventListener("click", () => guarded(async () => {
    const r = await post("/api/queue/retry");
    toast(r.retried ? "Trying " + r.retried + " " + plural(r.retried, "file", "files") + " again." : "Nothing to retry.", r.retried ? "ok" : "");
    await refreshQueue();
  }));
  $("queue-clear-btn").addEventListener("click", () => guarded(onClearQueue));
  $("queue-all").addEventListener("change", () => {
    state.queueSel.clear();
    if ($("queue-all").checked) for (const x of state.queue.jobs.filter(jobPickable)) state.queueSel.add(x.id);
    renderQueue();
  });
  for (const where of ["top", "up", "down", "bottom"]) $("queue-" + where).addEventListener("click", () => moveSelected(where));
  $("queue-remove").addEventListener("click", removeSelected);
  $("back-btn").addEventListener("click", () => { if (state.data && state.path !== null) navigate(state.data.parent || null); });
  $("queue-toggle").addEventListener("click", () => setDrawer(!$("queue-panel").classList.contains("open")));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && $("queue-panel").classList.contains("open")) setDrawer(false); });
  window.addEventListener("hashchange", loadFromHash);
  wireReview();
}

async function start() {
  upgradeTips(document);
  wire();
  await guarded(async () => {
    state.me = await api("/api/me");
    document.body.classList.toggle("role-user", !isAdmin());
    lockSuperOnly(state.me.role);
  });
  await guarded(async () => {
    const s = await api("/api/settings");
    state.roots = s.library_roots;
    state.settings = { review_dir: s.review_dir, review_ready: !!s.review_ready, review_warning: s.review_warning || "" };
  });
  try { state.defaults = await api("/api/defaults"); } catch (e) { /* keep the plain ones */ }
  applyDefaults();
  updateOriginalNote();
  guarded(loadHardware);
  guarded(loadConnections);
  guarded(loadSubs);
  loadFromHash();
  await guarded(refreshQueue);
  pollScan();
  schedulePoll();
  pollWatching();
}

start();
