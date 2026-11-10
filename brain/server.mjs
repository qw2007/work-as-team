// 妲霏雨 的大脑 shim：HTTP /ask → `dsh --profile headless --json`
//
// 为什么要这一层：DSH 的 CLI 一次调用要 3.6 秒、只认 stdin 任务、事件是 NDJSON。
// 让 Python 那侧直接解析 CLI 会把「换模型/换宿主」的成本摊到业务代码里。
// 这里只做五件事：串行、注入时间、解析 final.text、记流水与 usage、每天整理一次记忆。
//
// 两个端点：`POST /ask`（聊天，带会话编号）与 `POST /digest`（记忆整理，不带会话）。
// 加第三个：`POST /image`（app 把 QQ 里的图传进来落盘，返回路径，模型自己 read_image 看）。
// 图片为什么要经这里转一趟：app 容器里没有 `./brain` 这个挂载，它写不进 `inbox/`；
// 而 base64 走内网 HTTP 只在有图时发生，比给 app 多挂一个可写目录划算。
// 不做的：不做鉴权（只在 compose 内网）、不做重试循环（失败就如实回 error）、
// 不把 sessionId 回给调用方（会话编号是内部状态，泄漏出去没好处）。

import { createServer } from 'node:http';
import { spawn, execFile } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { appendFile, mkdir, readFile, realpath, writeFile } from 'node:fs/promises';
import { accessSync, constants as fsConstants, existsSync, readFileSync, readdirSync, renameSync, statSync, appendFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { promisify } from 'node:util';

const execFileP = promisify(execFile);
// 人格与运行时记忆的那张单表（required / expected / 每轮开场指令）都在这儿，见文件头。
import { expected, inlineList, promptLine, required } from './persona-wiring.mjs';
// 承诺账本（欠了谁一句话、什么时候该兑现）。写入判断归插件，到点开口归 app，这里只是账本。
import { add as addPromise, due as duePromises, load as loadPromises, markDone as markPromiseDone, pending as pendingPromises } from './promises.mjs';

const PORT = Number(process.env.BRAIN_PORT || 8080);
const ROOT = process.env.BRAIN_DIR || '/brain';
const DSH_HOME =
  process.env.DSH_HOME || path.join(process.env.HOME || '/home/brain', '.dsh');
const PROFILE = process.env.BRAIN_PROFILE || 'headless';
const TIMEOUT_MS = Number(process.env.BRAIN_TIMEOUT_MS || 90000);
// 每天的整理比一次聊天长得多：它要读几百行流水、逐份比对四个文件再写回。
// 90 秒会把它砍在半路 —— 2026-10-31 实测：写到一半超时，10 条已落盘但「DIGEST ok」没写，
// 看上去像失败，其实是没跑完。后台活没人等它，给 5 分钟。
const DIGEST_TIMEOUT_MS = Number(process.env.BRAIN_DIGEST_TIMEOUT_MS || 300000);
// 上一次整理的结果落盘。宿主 cron 的那枚 stamp 只记「跑过」、不记「跑成没跑成、花了多久」，
// 而「整理其实没跑成」是最难发现的一类故障（2026-10-30 就是假 stamp 压掉了 20 小时的重试）。
// 记在 DSH_HOME 而不是仓库：这是运行时状态，不进 git，跟着 brain-home 卷走。
const DIGEST_STATUS = path.join(DSH_HOME, 'wat-digest.json');
// cron 是 20 小时去重，再加一轮余量：超过 26 小时没成功过一次就算不对劲。
const DIGEST_STALE_MS = 26 * 3600 * 1000;
const MAX_BODY = 64 * 1024;
const MAX_TEXT = 4000;
// 会话映射：哪个 chat 接着哪个会话。
//
// 这张文件「写不进去」曾经安静地毁掉过跨轮记忆（2026-11-10）：它被写成 root:root 600，
// 而 server 是 uid 10001，`saveSessions` 的 catch 只 `console.error` 一句——于是映射永远停在
// 一个早就被清掉的会话 id 上，每轮 `/ask` 拿 `--session-id` 去撞「未知会话」，fail 后重试成
// 全新会话。表现是「她每句都像第一次见你」，日志里只有一行没人看的 EACCES。
//
// 所以这里做两件事：写不进去就**换一份能写的地方继续**（宁可换文件名，也不要丢记忆），
// 并把实际在用哪一份报给 `/health`。目录本身归 10001（只有文件被 chown 走），所以备用那份能落地。
const SESSIONS = path.join(DSH_HOME, 'bot-sessions.json');
const SESSIONS_FALLBACK = path.join(DSH_HOME, 'bot-sessions.local.json');
let sessionsPath = SESSIONS;
try {
  accessSync(SESSIONS, fsConstants.W_OK);
} catch {
  sessionsPath = SESSIONS_FALLBACK;
  console.error(
    `sessions 映射不可写（${SESSIONS}），改用 ${SESSIONS_FALLBACK}；` +
      '修法：chown 10001:10001 bot-sessions.json',
  );
}

// 图片：只收 `read_image` 认的四种；上限 8 MB——手机原图通常 2–4 MB，
// 再大就不是「看一眼」而是「搬文件」了，那种应该走文件那条路。
const INBOX = path.join(ROOT, 'inbox');
const MAX_IMAGE = 8 * 1024 * 1024;
const MAX_IMAGE_BODY = Math.ceil((MAX_IMAGE * 4) / 3) + 4096;
const IMAGE_MAGIC = {
  png: [0x89, 0x50, 0x4e, 0x47],
  jpg: [0xff, 0xd8, 0xff],
  jpeg: [0xff, 0xd8, 0xff],
  webp: [0x52, 0x49, 0x46, 0x46],
  gif: [0x47, 0x49, 0x46, 0x38],
};

// 文件（M3.19）：扩展名白名单 + 8 MB 上限。这里**不猜内容**——Office 是 zip、
// PDF 是对象结构，用文件头判断只会误杀；真正的把关在 app 侧 `file_text.extract()`。
const MAX_FILE = 8 * 1024 * 1024;
const MAX_FILE_BODY = Math.ceil((MAX_FILE * 4) / 3) + 4096;
const VOICE = path.join('/opt/brain-deps', 'voice.mjs');
const WAV2SILK = path.join('/opt/brain-deps', 'wav2silk.mjs');
const MAX_VOICE = 8 * 1024 * 1024;
const MAX_VOICE_BODY = Math.ceil((MAX_VOICE * 4) / 3) + 4096;
const VOICE_TIMEOUT_MS = Number(process.env.BRAIN_VOICE_TIMEOUT_MS || 60000);
const FILE_EXTS = new Set([
  'txt', 'md', 'csv', 'json', 'log', 'yaml', 'yml', 'sql', 'py',
  'docx', 'xlsx', 'pptx', 'pdf',
]);

const started = Date.now();
const chains = new Map(); // chat -> Promise，保证同一个人的消息不乱序

function cst(date = new Date()) {
  return date.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
}

async function loadSessions() {
  // 两份都读、备用那份优先：换过文件之后再修好属主，旧的死 id 不该把新的盖回去。
  const read = async (file) => {
    try {
      return JSON.parse(await readFile(file, 'utf8'));
    } catch {
      return {};
    }
  };
  const [primary, alt] = await Promise.all([read(SESSIONS), read(SESSIONS_FALLBACK)]);
  return { ...primary, ...alt };
}

async function saveSessions(map) {
  try {
    await mkdir(path.dirname(sessionsPath), { recursive: true });
    await writeFile(sessionsPath, JSON.stringify(map, null, 2) + '\n', 'utf8');
  } catch (err) {
    console.error("sessions 写不进去：", err.message);
    if (sessionsPath !== SESSIONS_FALLBACK) {
      // 换一份能写的继续：宁可映射换个文件名，也不要让每轮都从新会话开始。
      sessionsPath = SESSIONS_FALLBACK;
      console.error(`改用 ${SESSIONS_FALLBACK}；修法：chown 10001:10001 bot-sessions.json`);
      await saveSessions(map);
    }
  }
}

// 开场指令里最多贴多少字（第一轮才贴）。AGENTS.md 约 10 KB，加上 voice/state/facts/人物档案
// 通常 20 KB 上下；超了就只留标题并留一句「需要时自己 read」，绝不截半句。
const INLINE_MAX = 24000;

function readBrain(rel) {
  try {
    const body = readFileSync(path.join(ROOT, rel), 'utf8').trim();
    return body || null;
  } catch {
    return null;
  }
}

// 把「她每轮都要先读一遍」的那几份直接拼进任务：省掉 2–4 个工具轮（实测每轮 ≈ +1 秒）。
// 只在会话的第一轮贴（后续轮的内容已经在上文里），所以长对话不会每轮重复灌 20 KB。
function inlineBodies(peopleRel, opts = {}) {
  const parts = [];
  let used = 0;
  for (const rel of inlineList(peopleRel, opts)) {
    const body = readBrain(rel);
    if (!body) continue;
    if (used + body.length > INLINE_MAX) {
      parts.push(`===== brain/${rel} =====\n（太长，这一轮没贴，需要时自己 read）`);
      continue;
    }
    used += body.length;
    parts.push(`===== brain/${rel} =====\n${body}`);
  }
  return parts.join('\n\n');
}

// 一次 dsh 调用。返回 { reply, usage, sessionId, timing } 或抛错。
//
// timing 是延迟排查用的：三个时间点 + 模型轮数。
//   spawn   = 起进程到把任务写进 stdin 用了多久
//   first   = 到模型吐出第一段文字（用户真正"看到她在打字"的时刻）
//   total   = 到进程退出
// 为什么要这个：慢的时候分不清是"起进程慢"还是"模型慢"，这两种的修法完全不同。
//   from    = 群里这条消息是谁说的（QQ 号）。**不是**会话编号：
//             `chat` 是会话（一个群一段历史，上下文才接得上），`from` 是人的身份
//             （一个人一份档案）。混成一个会把群聊变成「一个人一段历史」，上下文就断了。
function runDsh(task, sessionId, chat, timeoutMs = TIMEOUT_MS, from = '') {
  const t0 = Date.now();
  return new Promise((resolve, reject) => {
    const args = ['--profile', PROFILE, '--json'];
    if (sessionId) args.push('--session-id', sessionId);
    args.push('-');

    const child = spawn('dsh', args, {
      cwd: ROOT,
      // BOT_CHAT：memory-persona 插件靠它知道自己现在在跟谁说话 —— 不传的话它就不注入，
      // 模型会退回到「people 目录里只有一份档案」然后写错人（2026-10-29 实测踩到）。
      //   BOT_FROM：群里 @ 她时「说话的是谁」。插件靠它把记忆/档案落到那个人身上，
      //   而不是落到群号上（群号档案就是「一个群一个人格」，会记错人）。
      env: { ...process.env, DSH_HOME, NO_COLOR: '1', BOT_CHAT: chat || '', BOT_FROM: from || '' },
      stdio: ['pipe', 'pipe', 'pipe'],
    });

    let out = '';
    let err = '';
    let reply = null;
    let session = null;
    let spawnMs = null;
    let bootMs = null;
    let firstTextMs = null;
    let rounds = 0;
    const usage = { inputTokens: 0, outputTokens: 0, cacheReadTokens: 0 };
    // 审计：她这一轮用了哪些工具、成没成。
    // 为什么要记：DSH 的会话文件只存 header（id/createdAt/cwd），事后查不到
    // 「这句话她到底看了哪个文件」。journal 里补一段是最省事的证据链。
    const toolCalls = [];
    const byCall = new Map();

    const timer = setTimeout(() => {
      child.kill('SIGKILL');
      reject(Object.assign(new Error('超时'), { code: 'timeout' }));
    }, timeoutMs);

    child.stdout.on('data', (buf) => {
      out += buf.toString('utf8');
      let idx;
      while ((idx = out.indexOf('\n')) >= 0) {
        const line = out.slice(0, idx).trim();
        out = out.slice(idx + 1);
        if (!line.startsWith('{')) continue;
        try {
          const ev = JSON.parse(line);
          if (ev.type === 'session' && ev.sessionId) {
            session = ev.sessionId;
            // 第一个 session 事件 = harness 起来了（还没开始调模型）。
            // 有了这个点才能把「起进程慢」和「模型慢」分开——两者的修法完全不同。
            if (bootMs === null) bootMs = Date.now() - t0;
          }
          if (ev.type === 'status' && ev.usage) {
            rounds += 1;
            usage.inputTokens += ev.usage.inputTokens || 0;
            usage.outputTokens += ev.usage.outputTokens || 0;
            usage.cacheReadTokens += ev.usage.cacheReadTokens || 0;
          }
          if (ev.type === 'text' && firstTextMs === null) firstTextMs = Date.now() - t0;
          if (ev.type === 'tool_call') {
            const item = { tool: String(ev.tool || '?'), args: briefArgs(ev.input), ok: null };
            toolCalls.push(item);
            if (ev.callId) byCall.set(ev.callId, item);
          }
          if (ev.type === 'tool_result' && ev.callId && byCall.has(ev.callId)) {
            byCall.get(ev.callId).ok = !ev.status || ev.status === 'completed';
          }
          if (ev.type === 'final' && typeof ev.text === 'string') reply = ev.text;
        } catch {
          /* 不是 JSON 就跳过：DSH 偶尔会往 stdout 混诊断行 */
        }
      }
    });
    child.stderr.on('data', (buf) => {
      err += buf.toString('utf8');
      if (err.length > 8000) err = err.slice(-8000);
    });
    child.on('error', (exc) => {
      clearTimeout(timer);
      reject(exc);
    });
    child.on('close', (code) => {
      clearTimeout(timer);
      const timing = {
        spawn: spawnMs,
        boot: bootMs,
        first: firstTextMs,
        total: Date.now() - t0,
        rounds,
      };
      if (reply !== null) {
        resolve({
          reply: reply.trim(),
          usage,
          sessionId: session || sessionId || null,
          code,
          timing,
          tools: toolCalls,
        });
      } else {
        reject(
          Object.assign(new Error(err.trim() || `dsh 退出码 ${code}，没有 final 事件`), {
            code: 'dsh',
            exit: code,
            stderr: err.trim(),
            timing,
          })
        );
      }
    });

    child.stdin.end(task.endsWith('\n') ? task : task + '\n');
    spawnMs = Date.now() - t0;
  });
}

// 一行的工具摘要。参数只留前 60 字——够认出「她查的是哪个文件」，
// 又不至于把整份文件内容抄进 journal。
function briefArgs(input) {
  try {
    const text = typeof input === 'string' ? input : JSON.stringify(input || {});
    return text.replace(/\s+/g, ' ').slice(0, 60);
  } catch {
    return '';
  }
}

// `bash(echo hi)→ok；read_file(/brain/x.py)→ok` 这种一行。
// ok 为 null 表示「调了但没等到结果」（超时/进程被杀），这本身就是要留痕的事。
function toolsLine(tools) {
  if (!tools || !tools.length) return '';
  const parts = tools.map((t) => {
    const mark = t.ok === null ? '?' : t.ok ? 'ok' : '失败';
    return `${t.tool}(${t.args || ''})→${mark}`;
  });
  const text = parts.join('；');
  return text.length > 300 ? `${text.slice(0, 300)}…` : text;
}

async function appendJournal(chat, said, reply, tools) {
  const now = new Date();
  const stamp = now.toISOString().slice(0, 7); // YYYY-MM
  const used = toolsLine(tools);
  const line =
    `- ${cst(now).slice(0, 16)} [${chat}] 用户：${said.replace(/\s+/g, ' ').slice(0, 120)}` +
    ` ｜ 妲霏雨：${reply.replace(/\s+/g, ' ').slice(0, 120)}` +
    (used ? ` ｜ 工具：${used}` : '') +
    '\n';
  const file = path.join(ROOT, 'memory', 'journal', `${stamp}.md`);
  try {
    await mkdir(path.dirname(file), { recursive: true });
    await appendFile(file, line, 'utf8');
  } catch (err) {
    console.error('journal 写不进去：', err.message);
  }
}

// 身份归一：`private:100000000` / `proactive:100000000` 都要落到同一份人物档案上，
// 而 people 下的文件名是裸 QQ 号（2026-10-29 实测：带前缀的路径从来没命中过）。
const personOf = (chat) => String(chat || '').split(':').pop();

// 运行时记忆该有哪些文件、哪些只算「期望」——清单本身在 persona-wiring.mjs（单表派生，
// 开场指令那句也从同一张表来，免得「清单说必须、prompt 却没提」）。
// 缺了**不算进程故障**（服务照跑），但必须喊出来：2026-10-30 有人为了「不入库」把
// memory/*.md 与 persona/appraisal.md 从库里删掉，磁盘上的文件跟着没了；插件读到空，于是
// 好感账本、人物档案、last_seen 全当「第一次见」，不报错也不告警。静默比崩溃难发现，
// 所以这里把「缺」变成一条可查的事实。
const missingOf = (rels) => rels.filter((rel) => !existsSync(path.join(ROOT, rel)));
const missingMemory = () => missingOf(required());
const missingExpected = () => missingOf(expected());

// 感觉账本 = dsh-memory-persona 插件的一半（注入那半在插件里）。
// 这里只做两件事：把模型留在正文末尾的 `[[aff ±N 理由]]` 剥掉，然后把这一笔记进去。
// 为什么不自己算：衰减、阻尼、日累计顶全在插件的 src/state.js 里，复制一份就会漂。
// 加载失败什么都不做 —— 账本坏了不许拦住聊天。
const LEDGER_URL = pathToFileURL(
  path.join(DSH_HOME, 'profiles', 'node_modules', 'dsh-memory-persona', 'src', 'ledger.js')
).href;
let ledger = null;
async function getLedger() {
  if (ledger) return ledger;
  try {
    ledger = await import(LEDGER_URL);
  } catch (err) {
    console.error('[feel] 账本加载失败，这一轮不结算：', err.message);
    ledger = undefined;
  }
  return ledger;
}

// 人格包的生效数值（pack.json）——只有 app 那边的主动开口要用。
// 为什么不让 app 直接读文件：app 容器看不到 /brain（compose 只挂了 ./config 与 ./workspaces），
// 给它多挂一个目录就是永久权限面。和 /memory 一样，只吐数值，不吐 prompt 文本。
// 与账本同一套加载法：读不到就 503，不许把聊天拖住。
const PACK_URL = pathToFileURL(
  path.join(DSH_HOME, 'profiles', 'node_modules', 'dsh-memory-persona', 'src', 'pack.js')
).href;
let packModule = null;
async function getPackModule() {
  if (packModule) return packModule;
  try {
    packModule = await import(PACK_URL);
  } catch (err) {
    console.error('[persona] 人格包读不了，/persona 停用：', err.message);
    packModule = undefined;
  }
  return packModule;
}

// 叫法映射（群聊 B 批 #7 的钥匙）：`memory/aliases.md` → { "<qq>": ["老张", "张哥"] }。
// app 读不到 `memory/`（compose 只挂 ./config、./workspaces），所以这一步必须在这里做；
// **解析与匹配都只在插件 src/aliases.js 里定义**（`readAliases` / `matchesAlias`），
// 这里不自己拆 Markdown、也不自己写正则——两边各写一份就是 ORDER 事故同款。
// 模块装不上就 503（app 侧按「没人叫她」处理）：假装「这个人没有叫法」会让人查错方向。
const ALIASES_URL = pathToFileURL(
  path.join(DSH_HOME, 'profiles', 'node_modules', 'dsh-memory-persona', 'src', 'aliases.js')
).href;
let aliasModule = null;
async function getAliasModule() {
  if (aliasModule !== null) return aliasModule;
  try {
    const mod = await import(ALIASES_URL);
    aliasModule = typeof mod.readAliases === 'function' ? mod : false;
    if (!aliasModule) console.error('[aliases] 插件没有导出 readAliases，叫法这条路先停用');
  } catch (err) {
    console.error('[aliases] 叫法模块读不了，群里只认 @、引用与大名：', err.message);
    aliasModule = false;
  }
  return aliasModule;
}

// 换窗标记：模型调 `rotate_session` 时由插件写（要点进 state.md，标记落到 memory/）。
// 为什么必须在这里消费：`bot-sessions.json` 只有本文件读写，插件删 key 会被同一轮的写回覆盖。
// 标记格式只在插件 src/rotate.js 里定义，这里不解析 JSON，只调它的函数。
// 加载失败当没有标记 —— 换不成窗比崩溃好。
const ROTATE_URL = pathToFileURL(
  path.join(DSH_HOME, 'profiles', 'node_modules', 'dsh-memory-persona', 'src', 'rotate.js')
).href;
let rotateModule = null; // null = 没试过，false = 试过失败，对象 = 可用
async function getRotateModule() {
  if (rotateModule !== null) return rotateModule || undefined;
  try {
    rotateModule = await import(ROTATE_URL);
  } catch (err) {
    console.error('[rotate] 换窗模块读不了，这一轮不换：', err.message);
    rotateModule = false;
  }
  return rotateModule || undefined;
}

// 只认单独占一行的 `[[aff +2 一句理由]]`；正文里夹着的不管，免得吃掉正常文字。
const AFF_MARK = /^[ \t]*\[\[\s*aff\s+([+-]?\d+(?:\.\d+)?)\s*([^\]]*)\]\][ \t]*$/gim;

