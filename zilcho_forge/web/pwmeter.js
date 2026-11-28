// Live password rules checklist and Weak -> Super Strong strength meter.
// Plain DOM creation only (no innerHTML, no external requests).

const COMMON = new Set([
  "12345678", "123456789", "1234567890", "12345678910", "123456789a", "a123456789", "123456789q",
  "1q2w3e4r5t", "1qaz2wsx", "1qaz2wsx3edc", "qwerty", "qwertyuiop", "qwerty123", "qwerty12345", "qwerty123456",
  "password", "password1", "password12", "password123", "password1234", "password12345", "passw0rd",
  "passw0rd123", "password!1", "p@ssword1", "p@ssw0rd1", "iloveyou", "iloveyou123", "iloveyou12",
  "sunshine123", "football123", "baseball123", "basketball1", "princess123", "superman123",
  "welcome", "welcome1", "welcome123", "welcome1234", "letmein", "letmein1", "letmein1234", "monkey12345", "dragon12345",
  "trustno1", "trustno1234", "admin", "admin123", "admin12345", "administrator", "adminadmin", "changeme",
  "changeme123", "qazwsxedcr", "0987654321", "1111111111", "0000000000", "1212121212", "123123123123",
  "abcdefghij", "abc1234567", "aaaaaaaaaa", "asdfghjkl1", "asdfghjkl;", "zxcvbnm123", "q1w2e3r4t5",
  "michael123", "computer123", "internet123", "whatever123", "liverpool123", "charlie1234",
  "passwordpassword", "zilchoforge",
]);

function isCommon(text) {
  const folded = text.toLowerCase().trim();
  if (COMMON.has(folded)) return true;
  const noSym = folded.replace(/[!@#$%^&*()\-_=+]+$/, "");
  if (noSym && COMMON.has(noSym)) return true;
  const stripped = folded.replace(/[!@#$%^&*()\-_=+0-9]+$/, "");
  return Boolean(stripped) && COMMON.has(stripped);
}

function usesUsername(text, username) {
  const u = (username || "").trim().toLowerCase();
  if (!u) return false;
  const folded = text.toLowerCase();
  return folded === u || (u.length >= 3 && folded.includes(u));
}

export function evaluatePassword(text, username = "") {
  const value = String(text || "");
  const rules = [
    { key: "len", ok: value.length >= 8 && value.length <= 200, label: "At least 8 characters (12+ recommended)" },
    { key: "upper", ok: /[A-Z]/.test(value), label: "Uppercase letter (A-Z)" },
    { key: "lower", ok: /[a-z]/.test(value), label: "Lowercase letter (a-z)" },
    { key: "num", ok: /[0-9]/.test(value), label: "Number (0-9)" },
    { key: "sym", ok: /[^A-Za-z0-9]/.test(value), label: "Symbol (! @ # $ % - _)" },
  ];
  const badUser = Boolean(value) && usesUsername(value, username);
  const badCommon = Boolean(value) && isCommon(value);
  const allOk = rules.every((r) => r.ok) && !badUser && !badCommon;

  let level = "empty";
  let label = "Use 8+ characters with upper, lower, number and symbol (12+ recommended).";
  let score = 0;
  if (value.length > 0) {
    if (!allOk) {
      level = "weak";
      score = 1;
      label = badUser ? "Weak: do not include your username."
        : badCommon ? "Weak: that password is too common."
          : "Weak: finish the checklist below.";
    } else if (value.length >= 16) {
      level = "super";
      score = 4;
      label = "Super Strong";
    } else if (value.length >= 12) {
      level = "strong";
      score = 3;
      label = "Strong";
    } else {
      level = "ok";
      score = 2;
      label = "OK (12+ characters recommended)";
    }
  }
  return { rules, badUser, badCommon, allOk, level, score, label };
}

export function attachPasswordMeter(inputId, containerId, getUsername = () => "") {
  const input = document.getElementById(inputId);
  const box = document.getElementById(containerId);
  if (!input || !box) return () => {};

  const bars = document.createElement("div");
  bars.className = "pw-bars";
  bars.setAttribute("aria-hidden", "true");
  const segs = [0, 1, 2, 3].map(() => {
    const s = document.createElement("span");
    bars.append(s);
    return s;
  });
  const text = document.createElement("p");
  text.className = "pw-label";
  text.setAttribute("role", "status");
  text.setAttribute("aria-live", "polite");

  const list = document.createElement("ul");
  list.className = "pw-rules";
  const initial = evaluatePassword("", "");
  const rows = initial.rules.map((r) => {
    const li = document.createElement("li");
    const mark = document.createElement("span");
    mark.className = "pw-mark";
    mark.setAttribute("aria-hidden", "true");
    const lbl = document.createElement("span");
    lbl.textContent = r.label;
    li.append(mark, lbl);
    list.append(li);
    return { key: r.key, li, mark };
  });

  box.replaceChildren(bars, text, list);

  const render = () => {
    const res = evaluatePassword(input.value, getUsername());
    box.dataset.level = res.level;
    text.textContent = res.label;
    segs.forEach((s, i) => s.classList.toggle("on", i < res.score));
    for (const r of res.rules) {
      const row = rows.find((x) => x.key === r.key);
      if (!row) continue;
      row.li.classList.toggle("ok", r.ok);
      row.mark.textContent = r.ok ? "✓" : "○";
    }
  };

  input.addEventListener("input", render);
  render();
  return render;
}
