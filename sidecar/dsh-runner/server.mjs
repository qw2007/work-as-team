// DSH 执行器 sidecar：`POST /run` → 起一个 DSH 会话，把它的 NDJSON 解析成
// `{ok, text, tools, tokens_in, tokens_out, error}` 交回 app。
//
// 只做「把一段指令交给 dsh，再把结果收回来」这一件事。门禁、记账、审批、急停
// 全在 app 那边——这里多一个判断，就会出现两套「这阶段算不算过」的规则。
import http from "node:http";
import { spawn } from "node:child_process";
import { existsSync, readdirSync, chmodSync, statSync } from "node:fs";

const PORT = Number(process.env.PORT || 8011);
const PROFILE = process.env.DSH_PIPELINE_PROFILE || "headless";
// 额外 patch 层：provider/工具接线的声明式入口，路径缺失时不加参数
const PATCH = process.env.DSH_PATCH || "";
const patchArgs = PATCH ? ["--patch", PATCH] : [];
const DSH_BIN = process.env.DSH_BIN || "dsh";
const MAX_TIMEOUT_S = 1800;

// dsh 写出来的文件常是 root:0600，而 app 以另一个 uid 去读（门禁 Q1、阶段签名）。
// 会话结束后把 cwd 下的文件放宽成 0644、目录 0755——只动这一次任务的目录。
function relax(dir) {
  let entries;
  try { entries = readdirSync(dir, { withFileTypes: true }); } catch { return; }
  for (const e of entries) {
    if (e.name === ".git" || e.name === "node_modules") continue;
    const p = `${dir}/${e.name}`;
    try {
      if (e.isDirectory()) { chmodSync(p, 0o755); relax(p); }
      else if (e.isFile()) chmodSync(p, 0o644);
    } catch { /* 尽力而为，失败不影响结果 */ }
  }
}

function send(res, code, payload) {  const body = JSON.stringify(payload);
  res.writeHead(code, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(body),
  });
  res.end(body);
}

function runDsh({ message, cwd, timeoutS }) {
  return new Promise((resolve) => {
    // cwd 走 spawn 的 cwd 选项：headless 应用不认 --cwd。
    const argv = [DSH_BIN, "--profile", PROFILE, ...patchArgs, "--json", message];
    let child;
    try {
      child = spawn(argv[0], argv.slice(1), {
        cwd,
        env: { ...process.env, NO_COLOR: "1" },
        stdio: ["ignore", "pipe", "pipe"],
      });
    } catch (err) {
      return resolve({ ok: false, error: `起不来：${err.message}` });
    }
    const text = [];
    let tools = 0;
    let tokensIn = 0;
    let tokensOut = 0;
    let cachedIn = 0;
    let finalText = "";
    let error = "";
    let buf = "";
    const timer = setTimeout(() => {
      error = `dsh 超时（${timeoutS}s）`;
      try { child.kill("SIGKILL"); } catch { /* 已经退了 */ }
    }, timeoutS * 1000);

    child.stdout.on("data", (chunk) => {
      buf += chunk.toString("utf8");
      let idx;
      while ((idx = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, idx).trim();
        buf = buf.slice(idx + 1);
        if (!line.startsWith("{")) continue;
        let ev;
        try { ev = JSON.parse(line); } catch { continue; }
        const kind = ev.type || ev.kind || "";
        if ((kind === "text" || kind === "message" || kind === "delta") && typeof ev.text === "string") {
          text.push(ev.text);
        } else if (kind === "tool_call") {
          tools += 1;
        } else if (kind === "status") {
          // 真实形状：usage 挂在 phase=="step_end" 上，一次 LLM 调用一条，字段是
          // {inputTokens, outputTokens, totalTokens, cacheReadTokens}。逐条累加。
          const usage = ev.usage || {};
          if (ev.phase === "step_end" || usage.inputTokens != null || usage.prompt_tokens != null) {
            tokensIn += Number(usage.inputTokens ?? usage.input_tokens ?? usage.prompt_tokens ?? 0) || 0;
            tokensOut += Number(usage.outputTokens ?? usage.output_tokens ?? usage.completion_tokens ?? 0) || 0;
            cachedIn += Number(usage.cacheReadTokens ?? usage.cache_read_tokens ?? 0) || 0;
          }
        } else if (kind === "final") {
          // final.text 是完整正文；text 事件是流式增量，两者同时存在时只用 final。
          if (typeof ev.text === "string") finalText = ev.text;
        } else if (kind === "error" || kind === "failure") {
          error = String(ev.message || ev.error || "");
        }
      }
    });
    let stderr = "";
    child.stderr.on("data", (chunk) => { stderr += chunk.toString("utf8").slice(0, 4000); });
    child.on("error", (err) => { error = error || `跑不起来：${err.message}`; });
    child.on("close", (code) => {
      clearTimeout(timer);
      relax(cwd);
      const body = (finalText || text.join("")).trim();
      const ok = code === 0 && body.length > 0 && !error;
      resolve({
        ok,
        text: body,
        tools,
        tokens_in: tokensIn,
        tokens_out: tokensOut,
        cached_in: cachedIn,
        error: ok ? "" : (error || (body ? "" : `dsh 退出码 ${code}`)),
        stderr: stderr.slice(-800),
      });
    });
  });
}

const server = http.createServer((req, res) => {
  if (req.method === "GET" && req.url === "/health") {
    return send(res, 200, { ok: true, dsh: DSH_BIN, profile: PROFILE });
  }
  if (req.method !== "POST" || req.url !== "/run") {
    return send(res, 404, { ok: false, error: "not found" });
  }
  const chunks = [];
  req.on("data", (c) => chunks.push(c));
  req.on("end", async () => {
    let body;
    try {
      body = JSON.parse(Buffer.concat(chunks).toString("utf8") || "{}");
    } catch (err) {
      return send(res, 400, { ok: false, error: `bad json: ${err.message}` });
    }
    const prompt = String(body.prompt || "");
    const system = String(body.system || "");
    const cwd = String(body.cwd || "/tmp");
    const timeoutS = Math.min(MAX_TIMEOUT_S, Math.max(30, Number(body.timeout_s) || 900));
    if (!prompt.trim()) return send(res, 400, { ok: false, error: "prompt is empty" });
    if (!existsSync(cwd)) return send(res, 400, { ok: false, error: `cwd not found: ${cwd}` });
    const out = await runDsh({ message: `${system}\n\n${prompt}`.trim(), cwd, timeoutS });
    // 契约上跑失败也是 200：失败是结果，不是传输错误（与 app 的 stage 语义一致）。
    send(res, 200, out);
  });
});

server.listen(PORT, "0.0.0.0", () => {
  console.log(`dsh-runner listening on ${PORT}, profile=${PROFILE}, bin=${DSH_BIN}`);
});
