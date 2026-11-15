// /bot 页面的行为：四类写操作 + 增量轮询。
// 约定：
// - 数据只打同源 /api/bot/*（bot 容器代取 /v1；浏览器拿不到 SERVICE_TOKEN）；
// - 错误分三种话说：断网 / 401（登录过期）/ 429（限流或额度）/ 502（bot 重启中）；
// - 轮询只在页面可见时跑，2 秒一次，按 id 增量插入，不重建整块。
"use strict";

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = (iso) => (iso ? new Date(iso).toLocaleString("sv") : "—");
const POLL_MS = 2000;

let lastEventId = 0;
let filter = "all";

function showError(msg) {
  const box = $("#error");
  if (!msg) { box.hidden = true; box.textContent = ""; return; }
  box.hidden = false;
  box.textContent = msg;
}

function explain(status, data) {
  if (status === 401) return "登录过期了：刷新页面重新登录面板，再回来这一页。";
  if (status === 429) return "被限流或额度用尽：" + (data.detail || data.message || "稍后再试");
  if (status === 502) return "bot 容器正在重启，稍等十秒再刷新。";
  if (status === 503) return "bot 的 Redis 或面板连不上，这次改动没生效。";
  return (data && (data.detail || data.message)) || ("HTTP " + status);
}

async function post(url, body) {
  let r;
  try {
    r = await fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body || {}),
    });
  } catch (e) {
    throw new Error("连不上 bot 容器（网络断了？）");
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(explain(r.status, data));
  return data;
}

async function withBusy(btn, label, fn) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = label || "处理中…";
  try {
    await fn();
  } catch (e) {
    showError(e.message || String(e));
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}

// ---- 写操作 ---------------------------------------------------------------

document.addEventListener("click", (ev) => {
  const save = ev.target.closest("[data-save]");
  if (save) {
    const key = save.dataset.save;
    const input = document.querySelector('input[data-key="' + key + '"]');
    withBusy(save, "存…", async () => {
      await post("/api/bot/switch", { key, value: input.value });
      showError("");
      await poll(true);
    });
    return;
  }

  const g = ev.target.closest("[data-gid]");
  if (g) {
    const gid = Number(g.dataset.gid);
    const field = g.dataset.field;
    const value = Number(g.dataset.value);
    withBusy(g, "改…", async () => {
      await post("/api/bot/groups", { gid, [field]: value });
      showError("");
      await poll(true);
    });
    return;
  }

  const del = ev.target.closest("[data-wl-del]");
  if (del) {
    withBusy(del, "删…", async () => {
      await post("/api/bot/whitelist", { list: "qq", action: "remove", number: del.dataset.wlDel });
      showError("");
      await poll(true);
    });
    return;
  }

  const f = ev.target.closest("#ev-filter button");
  if (f) {
    filter = f.dataset.f;
    document.querySelectorAll("#ev-filter button").forEach((b) => {
      b.setAttribute("aria-selected", String(b === f));
    });
    document.querySelectorAll("#ev-list li[data-kind]").forEach((li) => {
      li.hidden = !matchFilter(li.dataset.f);
    });
  }
});

$("#wl-add").addEventListener("click", (ev) => {
  const num = $("#wl-num").value.trim();
  withBusy(ev.target, "加…", async () => {
    await post("/api/bot/whitelist", { list: "qq", action: "add", number: num });
    $("#wl-num").value = "";
    showError("");
    await poll(true);
  });
});

$("#wl-del").addEventListener("click", (ev) => {
  const num = $("#wl-num").value.trim();
  withBusy(ev.target, "删…", async () => {
    await post("/api/bot/whitelist", { list: "qq", action: "remove", number: num });
    $("#wl-num").value = "";
    showError("");
    await poll(true);
  });
});

$("#mute").addEventListener("click", (ev) => {
  const btn = ev.currentTarget;
  const on = btn.dataset.on !== "1";
  withBusy(btn, "切换…", async () => {
    const data = await post("/api/bot/mute", { on });
    btn.dataset.on = data.muted ? "1" : "0";
    btn.textContent = data.muted ? "取消静音" : "静音";
    btn.classList.toggle("danger", !data.muted);
    showError("");
    await poll(true);
  });
});

