"use strict";
const $ = (s) => document.querySelector(s);
let timer = null;

function say(text, bad) {
  $("#message").textContent = text || "";
  $("#message").className = bad ? "error" : "";
}

function show(view) {
  for (const id of ["login", "passwords", "app"]) $("#" + id).hidden = id !== view;
  $("#restore-first").hidden = view !== "passwords";
  // Signed in, devices and health sit beside the logo. Before that they go under the form.
  // The mount stays with the logo either way, so it is above the login boxes.
  if (view === "app") $("#mount-box").before($("#info-box"));
  else $("#below").append($("#info-box"));
  fitName();
}

async function api(path, body, signal) {
  const options = body === undefined ? { signal } : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Cosmostro": "1" },
    body: JSON.stringify(body),
  };
  const response = await fetch("/api/" + path, options);
  const data = await response.json();
  if (response.status === 401) { clearInterval(timer); show("login"); }
  if (!response.ok) throw new Error(data.error);
  return data;
}

// What this computer cannot do is greyed out, not hidden. A phone has no hover, so a tap says why.
const UNAVAILABLE = "Unavailable on this system";
function unavailable(node, on) {
  node.classList.toggle("unavailable", on);
  node.title = on ? UNAVAILABLE : "";
}
document.addEventListener("click", (event) => {
  if (!event.target.closest(".unavailable")) return;
  event.preventDefault();
  event.stopPropagation();
  say(UNAVAILABLE);
}, true);

// Every user action reports success or the reason it failed.
async function act(work, done) {
  try { say(""); await work(); say(done); } catch (e) { say(e.message, true); }
}

function openTab(name) {
  for (const tab of document.querySelectorAll("[data-tab]")) {
    const selected = tab.dataset.tab === name;
    tab.setAttribute("aria-selected", selected);
    $("#" + tab.dataset.tab + "-tab").hidden = !selected;
  }
}
for (const tab of document.querySelectorAll("[data-tab]")) {
  tab.onclick = () => {
    say("");
    openTab(tab.dataset.tab);
    if (tab.dataset.tab === "devices") act(refreshDevices);
    if (tab.dataset.tab === "guide") act(openGuide);
  };
}
openTab("status");

const REMOTE = { Off: "Off", Stopped: "Disconnected", NeedsLogin: "Waiting for you to sign in",
  Starting: "Connecting", Running: "Connected" };

async function refreshRemote() {
  const r = await api("remote");
  unavailable($("#remote"), !r.installed);
  if (!r.installed) {
    for (const button of document.querySelectorAll("[data-remote]")) button.disabled = true;
    return;
  }
  $("#remote-state").textContent = r.error || REMOTE[r.state] || r.state;
  $("#remote-state").className = r.error ? "bad" : "";
  $("#remote-link").hidden = !r.url;
  if (r.url) $("#remote-link").href = r.url;
  const rows = r.state !== "Running" ? [] : [
    ["Name", r.name], ["Addresses", r.addresses.join("  ")],
    ...r.peers.map((p) => [p.name, p.direct ? "direct link" : "relayed (slower)"]),
    ...(r.expires ? [["Sign-in expires", new Date(r.expires).toLocaleDateString()
      + ". Turn off key expiry for this unit in Tailscale's admin page."]] : [])];
  $("#remote-facts").replaceChildren(...rows.flatMap(([k, v]) => [element("dt", k), element("dd", v)]));
  for (const button of document.querySelectorAll("[data-remote]")) {
    const what = button.dataset.remote;
    button.disabled = what === "connect" ? r.state === "Running"
      : what === "disconnect" ? r.state !== "Running" : r.state === "Off";
  }
}

for (const button of document.querySelectorAll("[data-remote]")) {
  button.onclick = () => {
    const action = button.dataset.remote;
    if (action === "sign_out" && !confirm("Sign this unit out of Tailscale?")) return;
    button.disabled = true;
    act(async () => {
      try { await api("remote", { action }); } finally { await refreshRemote(); }
    });
  };
}
setInterval(() => {
  if (!$("#app").hidden && !$("#status-tab").hidden) refreshRemote().catch(() => {});
}, 3000);

