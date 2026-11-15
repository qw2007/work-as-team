/* 讨论区逻辑：总览页与 /talk 页面共用这一份（2026-11-15 从 index.html 抽出）。
 * 只包含 talk* 的代码；总览页的 loadTemplates/loadRegistry/tick 仍留在 index.html。 */
const talk = { id: null, complete: false, busy: false };

// 讨论区被关掉时（INTAKE_ENABLED=0）：按住入口，并说清是「关着」不是「坏了」。
fetch("/api/intake/facts")
  .then(function (r) { return r.json(); })
  .then(function (f) {
    if (!f || f.enabled !== false) return;
    var start = document.querySelector("#talk-start");
    if (start) { start.disabled = true; start.textContent = "讨论区已关闭"; }
    talkNote("讨论区已关闭（INTAKE_ENABLED=0）", true);
  })
  .catch(function () {});
function talkNote(text, bad) {
  const note = document.querySelector("#talk-note");
  note.textContent = text || "";
  note.className = bad ? "note talk-bad" : "note";
}

function talkLog(role, text) {
  const log = document.querySelector("#talk-log");
  const empty = log.querySelector(".empty");
  if (empty) empty.remove();
  const li = document.createElement("li");
  li.className = "say " + (role === "assistant" ? "ai" : "me");
  // data-role 是视觉分层的唯一开关（见 app.css「对话」一节）：
  // you=自己的话（浅底块）、agent=对方的输出（无底色、只留细左边线）、system=系统行（小字缩进）。
  li.dataset.role = role === "assistant" ? "agent" : (role === "system" ? "system" : "you");
  li.textContent = text;
  log.appendChild(li);
  log.scrollTop = log.scrollHeight;
}

function talkDraft(data) {
  const box = document.querySelector("#talk-draft");
  const draft = data.draft || {};
  // 验收标准可能是数组，也可能是模型写成的一段文字（也可能为空）——
  // 这里两种都接住：讨论阶段的草稿不是契约，别因为形状不齐就让整块 UI 炸掉。
  const acceptance = Array.isArray(draft.acceptance)
    ? draft.acceptance.join("；")
    : (draft.acceptance == null ? "" : String(draft.acceptance));
  const rows = [
    ["标题", draft.title],
    ["模板", draft.template],
    ["优先级", draft.priority],
    // 0 不是「不要钱」，是「用模板默认」——accept 那边也是这么落地的。
    ["预算", draft.budget_usd ? "$" + Number(draft.budget_usd).toFixed(2) : "模板默认"],
    ["验收标准", acceptance],
  ];
  const list = document.createElement("dl");
  for (const [k, v] of rows) {
    const dt = document.createElement("dt");
    dt.textContent = k;
    const dd = document.createElement("dd");
    dd.textContent = v == null || v === "" ? "—" : String(v);
    list.append(dt, dd);
  }
  const brief = document.createElement("pre");
  brief.className = "talk-brief";
  brief.textContent = draft.brief || "（任务内容还没谈出来）";
  box.replaceChildren(list, brief);
  box.hidden = false;

  const missing = data.missing || [];
  if (missing.length) {
    talkNote("还差：" + missing.join("、") + "。补齐后「采纳」才会亮。");
  } else {
    talkNote("草稿齐了，可以采纳。" + (data.cost_usd ? " 这条讨论已花 $" + Number(data.cost_usd).toFixed(4) : ""));
  }
  // 这里只看草稿齐不齐：按钮的可用性由 talkSay 的 finally 再对一次（那时候 busy 已经落回 false）。
  document.querySelector("#talk-accept").disabled = !data.complete;
}