function takeAffinity(raw) {
  const notes = [];
  const text = String(raw || '')
    .replace(AFF_MARK, (_all, delta, reason) => {
      const value = Number(delta);
      if (Number.isFinite(value) && value !== 0) {
        notes.push({ delta: value, reason: String(reason || '').trim() });
      }
      return '';
    })
    .replace(/\n{3,}/g, '\n\n')
    .trim();
  // 剥完只剩空白就退回原文，免得整轮回话被清空。
  return { text: text || String(raw || '').trim(), notes };
}

// 一轮一次。故意只认第一条：模型不该在一轮里刷好几笔。
async function settleFeel(chat, notes) {
  const api = await getLedger();
  if (!api) return;
  try {
    if (notes.length) {
      const { delta, reason } = notes[0];
      if (notes.length > 1) console.error(`[feel] ${chat} 一轮写了 ${notes.length} 笔，只结算第一笔`);
      api.noteAffinity({ chat, delta, reason });
    }
    api.touchPerson({ chat });
  } catch (err) {
    console.error('[feel] 结算失败：', err.message);
  }
}

// from：群里说话那个人的 QQ 号（私聊与主动开口都是空串）。
// 它只影响「读谁的档案」这一件事，会话仍然是 chat 那一条。
const FROM_RE = /^\d{5,12}$/;

