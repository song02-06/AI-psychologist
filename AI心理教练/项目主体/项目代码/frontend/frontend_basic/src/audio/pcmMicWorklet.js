/**
 * 麦克风 PCM 采集 AudioWorkletProcessor（数字人实时打断上行链路的音频侧）。
 *
 * 为什么放独立音频线程而不是复用主线程的 ScriptProcessorNode：
 * ScriptProcessor 的回调跑在主线程，页面渲染/上传忙时会抖动丢帧；
 * AudioWorklet 由音频渲染线程驱动，20ms 帧的时间精度有保障，实时打断链路对
 * 帧的准时性敏感。
 *
 * 数据流：麦克风（AEC 已在 getUserMedia 约束里开启）→ MediaStreamAudioSource
 * → 本 processor（输入为 AudioContext 原生采样率，worklet 内通过全局 sampleRate
 * 读取）→ 线性插值重采样到 16kHz 单声道 → 每攒满 20ms（320 样本 / 640 字节
 * Int16 小端）postMessage 一帧到主线程。处理器内不 import 任何模块，保证
 * addModule 加载的文件自包含（worklet 全局作用域没有常规 Web API）。
 */

// 输出目标：16kHz / 20ms / 单声道 / Int16
const OUTPUT_RATE = 16000
const FRAME_SAMPLES = 320   // 20ms @ 16kHz = 320 个样本
const FRAME_BYTES = FRAME_SAMPLES * 2  // Int16 每样本 2 字节 = 640 字节

class PcmMicProcessor extends AudioWorkletProcessor {
  constructor() {
    super()
    // 重采样步长：每产出 1 个 16k 样本，需要前进多少个输入样本。
    // 例：输入 48kHz 时 step = 3，即每 3 个输入样本插值出 1 个输出样本。
    this.step = sampleRate / OUTPUT_RATE
    // 一个完整 20ms 帧对应的输入样本跨度：320 * step = sampleRate / 50。
    // 帧 k 覆盖输入区间 [k * frameSpan, (k+1) * frameSpan)，所有帧边界都落在
    // 这个固定网格上，长时间运行也不会因浮点累积产生漂移（帧对齐）。
    this.frameSpan = FRAME_SAMPLES * this.step

    // 环形缓冲：容量 = 1 秒输入样本（48kHz 时 48000 个 float，约 192KB，有界）。
    // 主线程短暂卡顿时有 1 秒缓冲兜底；更久没消费就丢弃最旧数据，
    // 实时链路优先保证低延迟，不追历史。
    this.capacity = Math.max(sampleRate, 16384)
    this.ring = new Float32Array(this.capacity)
    this.writePos = 0       // 环形写位置（0..capacity 循环）
    this.readFloatPos = 0   // 已消费的输入样本连续计数（浮点，用于跨样本插值）
    this.totalPushed = 0    // 已写入的输入样本连续计数

    this.frameOut = new Int16Array(FRAME_SAMPLES)
    this.frameCount = 0     // 当前帧已累积的输出样本数
  }

  process(inputs) {
    // 输入声道取第 0 路：麦克风轨道几乎总是单声道；个别立体声设备取左声道即可。
    const channel = inputs[0] && inputs[0][0]
    if (!channel) return true

    // ── 写入环形缓冲 ──
    for (let i = 0; i < channel.length; i++) {
      this.ring[this.writePos] = channel[i]
      this.writePos = (this.writePos + 1) % this.capacity
    }
    this.totalPushed += channel.length

    // ── 环形缓冲追尾保护 ──
    // 主线程停太久导致写位置追上读位置时，把读位置前移到还剩 capacity-1 个
    // 未读样本处（等价于丢掉最旧的一段历史），并向上取整到下一帧边界：
    // 保证丢掉的是整段历史、之后的帧仍然严格对齐 20ms 网格。
    if (this.totalPushed - this.readFloatPos > this.capacity - 1) {
      this.readFloatPos =
        Math.ceil((this.totalPushed - (this.capacity - 1)) / this.frameSpan) * this.frameSpan
      this.frameCount = 0 // 半帧作废，从新边界重新累计
    }

    // ── 线性插值重采样并产帧 ──
    // 条件 readFloatPos < totalPushed - 1 保证插值所需的下标 i0 与 i0+1
    // 都已在环形缓冲内（i0+1 落在 (readFloatPos, totalPushed) 区间里）。
    while (this.readFloatPos < this.totalPushed - 1) {
      const pos = this.readFloatPos
      const base = Math.floor(pos)
      const i0 = base % this.capacity
      const i1 = (i0 + 1) % this.capacity
      const frac = pos - base
      const s = this.ring[i0] * (1 - frac) + this.ring[i1] * frac

      // 限幅后转 Int16：负数乘 0x8000 得到含 -32768 的完整取值范围
      const v = Math.max(-1, Math.min(1, s))
      this.frameOut[this.frameCount] = v < 0 ? v * 0x8000 : v * 0x7fff

      this.frameCount++
      this.readFloatPos += this.step

      if (this.frameCount === FRAME_SAMPLES) {
        // 攒满 20ms：打包成 640 字节 Int16 小端，transfer 零拷贝交给主线程
        const bytes = new Uint8Array(FRAME_BYTES)
        const view = new DataView(bytes.buffer)
        for (let j = 0; j < FRAME_SAMPLES; j++) {
          view.setInt16(j * 2, this.frameOut[j], true)
        }
        this.port.postMessage(bytes, [bytes.buffer])
        this.frameCount = 0
      }
    }

    return true // 持续处理，直到上游断开
  }
}

registerProcessor('pcm-mic-processor', PcmMicProcessor)
