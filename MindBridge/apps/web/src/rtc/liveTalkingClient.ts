/**
 * LiveTalking WebRTC 拉流客户端（融合方案 Phase 1）。
 *
 * 职责：
 *  - POST /offer 建会话（经 vite /lt-api 代理到 8010，规避跨域）；
 *  - 显式声明 video/audio recvonly 收发器（空 offer 会让 LiveTalking 侧
 *    aiortc 崩：无 m-line 的 offer 在 and_direction 处抛 ValueError）；
 *  - 把远端音视频轨挂到 <video>，管理断开回调与幂等释放。
 *
 * 约定：媒体流为 127.0.0.1 直连（本机测试 iceServers 为空）；
 * 公网部署时由调用方传入 STUN/TURN 配置。
 */

export interface LiveTalkingClientOptions {
  /** offer 信令地址（默认经 vite 代理） */
  offerUrl?: string
  /** 释放会话地址（默认经 vite 代理） */
  releaseUrl?: string
  /** 形象 id（v2.5 §五.4：随 /offer 上送，渲染进程按 manifest 加载） */
  avatar?: string
  iceServers?: RTCIceServer[]
  /** ICE gathering 兜底等待（毫秒，默认 2000） */
  iceGatheringTimeoutMs?: number
  /** 连接断开（failed/closed）时回调；LiveTalking 侧此时已销毁会话 */
  onDisconnected?: (reason: string) => void
  /** 收到远端媒体流时回调（挂载 <video> 用） */
  onStream?: (stream: MediaStream) => void
}

export class LiveTalkingClient {
  private pc: RTCPeerConnection | null = null
  private sessionid = ''
  private closed = false
  private readonly opts: LiveTalkingClientOptions & {
    offerUrl: string
    releaseUrl: string
    iceServers: RTCIceServer[]
    iceGatheringTimeoutMs: number
    onDisconnected: (reason: string) => void
    onStream: (stream: MediaStream) => void
  }

  constructor(options: LiveTalkingClientOptions = {}) {
    this.opts = {
      offerUrl: '/lt-api/offer',
      releaseUrl: '/lt-api/release_session',
      iceServers: [],
      iceGatheringTimeoutMs: 2000,
      onDisconnected: options.onDisconnected ?? (() => {}),
      onStream: options.onStream ?? (() => {}),
      ...options,
    }
  }

  get sessionId(): string {
    return this.sessionid
  }

  get isConnected(): boolean {
    return this.pc !== null && this.pc.connectionState === 'connected'
  }

  /** 建连并返回渲染会话 ID（lt_sessionid）；失败抛错，由调用方决定降级。 */
  async connect(videoEl: HTMLVideoElement | null): Promise<string> {
    if (this.pc) {
      throw new Error('LiveTalkingClient 已连接，请先 disconnect')
    }
    this.closed = false

    const pc = new RTCPeerConnection({ iceServers: this.opts.iceServers })
    this.pc = pc

    // 显式声明接收轨道：浏览器默认 createOffer 在无轨道时可能产生空 offer，
    // LiveTalking 侧 aiortc 对空 offer 直接崩溃（v2.2 e2e 实测坑）。
    pc.addTransceiver('video', { direction: 'recvonly' })
    pc.addTransceiver('audio', { direction: 'recvonly' })

    pc.ontrack = (event) => {
      const stream = event.streams[0]
      if (!stream || !videoEl) return
      videoEl.srcObject = stream
      // 交互手势内自动播放；失败不致命（用户点击画布可再播）
      const play = videoEl.play()
      if (play && typeof play.catch === 'function') {
        play.catch(() => { /* 自动播放被拦截：等待用户手势 */ })
      }
      this.opts.onStream(stream)
    }

    pc.onconnectionstatechange = () => {
      const state = pc.connectionState
      if (state === 'failed' || state === 'closed') {
        this.opts.onDisconnected(state)
      }
    }

    const offer = await pc.createOffer()
    await pc.setLocalDescription(offer)
    await this.waitForIceGathering()

    const resp = await fetch(this.opts.offerUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        sdp: pc.localDescription?.sdp ?? '',
        type: pc.localDescription?.type ?? 'offer',
        // 形象 id 随信令上送（v2.5 §五.4）；渲染进程按 manifest 加载
        avatar: this.opts.avatar || undefined,
      }),
    })
    if (!resp.ok) {
      throw new Error(`LiveTalking /offer 失败: HTTP ${resp.status}`)
    }
    const answer = (await resp.json()) as { sdp?: string; type?: string; sessionid?: string }
    if (!answer.sdp || !answer.sessionid) {
      throw new Error('LiveTalking /offer 响应缺少 sdp/sessionid')
    }
    await pc.setRemoteDescription({
      type: (answer.type as RTCSdpType | undefined) ?? 'answer',
      sdp: answer.sdp,
    })
    this.sessionid = answer.sessionid
    return this.sessionid
  }

  /** 幂等断开：关 PeerConnection 并通知服务端释放会话名额。 */
  async disconnect(): Promise<void> {
    this.closed = true
    const pc = this.pc
    this.pc = null
    if (pc) {
      pc.onconnectionstatechange = null
      pc.ontrack = null
      pc.close()
    }
    if (this.sessionid) {
      const sid = this.sessionid
      this.sessionid = ''
      try {
        await fetch(this.opts.releaseUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ sessionid: sid }),
        })
      } catch {
        // 服务端 release_session 幂等；网络失败时连接关闭也会触发服务端清理
      }
    }
  }

  private async waitForIceGathering(): Promise<void> {
    const localPc = this.pc
    if (!localPc) return
    if (localPc.iceGatheringState === 'complete') return
    await new Promise<void>((resolve) => {
      const onState = () => {
        if (localPc.iceGatheringState === 'complete') finish()
      }
      const finish = () => {
        window.clearTimeout(timeout)
        localPc.removeEventListener('icegatheringstatechange', onState)
        resolve()
      }
      const timeout = window.setTimeout(finish, this.opts.iceGatheringTimeoutMs)
      localPc.addEventListener('icegatheringstatechange', onState)
    })
  }
}

/** 模块级单例：同一页面只应有一个数字人渲染会话。 */
let sharedClient: LiveTalkingClient | null = null

export function getLiveTalkingClient(): LiveTalkingClient {
  if (!sharedClient) {
    sharedClient = new LiveTalkingClient()
  }
  return sharedClient
}

export function resetLiveTalkingClient(): void {
  if (sharedClient) {
    void sharedClient.disconnect()
    sharedClient = null
  }
}