async function ask(chat, text, from = '', unlocked = false, stickers = []) {
  const who = FROM_RE.test(String(from || '')) ? String(from) : personOf(chat);
  const isGroup = String(chat || '').startsWith('group:');
  // facts 分级（2026-10-31）：开场指令里已经没有 facts.md 了，但 persona/memory.md 第 8 行
  // 仍写着「memory/facts.md：稳定事实」。群里那读就是泄露，所以这一句要明说禁止。
  // 第二句是同一件事的另一个入口：facts.md 只是「已写下来的」那份，机器参数她一条 `nproc`/`free`
  // 就能重新量出来（2026-10-31 实测：群里问「这机器多少核」，她没读 facts.md，直接跑了 bash）。
  // 第三句是 state.md 分级（同一天）：项目做到哪、什么没做完，也是私事。
  // 不是硬边界（memory/ 对她可写、bash 也还在），兜底仍是 /brain 的 :ro 与 voice.md 的纪律。
  const factsNote = isGroup
    ? '群里的规矩：memory/facts.md 里是私事，不要读它，也不要把里面的东西说出去；' +
      '也不要用 bash 或读文件去现查机器、账号的参数（核数、内存、磁盘、IP、账号名）。' +
      'memory/state.md 里是项目进度与没做完的事，同样是私事：群里不要读它，也不要说项目做到哪一步。' +
      '有人问这些，就说你这边查不到。\n'
    : '';
  // 系统内容（state.md / facts.system.md）只在活跃态——口令解锁后——才列进开场指令。
  // 没解锁再补一句「不要谈」，否则她会用 bash/read 去翻 /docs 与 knowledge/（仍然绕得过，
  // 见 docs/plan-system-hidden.md 的诚实边界；这一条挡的是「顺口就说」，不是信息隔离）。
  const systemNote = unlocked
    ? ''
    : '系统与项目的细节（机器、部署、面板、任务、告警）这一轮没解锁：不要说，也不要去翻 /docs 或 knowledge。' +
      '有人问就说「这个要口令解锁我才说」。\n';
  // 她能发的图（表情卡片）由 app 带过来：清单在 config/stickers.json，brain 看不到 config。
  // 名字必须原样写，认不出就不发——比乱发一张更糟（发错图比不发更像 bug）。
  const stickerNote = Array.isArray(stickers) && stickers.length
    ? '你能发的图（想要就单独写一行 `[[图:名字]]`，一条回复最多一张；图是语气、不是内容，' +
      '正经回答别配图，名字必须从这份清单里原样抄，认不出就别写）：\n' +
      stickers.map((s) => `- ${s}`).join('\n') + '\n'
    : '';
  const peopleRel = `memory/people/${who}.md`;
  const openOpts = { group: isGroup, unlocked };

  // 会话先于任务取：是不是「第一轮」决定要不要把纪律与档案贴进这一轮（见 inlineBodies）。
  const sessions = await loadSessions();
  let sid = sessions[chat] || null;
  const buildTask = (fresh) =>
    `（现在是 ${cst()}，北京时间）\n` +
    promptLine(peopleRel, { ...openOpts, inlined: fresh }) + '\n' +
    (fresh ? inlineBodies(peopleRel, openOpts) + '\n' : '') +
    factsNote +
    systemNote +
    stickerNote +
    `下面是对方发来的一条消息，用你的话回它。只输出要发出去的那段话，不要说明你在读什么、也不要复述这条指令。\n\n` +
    text;

  let res;
  try {
    res = await runDsh(buildTask(!sid), sid, chat, TIMEOUT_MS, from);
  } catch (exc) {
    // 会话过期/不存在：DSH 会直接报错，丢掉旧编号重来一次（重来时按第一轮算，把档案贴齐）
    if (sid && /session|未知|unknown|not found/i.test(exc.stderr || exc.message || '')) {
      sid = null;
      res = await runDsh(buildTask(true), null, chat, TIMEOUT_MS, from);
    } else {
      throw exc;
    }
  }
  // 换窗：插件在工具里放了标记，就在**写回之前**这一步消费。
  // 消费掉就这一轮不写回 session id ⇒ 下一轮 ask 找不到 key，自然从新会话开始。
  // 过期标记（server 当时没接住，超过 10 分钟）当它不存在，照样写回。
  const rotator = await getRotateModule();
  const memoryDir = path.join(ROOT, 'memory');
  let rotated = false;
  if (rotator) {
    try {
      const mark = rotator.readMarker(memoryDir, chat);
      if (mark.present) {
        rotator.clearMarker(memoryDir, chat);
        rotated = !mark.stale;
        if (mark.stale) {
          console.error(`[rotate] ${chat} 标记过期，忽略：${JSON.stringify(mark.data)}`);
        }
      }
    } catch (err) {
      console.error('[rotate] 读标记失败，这一轮不换：', err.message);
    }
  }
  if (rotated) {
    delete sessions[chat];
    await saveSessions(sessions);
    console.error(`[rotate] ${chat} 换窗：要点已进 state.md，下一轮新会话`);
  } else if (res.sessionId && res.sessionId !== sessions[chat]) {
    sessions[chat] = res.sessionId;
    await saveSessions(sessions);
  }
  // 剥尾注必须在 app 的 bot_segments.build() 之前发生，否则 `[[aff …]]` 会被当普通文字发进 QQ。
  const { text: said, notes } = takeAffinity(res.reply);
  res.reply = said;
  await settleFeel(chat, notes);
  await appendJournal(chat, text, res.reply, res.tools);
  const t = res.timing || {};
  // 一行一处，方便 `docker compose logs brain | grep timing` 直接看分布。
  // imgs / tools 是用来**分档**的：G4 的判据是分档的（纯文字 P50≤3.5s、P95≤8s；
  // 带图≤8s；带联网检索不压时限），没有这两个字段就只能算一个混在一起的均值，
  // 而混起来的均值恰好会把「带检索 37 秒」和「纯文字 2 秒」平均成一个谁都不像的数。
  const toolNames = [...new Set((res.tools || []).map((x) => x.tool).filter(Boolean))];
  const imgs = (text.match(/\/brain\/inbox\/[^\s)）]+/g) || []).length;
  console.error(
    `[timing] ${chat} spawn=${t.spawn}ms boot=${t.boot}ms first=${t.first}ms total=${t.total}ms rounds=${t.rounds} chars=${text.length} imgs=${imgs} tools=${toolNames.join(',') || '-'}`
  );
  // 同时落一行 JSONL（A1）：容器日志活不过一次 `up -d`，而 G4 判据要攒一周的分布。
  // 运行时数据，不入库（.gitignore），靠记忆快照恢复到新机器。
  recordTiming({
    ts: Date.now(),
    chat,
    kind: chat.startsWith('group:') ? 'group' : chat.startsWith('proactive:') ? 'proactive' : 'private',
    spawn: t.spawn || 0,
    boot: t.boot || 0,
    first: t.first || 0,
    total: t.total || 0,
    rounds: t.rounds || 0,
    chars: text.length,
    imgs,
    tools: toolNames,
    in: res.usage?.inputTokens || 0,
    out: res.usage?.outputTokens || 0,
    cache: res.usage?.cacheReadTokens || 0,
  });
  return res;
}

