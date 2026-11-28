// My Account, and for admins the People and web address boxes in Settings.
import { send } from "./net.js";
import { attachPasswordMeter } from "./pwmeter.js";

const $ = (id) => document.getElementById(id);
const EVENTS = [
  ["ready", "Files are ready to check in Waiting to Delete", false],
  ["failed", "A conversion failed", false],
  ["finished", "The queue finished", false],
  ["space", "The waiting folder's drive is low on space", true],
  ["connection", "A connection stopped working", true],
];
const ROLE = { user: "User", admin: "Admin", super: "Super admin" };
let me = null;

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "text") node.textContent = v;
    else if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== false && v !== null && v !== undefined) node.setAttribute(k, v === true ? "" : v);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}

const isAdmin = () => !!me && me.role !== "user";

// Run one action with its button off, and say how it went in `status`.
async function run(status, button, work) {
  const note = $(status);
  note.textContent = "";
  note.classList.remove("bad");
  if (button) button.disabled = true;
  try {
    const said = await work();
    note.textContent = said || "";
  } catch (e) {
    if (e.status === 401) { location.href = "/signin"; return; }
    note.textContent = e.message;
    note.classList.add("bad");
  } finally {
    if (button) button.disabled = false;
  }
}

function onForm(form, status, work) {
  $(form).addEventListener("submit", (e) => {
    e.preventDefault();
    run(status, e.submitter, work);
  });
}

// ---------- small dialogs ----------

function ask(title, text, goLabel) {
  const dialog = $("account-ask");
  $("account-ask-h").textContent = title;
  $("account-ask-text").textContent = text;
  $("account-ask-go").textContent = goLabel;
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "go"), { once: true });
  });
}

// A password or codes shown this once; wiped from the page when closed.
function showOnce(title, text, secret) {
  $("secret-h").textContent = title;
  $("secret-text").textContent = text;
  $("secret-value").textContent = secret;
  $("secret-copied").textContent = "";
  $("secret-dialog").showModal();
}

async function copySecret() {
  try {
    await navigator.clipboard.writeText($("secret-value").textContent);
    $("secret-copied").textContent = "Copied.";
  } catch (e) {
    $("secret-copied").textContent = "Copying is not available here. Select the text and copy it.";
  }
}

// ---------- my account ----------

function showMe() {
  $("who-name").textContent = me.name;
  $("me-who").textContent = "Username: " + me.username + " (" + ROLE[me.role] + ")";
  $("me-name").value = me.name;
  $("me-email").value = me.email;
  $("me-profile-password").value = "";
  $("me-events").replaceChildren(...EVENTS.filter(([, , admins]) => isAdmin() || !admins)
    .map(([key, label]) => {
      const box = el("input", { type: "checkbox", value: key });
      box.checked = me.events.includes(key);
      return el("label", { class: "check" }, box, el("span", { text: label }));
    }));
  $("me-alert-note").textContent = me.email ? "Alerts are sent to your email."
    : me.has_message_address ? "Alerts are sent to the message address an admin saved for you."
      : "Add your email to receive alerts.";
  $("me-codes-state").textContent = me.totp_on
    ? "Two-step codes are on. Signing in asks for a code from your authenticator app."
    : "Two-step codes are off." + (isAdmin() ? " They are recommended for admins." : "");
  $("me-codes-off").hidden = !me.totp_on;
  $("me-codes-new").hidden = !me.totp_on;
  $("me-codes-start").hidden = me.totp_on;
  $("me-codes-password").value = "";
}

async function loadMe() {
  me = await send("GET", "/api/me");
  showMe();
}

function endSetup() {
  $("me-codes-setup").hidden = true;
  $("me-codes-qr").removeAttribute("src");
  $("me-codes-key").textContent = "";
  $("me-codes-value").value = "";
}

async function startCodes() {
  const found = await send("POST", "/api/me/codes/start", { password: $("me-codes-password").value });
  $("me-codes-qr").src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(found.qr);
  $("me-codes-key").textContent = found.secret.replace(/(.{4})/g, "$1 ").trim();
  $("me-codes-setup").hidden = false;
  $("me-codes-value").focus();
  return "";
}

function showBackup(codes) {
  showOnce("Save Your Backup Codes",
    "Each code works once, if you do not have your phone. Keep them somewhere safe. They are not shown again.",
    codes.join("\n"));
}

