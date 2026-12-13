import { api } from '../api'

/**
 * 流式语音播放：后端按块返回 24kHz PCM16，这里解码后排队播。
 * 参考快速语音方案——首包就到、按句接续，不等整段合成。
 */
const SAMPLE_RATE = 24000
const STORAGE_KEY = 'detective.voice.enabled'
const VOICES = ['冰糖', '茉莉', '苏打', '白桦']

let context: AudioContext | null = null
let sources: AudioBufferSourceNode[] = []
let endTime = 0
/** 每次打断 +1，旧流读到新代号就不再出声。 */
let generation = 0
let queue: Promise<void> = Promise.resolve()

export function voiceEnabled(): boolean {
  return localStorage.getItem(STORAGE_KEY) === '1'
}

export function setVoiceEnabled(value: boolean): void {
  localStorage.setItem(STORAGE_KEY, value ? '1' : '0')
  if (!value) stopVoice()
}

export function stopVoice(): void {
  generation += 1
  queue = Promise.resolve()
  for (const source of sources) {
    try { source.stop() } catch { /* 已播放完 */ }
  }
  sources = []
  endTime = 0
}

/** 同一角色固定同一个音色，避免每次换声音。 */
export function voiceForRole(roleId: string): string {
  let hash = 0
  for (let index = 0; index < roleId.length; index += 1) {
    hash = (hash * 31 + roleId.charCodeAt(index)) % 9973
  }
  return VOICES[hash % VOICES.length]
}

function audioContext(): AudioContext {
  if (!context) context = new AudioContext({ sampleRate: SAMPLE_RATE })
  if (context.state === 'suspended') void context.resume()
  return context
}

function playPcm(buffer: ArrayBuffer, token: number): void {
  if (token !== generation) return
  const audio = audioContext()
  const view = new DataView(buffer)
  const length = Math.floor(buffer.byteLength / 2)
  if (!length) return
  const channel = new Float32Array(length)
  for (let index = 0; index < length; index += 1) {
    channel[index] = view.getInt16(index * 2, true) / 32768
  }
  const node = audio.createBuffer(1, length, SAMPLE_RATE)
  node.copyToChannel(channel, 0)
  const source = audio.createBufferSource()
  source.buffer = node
  source.connect(audio.destination)
  const start = Math.max(audio.currentTime + 0.03, endTime)
  source.start(start)
  endTime = start + node.duration
  sources.push(source)
  source.onended = () => { sources = sources.filter((item) => item !== source) }
}

async function speakOne(text: string, roleId: string): Promise<void> {
  if (!voiceEnabled() || !text.trim()) return
  const token = generation
  const response = await api.ttsStream(text.slice(0, 1200), voiceForRole(roleId))
  if (!response.ok || !response.body) return
  const reader = response.body.getReader()
  while (token === generation) {
    const { done, value } = await reader.read()
    if (done) break
    if (value && value.byteLength) {
      playPcm(value.buffer.slice(value.byteOffset, value.byteOffset + value.byteLength) as ArrayBuffer, token)
    }
  }
}

/** 排队朗读一段发言；语音关闭时直接忽略。 */
export function speak(text: string, roleId: string): void {
  if (!voiceEnabled()) return
  queue = queue.then(() => speakOne(text, roleId)).catch(() => undefined)
}