// 延迟记录的落盘口。超过 2 MB 就滚一份（一天的量约 60 KB，滚一次是「很久没看」的信号）。
const TIMING_FILE = path.join(ROOT, 'memory', 'timing.jsonl');
function recordTiming(row) {
  try {
    if (existsSync(TIMING_FILE) && statSync(TIMING_FILE).size > 2 * 1024 * 1024) {
      renameSync(TIMING_FILE, TIMING_FILE + '.1');
    }
    appendFileSync(TIMING_FILE, JSON.stringify(row) + '\n');
  } catch (err) {
    // 记不下来只影响观察，不该让这一轮回复失败。
    console.error('[timing] 落盘失败（这一轮照常回）：', err.message);
  }
}

// 今天（CST）到最近 N 天的汇总。分区只按「谁在说话」分：私聊 / 群聊 / 主动开口。
// 费用不在这里算——大脑直连厂商，网关账本里没有这一路；硬编码单价在这里等于
// 把模型名和价格搬进代码（规格只允许它们待在 config/）。
function timingStats(days) {
  const since = cstDayStart(Date.now()) - (days - 1) * 86400000;
  const by = {};
  let rows = 0;
  try {
    for (const line of readFileSync(TIMING_FILE, 'utf8').split('\n')) {
      if (!line.trim()) continue;
      let row;
      try {
        row = JSON.parse(line);
      } catch {
        continue; // 半行（写的时候被杀）跳过就行
      }
      if (!row || !(row.ts >= since)) continue;
      rows += 1;
      const k = row.kind || 'private';
      const b = (by[k] = by[k] || { n: 0, in: 0, out: 0, cache: 0, totals: [] });
      b.n += 1;
      b.in += row.in || 0;
      b.out += row.out || 0;
      b.cache += row.cache || 0;
      if (row.total) b.totals.push(row.total);
    }
  } catch {
    return { ok: false, detail: '还没有延迟记录（timing.jsonl 不存在）', n: 0, by_kind: {} };
  }
  const out = {};
  for (const [k, b] of Object.entries(by)) {
    out[k] = { n: b.n, in: b.in, out: b.out, cache: b.cache, p50_ms: pctOf(b.totals, 50), p95_ms: pctOf(b.totals, 95) };
  }
  return { ok: true, days, n: rows, by_kind: out };
}

