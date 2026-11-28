// The screens for people who are not signed in yet: setup, sign in, codes and passwords.
import { send } from "./net.js";
import { attachPasswordMeter } from "./pwmeter.js";

const $ = (id) => document.getElementById(id);
const VIEWS = ["setup", "signin", "code", "password", "forgot", "reset"];
let resetToken = "";
let state = {};
let refreshMeters = [];

function show(name, notice) {
  for (const v of VIEWS) $("view-" + v).hidden = v !== name;
  $("notice").textContent = notice || "";
  const form = $("view-" + name);
  form.querySelector(".signin-error").textContent = "";
  for (const input of form.querySelectorAll('input[type="password"]')) input.value = "";
  for (const fn of refreshMeters) fn();
  const first = [...form.querySelectorAll("input")].find((i) => !i.value);
  if (first) first.focus();
}

function enter() { location.replace("/"); }

function showSignIn(notice) {
  $("forgot-link").hidden = !state.forgot_available;
  $("forgot-none").hidden = !!state.forgot_available;
  show("signin", notice);
}

// A new password typed twice, checked before it is sent.
function twice(first, second) {
  if ($(first).value !== $(second).value) throw new Error("The two passwords do not match.");
  return $(first).value;
}

function onSubmit(name, work) {
  const form = $("view-" + name);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const error = form.querySelector(".signin-error");
    const button = form.querySelector('button[type="submit"]');
    error.textContent = "";
    button.disabled = true;
    try {
      await work();
    } catch (err) {
      if (err.status === 401 && name === "code" && /sign in again/i.test(err.message)) {
        showSignIn(err.message);
      } else {
        error.textContent = err.message;
      }
    } finally {
      button.disabled = false;
    }
  });
}

function wire() {
  onSubmit("setup", async () => {
    const password = twice("setup-pass", "setup-again");
    await send("POST", "/api/auth/setup", {
      code: $("setup-code").value, username: $("setup-user").value, password,
      email: $("setup-email").value,
    });
    enter();
  });
  onSubmit("signin", async () => {
    const reply = await send("POST", "/api/auth/sign-in",
      { username: $("signin-user").value, password: $("signin-pass").value });
    $("signin-pass").value = "";
    if (reply.needs_code) { $("code-value").value = ""; show("code"); }
    else if (reply.must_change) show("password");
    else enter();
  });
  onSubmit("code", async () => {
    const reply = await send("POST", "/api/auth/code", { code: $("code-value").value });
    if (reply.must_change) show("password");
    else enter();
  });
  onSubmit("password", async () => {
    await send("POST", "/api/me/password", { new: twice("change-pass", "change-again") });
    enter();
  });
  onSubmit("forgot", async () => {
    const reply = await send("POST", "/api/auth/forgot", { who: $("forgot-who").value });
    showSignIn(reply.message);
  });
  onSubmit("reset", async () => {
    await send("POST", "/api/auth/reset",
      { token: resetToken, password: twice("reset-pass", "reset-again") });
    resetToken = "";
    showSignIn("Your password is changed. Sign in with it.");
  });
  $("forgot-link").addEventListener("click", () => {
    $("forgot-who").value = $("signin-user").value;
    show("forgot");
  });
  for (const b of document.querySelectorAll(".back")) b.addEventListener("click", () => showSignIn());
  $("change-out").addEventListener("click", async () => {
    try { await send("POST", "/api/auth/sign-out"); } catch (e) { /* signing out regardless */ }
    showSignIn();
  });
  const setupMeter = attachPasswordMeter("setup-pass", "setup-meter", () => $("setup-user").value);
  $("setup-user").addEventListener("input", setupMeter);
  refreshMeters = [
    setupMeter,
    attachPasswordMeter("change-pass", "change-meter", () => (state.user && state.user.username) || $("signin-user").value),
    attachPasswordMeter("reset-pass", "reset-meter"),
  ];
}

async function start() {
  wire();
  // a password link carries its code after "#", which is never sent to the server in a web address
  if (location.hash.startsWith("#reset=")) {
    resetToken = location.hash.slice("#reset=".length);
    history.replaceState(null, "", location.pathname);
  }
  try {
    state = await send("GET", "/api/auth/state");
  } catch (e) {
    showSignIn(e.message);
    return;
  }
  if (state.setup_needed) show("setup");
  else if (resetToken) show("reset");
  else if (state.signed_in && state.must_change) show("password");
  else if (state.signed_in) enter();
  else showSignIn();
}

// opening a new password link while this page is already open
window.addEventListener("hashchange", () => {
  if (location.hash.startsWith("#reset=")) location.reload();
});

start();