function wireAccount() {
  onForm("me-profile", "me-profile-status", async () => {
    const events = [...$("me-events").querySelectorAll("input:checked")].map((b) => b.value);
    me = await send("PUT", "/api/me", {
      name: $("me-name").value, email: $("me-email").value, events,
      password: $("me-profile-password").value,
    });
    showMe();
    return "Saved.";
  });
  const refreshMeMeter = attachPasswordMeter("me-new", "me-pw-meter", () => (me && me.username) || "");
  onForm("me-password-form", "me-password-status", async () => {
    if ($("me-new").value !== $("me-again").value) throw new Error("The two new passwords do not match.");
    await send("POST", "/api/me/password", { current: $("me-current").value, new: $("me-new").value });
    $("me-password-form").reset();
    refreshMeMeter();
    return "Your password is changed. Other devices are signed out.";
  });
  $("me-codes-start").addEventListener("click", (e) => run("me-codes-status", e.target, startCodes));
  onForm("me-codes-confirm", "me-codes-status", async () => {
    const r = await send("POST", "/api/me/codes/confirm", { code: $("me-codes-value").value });
    endSetup();
    await loadMe();
    showBackup(r.backup);
    return "Two-step codes are on.";
  });
  $("me-codes-new").addEventListener("click", (e) => run("me-codes-status", e.target, async () => {
    const r = await send("POST", "/api/me/codes/backup", { password: $("me-codes-password").value });
    $("me-codes-password").value = "";
    showBackup(r.backup);
    return "New backup codes made. The old ones no longer work.";
  }));
  $("me-codes-off").addEventListener("click", (e) => run("me-codes-status", e.target, async () => {
    await send("POST", "/api/me/codes/off", { password: $("me-codes-password").value });
    await loadMe();
    return "Two-step codes are off.";
  }));
  $("me-sign-out").addEventListener("click", (e) => run("me-devices-status", e.target, async () => {
    await send("POST", "/api/auth/sign-out");
    location.href = "/signin";
    return "";
  }));
  $("me-sign-out-others").addEventListener("click", (e) => run("me-devices-status", e.target, async () => {
    await send("POST", "/api/me/sign-out-others");
    return "Your other devices are signed out.";
  }));
}

// ---------- people (admins) ----------

function handedOver(r, what) {
  if (r.sent) return what + " A temporary password was sent to " + r.person.name + ".";
  showOnce("Temporary Password for " + r.person.name,
    (r.why ? "It could not be sent: " + r.why + " " : "")
    + "Give it to them yourself. It lasts 72 hours and is not shown again. Username: " + r.person.username,
    r.password);
  return what;
}

function field(label, input) {
  const id = "p-" + Math.random().toString(36).slice(2, 10);
  input.id = id;
  return el("div", { class: "field" }, el("label", { for: id, text: label }), input);
}

function tick(label) {
  const box = el("input", { type: "checkbox" });
  return [box, el("label", { class: "check" }, box, el("span", { text: label }))];
}

function personStatus(p) {
  const parts = [ROLE[p.role], p.username];
  if (!p.enabled) parts.push("Turned off");
  else if (p.must_change) parts.push("Waiting for first sign-in");
  if (p.totp_on) parts.push("Two-step codes on");
  parts.push(p.last_sign_in ? "Last signed in " + new Date(p.last_sign_in * 1000).toLocaleString() : "Never signed in");
  return parts.join(" · ");
}