function cstDayStart(ts) {
  return ts - ((ts + 8 * 3600000) % 86400000);
}

function pctOf(values, p) {
  if (!values.length) return null;
  const s = [...values].sort((a, b) => a - b);
  const idx = Math.min(s.length - 1, Math.max(0, Math.round((p / 100) * s.length + 0.5) - 1));
  return s[idx];
}

// 每天一次的记忆整理：读流水，把值得留下的追加进 facts/people，更新 state。
// 不给会话编号（这是整理，不是聊天），也不追 journal（否则整理本身又变成流水）。
const DIGEST_TASK =
  `（现在是 ${cst()}，北京时间）\n` +
  `这是一次记忆整理，不回答任何人，也不用输出给人看的话。\n` +
  `1. 读 memory/journal/ 里所有 .md（一行一条流水，可能很长）。\n` +
  `2. 读 memory/state.md、memory/facts.md、memory/people/ 下每一份。\n` +
  `3. 把流水里**以后还用得上**的东西补进去：偏好、承诺、决定、边界、发生过的事。\n` +
  `   流水里那些一次性的闲聊（问天气、猜菜名、寒暄）直接丢掉，别搬进记忆。\n` +
  `4. state.md 的「现在到哪了」按最新事实就地改写；「没做完的」跟着更新。\n` +
  `5. 只追加或就地改写，**不许删别人的记录**；确实过时的写一行「（已过时：…）」。\n` +
  `6. 同一个事实**只落一处**，别三份都写一遍：\n` +
  `   · 关于某个人的（他的习惯、称呼、边界、上次聊到）→ 只进 memory/people/<qq>.md\n` +
  `   · 不随人变的（机器、能力、项目、约定、术语）→ 只进 memory/facts.md\n` +
  `   · 当前状态与没做完的 → 只进 memory/state.md\n` +
  `   写之前先 grep 一遍现有条目：已经写过的不重写；发现别处也写过同一件事，就在别处补一行「（已过时：已并到 X）」。\n` +
  `7. 口令、token、密码、模型名，一个字都不许写进记忆文件。\n` +
  `8. 每条事实后面带上日期（YYYY-MM-DD），写在行首。\n` +
  `9. 每条新写的记忆，行尾再补一个重要性，写成注释 \`<!-- imp=N -->\`，N 是 1–10 的整数。\n` +
  `   判据是「弄错或忘掉会怎样」，不是「读起来是否重要」：\n` +
  `   · 9–10：不能弄错，弄错就出事（他能做什么、碰不得的边界、身份、承诺、谁的话不能转给谁）\n` +
  `   · 7–8：稳定，以后一定还会用到（机器参数、协作约定、他长期的习惯与偏好）\n` +
  `   · 4–6：有用但会变（最近在做的事、项目当前状态、上次聊到哪）\n` +
  `   · 1–3：留着好看的细节（喜欢什么颜色、某次玩笑）\n` +
  `   没把握就给 4。**别把所有行都写 8**——全一样就等于没有重要性，注入排序会失效。\n` +
  `   另外：老行如果还没有 \`<!-- imp=… -->\` 而你现在看得懂它有多重要，可以顺手在行尾补一个，\n` +
  `   但**一次最多补 10 行**，挑最有用的补。宁可少补，不要为了让文件看起来齐整而批量刷分。\n` +
  `做完在最后一行写「DIGEST ok」，前面用一两句话说明你改了什么、哪些流水被你判定为一次性的。`;

async function digest() {
  const t0 = Date.now();
  let ok = false;
  try {
    const res = await runDsh(DIGEST_TASK, null, '', DIGEST_TIMEOUT_MS);
    ok = Boolean(res?.reply && /DIGEST\s*ok/i.test(String(res.reply)));
    // 整理成功（写了 DIGEST ok）之后轮换：记忆已经落盘，这时丢上下文不会丢信息。
    // 只清映射，**不删会话文件**——旧会话留着当审计（`sessions/--brain--/session-*/`）。
    // 探针/diagnostic 的 key 留着，免得调试时每次都被换掉。
    if (ok) {
      const sessions = await loadSessions();
      const kept = {};
      for (const [key, sid] of Object.entries(sessions)) {
        if (/^(probe|mcp-probe|key-probe|final-check)/.test(key)) kept[key] = sid;
      }
      const dropped = Object.keys(sessions).length - Object.keys(kept).length;
      await saveSessions(kept);
      if (dropped > 0) console.error(`[rotate] digest 之后轮换 ${dropped} 个会话（记忆已落盘）`);
    }
    return res;
  } finally {
    // 成功失败都记：一次失败之后「上一次成功是几个小时前」才是真正要看的数。
    recordDigest({ ok, ms: Date.now() - t0 });
  }
}

// 上一次整理的记录（`{ok, ms, at}`）。文件坏了/没写过都当成「还不知道」，不抛。
function digestStatus() {
  try {
    const raw = JSON.parse(readFileSync(DIGEST_STATUS, 'utf8'));
    const at = Number(raw.at || 0);
    return {
      known: at > 0,
      ok: Boolean(raw.ok),
      ms: Number(raw.ms || 0),
      at: at > 0 ? new Date(at).toISOString() : '',
      age_s: at > 0 ? Math.round((Date.now() - at) / 1000) : null,
      stale: at > 0 ? Date.now() - at > DIGEST_STALE_MS : false,
    };
  } catch {
    return { known: false, ok: false, ms: 0, at: '', age_s: null, stale: false };
  }
}

function recordDigest({ ok, ms }) {
  try {
    const tmp = `${DIGEST_STATUS}.tmp`;
    writeFileSync(tmp, JSON.stringify({ ok: Boolean(ok), ms: Number(ms) || 0, at: Date.now() }) + '\n');
    renameSync(tmp, DIGEST_STATUS);
  } catch (exc) {
    console.error('[digest] 上次整理的结果没记下来：', exc.message);
  }
}

function readBody(req, limit = MAX_BODY) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on('data', (buf) => {
      size += buf.length;
      if (size > limit) {
        reject(new Error('body 太大'));
        req.destroy();
        return;
      }
      chunks.push(buf);
    });
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

function imageExt(name) {
  const ext = String(name || '')
    .toLowerCase()
    .replace(/^.*\./, '');
  return IMAGE_MAGIC[ext] ? ext : '';
}

// 按文件头认真实格式。QQ 的动图/表情包经常「名字 .gif、内容 webp」，按名字校验会把图拒掉
// （真机 2026-10-29 报过一次「文件头不像图片」）。webp 要看到 RIFF....WEBP 才算。
function sniffImage(data) {
  const head = data.subarray(0, 12);
  for (const [ext, magic] of Object.entries(IMAGE_MAGIC)) {
    if (ext === 'webp') continue;
    if (magic.every((byte, i) => head[i] === byte)) return ext === 'jpeg' ? 'jpg' : ext;
  }
  if (head.subarray(0, 4).toString('latin1') === 'RIFF'
    && head.subarray(8, 12).toString('latin1') === 'WEBP') return 'webp';
  return '';
}

async function saveImage(payload) {
  const data = Buffer.from(String(payload.data || ''), 'base64');
  if (!data.length) throw new Error('图片是空的');
  if (data.length > MAX_IMAGE) throw new Error(`图片太大（${data.length} 字节，上限 ${MAX_IMAGE}）`);
  const ext = sniffImage(data);
  if (!ext) {
    const head = [...data.subarray(0, 12)].map((b) => b.toString(16).padStart(2, '0')).join(' ');
    throw new Error(`认不出这是什么图，文件头：${head || '（空）'}`);
  }
  await mkdir(INBOX, { recursive: true });
  const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14);
  const name = `${stamp}-${randomBytes(4).toString('hex')}.${ext}`;
  const target = path.join(INBOX, name);
  await writeFile(target, data);
  // B1：大图先缩小再交给模型。原图照留（她自己 `read_file` 要原始像素还得有），
  // 但喂给模型的那条路径换成缩好的——一张 8 MB 的截图在模型眼里就是几千个 token。
  const small = await shrinkImage(target, ext, data.length);
  return { path: small.path, bytes: small.bytes, shrunk: small.shrunk, original: target };
}