// Camera makers' software. The buttons are grey when the Pi cannot reach the download.
async function refreshVendors() {
  api("vendor").then((v) => unavailable($("#vendors").parentElement, !v.vendors.length)).catch(() => {});
  const found = await api("vendor");
  const busy = found.vendors.some((v) => v.running);
  redraw($("#vendors"), JSON.stringify(found), () => found.vendors.map((v) => {
    const button = element("button", v.running ? `Downloading ${v.label}: ${v.done} of ${v.total}`
      : v.installed ? `${v.label} software installed` : `Load ${v.label} software`, async () => {
      button.disabled = true;
      await act(() => api("vendor", { vendor: v.id }));
      refreshVendors().catch(() => {});
    });
    button.className = "wide-button";
    button.disabled = busy || v.installed || !found.online;
    return button;
  }));
  const failed = found.vendors.find((v) => v.error);
  $("#vendor-note").textContent = failed ? `${failed.label}: ${failed.error}`
    : !found.online && !found.vendors.every((v) => v.installed) ? "No internet connection: connect this unit to load these."
    : found.vendors.some((v) => v.done && v.done === v.total && !v.running)
      ? "Installed. Unplug the camera, plug it in again, then add its driver above." : "";
  $("#vendor-note").classList.toggle("bad", !!failed);
}
setInterval(() => {
  if (!$("#app").hidden && !$("#devices-tab").hidden) refreshVendors().catch(() => {});
}, 2000);

async function showSsh() {
  const { enabled } = await api("ssh");
  $("#ssh-switch").checked = enabled;
  $("#ssh-state").textContent = enabled ? "On" : "Off";
  $("#ssh-on").hidden = true;
}
document.querySelector('[data-tab="device"]').addEventListener("click", () => showSsh().catch((e) => say(e.message, true)));
// Turning it on asks for the password first; turning it off is immediate.
$("#ssh-switch").onchange = (event) => {
  if (event.target.checked) {
    $("#ssh-on").hidden = false;
    $("#ssh-on").current.focus();
  } else {
    act(async () => { try { await api("ssh", { enabled: false }); } finally { await showSsh(); } }, "SSH is off");
  }
};
$("#ssh-on").onsubmit = (event) => {
  event.preventDefault();
  const form = event.target;
  act(async () => {
    await api("ssh", { enabled: true, current: form.current.value });
    form.reset();
    await showSsh();
  }, "SSH is on");
};

async function showBoost() {
  const { enabled, restart_needed } = await api("usb/boost");
  $("#boost-restart").hidden = !restart_needed;
  $("#boost").hidden = false;
  unavailable($("#boost"), enabled === null);
  $("#boost-switch").checked = enabled;
  $("#boost-state").textContent = enabled ? "On: 1.6 A forced" : "Automatic";
}
document.querySelector('[data-tab="device"]').addEventListener("click", () => showBoost().catch((e) => say(e.message, true)));
$("#boost-switch").onchange = (event) => {
  const enabled = event.target.checked;
  if (enabled && !confirm("Force 1.6 A for USB? Only do this if your power supply can give 5 A at 5 V.")) {
    event.target.checked = false;
    return;
  }
  act(async () => { try { await api("usb/boost", { enabled }); } finally { await showBoost(); } },
      "Saved. Restart the Pi for it to take effect.");
};

const SERVICES = { 22: "SSH", 53: "DNS", 80: "Web", 443: "Web", 4400: "PHD2", 7624: "INDI", 7626: "Relay", 11111: "Alpaca" };

function ago(seconds) {
  if (seconds < 90) return "just now";
  if (seconds < 5400) return `${Math.round(seconds / 60)} min ago`;
  return seconds < 129600 ? `${Math.round(seconds / 3600)} h ago` : `${Math.round(seconds / 86400)} days ago`;
}

