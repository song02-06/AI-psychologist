/**
 * 全双工演示工作台编排（v2改进 Phase 4）。
 *
 * 统一编排演示页的前端状态：Socket.IO 连接、麦克风 PCM 上行（复用既有
 * pcmUplink）、LiveTalking WebRTC 拉流、本地摄像头低帧率面部帧上报、
 * 5 个遥测事件订阅与响应式状态维护。所有后端状态只读自下推事件，不自行推断。
 */
import { reactive, ref, onUnmounted, type Ref } from 'vue'
import { io, type Socket } from 'socket.io-client'
import { LiveTalkingClient } from '@/rtc/liveTalkingClient'
import { startPcmUplink } from '@/audio/pcmUplink'

export type DuplexState = 'idle' | 'listening' | 'thinking' | 'speaking' | 'interrupted'

export interface DemoLogLine {
  time: string
  text: string
}

export function useDuplexDemo(dhVideoRef: Ref<HTMLVideoElement | null>) {
  const socketStatus = ref<'disconnected' | 'connecting' | 'connected'>('disconnected')
  const duplexState = ref<DuplexState>('idle')
  const dhStatus = ref<'off' | 'connecting' | 'connected' | 'degraded'>('off')
  const micError = ref('')

  const asr = reactive({ partial: '', final: '', emo: '' })
  const aiText = ref('')
  const emotion = reactive({
    status: 'NO_EVIDENCE' as string,
    face: null as any,
    voice: null as any,
    text: null as any,
    fused: { label: null as string | null, confidence: 0, probs: {} as Record<string, number> },
  })
  const behavior = reactive({
    audiotype: null as string | null,
    ttsRate: '+0%',
    ttsEmotion: '中性',
    intent: '',
    source: '',
    cooldownActive: false,
    crisis: null as { level: string; score: number; flagged: boolean; reasons: string[] } | null,
  })
  const metrics = reactive({
    turnId: null as number | null,
    genId: null as number | null,
    asrMs: null as number | null,
    fusionMs: null as number | null,
    llmFirstMs: null as number | null,
    ttsFirstMs: null as number | null,
    firstAudioMs: null as number | null,
    interruptMs: null as number | null,
    interrupted: false,
  })
  const logLines = ref<DemoLogLine[]>([])

  let socket: Socket | null = null
  let ltClient: LiveTalkingClient | null = null
  let uplinkStop: (() => void) | null = null
  let mediaStream: MediaStream | null = null
  let audioContext: AudioContext | null = null
  let frameTimer: number | null = null
  let started = false

  const pushLog = (text: string) => {
    logLines.value.push({
      time: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
      text,
    })
    if (logLines.value.length > 30) logLines.value.shift()
  }

  const bindTelemetry = (sock: Socket) => {
    sock.on('vc_state_change', (data: { state: string }) => {
      if (['listening', 'thinking', 'speaking'].includes(data.state)) {
        duplexState.value = data.state as DuplexState
      }
    })
    sock.on('vc_duplex_state', (data: { state: DuplexState; turn_id?: number; generation_id?: number }) => {
      duplexState.value = data.state
      pushLog(`duplex_state → ${data.state} (turn=${data.turn_id ?? '-'} gen=${data.generation_id ?? '-'})`)
    })
    sock.on('vc_asr_stream', (data: { turn_id?: number; text: string; is_final: boolean }) => {
      if (data.is_final) {
        asr.final = data.text
        asr.partial = ''
        pushLog(`ASR 定稿: ${data.text.slice(0, 40)}`)
      } else {
        asr.partial = data.text
      }
    })
    sock.on('vc_asr_result', (data: { text: string; emo: string }) => {
      asr.final = data.text
      asr.emo = data.emo
    })
    sock.on('vc_llm_token', (data: { token: string }) => {
      aiText.value += data.token
    })
    sock.on('vc_llm_done', (data: { full_response: string }) => {
      aiText.value = data.full_response || aiText.value
    })
    sock.on('vc_emotion_snapshot', (data: any) => {
      emotion.status = data?.status ?? 'NO_EVIDENCE'
      const mods = data?.modalities ?? {}
      if (mods.face) emotion.face = mods.face
      if (mods.voice) emotion.voice = mods.voice
      if (mods.text) emotion.text = mods.text
      if (data?.fused) {
        emotion.fused.label = data.fused.label
        emotion.fused.confidence = data.fused.confidence ?? 0
        emotion.fused.probs = data.fused.probs ?? {}
      }
      if (data?.fused?.label) {
        pushLog(`情绪快照: ${data.fused.label} (${Math.round((data.fused.confidence ?? 0) * 100)}%)`)
      }
    })
    sock.on('vc_behavior_safety', (data: any) => {
      behavior.audiotype = data?.audiotype ?? null
      behavior.ttsRate = data?.tts_rate ?? '+0%'
      behavior.ttsEmotion = data?.tts_emotion ?? '中性'
      behavior.intent = data?.intent ?? ''
      behavior.source = data?.source ?? ''
      behavior.cooldownActive = !!data?.cooldown_active
      behavior.crisis = data?.crisis ?? null
      pushLog(`行为决策: ${data?.source} → audiotype=${data?.audiotype ?? '-'} rate=${data?.tts_rate}`)
    })
    sock.on('vc_turn_metrics', (data: any) => {
      metrics.turnId = data?.turn_id ?? null
      metrics.genId = data?.generation_id ?? null
      metrics.asrMs = data?.asr_ms ?? null
      metrics.fusionMs = data?.fusion_ms ?? null
      metrics.llmFirstMs = data?.llm_first_ms ?? null
      metrics.ttsFirstMs = data?.tts_first_ms ?? null
      metrics.firstAudioMs = data?.first_audio_ms ?? null
      metrics.interruptMs = data?.interrupt_ms ?? null
      metrics.interrupted = !!data?.interrupted
      pushLog(`轮次遥测: 首音=${data?.first_audio_ms ?? '-'}ms 打断=${data?.interrupt_ms ?? '-'}ms`)
    })
    sock.on('vc_interrupted', () => {
      pushLog('vc_interrupted：旧回复已停止')
    })
    sock.on('vc_render_status', (data: { status?: string; reason?: string }) => {
      if (data?.status === 'degraded') {
        dhStatus.value = 'degraded'
        pushLog(`渲染降级: ${data.reason ?? ''}`)
      }
    })
    sock.on('vc_error', (data: { message?: string }) => {
      pushLog(`⚠ 错误: ${data?.message ?? '未知错误'}`)
    })
    sock.on('vc_tts_done', (data: { text: string }) => {
      pushLog(`TTS 句完成: ${(data?.text ?? '').slice(0, 24)}`)
    })
  }

  /** 开始演示：Socket → 麦克风 PCM 上行 → WebRTC 数字人 → vc_start 绑定。
   *  avatarId：形象 id（v2.5 §五.4），随 /offer 与 vc_start 上送。 */
  const start = async (avatarId?: string): Promise<void> => {
    if (started) return
    started = true
    micError.value = ''
    pushLog('开始演示…')

    // 1) Socket.IO
    socketStatus.value = 'connecting'
    socket = io('', {
      transports: ['websocket', 'polling'],
      reconnection: true,
      auth: { token: localStorage.getItem('mb_access_token') ?? undefined },
    })
    const sock = socket
    sock.on('connect', () => {
      socketStatus.value = 'connected'
      pushLog(`WS 已连接 sid=${sock.id}`)
    })
    sock.on('disconnect', () => {
      socketStatus.value = 'disconnected'
    })
    bindTelemetry(sock)

    // 2) 麦克风（AudioContext + PCM 上行；失败不阻断数字人观看）
    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        video: false,
      })
      const AC = window.AudioContext || (window as any).webkitAudioContext
      audioContext = new AC({ sampleRate: 48000 })
      const uplink = await startPcmUplink({
        socket: sock,
        audioContext,
        mediaStream,
        onState: (state, detail) => pushLog(`PCM上行: ${state}${detail ? ' - ' + detail : ''}`),
      })
      uplinkStop = uplink.stop
      startFaceUpload(sock)
    } catch (err: any) {
      micError.value = `麦克风不可用（${err?.name ?? 'error'}），仍可观看数字人：请用无头客户端驱动对话`
      pushLog(micError.value)
    }

    // 3) 数字人 WebRTC（失败 → 上报降级，切纯语音）
    dhStatus.value = 'connecting'
    try {
      ltClient = new LiveTalkingClient({
        avatar: avatarId,
        onDisconnected: (reason) => {
          dhStatus.value = 'degraded'
          sock.emit('vc_render_degrade', { reason: `rtc_${reason}` })
        },
      })
      const ltSessionId = await ltClient.connect(dhVideoRef.value)
      dhStatus.value = 'connected'
      pushLog(`WebRTC 已连接 lt_sessionid=${ltSessionId.slice(0, 8)}…`)
      // 4) 绑定会话（后端解析 lt_sessionid 完成渲染会话绑定）
      sock.emit('vc_start', {
        consent: { mic: true, camera: true, multimodal: true, basis: 'mindbridge-web' },
        lt_sessionid: ltSessionId,
        avatar_id: avatarId,
      })
      pushLog('vc_start 已发送（含 lt_sessionid' + (avatarId ? `、avatar_id=${avatarId}` : '') + '）')
    } catch (err: any) {
      dhStatus.value = 'degraded'
      pushLog(`WebRTC 失败，降级纯语音: ${err?.message ?? err}`)
      sock.emit('vc_render_degrade', { reason: 'offer_failed' })
      sock.emit('vc_start', {
        consent: { mic: true, camera: true, multimodal: true, basis: 'mindbridge-web' },
        avatar_id: avatarId,
      })
    }
  }

  /** 本地摄像头 1~2fps 抽帧上报（面部模态；拿不到摄像头则留 NO_EVIDENCE）。 */
  const startFaceUpload = (sock: Socket) => {
    ;(async () => {
      try {
        const camStream = await navigator.mediaDevices.getUserMedia({
          video: { width: 320, height: 240 },
        })
        const track = camStream.getVideoTracks()[0]
        if (!track) return
        const el = document.createElement('video')
        el.srcObject = camStream
        await el.play()
        const canvas = document.createElement('canvas')
        const ctx = canvas.getContext('2d')
        if (!ctx) return
        frameTimer = window.setInterval(() => {
          if (!socket?.connected) return
          canvas.width = el.videoWidth || 320
          canvas.height = el.videoHeight || 240
          ctx.drawImage(el, 0, 0, canvas.width, canvas.height)
          canvas.toBlob((blob) => {
            if (!blob || !socket?.connected) return
            blob.arrayBuffer().then((buf) => {
              socket?.emit('vc_video_frame', buf)
            }).catch(() => {})
          }, 'image/jpeg', 0.6)
        }, 700)
        pushLog('摄像头面部观测已启动（~1.4fps）')
      } catch {
        pushLog('摄像头不可用：面部模态 NO_EVIDENCE')
      }
    })()
  }

  /** 停止演示：释放麦克风/摄像头/WebRTC/会话。幂等。 */
  const stop = () => {
    if (frameTimer !== null) {
      window.clearInterval(frameTimer)
      frameTimer = null
    }
    if (uplinkStop) {
      try { uplinkStop() } catch { /* ignore */ }
      uplinkStop = null
    }
    if (socket?.connected) {
      socket.emit('vc_stop')
    }
    if (ltClient) {
      void ltClient.disconnect()
      ltClient = null
    }
    if (mediaStream) {
      mediaStream.getTracks().forEach((t) => t.stop())
      mediaStream = null
    }
    if (audioContext) {
      void audioContext.close().catch(() => {})
      audioContext = null
    }
    socket?.disconnect()
    socket = null
    started = false
    socketStatus.value = 'disconnected'
    duplexState.value = 'idle'
    dhStatus.value = 'off'
    aiText.value = ''
    asr.partial = ''
    asr.final = ''
    pushLog('演示已停止')
  }

  /** 演示按钮：模拟渲染降级（现场展示容错）。 */
  const simulateDegrade = () => {
    if (!socket?.connected) return
    socket.emit('vc_render_degrade', { reason: 'demo_simulate' })
    pushLog('已发送 vc_render_degrade（模拟降级）')
  }

  /** 演示按钮：手动打断（等价 vc_interrupt：停旧回复、可随时开新轮）。 */
  const manualInterrupt = () => {
    if (!socket?.connected) return
    socket.emit('vc_interrupt')
    pushLog('已发送 vc_interrupt（手动打断）')
  }

  onUnmounted(stop)

  return {
    socketStatus, duplexState, dhStatus, micError,
    asr, aiText, emotion, behavior, metrics, logLines,
    start, stop, simulateDegrade, manualInterrupt,
  }
}
