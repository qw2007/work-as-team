// 「这条消息是谁在说话」—— 插件与宿主（`server.mjs` → `ledger.js`）共用的唯一判据。
//
// 单独一个文件是为了不让 `ledger.js` 去 import `index.js`：宿主只该拿一个窄门面，
// 而「哪个 qq 对应哪份档案」这件事**必须只有一份实现**（两份一定漂，§11.18）。

const SPEAKER_RE = /^\d{5,12}$/

// `private:100000000` / `proactive:100000000` / `group:123` 的末段。
// 注意群聊的末段是**群号不是人**，所以群聊还要看下面的 speakerOf。
export function personOf(chat) {
  return String(chat ?? '').split(':').pop()
}

export function isGroupChat(chat) {
  return String(chat ?? '').startsWith('group:')
}

// 群聊里 `chat` 是 `group:<群号>`，app 会把发言人 qq 单独传下来（brain 侧放进 `BOT_FROM`）。
// **只有群聊认它**：私聊与主动消息的末段本来就是那个人，让外部变量去覆盖它
// 只会多一个「记忆写错人」的入口（2026-10-31 定）。
// 为什么不把发言人塞进 chat key：chat key 是**会话编号**，混进人会把「一个群一段历史」
// 变成「一个人一段历史」，群里就再也接不上上下文了。
export function speakerOf(chat, env = process.env) {
  const from = String(env?.BOT_FROM ?? '').trim()
  if (isGroupChat(chat) && SPEAKER_RE.test(from)) return from
  return personOf(chat)
}

// 「他真的说过话」——只对群聊成立，用来决定要不要给他建一份空档案。
export function spokeHere(chat, env = process.env) {
  return isGroupChat(chat) && SPEAKER_RE.test(String(env?.BOT_FROM ?? '').trim())
}