// One line for each address: what it used, and what it was refused.
async function showConnections() {
  const { connections } = await api("connections");
  const byAddress = new Map();
  for (const c of connections) {
    const found = byAddress.get(c.address) || { used: new Set(), refused: new Set(), ago: c.ago };
    (c.blocked ? found.refused : found.used).add(SERVICES[c.port] || `port ${c.port}`);
    byAddress.set(c.address, found);
  }
  $("#connections").replaceChildren(...[...byAddress].map(([address, c]) => {
    const parts = [address, [...c.used].join(", "), c.refused.size ? `Blocked: ${[...c.refused].join(", ")}` : "", ago(c.ago)];
    return element("li", parts.filter(Boolean).join(" · "));
  }));
  if (!byAddress.size) $("#connections").replaceChildren(element("li", "None yet"));
}
document.querySelector('[data-tab="status"]').addEventListener("click", () => showConnections().catch((e) => say(e.message, true)));
setInterval(() => { if ($("#connections").offsetParent) showConnections().catch(() => {}); }, 5000);

async function showAccess() {
  const found = await api("access");
  $("#access").entries.value = found.entries.join("\n");
  $("#access-state").textContent = found.default ? "Using the default." : "Using your own list.";
}
document.querySelector('[data-tab="device"]').addEventListener("click", () => showAccess().catch((e) => say(e.message, true)));
function saveAccess(entries) {
  act(async () => { await api("access", { entries }); await showAccess(); }, "Saved. It applies to new connections.");
}
$("#access").onsubmit = (event) => {
  event.preventDefault();
  saveAccess(event.target.entries.value.split(/[\s,]+/).filter(Boolean));
};
$("#access-default").onclick = () => saveAccess(null);

$("#boost-reboot").onclick = () => $("#reboot").click();  // asks first

function element(tag, text, onclick) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (onclick) { node.type = "button"; node.onclick = onclick; }
  return node;
}

// options are [value, label]; the current value is always selectable, even if unlisted.
function fill(select, options, current) {
  if (!options.some(([value]) => value === current)) {
    options = [[current || "", current || "Not set"], ...options];
  }
  select.replaceChildren(...options.map(([value, label]) => new Option(label, value)));
  select.value = current || "";
}

async function refreshStatus() {
  const s = await api("status");
  const rows = [
    ["Mode", s.mode === "hotspot" ? "Hotspot" : s.mode === "client" ? "Wi-Fi client" : "Starting"],
    ["Network", s.ssid || "-"],
    ["Name", s.hostname + ".local"],
    ...Object.entries(s.addresses).map(([name, list]) => [name, list.join("  ")]),
    ["Last switch", s.last_switch ? new Date(s.last_switch * 1000).toLocaleString() : "-"],
  ];
  if (s.link) rows.push(["Link test", `${s.link.received} of ${s.link.sent} answered by ${s.link.hop}`
    + (s.link.ms === null ? "" : `, ${s.link.ms.toFixed(0)} ms`)]);
  if (s.error) rows.push(["Problem", s.error]);
  $("#status").replaceChildren(...rows.flatMap(([k, v]) => [element("dt", k), element("dd", v)]));
  return s;
}

async function refreshNetworks() {
  const { saved, nearby } = await api("networks");
  const names = saved.map((n) => n.ssid);
  const up = (i) => act(async () => {
    [names[i - 1], names[i]] = [names[i], names[i - 1]];
    await api("networks/order", { order: names });
    await refreshNetworks();
  });
  $("#saved").replaceChildren(...saved.map((net, i) => {
    const li = element("li", "");
    li.append(element("span", net.ssid));
    if (i) li.append(element("button", "Move up", () => up(i)));
    li.append(element("button", "Forget", () => act(async () => {
      await api("networks/forget", { ssid: net.ssid });
      await refreshNetworks();
    }, "Forgotten")));
    return li;
  }));
  found = nearby;
  drawNearby();
}

// Pages rather than a scrolling box: on a phone, dragging one down reloads the page.
const PER_PAGE = 5;
let found = [];
let foundPage = 0;