async function talkStart() {
  if (talk.busy) return;
  talk.busy = true;
  document.querySelector("#talk-start").disabled = true;
  try {
    const res = await fetch("api/discussions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind: "intake", tier: document.querySelector('input[name="talkTier"]:checked').value }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "HTTP " + res.status);
    talk.id = data.id;
    talk.complete = false;
    document.querySelector("#talk-log").replaceChildren();
    document.querySelector("#talk-draft").hidden = true;
    document.querySelector("#talkMeta").textContent = "会话 #" + talk.id + " · " + data.tier;
    document.querySelector("#talk-drop").hidden = false;
    document.querySelector("#talk-start").textContent = "重开一条";
    document.querySelector("#talk-accept").disabled = true;
    document.querySelector("#talk-send").disabled = false;
    document.querySelector("#talk-say").focus();
    talkNote("说一句话开始：要做什么、给谁看、怎么算做完。");
  } catch (err) {
    talkNote("开不了讨论：" + err, true);
  } finally {
    talk.busy = false;
    document.querySelector("#talk-start").disabled = false;
  }
}

function talkThinking(on) {
  const log = document.querySelector("#talk-log");
  const old = log.querySelector("#talk-thinking");
  if (old) old.remove();
  if (!on) return;
  const li = document.createElement("li");
  li.id = "talk-thinking";
  li.className = "say thinking";
  li.dataset.role = "agent";
  li.innerHTML = '<i></i><i></i><i></i>';
  log.appendChild(li);
  log.scrollTop = log.scrollHeight;
}

async function talkSay() {
  if (talk.busy || !talk.id) return;
  const box = document.querySelector("#talk-say");
  const text = box.value.trim();
  if (!text) return;
  talk.busy = true;
  talkThinking(true);
  box.value = "";
  talkLog("user", text);
  document.querySelector("#talk-send").disabled = true;
  try {
    const res = await fetch("api/discussions/" + talk.id + "/messages", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "HTTP " + res.status);
    talkLog("assistant", data.reply || "（模型没回话）");
    if ((data.questions || []).length) {
      talkLog("assistant", "想先确认：" + data.questions.join("；"));
    }
    talk.complete = Boolean(data.complete);
    talkDraft(data);
  } catch (err) {
    talkNote("这一轮没发出去：" + err, true);
  } finally {
    talk.busy = false;
    talkThinking(false);
    document.querySelector("#talk-send").disabled = !talk.id;
    document.querySelector("#talk-accept").disabled = !talk.complete;
    box.focus();
  }
}

async function talkAccept() {
  if (talk.busy || !talk.id) return;
  talk.busy = true;
  document.querySelector("#talk-accept").disabled = true;
  try {
    const res = await fetch("api/discussions/" + talk.id + "/accept", { method: "POST" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "HTTP " + res.status);
    talkNote("已建任务 #" + data.task_id + "，跳过去。");
    location.href = "task/" + data.task_id;
  } catch (err) {
    talkNote("建不了任务：" + err, true);
    document.querySelector("#talk-accept").disabled = !talk.complete;
  } finally {
    talk.busy = false;
  }
}

function talkDrop() {
  // 放弃只清前端：讨论本身留在 discussions 表里，7 天后由 monitor 清；
  // 不删是为了「谈过什么」可回看，而不是点一下就当无事发生。
  talk.id = null;
  talk.complete = false;
  document.querySelector("#talk-log").replaceChildren();
  const li = document.createElement("li");
  li.className = "empty";
  li.textContent = "这条不建了。点「开始讨论」可以重开一条。";
  document.querySelector("#talk-log").appendChild(li);
  document.querySelector("#talk-draft").hidden = true;
  document.querySelector("#talkMeta").textContent = "没开始";
  document.querySelector("#talk-drop").hidden = true;
  document.querySelector("#talk-start").textContent = "开始讨论";
  document.querySelector("#talk-send").disabled = true;
  document.querySelector("#talk-accept").disabled = true;
  talkNote("");
}

document.querySelector("#talk-start").addEventListener("click", talkStart);
document.querySelector("#talk-send").addEventListener("click", talkSay);
document.querySelector("#talk-accept").addEventListener("click", talkAccept);
document.querySelector("#talk-drop").addEventListener("click", talkDrop);
document.querySelector("#talk-say").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) talkSay();
});

// 讨论深链：/?talk=<id> 回放一条讨论（不调模型、不花钱）；?thinking=1 额外挂三点看中间态。
// 注意 transcript 里 assistant 那一轮存的是模型原文，可能是 JSON（{"say","questions","draft"}），
// 所以回放时先试 JSON：能解出 say 就显示 say，并把 draft 喂给草稿面板；解不出才按纯文本显示。
// 回放一条讨论。thinking=true 时额外挂一个三点占位，看模型正在做什么。
// 拆成具名函数是为了让页面上的开关能重放一次，不用改 URL。
function talkReplay(id, thinking) {
  const box = document.querySelector("#talk-box");
  if (box) box.open = true;
  fetch("/api/discussions/" + id)
    .then(function (r) { return r.json().then(function (d) { return [r.ok, d]; }); })
    .then(function (pair) {
      const ok = pair[0], data = pair[1];
      if (!ok) { talkNote("回放失败：" + (data.detail || "HTTP"), true); return; }
      talk.id = data.id;
      talk.complete = Boolean(data.complete);
      const log = document.querySelector("#talk-log");
      log.replaceChildren();
      let draft = null, brief = "";
      for (const t of data.transcript || []) {
        let text = String(t.content == null ? "" : t.content);
        if (t.role === "assistant") {
          let parsed = null;
          try { parsed = JSON.parse(text); } catch (e) { parsed = null; }
          if (parsed && typeof parsed === "object" && typeof parsed.say === "string") {
            text = parsed.say;
            if (parsed.draft && typeof parsed.draft === "object") draft = parsed.draft;
            if ((parsed.questions || []).length) text += "\n想先确认：" + parsed.questions.join("；");
          }
        }
        if (t.role === "user") { brief = text; talkLog("user", text); }
        else talkLog("assistant", text);
      }
      // 草稿的权威来源是讨论行本身（get 已经把 title/brief/template/... 摊平返回）；
      // JSON 里的 draft 只是模型这一轮的提议，缺项时不能盖掉库里已有的值。
      const merged = {
        title: data.title, brief: data.brief || brief, template: data.template,
        priority: data.priority, budget_usd: data.budget_usd, acceptance: data.acceptance,
      };
      talkDraft({ draft: merged, complete: data.complete });
      document.querySelector("#talkMeta").textContent =
        "会话 #" + data.id + " · " + (data.tier || "") + (data.accepted_at ? " · 已采纳" : "");
      talkNote(
        (data.complete ? "草稿齐了。" : "还差：" + (data.missing || []).join("、")) +
        (data.cost_usd ? " 这条讨论已花 $" + Number(data.cost_usd).toFixed(4) : "")
      );
      document.querySelector("#talk-accept").disabled = !data.complete || Boolean(data.accepted_at);
      if (thinking) talkThinking(true);
      else talkThinking(false);
    })
    .catch(function (err) { talkNote("回放失败：" + err, true); });
}

// 入口：地址里带 ?talk= 或页面 <body data-talk> 给了 id 就回放；
// 回放页上的「显示中间态」勾选框会就地重放一次，不刷新页面。
(function () {
  const q = new URLSearchParams(location.search);
  const id = Number(document.body.dataset.talk || q.get("talk") || 0);
  if (!id) return;
  const thinking = q.get("thinking") === "1";
  talkReplay(id, thinking);
  const box = document.querySelector("#talk-thinking");
  if (box) {
    box.checked = thinking;
    box.addEventListener("change", function () {
      talkThinking(false);
      talkReplay(id, box.checked);
    });
  }
})();
