const $ = (id) => document.getElementById(id);
const el = (tag, text, cls = "") => {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = cls;
  return node;
};
function button(parent, text, action, cls = "") {
  const node = el("button", text, cls);
  node.onclick = action;
  parent.append(node);
  return node;
}
let token = localStorage.getItem("token"),
  profile,
  mode,
  busy = false,
  speak = false,
  abort,
  lastStatus = "",
  cartKey = "",
  guest = localStorage.getItem("guest") !== "no";
const dietNames = {
  veg: "Vegetarian",
  nonveg: "Non-veg",
  jain: "Jain",
  eggetarian: "Eggetarian",
};
async function api(path, data, method, signal) {
  const res = await fetch("/api/" + path, {
    headers: {
      "Content-Type": "application/json",
      Authorization: "Bearer " + token,
    },
    method: method || (data ? "POST" : "GET"),
    body: data ? JSON.stringify(data) : undefined,
    signal,
  });
  if (res.status === 401 && path === "profile") return null;
  if (!res.ok) {
    let detail = (await res.json()).detail;
    throw Error(
      typeof detail === "string"
        ? detail
        : detail?.[0]?.msg || "Check your settings",
    );
  }
  return ["chat", "events"].includes(path) ? res : res.json();
}
async function* read(res) {
  let buf = "";
  for await (const part of res.body.pipeThrough(new TextDecoderStream())) {
    buf += part;
    const rows = buf.split("\n");
    buf = rows.pop();
    for (const row of rows)
      if (row && !row.startsWith(":"))
        yield JSON.parse(row.replace(/^data: /, ""));
  }
}
function showProfile() {
  $("city").textContent = profile.city;
  $("account").textContent = guest ? "Sign in" : "Account";
  $("tags").replaceChildren(
    ...[
      dietNames[profile.diet],
      "₹" + profile.budget + " limit",
      ...profile.allergens.map((a) => "No " + a.replace("_", " ")),
    ].map((t) => el("span", t)),
  );
}
function renderCart(c) {
  const key = JSON.stringify(c);
  if (key === cartKey) return;
  cartKey = key;
  const b = $("basket"),
    n = c.items.reduce((a, x) => a + x.quantity, 0);
  $("qty").textContent = n;
  $("count").textContent = n + (n === 1 ? " item" : " items");
  b.replaceChildren();
  if (!n) {
    b.innerHTML =
      '<div class="empty"><svg viewBox="0 0 120 112"><ellipse cx="60" cy="101" rx="39" ry="5" fill="#f2eee5"/><g stroke="#ad8a5f" stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round"><path d="m32 34 55-6 9 65-63 7-10-12Z" fill="#ffe3af"/><path d="m32 34 5 53-4 13M37 87l-14 1" fill="none"/><path d="M44 43C39 6 70 5 71 40" fill="none"/><path d="M52 62v3m20-5v3m-15 9q7-6 13-1" fill="none"/></g><path d="m11 47 10 4m-4-20 8 6m67-16 7-9m-1 20 11-4" stroke="#fa9054" stroke-width="3" stroke-linecap="round"/></svg><b>Your cart is empty</b><p>Tell Genie what you’re craving to get started.</p></div>';
    return;
  }
  b.append(
    el("b", c.restaurant),
    el("small", c.eta_minutes + " min to " + profile.address),
  );
  for (const x of c.items) {
    const line = el("div", "", "line"),
      row = el("div", "", "row");
    row.append(el("b", x.name), el("span", "₹" + x.price * x.quantity));
    line.append(
      row,
      el(
        "small",
        "Spice " +
          x.spice_level +
          "/5 · " +
          (x.allergens.join(", ") || "No listed allergens"),
      ),
    );
    button(line, "−", () =>
      send(
        x.quantity === 1
          ? "remove " + x.id
          : "make it " + (x.quantity - 1) + " " + x.id,
      ),
    );
    line.append(el("b", x.quantity));
    button(line, "+", () => send("make it " + (x.quantity + 1) + " " + x.id));
    b.append(line);
  }
  const total = el("div", "", "row");
  total.append(el("b", "Total"), el("b", "₹" + c.total));
  b.append(total);
  button(b, "Review order", () => send("checkout"), "primary");
}
function bubble(text, mine = false) {
  $("intro").hidden = true;
  const box = el("div", text, "bubble" + (mine ? " mine" : ""));
  $("feed").append(box);
  scrollEnd();
  return box;
}
function scrollEnd() {
  $("feed").scrollTop = $("feed").scrollHeight;
}
async function watch() {
  abort?.abort();
  const ctl = new AbortController();
  abort = ctl;
  while (!ctl.signal.aborted) {
    try {
      for await (const event of read(
        await api("events", null, "GET", ctl.signal),
      )) {
        renderCart(event.cart);
        const o = event.order;
        if (!o) continue;
        const status = o.order_id + " · " + o.status.replaceAll("_", " ");
        if (status === lastStatus) continue;
        $("live").replaceChildren(el("b", status));
        if (["PLACED", "ACCEPTED"].includes(o.status))
          button($("live"), "Cancel order", () =>
            send("cancel order " + o.order_id),
          );
        if (lastStatus.startsWith(o.order_id) && !busy) bubble(status);
        lastStatus = status;
      }
    } catch {
      if (!ctl.signal.aborted)
        await new Promise((resolve) => setTimeout(resolve, 3500));
    }
  }
}
let reviewRef = "";
async function send(text, previewRef = reviewRef) {
  if (busy || !text.trim()) return;
  busy = true;
  $("side").classList.remove("open");
  $("send").disabled = true;
  $("promptBox").value = "";
  document
    .querySelectorAll(".bubble button")
    .forEach((b) => (b.disabled = true));
  bubble(text, true);
  const box = bubble(""),
    trace = el("details", ""),
    summary = el("summary", "Looking for a match…"),
    reply = el("div", "");
  trace.append(summary);
  box.append(trace, reply);
  let calls = 0;
  try {
    for await (const event of read(
      await api("chat", { text, review_ref: previewRef }),
    )) {
      if (event.tool) {
        summary.textContent =
          ++calls +
          " tool call" +
          (calls > 1 ? "s" : "") +
          " · " +
          event.tool.replaceAll("_", " ");
        const args = Object.entries(event.arguments)
          .filter(([, v]) => v != null && String(v) !== "")
          .map(([key, value]) => key.replaceAll("_", " ") + " = " + value)
          .join(" · ");
        trace.append(
          el(
            "p",
            calls +
              ". " +
              event.tool.replaceAll("_", " ") +
              (args ? " — " + args : ""),
          ),
        );
      }
      if (event.delta) reply.textContent += event.delta;
      if (event.message) {
        reviewRef = event.review_ref || "";
        if (!calls) trace.remove();
        reply.textContent = event.message;
        if (event.cart) renderCart(event.cart);
        if (event.kind === "preview" || event.kind === "reconfirm") {
          button(
            box,
            event.kind === "preview" ? "Yes, confirm" : "Yes, confirm again",
            () => send("yes", event.review_ref),
          );
          button(box, "No", () => send("no"));
        }
        for (const x of event.choices || []) {
          const pick = button(box, "", () => send("Add " + x.id), "pick");
          const row = el("div", "", "row");
          row.append(el("b", x.name), el("b", "₹" + x.price));
          pick.append(
            row,
            el(
              "small",
              x.restaurant + " · " + x.eta_minutes + " min · ★ " + x.rating,
            ),
            el(
              "small",
              (x.jain_friendly ? "Jain-friendly" : x.veg_type) +
                " · Spice " +
                x.spice_level +
                "/5 · " +
                (x.allergens.length
                  ? "Contains " + x.allergens.join(", ").replaceAll("_", " ")
                  : "No listed allergens"),
            ),
          );
        }
        if (speak && window.speechSynthesis) {
          speechSynthesis.cancel();
          speechSynthesis.speak(new SpeechSynthesisUtterance(event.message));
        }
      }
      scrollEnd();
    }
  } catch (err) {
    reply.textContent = err.message + " · Refresh to reconnect.";
  } finally {
    busy = false;
    $("send").disabled = false;
  }
}
function modal(next) {
  mode = next;
  const login = mode === "login",
    prefs = mode === "prefs";
  $("auth").hidden = prefs;
  $("preferences").hidden = login;
  for (const x of ["email", "pass"]) $(x).required = !prefs;
  $("title").textContent = login
    ? "Welcome back"
    : prefs
      ? "Your preferences"
      : "Create an account";
  $("save").textContent = login
    ? "Sign in"
    : prefs
      ? "Save preferences"
      : "Create account";
  $("logout").hidden = guest || !prefs;
  $("switchMode").hidden = prefs;
  $("switchMode").textContent = login
    ? "New here? Create account"
    : "Already registered? Sign in";
  $("town").value = profile.city;
  for (const k of ["address", "diet", "budget", "lat", "lng"])
    $(k).value = profile[k] ?? "";
  for (const x of $("allergies").querySelectorAll("input"))
    x.checked = profile.allergens.includes(x.value);
  $("error").textContent = "";
  $("modal").showModal();
}
$("settings").onsubmit = async (e) => {
  e.preventDefault();
  const data = {
    city: $("town").value,
    address: $("address").value,
    diet: $("diet").value,
    budget: Number($("budget").value),
    allergens: [...$("allergies").querySelectorAll(":checked")].map(
      (x) => x.value,
    ),
  };
  for (const k of ["lat", "lng"]) if ($(k).value) data[k] = Number($(k).value);
  try {
    if (mode === "prefs") await api("profile", data, "PUT");
    else {
      const auth = { email: $("email").value, password: $("pass").value };
      if (mode === "signup") auth.profile = data;
      const r = await api(mode, auth);
      localStorage.setItem("token", r.token);
      localStorage.setItem("guest", "no");
    }
    location.reload();
  } catch (err) {
    $("error").textContent = err.message;
  }
};
$("account").onclick = () => modal(guest ? "login" : "prefs");
$("locationBtn").onclick = $("edit").onclick = () => modal("prefs");
$("logout").onclick = async () => {
  await api("logout", {});
  localStorage.removeItem("token");
  localStorage.removeItem("guest");
  location.reload();
};
$("exit").onclick = () => $("modal").close();
$("switchMode").onclick = () => modal(mode === "login" ? "signup" : "login");
$("cartBtn").onclick = () => $("side").classList.add("open");
$("closeCart").onclick = () => $("side").classList.remove("open");
$("reset").onclick = async () => {
  if (!busy) {
    await api("reset", {});
    location.reload();
  }
};
$("compose").onsubmit = (e) => {
  e.preventDefault();
  send($("promptBox").value);
};
$("promptBox").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    send(e.target.value);
  }
};
document
  .querySelectorAll("[data-msg]")
  .forEach((b) => (b.onclick = () => send(b.dataset.msg)));