function drawNearby() {
  const pages = Math.max(1, Math.ceil(found.length / PER_PAGE));
  foundPage = Math.min(foundPage, pages - 1);
  const shown = found.slice(foundPage * PER_PAGE, (foundPage + 1) * PER_PAGE);
  $("#nearby").replaceChildren(...shown.map((net) => {
    const li = element("li", "");
    const label = `${net.ssid}  ${net.signal}%${net.secured ? " 🔒" : ""}`;
    li.append(element("button", label, () => {
      $("#network").ssid.value = net.ssid;
      $("#network").password.focus();
    }));
    return li;
  }));
  $("#nearby-pages").hidden = pages < 2;
  $("#nearby-page").textContent = `${foundPage + 1} of ${pages}`;
  $("#nearby-back").disabled = foundPage === 0;
  $("#nearby-next").disabled = foundPage === pages - 1;
}
$("#nearby-back").onclick = () => { foundPage -= 1; drawNearby(); };
$("#nearby-next").onclick = () => { foundPage += 1; drawNearby(); };

// Under the name: what to give a client program, one line for each service. An address and its
// port select separately (for two fields) or dragged across together.
let endpoints = "";
async function showEndpoints() {
  const found = await api("endpoints");
  if (JSON.stringify(found) === endpoints) return;  // redrawing would drop a selection
  endpoints = JSON.stringify(found);
  const { alpaca, indi, addresses } = found;
  const written = (address, port) => {
    const code = element("code", "");
    const [open, close] = address.includes(":") ? ["[", "]:"] : ["", ":"];
    code.append(open, element("b", address), close, element("b", port));
    return code;
  };
  $("#endpoints").replaceChildren(...[...new Set(addresses.map((a) => a.network))].flatMap((network) => {
    const here = addresses.filter((a) => a.network === network);
    const lines = [["Alpaca", alpaca], ["INDI", indi]].filter(([, port]) => port).map(([name, port]) => {
      const [first, ...others] = here.map((a) => written(a.address, port));
      const label = element("span", `${name} `), line = element("dd", "");
      label.append(first);
      line.append(label, ...others);
      return line;
    });
    const blocked = here.filter((a) => !a.allowed).map((a) => a.address);
    if (blocked.length) {
      lines.push(element("dd", ""));
      lines.at(-1).append(element("em", `Blocked until added to the allow list: ${blocked.join(", ")}`));
    }
    return [element("dt", network), ...lines];
  }));
  $("#endpoints").hidden = !addresses.length;
  fitName();
}
showEndpoints().catch(() => {});  // before signing in too
setInterval(() => showEndpoints().catch(() => {}), 15000);

async function load() {
  const status = await api("status");
  if (status.must_change_passwords) return show("passwords");
  show("app");
  await startSite();
  await refreshStatus();
  await showEndpoints();
  await refreshNetworks();
  const settings = await api("settings");
  const form = $("#settings");
  form.elements.name.maxLength = UNIT_MAX;
  form.elements.name.value = status.unit_name || settings.hostname || "";
  form.lost_timeout.value = status.lost_timeout;
  fill(form.timezone, (settings.timezones || []).map((v) => [v, v]), settings.timezone);
  fill(form.locale, (settings.locales || []).map((v) => [v, v]), settings.locale);
  fill(form.country, (settings.countries || []).map(([code, name]) => [code, `${name} (${code})`]),
    settings.country);
  $("#hotspot").ssid.value = status.hotspot_ssid;
  const hotspot = await api("hotspot");
  fill($("#hotspot").radio, hotspot.radios, hotspot.radio);
  fill($("#hotspot").security, hotspot.security_options, hotspot.security);
  showWpa3Note();
  clearInterval(timer);
  timer = setInterval(() => refreshStatus().catch(() => say("Appliance not reachable")), 5000);
}