// 图片缩到最长边 1024、JPEG q4（≈ q80）。为什么用 ffmpeg 而不是引一个图像库：
// brain 镜像里本来就有 ffmpeg（动图抽帧要用），app 镜像里没有 PIL，为这十行加依赖不值。
// 动图（gif）跳过：缩完只剩一帧，等于把动图变成静图。
const IMAGE_MAX_SIDE = 1024;
const SHRINK_MIN_BYTES = 400 * 1024;
async function shrinkImage(file, ext, bytes) {
  if (ext === 'gif' || bytes < SHRINK_MIN_BYTES) return { path: file, bytes, shrunk: false };
  const out = file.replace(/\.[^.]+$/, '') + '-small.jpg';
  try {
    await execFileP('ffmpeg', [
      '-y', '-loglevel', 'error', '-i', file,
      '-vf', `scale='min(${IMAGE_MAX_SIDE},iw)':-2`, '-q:v', '4', out,
    ], { timeout: 15000 });
    const small = statSync(out).size;
    if (small > 0 && small < bytes) return { path: out, bytes: small, shrunk: true };
    return { path: file, bytes, shrunk: false };
  } catch (err) {
    console.error('[image] 缩图没成功，照原图用：', err.message);
    return { path: file, bytes, shrunk: false };
  }
}

async function saveFile(payload) {
  const ext = String(payload.name || payload.ext || '')
    .toLowerCase()
    .replace(/^.*\./, '');
  if (!FILE_EXTS.has(ext)) {
    throw new Error(`不收 .${ext} 这种文件（收 ${[...FILE_EXTS].join('/')}）`);
  }
  const data = Buffer.from(String(payload.data || ''), 'base64');
  if (!data.length) throw new Error('文件是空的');
  if (data.length > MAX_FILE) throw new Error(`文件太大（${data.length} 字节，上限 ${MAX_FILE}）`);
  await mkdir(INBOX, { recursive: true });
  const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14);
  // 原件留一份，抽出来的正文另存一份 `<原名>.txt`：名字里带出「这是谁抽的」。
  const base = String(payload.name || '').replace(/[^\w.\-\u4e00-\u9fa5]/g, '_').slice(-60);
  const name = base && base.toLowerCase().endsWith(`.${ext}`)
    ? `${stamp}-${randomBytes(3).toString('hex')}-${base}`
    : `${stamp}-${randomBytes(4).toString('hex')}.${ext}`;
  const target = path.join(INBOX, name);
  await writeFile(target, data);
  return { path: target, bytes: data.length };
}

// 语音的几种活都交给 /opt/brain-deps/ 下的小脚本（那边的裸导入才解析得到
// silk-wasm / msedge-tts / mpg123-decoder）。它们一行 JSON 打到 stdout。
function runScript(script, args) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [script, ...args], { stdio: ['ignore', 'pipe', 'pipe'] });
    let out = '';
    let err = '';
    const timer = setTimeout(() => {
      child.kill('SIGKILL');
      reject(new Error(`语音处理超时（${VOICE_TIMEOUT_MS}ms）`));
    }, VOICE_TIMEOUT_MS);
    child.stdout.on('data', (b) => { out += b.toString('utf8'); });
    child.stderr.on('data', (b) => { err += b.toString('utf8'); });
    child.on('error', (exc) => { clearTimeout(timer); reject(exc); });
    child.on('close', (code) => {
      clearTimeout(timer);
      if (code !== 0) return reject(new Error((err || out).trim().slice(0, 300) || `${path.basename(script)} 退出码 ${code}`));
      try {
        resolve(JSON.parse(out.trim().split('\n').pop()));
      } catch {
        reject(new Error(`${path.basename(script)} 输出不是 JSON：${out.slice(0, 200)}`));
      }
    });
  });
}

function runVoice(args) {
  return runScript(VOICE, args);
}

function stampName(ext) {
  const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14);
  return `${stamp}-${randomBytes(4).toString('hex')}.${ext}`;
}

