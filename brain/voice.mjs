// 语音的两件底层活：silk ↔ pcm ↔ wav，以及 文本 → silk（TTS）。
//
// 依赖装在镜像的 /opt/brain-deps/node_modules（这个文件也被复制到那儿再执行），
// 裸导入才解析得到：silk-wasm / msedge-tts / mpg123-decoder。
//
// 用法：
//   node voice.mjs decode <silk 路径> <wav 输出路径>
//   node voice.mjs speak  <文字> <silk 输出路径> [声音名]
// 两个都把结果以一行 JSON 打到 stdout（stderr 留给报错）。
import { readFile, writeFile } from 'node:fs/promises'
import { decode, encode } from 'silk-wasm'
import { MsEdgeTTS, OUTPUT_FORMAT } from 'msedge-tts'
import { MPEGDecoder } from 'mpg123-decoder'

const RATE = 16000 // SenseVoice 只吃 16k

function wavHeader(pcmBytes, rate) {
  const h = Buffer.alloc(44)
  h.write('RIFF', 0)
  h.writeUInt32LE(36 + pcmBytes, 4)
  h.write('WAVE', 8)
  h.write('fmt ', 12)
  h.writeUInt32LE(16, 16)
  h.writeUInt16LE(1, 20)
  h.writeUInt16LE(1, 22)
  h.writeUInt32LE(rate, 24)
  h.writeUInt32LE(rate * 2, 28)
  h.writeUInt16LE(2, 32)
  h.writeUInt16LE(16, 34)
  h.write('data', 36)
  h.writeUInt32LE(pcmBytes, 40)
  return h
}

async function toWav(pcm, rate, out) {
  const body = Buffer.from(pcm)
  await writeFile(out, Buffer.concat([wavHeader(body.length, rate), body]))
  return { wav: out, pcm: body.length, durMs: Math.round((body.length / 2 / rate) * 1000) }
}

async function decodeSilk(src, out) {
  const silk = await readFile(src)
  const r = await decode(silk, RATE)
  return { ...(await toWav(r.data, RATE, out)), silk: silk.length, rate: RATE }
}

async function speak(text, out, voice = 'zh-CN-XiaoxiaoNeural') {
  const tts = new MsEdgeTTS()
  // 必须用 24k 那个格式：16k 的 AUDIO_16KHZ_32KBITRATE_MONO_MP3 实测会报
  // 「Stream closed before the synthesis completed」——微软那边没吐完就断了。
  // 24k 也好，silk 本来就常用 24k 存，不必重采样。
  await tts.setMetadata(voice, OUTPUT_FORMAT.AUDIO_24KHZ_48KBITRATE_MONO_MP3)
  const { audioStream } = tts.toStream(text)
  const chunks = []
  for await (const chunk of audioStream) chunks.push(chunk)
  const mp3 = Buffer.concat(chunks)
  if (!mp3.length) throw new Error('TTS 没吐东西（微软那边拒绝了这个声音或这段文字？）')

  const dec = new MPEGDecoder()
  await dec.ready
  const r = await dec.decode(mp3)
  const pcm = new Int16Array(r.samplesDecoded)
  const src = r.channelData[0]
  for (let i = 0; i < r.samplesDecoded; i++) {
    const v = Math.round(src[i] * 32767)
    pcm[i] = v > 32767 ? 32767 : v < -32768 ? -32768 : v
  }
  const enc = await encode(Buffer.from(pcm.buffer), r.sampleRate)
  await writeFile(out, enc.data)
  return {
    silk: out,
    bytes: enc.data.length,
    durMs: Math.round(enc.duration),
    mp3: mp3.length,
    rate: r.sampleRate,
    voice,
  }
}

async function encodeMp3(src, out) {
  const mp3 = await readFile(src)
  const dec = new MPEGDecoder()
  await dec.ready
  const r = await dec.decode(mp3)
  const pcm = new Int16Array(r.samplesDecoded)
  const chan = r.channelData[0]
  for (let i = 0; i < r.samplesDecoded; i++) {
    const v = Math.round(chan[i] * 32767)
    pcm[i] = v > 32767 ? 32767 : v < -32768 ? -32768 : v
  }
  const enc = await encode(Buffer.from(pcm.buffer), r.sampleRate)
  await writeFile(out, enc.data)
  return { silk: out, bytes: enc.data.length, durMs: Math.round(enc.duration), mp3: mp3.length, rate: r.sampleRate }
}

const [cmd, ...rest] = process.argv.slice(2)
try {
  let out
  if (cmd === 'decode') {
    const [src, dst] = rest
    if (!src || !dst) throw new Error('decode 要两个参数：<silk> <wav>')
    out = await decodeSilk(src, dst)
  } else if (cmd === 'encode') {
    const [src, dst] = rest
    if (!src || !dst) throw new Error('encode 要两个参数：<mp3> <silk 输出>')
    out = await encodeMp3(src, dst)
  } else if (cmd === 'speak') {
    const [text, dst, voice] = rest
    if (!text || !dst) throw new Error('speak 要两个参数：<文字> <silk 输出>')
    out = await speak(text, dst, voice)
  } else {
    throw new Error(`不认识的子命令 ${cmd || '(空)'}，只有 decode / speak`)
  }
  process.stdout.write(JSON.stringify(out) + '\n')
} catch (err) {
  process.stderr.write(`${err && err.message ? err.message : err}\n`)
  process.exit(1)
}