// Names are cut to fit, never wrapped.
const UNIT_MAX = 16, DEVICE_MAX = 18;
const cut = (text, most) => text.length > most ? text.slice(0, most - 1).trimEnd() + "…" : text;
let unitName = "Cosmostro";
// The logo is as tall as the box beside it, with the name centred between the two. Where
// the screen is too narrow for that, the name goes under the logo. The name never wraps.
function fitName() {
  const head = $("#head"), box = $("#info-box"), logo = $("#logo"), h = $("#unit");
  const beside = box.parentElement === head && !box.hidden;
  const gap = 8, tall = beside ? box.offsetHeight : 104, wide = head.clientWidth - (beside ? box.offsetWidth + gap : 0);
  head.classList.remove("stacked", "wide");
  // Measured while the addresses have the whole width: what their longest part needs.
  const need = Math.max(0, ...[...$("#endpoints").querySelectorAll("dd > :not(em)")]
    .map((n) => Math.ceil(n.getBoundingClientRect().width) + 1));  // whole pixels wrap a character
  h.textContent = cut(unitName, UNIT_MAX);
  h.style.width = "max-content";
  let size = 20, side = 0;
  for (; size >= 14; size--) {
    h.style.fontSize = `${size}px`;
    side = Math.min(tall, wide - gap - h.offsetWidth);
    if (side >= tall * 0.6) break;
  }
  h.style.width = "";
  if (side < tall * 0.6) {
    head.classList.add("stacked");
    size = 20;
    side = Math.min(wide, tall - 30);
    h.style.fontSize = `${size}px`;
  }
  // Under the name, if the logo can stay a fair size and leave them room.
  const room = wide - need - (beside ? gap : 2 * gap);
  if (need && !head.classList.contains("stacked") && room >= tall * 0.6) {
    head.classList.add("wide");
    side = Math.min(side, room);
  }
  logo.style.width = logo.style.height = `${side}px`;
  h.style.maxWidth = head.classList.contains("stacked") ? `${Math.max(side, wide)}px` : "";
  let most = UNIT_MAX;
  while (h.scrollWidth > h.clientWidth && size > 13) h.style.fontSize = `${--size}px`;
  while (h.scrollWidth > h.clientWidth && most > 4) h.textContent = cut(unitName, --most);
  h.title = unitName;
}
addEventListener("resize", fitName);

// The mount's clock, in the time zone of the site, ticking between answers from the Pi.
let mount = null;
function drawMount() {
  $("#mount-box").hidden = !mount;
  if (!mount) return;
  $("#mount-name").textContent = `Mount: ${mount.name.replace(/ Simulator$/, " Sim")}`;
  let when = "Time not reported";
  if (mount.time !== null) {
    const local = new Date((mount.time + mount.offset + (Date.now() - mount.read) / 1000) * 1000).toISOString();
    const hours = mount.offset / 3600;
    when = `${local.slice(0, 10)} ${local.slice(11, 19)} (UTC${hours < 0 ? "−" : "+"}${Math.abs(hours)})`;
  }
  $("#mount-time").textContent = when;
  $("#mount-place").textContent = mount.lat === null ? "Location not set"
    : `${Math.abs(mount.lat).toFixed(4)}° ${mount.lat < 0 ? "S" : "N"}  ${Math.abs(mount.lon).toFixed(4)}° ${mount.lon < 0 ? "W" : "E"}`;
}
setInterval(drawMount, 1000);

// Redrawn only when something changes, so a tap is not swallowed.
function drawSockets(sockets, budget) {
  drawBudget(sockets, budget);
  const list = $("#usb-list");
  if (list.dataset.key === JSON.stringify(sockets)) return;
  list.dataset.key = JSON.stringify(sockets);
  list.replaceChildren(...sockets.flatMap((s) => {
    const row = element("dd", s.devices.join(", ") || "Empty");
    if (s.devices.length) {
      const button = element("button", "Reset", () => {
        if (!confirm(`Reset ${s.port}: ${s.devices.join(", ")}? Whatever it is doing stops.`)) return;
        act(() => press(button, () => api("usb/reset", { port: s.port })), `${s.port} was reset`);
      });
      row.append(button);
    }
    return [element("dt", s.port), row];
  }));
}