$("sound").onclick = () => {
  speak = !speak;
  $("sound").textContent = speak ? "Voice on" : "Voice off";
  if (!speak) window.speechSynthesis?.cancel();
};
$("voice").onclick = () => {
  const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Speech)
    return bubble(
      "Voice input is unavailable in this browser. Try Chrome or type a request.",
    );
  const mic = new Speech();
  mic.lang = "en-IN";
  mic.onresult = (e) => {
    $("promptBox").value = e.results[0][0].transcript;
    $("promptBox").focus();
  };
  mic.onerror = () =>
    bubble("Couldn’t hear you. Check microphone access or type instead.");
  mic.onend = () => ($("voice").style.color = "");
  $("voice").style.color = "orangered";
  mic.start();
};
async function init() {
  const opt = await api("options");
  for (const c of opt.cities) $("town").append(new Option(c, c));
  for (const a of opt.allergens) {
    const label = el("label", a.replace("_", " ")),
      check = el("input", "");
    check.type = "checkbox";
    check.value = a;
    label.prepend(check);
    $("allergies").append(label);
  }
  if (token) profile = await api("profile");
  const expired = Boolean(token && !profile);
  if (!profile) {
    token = (await api("eval/token", {})).token;
    localStorage.setItem("token", token);
    localStorage.setItem("guest", "yes");
    guest = true;
    profile = await api("profile");
  }
  showProfile();
  if (expired) {
    bubble(
      "The previous session expired or the demo restarted. Review your diet and allergies before ordering again.",
    );
    modal("prefs");
  }
  watch();
}
init().catch((err) => bubble("Could not connect. " + err.message));