$("#restart-ask").addEventListener("click", (ev) => {
  withBusy(ev.currentTarget, "取码…", async () => {
    const data = await post("/api/bot/napcat-restart/ask", {});
    $("#restart-box").hidden = false;
    $("#restart-note").textContent = "确认码 " + data.code + "，三分钟内有效（只会显示这一次）。";
    $("#restart-code").value = "";
    $("#restart-code").focus();
  });
});

$("#restart-cancel").addEventListener("click", () => {
  $("#restart-box").hidden = true;
  $("#restart-note").textContent = "";
});

$("#restart-go").addEventListener("click", (ev) => {
  const code = $("#restart-code").value.trim();
  withBusy(ev.currentTarget, "重启中…", async () => {
    await post("/api/bot/napcat-restart", { code });
    $("#restart-box").hidden = true;
    $("#restart-note").textContent = "已发出重启；NapCat 起来后要重新扫码。";
    showError("");
    await poll(true);
  });
});

// ---- 读：轮询 -------------------------------------------------------------

function matchFilter(kind) {
  if (filter === "all") return true;
  if (filter === "in") return kind === "bot.message";
  if (filter === "out") return kind === "bot.reply" || kind === "bot.push";
  return !["bot.message", "bot.reply", "bot.push"].includes(kind);
}

// ---- 轮询写入的小工具：能不改 DOM 就不改 ------------------------------------
// 轮询式前端最常见的坑是「不比对就重绘」：每 2 秒 replaceChildren 一次，
// 数据一个字没变，浏览器也要重新布局整列——看起来就是「所有东西一起闪」。
// 所以凡是整块写入，都先算一个内容签名，没变就完全不碰 DOM。
function setHTML(el, html) {
  if (!el || el.dataset.sig === html) return;
  el.dataset.sig = html;
  el.innerHTML = html;
}

function setText(el, text) {
  const s = String(text ?? "");
  if (el && el.textContent !== s) el.textContent = s;
}

function setClass(el, cls) {
  if (el && el.className !== cls) el.className = cls;
}

function renderStatus(st) {
  const ch = st.channel || {};
  const pulse = $("#pulse");
  if (pulse) {
    setText(pulse, ch.ok ? "通道正常" : "通道异常");
    setClass(pulse, "pill " + (ch.ok ? "ok" : "bad"));
  }
  setText($("#summary"), (st.enabled ? "她在" : "已停用") + (st.muted ? " · 静音中" : ""));
  if (st.whitelist) {
    const list = (id, arr, empty) => {
      const rows = (arr && arr.length) ? arr : null;
      setHTML($(id), rows
        ? rows.map((x) => '<li><code>' + esc(x) + "</code></li>").join("")
        : '<li class="muted">' + empty + "</li>");
    };
    list("#wl-qq-list", st.whitelist.qq, "（空）谁都进不来");
    list("#wl-group-list", st.whitelist.groups, "（空）她在群里听不见");
    setText($("#wl-source"), st.whitelist.qq_source || "—");
    setText($("#wg-source"), st.whitelist.group_source || "—");
    setText($("#wl-count"), (st.whitelist.qq || []).length + " 个");
    setText($("#wg-count"), (st.whitelist.groups || []).length + " 个");
  }
}

function renderPeople(rows) {
  const ul = $("#pp-list");
  if (!ul || !Array.isArray(rows)) return;
  setText($("#pp-count"), String(rows.length));
  if (!rows.length) {
    setHTML(ul, '<li class="muted">还没有任何人被她记下来。</li>');
    return;
  }
  setHTML(ul, rows.map((p) => {
    const name = esc(p.name || p.qq);
    const hl = (p.highlights || []).map((h) => "<li>" + esc(h) + "</li>").join("");
    return '<li class="pp-row"><div><b>' + name + "</b> <code>" + esc(p.qq) + "</code>"
      + (p.pinned ? ' <span class="pill">钉住</span>' : "") + "</div>"
      + '<div class="muted">好感 ' + esc(p.affinity) + " · 聊过 " + esc(p.turns) + " 次 · 上次 " + esc(p.last_seen || "—") + "</div>"
      + (hl ? '<ul class="b-mini-list">' + hl + "</ul>" : "") + "</li>";
  }).join(""));
}

