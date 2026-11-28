/**
 * 低延迟 PCM 上行链路（数字人实时打断用）。
 *
 * 与 VideoCallPanel 里 MediaRecorder 的「整段 webm 上传」并存：
 * 后者负责最终转写与归档，本模块只负责把麦克风实时打成 16kHz/20ms 的 PCM 帧，
 * 通过 Socket.IO 二进制事件 vc_pcm_frame 送出去，让服务端能在用户开口的第一时间
 * （~60ms 粒度）检测到语音并打断 AI 说话。
 *
 * 音频处理全部在 AudioWorklet（pcmMicWorklet.js）里完成，主线程只做
 * 「每 3 帧打一个包 + socket.emit」这两件轻量的事。
 */

// 与 pcmMicWorklet.js 保持一致的帧参数
const WORKLET_PROCESSOR_NAME = 'pcm-mic-processor'
const FRAME_BYTES = 640          // 20ms @ 16kHz Int16 = 320 样本 × 2 字节
const PACK_FRAMES = 3            // 每 3 帧（60ms）发一个包：延迟与包数之间的折中
const PACK_BYTES = FRAME_BYTES * PACK_FRAMES

/**
 * 启动低延迟 PCM 上行。
 *
 * @param {object} opts
 * @param {{ connected: boolean, emit: (event: string, ...args: unknown[]) => unknown }} opts.socket  当前通话的 Socket.IO 连接
 * @param {AudioContext} opts.audioContext  复用的 AudioContext（组件音量计创建的 48kHz 上下文）
 * @param {MediaStream} opts.mediaStream    含麦克风轨的 MediaStream
 * @param {(state: string, detail?: string) => void} [opts.onState] 状态回调（日志用）
 * @param {() => boolean} [opts.isActive]   返回 false 时丢弃帧不发送（如用户暂停通话）
 * @returns {Promise<{ stop: () => void }>}  resolve 后调用返回对象的 stop() 断开并清理
 */
export async function startPcmUplink({ socket, audioContext, mediaStream, onState, isActive }) {
  const report = (state, detail) => {
    try { onState?.(state, detail) } catch { /* 日志回调失败不影响链路 */ }
  }
  let stopped = false
  let emitErrorReported = false

  const source = audioContext.createMediaStreamSource(mediaStream)
  let node = null

  const cleanup = () => {
    if (node) {
      try { node.port.onmessage = null } catch { /* 断开时端口可能已失效 */ }
      try { node.disconnect() } catch { /* 同上 */ }
      node = null
    }
    try { source.disconnect() } catch { /* 同上 */ }
  }

  report('starting')
  try {
    if (!audioContext.audioWorklet || typeof audioContext.audioWorklet.addModule !== 'function') {
      throw new Error('当前浏览器不支持 AudioWorklet')
    }
    // Vite 对 worklet 的加载方式（本项目 Vite 6）：
    // new URL('./x.js', import.meta.url) 会被 Vite 静态分析——dev 下直接指向
    // /src/audio/pcmMicWorklet.js（原样返回，该文件零 import 所以无需打包），
    // build 时被重写为 dist/assets 里带 hash 的产物 URL。worklet 文件自包含，
    // 因此不需要拷贝到 public 目录的方案。
    const moduleUrl = new URL('./pcmMicWorklet.js', import.meta.url)
    await audioContext.audioWorklet.addModule(moduleUrl)

    node = new AudioWorkletNode(audioContext, WORKLET_PROCESSOR_NAME, {
      numberOfInputs: 1,
      // 纯采集节点：不接输出，麦克风声音不会通过扬声器回放（防回声/啸叫）。
      // 不强制 channelCountMode：麦克风轨几乎总是单声道，worklet 内取第 0 声道，
      // 避免个别浏览器对 explicit 模式实现不一致的兼容问题。
      numberOfOutputs: 0,
    })
    source.connect(node)
  } catch (err) {
    report('error', err && err.message ? err.message : String(err))
    cleanup()
    throw err
  }

  let pack = new Uint8Array(PACK_BYTES)
  let packCount = 0

  node.port.onmessage = (event) => {
    if (stopped) return
    const frame = event.data
    if (!(frame instanceof Uint8Array) || frame.byteLength !== FRAME_BYTES) return

    pack.set(frame, packCount * FRAME_BYTES)
    packCount += 1
    if (packCount < PACK_FRAMES) return
    packCount = 0

    if (isActive && !isActive()) return // 暂停期间不送帧，与 MediaRecorder 暂停丢弃分片一致
    if (!socket || !socket.connected) {
      // 断线时不发：socket.io 会把离线 emit 积压在内存里，重连后补发的旧音频
      // 与重连新建的会话错位且毫无意义，实时链路直接丢弃。
      return
    }
    try {
      // 二进制附件（非 base64）：socket.io 的 parser 支持 TypedArray/ArrayBuffer，
      // ArrayBuffer 原样走 WebSocket 帧，服务端收到 Buffer。
      // pack 的 byteOffset 恒为 0，slice 到精确长度再取 .buffer 是防御性写法，
      // 避免任何视图裁剪导致的多余尾部字节。
      socket.emit(
        'vc_pcm_frame',
        pack.buffer.slice(pack.byteOffset, pack.byteOffset + pack.byteLength),
      )
    } catch (err) {
      // emit 只在 socket 被销毁等极端情况下抛错；只报一次，避免刷屏
      if (!emitErrorReported) {
        emitErrorReported = true
        report('error', 'emit 失败: ' + (err && err.message ? err.message : String(err)))
      }
    }
  }

  report('running')
  return {
    /** 断开 worklet 与源节点并停止发送。幂等；不关闭传入的 AudioContext（归调用方管理）。 */
    stop() {
      if (stopped) return
      stopped = true
      cleanup()
      report('stopped')
    },
  }
}