// Every device that draws on the Pi, biggest first.
function drawDraws(sockets, over) {
  const list = $("#usb-draws");
  const key = JSON.stringify([sockets, over]);
  if (list.dataset.key === key) return;
  list.dataset.key = key;
  const draws = sockets.flatMap((s) => s.power.map((d) => ({ ...d, port: s.port }))).sort((a, b) => b.ma - a.ma);
  list.className = over ? "bad" : "";
  list.replaceChildren(...draws.map((d) => {
    const li = element("li", `${d.ma} mA · ${d.name} · ${d.port} · ${d.measured ? "measured" : "declared"} `);
    li.append(element("button", "Set", () => setMeasured(d)));
    return li;
  }));
}

function drawBudget(sockets, budget) {
  if (!budget) return;
  const { used_ma: used, limit_ma: limit, volts } = budget;
  drawDraws(sockets, limit && used > limit);
  $("#usb-budget").className = limit && used > limit ? "bad" : "";
  const meter = $("#usb-meter");
  meter.hidden = false;
  unavailable(meter, !limit);
  Object.assign(meter, { max: limit || 1, high: (limit || 1) * 0.8, optimum: 0, value: limit ? used : 0 });
  const parts = [limit ? `${used} of ${limit} mA, ${limit - used < 0 ? `${used - limit} over` : `${limit - used} spare`}`
                       : `${used} mA declared`];
  if (volts) parts.push(`${volts.toFixed(2)} V into the Pi`);
  $("#usb-budget").textContent = parts.join(" · ");
  if (!volts) {
    const span = element("span", " · Input voltage");
    unavailable(span, true);
    $("#usb-budget").append(span);
  }
}

function setMeasured(d) {
  const answer = prompt(`Current ${d.name} really draws, in mA. Leave blank to use what it declares.`,
                        d.measured ? d.ma : "");
  if (answer === null) return;
  const ma = answer.trim() === "" ? null : Number(answer);
  act(async () => { await api("usb/measured", { id: d.id, ma }); await refreshOverview(); }, "Saved");
}

// Who this is and whether it is well: shown even before signing in.
async function refreshOverview() {
  const found = await (await fetch("/api/overview")).json();
  if (!found.name) return;
  mount = found.mount && { ...found.mount, read: Date.now() };
  drawMount();
  unitName = found.name === "cosmostro" ? "Cosmostro" : found.name;  // the default hostname
  document.title = found.name;
  const item = (level, text) => {
    const li = element("li", text);
    li.className = level;
    return li;
  };
  // Short in the box; the whole sentence is in the warning below when it matters.
  const short = (h) => h.level === "unavailable" ? h.text : h.id === "power" ? { ok: "Power", wait: "Power dipped", bad: "Power weak" }[h.level]
    : h.id !== "disk" && h.id !== "heat" ? h.text
    : h.id === "disk" ? h.text.replace("Card nearly full: ", "") : h.text.replace(/ and .*/, "");
  // One dot for each socket, filled when something is in it.
  const sockets = ["USB 3", "USB 2"].map((kind) => {
    const these = found.usb.filter((s) => s.kind === kind);
    if (!these.length) return null;
    const li = element("li", kind);
    li.className = "sockets";
    li.title = these.map((s) => `${s.port}: ${s.devices.join(", ") || "empty"}`).join("\n");
    li.append(...these.map((s) => {
      const dot = element("i", "");
      dot.className = s.devices.length ? "used" : "";
      return dot;
    }));
    return li;
  }).filter(Boolean);
  $("#health").replaceChildren(...found.health.map((h) => {
    const li = item(h.level, short(h));
    if (h.level === "unavailable") unavailable(li, true);
    return li;
  }), ...sockets);
  for (const node of document.querySelectorAll('[data-tab="wifi"], [data-tab="hotspot"], [data-mode]')) {
    unavailable(node, (found.unavailable || []).includes("wifi"));
  }
  $("#usb").hidden = !found.usb_budget && !found.usb.length;
  drawSockets(found.usb, found.usb_budget);
  // Connected first. "ZWO CCD ASI294MC Pro" is the ASI294MC Pro to its owner.
  const devices = [...found.devices].sort((a, b) => (a.state === "off") - (b.state === "off") || a.name.localeCompare(b.name));
  $("#lamps").replaceChildren(...devices.map((d) => {
    const li = item(d.state, "");
    li.title = d.name;
    // Our own simulators keep their kind instead: "CM CCD Sim" and "CM Focuser Sim".
    const short = d.name.replace(/^Cosmostro (?=.* Simulator$)/, "CM ").replace(/^(?!CM )\w+ CCD (?=\S)/, "").replace(/ Simulator$/, " Sim");
    li.append(element("span", cut(short, DEVICE_MAX)));
    if (d.use) li.append(element("small", d.use));
    return li;
  }));
  $("#info-box").hidden = !found.health.length && !found.devices.length;
  $("#devices-part").hidden = !found.devices.length;
  fitName();
  const warnings = [...found.health.filter((h) => h.level === "bad" && h.id !== "usb").map((h) => h.text), ...found.warnings];
  $("#warnings").replaceChildren(...warnings.map((w) => {
    const p = element("p", w);
    p.className = "bad";
    return p;
  }));
}
refreshOverview().catch(() => {});
setInterval(() => refreshOverview().catch(() => {}), 4000);