const server = createServer(async (req, res) => {
  const send = (code, obj) => {
    const body = JSON.stringify(obj);
    res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' });
    res.end(body);
  };

  if (req.method === 'GET' && req.url === '/health') {
    return send(200, {
      ok: true,
      profile: PROFILE,
      uptime_s: Math.round((Date.now() - started) / 1000),
      dsh_home: DSH_HOME,
      digest: digestStatus(),
      // 会话映射实际写在哪一份：`fallback: true` 说明主文件写不进去（跨轮记忆会断，要修属主）。
      sessions: { path: sessionsPath, fallback: sessionsPath !== SESSIONS },
    });
  }
  // GET /memory —— 运行时记忆文件在不在（给 app 的 /health 与探针用）。
  // 只报「有哪些/缺哪些」，不吐内容：记忆里有用户的原话。
  if (req.method === 'GET' && req.url === '/memory') {
    const missing = missingMemory();
    const expectedMissing = missingExpected();
    let people = [];
    try {
      people = readdirSync(path.join(ROOT, 'memory', 'people')).filter((f) => f.endsWith('.md'));
    } catch {
      // people/ 还没建就是「一份档案都没有」，不是错误
    }
    return send(200, { ok: missing.length === 0, missing, expected_missing: expectedMissing, people });
  }
  // GET /timing —— 今天（北京时间）按来源汇总的延迟与 token（给面板的「今天花了多少」）。
  // 数据源是 `memory/timing.jsonl`：容器日志活不过一次重启，攒不出判据。
  if (req.method === 'GET' && req.url.startsWith('/timing')) {
    const days = Number(new URL(req.url, 'http://x').searchParams.get('days') || 1) || 1;
    return send(200, timingStats(days));
  }
  // GET /persona —— 人格包的生效数值里，app 用得到的那几项。
  // 主动开口的「一天几条、哪几个小时不说」写在 persona/pack.json（换人格就换频率与作息），
  // 执行仍留在 app：它才看得见 NapCat 闸、去重与每天的计数。
  if (req.method === 'GET' && req.url === '/persona') {
    const mod = await getPackModule();
    if (!mod) return send(503, { ok: false, error: 'persona-pack-unavailable' });
    // resolvePack 要的是「记忆根」（<x>/memory），persona 目录由它自己推成 <x>/persona。
    const resolved = mod.resolvePack({ root: path.join(ROOT, 'memory') });
    return send(200, {
      ok: true,
      present: resolved.present,
      error: resolved.error || '',
      proactive: resolved.numbers.proactive,
      traits: resolved.numbers.traits,
      levels: resolved.numbers.levels,
      // 群聊 B 批 #6：群里被 @ 之后「还醒着」多久，写在人格包 group.awakeSeconds。
      // 出厂值由插件的 DEFAULT_PACK 给（600 秒）；这里只把它带出来，读法与 proactive 同源，
      // 免得 app 为了一个整数自己去解析 pack.json——那会是第二份格式。
      group: resolved.numbers.group,
    });
  }
  // GET /aliases —— 叫法映射，给 app 的群聊投递过滤用（B 批 #7）。
  // 只吐「谁被叫什么」，不吐别的东西：这份数据里可能有真名与昵称，但它本来就是为了判断
  // 「这句是不是在叫她」才存在的；吐空（模块没导出）时过滤退化成「只认 @ 与大名」。
  if (req.method === 'GET' && req.url === '/aliases') {
    const mod = await getAliasModule();
    // 模块没装上就说 503，别假装「这个人没有叫法」——两者在 app 侧看起来一样，
    // 但一个该修插件、一个该等她自己学。日志已经在 getAliasModule 里打过一行。
    if (!mod) return send(503, { ok: false, detail: '叫法模块还没装上（插件没导出 readAliases）' });
    try {
      // 入参是**记忆根** `/brain/memory`，不是 `/brain`：传错插件会静默回 {}。
      const aliases = mod.readAliases(path.join(ROOT, 'memory')) || {};
      return send(200, { ok: true, present: true, aliases });
    } catch (err) {
      console.error('[aliases] 读叫法出错，这一轮按空处理：', err.message);
      return send(503, { ok: false, detail: err.message });
    }
  }
  // POST /alias-match —— 「这句里有没有人在叫她」。判定规则在插件里（`matchesAlias`），
  // app 一个请求问一次：匹配逻辑跨语言各写一份，两份必然漂。
  if (req.method === 'POST' && req.url === '/alias-match') {
    const mod = await getAliasModule();
    if (!mod || typeof mod.matchesAlias !== 'function') {
      return send(503, { ok: false, detail: '叫法模块还没装上（插件没导出 matchesAlias）' });
    }
    const payload = JSON.parse((await readBody(req)) || '{}');
    // 插件的契约是 `matchesAlias(text, ['老张', '张哥'])`——一个**扁平列表**。
    // 这里只是把 app 手里的映射摊平（它只有 {qq: [叫法]}），判定仍然只在插件里。
    const raw = payload.aliases || {};
    const names = Array.isArray(raw)
      ? raw
      : [...new Set(Object.values(raw).flat().filter((x) => typeof x === 'string' && x.trim()))];
    try {
      const hits = mod.matchesAlias(String(payload.text || ''), names) || [];
      return send(200, { ok: true, hits });
    } catch (err) {
      console.error('[aliases] 匹配出错，这一轮按没叫处理：', err.message);
      return send(503, { ok: false, detail: err.message });
    }
  }
  // 承诺账本（`docs/bot-backlog.md` 第 14 条）：她答应过的事，到点才许提。
  // 三条规矩落在这里：同一件事只记一条、一天最多 3 条、ttl 过了自己作废。
  // 不做的：不判断「用户这句算不算回答」（语义判断必错），也不在这里发消息（插件没有时钟）。
  if (req.method === 'GET' && req.url.startsWith('/promises')) {
    const now = Date.now();
    const { rows, bad, file } = loadPromises(ROOT);
    const want = new URL(req.url, 'http://x').searchParams;
    // `?all=1` 给观察窗用：pending/due 都看不见 asked 与 done，而「追问只问一次」要靠这两笔账判断。
    const list = want.get('all')
      ? rows
      : want.get('due')
        ? duePromises(rows, now)
        : pendingPromises(rows, now);
    return send(200, { ok: true, all: rows.length, bad, ledger: path.relative(ROOT, file), list });
  }
  if (req.method === 'POST' && (req.url === '/promise-add' || req.url === '/promise-done')) {
    let body;
    try {
      body = JSON.parse(await readBody(req));
    } catch (err) {
      return send(400, { ok: false, detail: `请求体不是 JSON：${err.message}` });
    }
    if (req.url === '/promise-done') {
      const done = markPromiseDone(ROOT, body.id);
      if (!done.ok) return send(404, { ok: false, detail: `账本里没有 ${body.id}` });
      return send(200, { ok: true, row: done.row });
    }
    try {
      const added = addPromise(ROOT, {
        chat: body.chat,
        kind: body.kind,
        matter: body.matter,
        dueAt: body.due_at || body.dueAt,
        ttlH: body.ttl_h ?? body.ttlH,
      });
      // 201 是「记下了」；200 是「这条已经在了」（去重命中，不是错误）
      return send(added.dup ? 200 : 201, {
        ok: true,
        dup: added.dup,
        row: added.row,
        ledger: path.relative(ROOT, added.file),
      });
    } catch (err) {
      return send(400, { ok: false, detail: err.message });
    }
  }
  // GET /file?path=/brain/inbox/x.png —— 把 inbox 里的图交给 NapCat 去发。
  // 为什么不让 app 读文件：图在 brain 的挂载里，app 容器看不到；与其给 app 多挂一个
  // 目录（永久权限面），不如让 NapCat 直接按 URL 取（OneBot 的 image 段支持 http 地址）。
  if (req.method === 'GET' && req.url.startsWith('/file')) {
    const want = new URL(req.url, 'http://x').searchParams.get('path') || '';
    let abs;
    try {
      abs = await realpath(want);
    } catch {
      return send(404, { ok: false, detail: '文件不存在' });
    }
    const root = await realpath(INBOX).catch(() => INBOX);
    if (!abs.startsWith(root + path.sep)) {
      // 只开放 inbox，别让一句 [[图片:/brain/memory/state.md]] 把记忆读成图片发出去。
      return send(403, { ok: false, detail: '只发 inbox 里的文件' });
    }
    const ext = path.extname(abs).slice(1).toLowerCase();
    const type = { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg',
      webp: 'image/webp', gif: 'image/gif' }[ext] || 'application/octet-stream';
    try {
      const bytes = await readFile(abs);
      res.writeHead(200, { 'content-type': type, 'content-length': bytes.length });
      return res.end(bytes);
    } catch (exc) {
      return send(500, { ok: false, detail: String(exc.message || exc).slice(0, 200) });
    }
  }
  if (req.method === 'POST' && req.url === '/digest') {
    const t0 = Date.now();
    try {
      const out = await digest();
      return send(200, { ok: true, ms: Date.now() - t0, usage: out.usage, said: out.reply });
    } catch (exc) {
      console.error('digest 失败：', exc.code || '', exc.message);
      return send(502, {
        ok: false,
        detail: String(exc.message || exc).slice(0, 300),
        ms: Date.now() - t0,
      });
    }
  }
  if (req.method === 'POST' && req.url === '/image') {
    let payload;
    try {
      payload = JSON.parse((await readBody(req, MAX_IMAGE_BODY)) || '{}');
    } catch (exc) {
      return send(400, { ok: false, detail: `body 不是 JSON：${exc.message}` });
    }
    try {
      const saved = await saveImage(payload);
      return send(200, { ok: true, path: saved.path, bytes: saved.bytes, shrunk: saved.shrunk, original: saved.original });
    } catch (exc) {
      return send(400, { ok: false, detail: String(exc.message || exc).slice(0, 200) });
    }
  }
  if (req.method === 'POST' && req.url === '/file') {
    // 收文件（M3.19）：app 把 QQ 里取下来的原件与抽出来的正文都走这里落盘。
    let payload;
    try {
      payload = JSON.parse((await readBody(req, MAX_FILE_BODY)) || '{}');
    } catch (exc) {
      return send(400, { ok: false, detail: `body 不是 JSON：${exc.message}` });
    }
    try {
      const saved = await saveFile(payload);
      return send(200, { ok: true, path: saved.path, bytes: saved.bytes });
    } catch (exc) {
      return send(400, { ok: false, detail: String(exc.message || exc).slice(0, 200) });
    }
  }
  if (req.method === 'POST' && req.url === '/voice') {
    // 收语音（M3.20）：app 把 QQ 里的 silk 送来，这里解成 16k wav 再回给它去做 STT。
    // 为什么解码在 brain：silk-wasm 是 node 的库，app 镜像里没有 node。
    let payload;
    try {
      payload = JSON.parse((await readBody(req, MAX_VOICE_BODY)) || '{}');
    } catch (exc) {
      return send(400, { ok: false, detail: `body 不是 JSON：${exc.message}` });
    }
    const data = Buffer.from(String(payload.data || ''), 'base64');
    if (!data.length) return send(400, { ok: false, detail: '语音是空的' });
    if (data.length > MAX_VOICE) return send(400, { ok: false, detail: `语音太大（${data.length} 字节）` });
    try {
      await mkdir(INBOX, { recursive: true });
      const silkName = stampName('silk');
      const silkPath = path.join(INBOX, silkName);
      await writeFile(silkPath, data);
      const wavPath = silkPath.replace(/\.silk$/, '.wav');
      const info = await runVoice(['decode', silkPath, wavPath]);
      const wav = await readFile(wavPath);
      return send(200, { ok: true, silk: silkPath, path: wavPath, bytes: wav.length, durMs: info.durMs, wav: wav.toString('base64') });
    } catch (exc) {
      return send(400, { ok: false, detail: String(exc.message || exc).slice(0, 200) });
    }
  }
  if (req.method === 'POST' && req.url === '/speak') {
    // 发语音（M3.20）：一行字 → silk（app 拿 base64 直接当 record 段发出去）。
    let payload;
    try {
      payload = JSON.parse((await readBody(req)) || '{}');
    } catch (exc) {
      return send(400, { ok: false, detail: `body 不是 JSON：${exc.message}` });
    }
    const text = String(payload.text || '').trim();
    if (!text) return send(400, { ok: false, detail: 'text 必填' });
    if (text.length > 200) return send(400, { ok: false, detail: '一次最多 200 字，长的就打字吧' });
    try {
      await mkdir(INBOX, { recursive: true });
      const silkPath = path.join(INBOX, stampName('silk'));
      const info = await runVoice(['speak', text, silkPath, String(payload.voice || '')].filter(Boolean));
      const silk = await readFile(silkPath);
      return send(200, { ok: true, path: silkPath, bytes: silk.length, durMs: info.durMs, silk: silk.toString('base64') });
    } catch (exc) {
      return send(400, { ok: false, detail: String(exc.message || exc).slice(0, 200) });
    }
  }
  if (req.method === 'POST' && req.url === '/encode') {
    // TTS 已经在 app 那边做完了（python 的 edge-tts 只要 1.7 秒，node 那个包要 35 秒），
    // 这里只把 mp3 压成 silk。两端各干自己顺手的一半。
    let payload;
    try {
      payload = JSON.parse((await readBody(req, MAX_VOICE_BODY)) || '{}');
    } catch (exc) {
      return send(400, { ok: false, detail: `body 不是 JSON：${exc.message}` });
    }
    const mp3 = Buffer.from(String(payload.mp3 || ''), 'base64');
    if (!mp3.length) return send(400, { ok: false, detail: 'mp3 是空的' });
    if (mp3.length > MAX_VOICE) return send(400, { ok: false, detail: `mp3 太大（${mp3.length} 字节）` });
    try {
      await mkdir(INBOX, { recursive: true });
      const mp3Path = path.join(INBOX, stampName('mp3'));
      await writeFile(mp3Path, mp3);
      const silkPath = mp3Path.replace(/\.mp3$/, '.silk');
      const info = await runVoice(['encode', mp3Path, silkPath]);
      const silk = await readFile(silkPath);
      return send(200, { ok: true, path: silkPath, bytes: silk.length, durMs: info.durMs, silk: silk.toString('base64') });
    } catch (exc) {
      return send(400, { ok: false, detail: String(exc.message || exc).slice(0, 200) });
    }
  }
  if (req.method === 'POST' && req.url === '/encode-wav') {
    // 千夏的音色由宿主上的 GPT-SoVITS 合成，出来就是 wav（32 kHz），这里只压成 silk。
    // 和 /encode 分开：mp3 要解码器、wav 只要读 PCM，两条路互不牵连。
    let payload;
    try {
      payload = JSON.parse((await readBody(req, MAX_VOICE_BODY)) || '{}');
    } catch (exc) {
      return send(400, { ok: false, detail: `body 不是 JSON：${exc.message}` });
    }
    const wav = Buffer.from(String(payload.wav || ''), 'base64');
    if (!wav.length) return send(400, { ok: false, detail: 'wav 是空的' });
    if (wav.length > MAX_VOICE) return send(400, { ok: false, detail: `wav 太大（${wav.length} 字节）` });
    if (wav.toString('ascii', 0, 4) !== 'RIFF') return send(400, { ok: false, detail: '不是 wav（缺 RIFF 头）' });
    try {
      await mkdir(INBOX, { recursive: true });
      const wavPath = path.join(INBOX, stampName('wav'));
      await writeFile(wavPath, wav);
      const silkPath = wavPath.replace(/\.wav$/, '.silk');
      const info = await runScript(WAV2SILK, [wavPath, silkPath]);
      const silk = await readFile(silkPath);
      return send(200, { ok: true, path: silkPath, bytes: silk.length, durMs: Math.round((info.sec || 0) * 1000), silk: silk.toString('base64') });
    } catch (exc) {
      return send(400, { ok: false, detail: String(exc.message || exc).slice(0, 200) });
    }
  }
  if (req.method !== 'POST' || req.url !== '/ask') return send(404, { ok: false, detail: '只有 /ask、/digest、/image、/file、/voice、/speak、/encode、/encode-wav、/promises、/promise-add、/promise-done，以及 /health、/memory、/persona、/aliases' });


  let payload;
  try {
    payload = JSON.parse((await readBody(req)) || '{}');
  } catch (exc) {
    return send(400, { ok: false, detail: `body 不是 JSON：${exc.message}` });
  }
  const chat = String(payload.chat || '').trim();
  const text = String(payload.text || '').trim();
  // 只认 5–12 位数字：app 那边会塞空串或占位符，别把它当成一个人。
  const rawFrom = String(payload.from || '').trim();
  const from = FROM_RE.test(rawFrom) ? rawFrom : '';
  if (from !== rawFrom) console.error(`[ask] ${chat} 的 from 不是 QQ 号，忽略：${JSON.stringify(rawFrom.slice(0, 20))}`);
  // 活跃态：app 那边把「这个会话有没有被口令解锁」传下来（Redis 里的 gate，10 分钟过期）。
  // 只认真正的布尔与 "1"/"true"，别让字符串 "false" 把它打开。
  const unlocked = payload.unlocked === true || payload.unlocked === 1 || payload.unlocked === 'true';
  // 表情卡片索引（app 从 config/stickers.json 读出来带过来）：只收字符串、最多 40 条，
  // 免得一条超长 body 把开场指令顶爆。
  const stickers = Array.isArray(payload.stickers)
    ? payload.stickers.map((s) => String(s || '').trim()).filter(Boolean).slice(0, 40)
    : [];
  if (!chat) return send(400, { ok: false, detail: 'chat 必填' });
  if (!text) return send(400, { ok: false, detail: 'text 必填' });
  if (text.length > MAX_TEXT) return send(400, { ok: false, detail: '太长' });

  const prev = chains.get(chat) || Promise.resolve();
  const job = prev.then(async () => {
    const t0 = Date.now();
    try {
      const out = await ask(chat, text, from, unlocked, stickers);
      return {
        ok: true,
        reply: out.reply,
        ms: Date.now() - t0,
        usage: out.usage,
        timing: out.timing,
        tools: out.tools,
      };
    } catch (exc) {
      console.error('ask 失败：', exc.code || '', exc.message);
      return {
        ok: false,
        detail: String(exc.message || exc).slice(0, 300),
        ms: Date.now() - t0,
      };
    }
  });
  chains.set(
    chat,
    job.catch(() => {})
  );
  const result = await job;
  return send(result.ok ? 200 : 502, result);
});

