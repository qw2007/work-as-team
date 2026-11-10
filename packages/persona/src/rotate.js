// 换窗（会话轮换）：**标记 + 要点落盘**，两侧共用同一份标记格式。
//
// 为什么要标记文件而不是直接删 `bot-sessions.json` 里的 key：
// 那份 map 只有 `brain/server.mjs` 一个读写方（`server.mjs:38/76/85`），每轮 `/ask`
// 成功后都会把当前 session id 写回。插件在工具里删 key，同一轮结束就被写回去了
// ——静默失效。所以插件只负责「写要点 + 放标记」，由 server.mjs 在写回前看见标记
// 并跳过写回。标记的读写入口都放在这里，server.mjs 用 `readMarker`/`clearMarker`
// 这两个函数，格式只有一处定义（否则两边迟早分叉，同 §9.2 的 `ORDER` 事故）。

import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import path from 'node:path'

/** 标记超过这个时间还没被消费，就当它过期（防止 server 侧没合上时永久挂着）。 */
export const MARKER_TTL_MS = 10 * 60 * 1000

/** 要点最多写多少字——够说清「在做什么、他说过什么要紧的、下一步」，装不下就是没想清楚。 */
export const CARRY_MAX_CHARS = 600

/** `private:100000000` → `.rotate-private_100000000`（chat key 里有冒号，不能直接当文件名）。 */
export function markerNameOf(chat) {
  const safe = String(chat || '').trim().replace(/[^\w.-]+/g, '_')
  return `.rotate-${safe || 'unknown'}`
}

export function markerPathOf(memoryDir, chat) {
  return path.join(memoryDir, markerNameOf(chat))
}

/** 把要点插进 state.md：今天有 `## YYYY-MM-DD` 段就插在段首，没有就新起一段。 */
export function insertCarryLine(text, { today, carry }) {
  const line = `- ${today} 换窗前记下：${carry}`
  const lines = String(text || '').split('\n')
  const head = lines.findIndex((l) => l.trim() === `## ${today}`)
  if (head >= 0) {
    lines.splice(head + 1, 0, line)
    return lines.join('\n')
  }
  const body = String(text || '').replace(/\n*$/, '')
  return `${body}${body ? '\n' : ''}\n## ${today}\n${line}\n`
}

function writeAtomic(file, text) {
  mkdirSync(path.dirname(file), { recursive: true })
  const tmp = `${file}.tmp-${process.pid}`
  writeFileSync(tmp, text, 'utf8')
  renameSync(tmp, file)
}

/**
 * 写要点 + 放标记。任何一步失败都不抛：换不成窗比崩溃好（还能接着聊）。
 * 返回 `{ ok, message }`，message 是给模型看的一句话。
 */
export function requestRotate({ memoryDir, chat, carry, reason = '', at = Date.now() }) {
  const text = String(carry || '').trim()
  if (!text) {
    return { ok: false, message: '换窗前得先写要点（carry 是必填），不然下一段我不知道我们在做什么。' }
  }
  if (text.length > CARRY_MAX_CHARS) {
    return { ok: false, message: `要点太长了（${text.length} 字，上限 ${CARRY_MAX_CHARS}）：挑真正要紧的写，别把整段话抄一遍。` }
  }
  if (!memoryDir) {
    return { ok: false, message: '找不到记忆目录，这次没记、也没换。' }
  }

  const today = new Date(at).toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })
  const stateFile = path.join(memoryDir, 'state.md')
  try {
    const before = existsSync(stateFile) ? readFileSync(stateFile, 'utf8') : ''
    writeAtomic(stateFile, insertCarryLine(before, { today, carry: text }))
  } catch (error) {
    return { ok: false, message: `要点没写进 state.md（${error.code || error.message}），所以这次没换。` }
  }

  try {
    writeAtomic(markerPathOf(memoryDir, chat), JSON.stringify({ chat, reason, at }) + '\n')
  } catch (error) {
    return { ok: false, message: `要点写好了，但换窗标记没放上（${error.code || error.message}）：这一轮接着聊，下次再换。` }
  }

  return { ok: true, message: '要点记进 state.md 了，换窗标记也放好了：这一轮说完，下一句就是新的一段。' }
}

/**
 * server.mjs 用：看有没有给它放的标记。
 * `stale: true` 表示标记过期（server 侧当时没接住），调用方应当当它不存在并清掉。
 */
export function readMarker(memoryDir, chat, { now = Date.now(), ttlMs = MARKER_TTL_MS } = {}) {
  const file = markerPathOf(memoryDir, chat)
  if (!existsSync(file)) return { present: false, stale: false, data: null, file }
  try {
    const data = JSON.parse(readFileSync(file, 'utf8'))
    const at = Number(data?.at) || 0
    return { present: true, stale: now - at > ttlMs, data, file }
  } catch {
    // 半截文件也别让它卡住：当过期处理，调用方会清掉。
    return { present: true, stale: true, data: null, file }
  }
}

export function clearMarker(memoryDir, chat) {
  try {
    rmSync(markerPathOf(memoryDir, chat), { force: true })
    return true
  } catch {
    return false
  }
}

export function makeRotateTool(config = {}) {
  const memoryDirOf = () => config.memoryDir || path.join(process.env.BRAIN_DIR || process.cwd(), 'memory')
  return {
    name: 'rotate_session',
    description:
      '换一段新会话。只有一种情况该用：这一段聊得太长、你觉得自己快记不住前面的了。' +
      '用之前必须把要点写进 carry（我们在做什么、他说过什么要紧的、下一步该说什么）——' +
      '那是你唯一的机会，换了之后就看不到这段原文了。' +
      '记忆文件里的东西不受影响，换窗只丢「刚才这段对话」。别为了躲一句话就换。',
    parameters: {
      type: 'object',
      properties: {
        carry: {
          type: 'string',
          description: `要带进新一段的要点，一段话，不超过 ${CARRY_MAX_CHARS} 字：在做什么、他说过什么要紧的、下一步`,
        },
        reason: { type: 'string', description: '为什么换（一句），记在标记里备查' },
      },
      required: ['carry'],
      additionalProperties: false,
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: String(value ?? '') }],
    },
    async execute(args = {}) {
      const chat = process.env.BOT_CHAT || process.env[config.envChatKey || 'BOT_CHAT'] || ''
      const r = requestRotate({
        memoryDir: memoryDirOf(),
        chat,
        carry: args.carry,
        reason: args.reason || '',
      })
      return r.message
    },
  }
}