function submit(id, handler, done) {
  $(id).onsubmit = (event) => {
    event.preventDefault();
    act(() => handler(event.target, Object.fromEntries(new FormData(event.target))), done);
  };
}

// A hidden password typed once can lock you out of a headless box.
function mustMatch(data, ...names) {
  for (const name of names) {
    if (data[name] !== data[`${name}_again`]) throw new Error("The two passwords don't match");
  }
}

submit("#login", async (form, data) => { await api("login", data); form.password.value = ""; await load(); });
submit("#passwords", async (form, data) => { mustMatch(data, "admin_password", "hotspot_password"); await api("passwords", data); form.reset(); show("login"); },
  "Passwords changed. Rejoin the hotspot if you were on it, then log in.");
submit("#admin-password", async (form, data) => {
  mustMatch(data, "new");
  await api("admin_password", data);
  form.reset();
}, "Password changed. Other devices are logged out.");
function showWpa3Note() { $("#wpa3-note").hidden = $("#hotspot").security.value !== "wpa3"; }
$("#hotspot").security.onchange = showWpa3Note;
submit("#network", async (form, data) => {
  await api("networks", { ...data, hidden: form.hidden.checked });
  form.reset();
  await refreshNetworks();
}, "Saved. Press “Join a saved network” to switch.");
submit("#wired", (form, data) => api("wired", data), "Applying");
submit("#hotspot", async (form, data) => { mustMatch(data, "password"); await api("hotspot", data); }, "Saved. Rejoin the hotspot if it changed.");
submit("#settings", (form, data) => api("settings", { ...data, lost_timeout: Number(data.lost_timeout) }), "Saved");

for (const button of document.querySelectorAll("[data-mode]")) {
  button.onclick = () => act(() => api("switch", { mode: button.dataset.mode }),
    "Switching. You may need to move your phone to the other network.");
}
$("#reveal").onchange = (e) => {
  for (const input of $("#passwords").querySelectorAll("[autocomplete=new-password]")) {
    input.type = e.target.checked ? "text" : "password";
  }
};
$("#wired").method.onchange = (e) => { $("#static").hidden = e.target.value !== "static"; };
$("#scan").onclick = () => act(async () => {
  await api("scan", {});
  say("Scanning");
  await new Promise((resolve) => setTimeout(resolve, 6000));
  await refreshNetworks();
});
$("#check").onclick = () => act(async () => {
  say("Testing");
  const { checks } = await api("check", {});
  $("#checks").replaceChildren(...checks.map((c) => element("li", `${c.ok ? "OK" : "FAILED"}: ${c.name}`)));
});
for (const [id, question] of [["reboot", "Reboot the appliance?"], ["poweroff", "Shut down the appliance?"]]) {
  $("#" + id).onclick = () => { if (confirm(question)) act(() => api(id, {}), "OK"); };
}
$("#logout").onclick = () => act(async () => { await api("logout", {}); clearInterval(timer); show("login"); });