server.listen(PORT, '0.0.0.0', () => {
  console.log(`妲霏雨 brain listening :${PORT} profile=${PROFILE} dir=${ROOT}`);
  // 起来的时候先看一眼运行时记忆还在不在。
  // 为什么要有这一句：2026-10-30 有人把 memory/*.md 与 persona/appraisal.md 从库里删掉
  // （本意只是「不入库」，但 git rm 会连磁盘一起删），插件读到空文件后**静默**把好感与
  // 人物档案当「第一次见面」，不报错、不告警——这种失败比崩溃难发现一百倍。
  // 两级分开报：「必须」缺了才是故障，「期望」缺了只是降级（memory.md 缺，她会退回自己
  // edit 记忆文件，人还在、规矩松了）。
  const miss = missingMemory();
  const missSoft = missingExpected();
  if (miss.length || missSoft.length) {
    const say = [
      miss.length ? `必须：${miss.join('、')}` : '',
      missSoft.length ? `期望：${missSoft.join('、')}` : '',
    ].filter(Boolean).join('；');
    console.error(`运行时记忆缺文件（${say}）。恢复：scripts/pull-brain-memory.sh --restore`);
    const now = new Date();
    const line =
      `- ${cst(now).slice(0, 16)} [system] 启动时发现运行时记忆缺文件（${say}）` +
      '（插件会静默当成「第一次见面」，别只当它不存在）\n';
    appendFile(path.join(ROOT, 'memory', 'journal', `${now.toISOString().slice(0, 7)}.md`), line)
      .catch((exc) => console.error('连 journal 都写不进：', exc.message));
  }
});
