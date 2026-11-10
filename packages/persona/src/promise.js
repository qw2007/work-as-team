// 承诺账本（P2）：**只通过 brain 的 HTTP 端点写**，不自己碰 promises.jsonl。
//
// 为什么不直接写文件：账本只有一处实现（`brain/promises.mjs`：去重、每天 3 条上限、
// TTL、原子替换都在那儿）。插件再写一份，两边格式迟早分叉——那正是 §9.2 那个
// `ORDER` bug 的同款事故。所以插件只负责「把模型判定的这一条翻译成一次 POST」。
//
// 为什么不在这里判断「这句话算不算承诺」：那是语言判断，插件只提供工具，
// 用不用由模型决定（P5 观察窗数的就是「她到底会不会用」）。

const TIMEOUT_MS = 5000
const KINDS = new Set(['promise', 'followup'])

export function brainUrlOf(config = {}) {
  return (
    config.brainUrl ||
    process.env.BRAIN_URL ||
    `http://127.0.0.1:${process.env.BRAIN_PORT || 8080}`
  ).replace(/\/+$/, '')
}

/**
 * chat key → 账本里的 chat 字段。
 * 账本要的是 `100000000` 或 `group:<gid>`（见 backlog 第 14 条）；
 * 而 brain 传下来的 key 是 `private:100000000` / `proactive:100000000` / `group:123456`。
 */
export function promiseChatOf(chat) {
  const raw = String(chat || '').trim()
  if (!raw) return ''
  const [kind, ...rest] = raw.split(':')
  if (rest.length === 0) return raw
  const id = rest.join(':')
  return kind === 'group' ? `group:${id}` : id
}

/**
 * 记一条。任何失败都返回 { ok:false, message }，**从不抛**——
 * 一个账本写不进去，不该把这一轮聊天弄崩。
 */
export async function addPromise({
  chat,
  matter,
  kind = 'promise',
  dueAt = '',
  ttlH,
  config = {},
  now,
  fetchImpl,
} = {}) {
  const who = promiseChatOf(chat)
  const text = String(matter || '').trim()
  if (!who) return { ok: false, message: '不知道该记给谁（这一轮没有 chat），这次没记。' }
  if (!text) return { ok: false, message: '这件事是空的，这次没记。' }
  if (!KINDS.has(kind)) return { ok: false, message: `kind 只能是 promise 或 followup，收到「${kind}」。` }

  const body = { chat: who, matter: text, kind }
  if (dueAt) body.due_at = String(dueAt)
  if (ttlH !== undefined && ttlH !== null && ttlH !== '') body.ttl_h = Number(ttlH)

  const doFetch = fetchImpl || globalThis.fetch
  if (typeof doFetch !== 'function') return { ok: false, message: '没有可用的 fetch，这次没记。' }

  let res
  try {
    res = await doFetch(`${brainUrlOf(config)}/promise-add`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(config.promiseTimeoutMs || TIMEOUT_MS),
    })
  } catch (error) {
    return { ok: false, message: `账本没连上（${error?.name || 'network'}），这次没记。` }
  }

  let payload = null
  try {
    payload = await res.json()
  } catch {
    payload = null
  }

  if (res.status === 201 && payload?.ok) {
    return { ok: true, dup: false, row: payload.row, message: `记下了：${payload.row?.matter || text}` }
  }
  if (res.status === 200 && payload?.ok) {
    return { ok: true, dup: true, row: payload.row, message: '这件事账本里已经有了，没重复记。' }
  }
  const detail = payload?.detail || payload?.message || `HTTP ${res.status}`
  return { ok: false, message: `没记上：${detail}` }
}

export function makePromiseTool(config = {}) {
  return {
    name: 'promise',
    description:
      '记一笔「你欠他一句话」。两种：promise = 你答应过「等结果出来我告诉你」；' +
      'followup = 你问了他一个问题、他没回答，之后还想再问一次。' +
      '只记具体的事（「那个报错最后修好了吗」），绝不许记情绪追问（「你为什么不回我」）。' +
      '同一件事只会记一条；每天最多 3 条。这件事以后要不要开口是系统的事，你只管记下来。',
    parameters: {
      type: 'object',
      properties: {
        matter: { type: 'string', description: '具体的那件事，一句话，不超过 200 字' },
        kind: {
          type: 'string',
          enum: ['promise', 'followup'],
          description: 'promise（默认，欠他一句话）/ followup（没等到回答再问一次）',
        },
        due_at: { type: 'string', description: '什么时候谈得上兑现（ISO 时间）。不填就用默认：promise 2 小时、followup 3 小时' },
        ttl_h: { type: 'integer', description: '多久没兑现就作废，默认 24 小时' },
      },
      required: ['matter'],
      additionalProperties: false,
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: String(value ?? '') }],
    },
    async execute(args = {}) {
      const r = await addPromise({
        chat: process.env.BOT_CHAT || process.env[config.envChatKey || 'BOT_CHAT'] || '',
        matter: args.matter,
        kind: args.kind || 'promise',
        dueAt: args.due_at || '',
        ttlH: args.ttl_h,
        config,
      })
      return r.message
    },
  }
}