function renderPromises(rows) {
  const ul = $("#pr-list");
  if (!ul || !Array.isArray(rows)) return;
  setText($("#pr-count"), String(rows.length));
  if (!rows.length) {
    setHTML(ul, '<li class="muted">账本空着：她最近没答应过什么。</li>');
    return;
  }
  setHTML(ul, rows.map((p) => {
    const bits = [esc(p.kind || "promise")];
    if (p.due_at) bits.push("到点 " + esc(p.due_at));
    if (p.chat) bits.push(esc(p.chat));
    return '<li class="pp-row"><div>' + esc(p.matter || "") + "</div>"
      + '<div class="muted">' + bits.join(" · ") + "</div></li>";
  }).join(""));
}

function renderEvents(rows) {
  const ol = $("#ev-list");
  if (!ol || !Array.isArray(rows)) return;
  const fresh = rows.filter((r) => r && r.id && r.id > lastEventId).sort((a, b) => a.id - b.id);
  if (fresh.length) {
    if (ol.firstElementChild && ol.firstElementChild.classList.contains("muted")) ol.innerHTML = "";
    for (const ev of fresh.reverse()) {
      const li = document.createElement("li");
      li.dataset.id = ev.id;
      li.dataset.kind = ev.kind;
      li.dataset.f = ev.kind === "bot.message" ? "in" : (ev.kind === "bot.reply" || ev.kind === "bot.push") ? "out" : "sys";
      li.hidden = !matchFilter(li.dataset.f);
      li.className = "is-new";
      li.innerHTML = '<span class="b-t">' + esc(fmt(ev.ts)) + "</span>"
        + '<span class="pill ' + (ev.kind === "bot.reply" ? "ok" : "") + '">' + esc(ev.kind) + "</span>"
        + '<span class="b-sum">' + esc(summarise(ev.payload)) + "</span>";
      ol.insertBefore(li, ol.firstElementChild);
      setTimeout(() => li.classList.remove("is-new"), 400);
    }
    lastEventId = fresh.reduce((m, r) => Math.max(m, r.id), lastEventId);
    const keep = 60;
    while (ol.children.length > keep) ol.removeChild(ol.lastElementChild);
    $("#ev-count").textContent = ol.children.length;
  }
}

function summarise(p) {
  if (p == null) return "";
  if (typeof p === "string") return p;
  const bits = [];
  if (p.chat) bits.push(p.chat);
  if (p.msg_kind) bits.push(p.msg_kind);
  if (p.chars != null) bits.push(p.chars + " 字");
  if (p.pieces != null) bits.push(p.pieces + " 段");
  if (p.task_id != null) bits.push("任务 #" + p.task_id);
  if (p.push_kind) bits.push(p.push_kind);
  if (p.key) bits.push(p.key);
  if (p.kind) bits.push(p.kind);
  return bits.join(" · ") || JSON.stringify(p).slice(0, 120);
}

let pollTimer = null;

async function poll(once) {
  if (document.visibilityState !== "visible" && !once) return;
  let st;
  try {
    st = await (await fetch("/api/bot/state", { cache: "no-store" })).json();
  } catch (e) {
    return; // 轮询失败不刷红：网络抖动交给「下一次成功」自己恢复
  }
  renderStatus(st);
  renderPeople(st.people);
  renderPromises(st.promises);
  if (st.whitelist && st.whitelist.error) showError("白名单读不到：" + st.whitelist.error);
  renderEvents(st.events);
  setText($("#counts"), st.degraded && st.degraded.length
    ? "降级：" + st.degraded.map((d) => d.key).join("、")
    : "");
}

function schedule() {
  if (pollTimer) clearTimeout(pollTimer);
  if (document.visibilityState !== "visible") return; // 后台不跑
  pollTimer = setTimeout(async () => {
    await poll();
    schedule();
  }, POLL_MS);
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") { poll(); schedule(); }
  else if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
});

(async () => {
  const ol = $("#ev-list");
  if (ol) {
    const ids = Array.from(ol.children).map((li) => Number(li.dataset.id || 0));
    lastEventId = ids.reduce((m, x) => Math.max(m, x), 0);
    document.querySelectorAll("#ev-list li[data-kind]").forEach((li) => {
      li.dataset.f = li.dataset.kind === "bot.message" ? "in"
        : (li.dataset.kind === "bot.reply" || li.dataset.kind === "bot.push") ? "out" : "sys";
      li.hidden = !matchFilter(li.dataset.f);
    });
  }
  await poll(true);
  schedule();
})();