function personCard(p) {
  const self = p.id === me.id;
  const card = el("details", { class: "person" },
    el("summary", {}, el("span", { class: "person-name", text: p.name }),
      el("span", { class: "field-note", text: personStatus(p) })));
  if (p.role === "super" && !self) {
    card.append(el("p", { class: "field-note", text: "Only the super admin can change this account." }));
    return card;
  }
  const name = el("input", { type: "text", maxlength: "60" });
  name.value = p.name;
  const email = el("input", { type: "email", autocomplete: "off" });
  email.value = p.email;
  const role = el("select", {}, el("option", { value: "user", text: "User" }), el("option", { value: "admin", text: "Admin" }));
  role.value = p.role === "admin" ? "admin" : "user";
  const [enabled, enabledRow] = tick("This account can sign in");
  enabled.checked = p.enabled;
  const message = el("input", { type: "password", autocomplete: "new-password" });
  const [dropMessage, dropRow] = tick("Remove the saved message address");
  const mine = el("input", { type: "password", autocomplete: "current-password" });
  const status = el("p", { class: "field-note", role: "status" });
  const say = async (button, work) => {
    status.textContent = "";
    status.classList.remove("bad");
    button.disabled = true;
    try { await work(); }
    catch (e) { status.textContent = e.message; status.classList.add("bad"); }
    finally { button.disabled = false; }
  };
  const save = el("button", { type: "submit", class: "btn btn-primary btn-small", text: "Save" });
  const form = el("form", { class: "connection", novalidate: true },
    field("Name", name), field("Email", email),
    self ? null : field("Role", role), self ? null : enabledRow,
    field(p.message_kind ? "Message address (a " + p.message_kind + " address is saved; leave empty to keep it)" : "Message address (optional, for texts or other services)", message),
    el("p", { class: "field-note", text: "Use an address only this person can read." }),
    p.message_kind ? dropRow : null,
    self ? field("Your current password (only needed to change your email or message address)", mine) : null,
    el("div", { class: "conn-actions" }, save));
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    say(save, async () => {
      await send("PUT", "/api/people/" + p.id, {
        name: name.value, email: email.value,
        role: self ? p.role : role.value, enabled: self ? true : enabled.checked,
        message_address: dropMessage.checked ? "" : (message.value.trim() || null),
        password: mine.value,
      });
      if (self) await loadMe();
      await loadPeople("Saved " + name.value + ".");
    });
  });
  card.append(form);
  if (!self) {
    const [show, showRow] = tick("Show me the temporary password instead of sending it");
    const [drop, dropCodesRow] = tick("Also turn off their two-step codes (for a lost phone)");
    const reset = el("button", { type: "button", class: "btn btn-small", text: "Reset Password" });
    const remove = el("button", { type: "button", class: "btn btn-small btn-danger", text: "Remove" });
    reset.addEventListener("click", () => say(reset, async () => {
      if (!await ask("Reset the password for " + p.name + "?", "They are signed out everywhere and get a temporary password.", "Reset Password")) return;
      const r = await send("POST", "/api/people/" + p.id + "/reset", { show: show.checked, drop_codes: drop.checked });
      await loadPeople(handedOver(r, "Password reset."));
    }));
    remove.addEventListener("click", () => say(remove, async () => {
      if (!await ask("Remove " + p.name + "?", "They can no longer sign in. Their past conversions stay in History.", "Remove")) return;
      await send("DELETE", "/api/people/" + p.id);
      await loadPeople("Removed " + p.name + ".");
    }));
    card.append(el("div", { class: "connection" }, showRow, p.totp_on ? dropCodesRow : null,
      el("div", { class: "conn-actions" }, reset, remove)));
  }
  card.append(status);
  return card;
}

async function loadPeople(said) {
  const found = await send("GET", "/api/people");
  const open = new Set([...$("people-list").querySelectorAll("details[open]")].map((d) => d.dataset.id));
  $("people-list").replaceChildren(...found.people.map((p) => {
    const card = personCard(p);
    card.dataset.id = String(p.id);
    card.open = open.has(String(p.id));
    return card;
  }));
  $("people-status").textContent = said || "";
}

function wirePeople() {
  onForm("people-add", "people-add-status", async () => {
    const r = await send("POST", "/api/people", {
      username: $("new-username").value, name: $("new-name").value, role: $("new-role").value,
      email: $("new-email").value, message_address: $("new-message").value,
      show: $("new-show").checked,
    });
    $("people-add").reset();
    const said = handedOver(r, "Added " + r.person.name + ".");
    await loadPeople();
    return said;
  });
  onForm("address-form", "address-status", async () => {
    const r = await send("PUT", "/api/address", { address: $("address-value").value });
    $("address-value").value = r.address;
    return r.address ? "Saved." : "Removed. Password links are off.";
  });
}

async function loadAdmin() {
  await run("people-status", null, async () => {
    await loadPeople();
    $("address-value").value = (await send("GET", "/api/address")).address;
    return "";
  });
}

// ---------- start up ----------

// Load a page's boxes each time it is opened.
function whenShown(panel, load) {
  const node = $(panel);
  new MutationObserver(() => { if (!node.hidden) load(); })
    .observe(node, { attributes: true, attributeFilter: ["hidden"] });
  if (!node.hidden) load();
}

async function start() {
  wireAccount();
  wirePeople();
  $("secret-copy").addEventListener("click", copySecret);
  $("secret-dialog").addEventListener("close", () => { $("secret-value").textContent = ""; });
  try { await loadMe(); } catch (e) { if (e.status === 401 || e.status === 403) location.href = "/signin"; return; }
  whenShown("panel-account", () => { endSetup(); run("me-profile-status", null, async () => { await loadMe(); return ""; }); });
  if (isAdmin()) whenShown("panel-settings", loadAdmin);
}

start();
