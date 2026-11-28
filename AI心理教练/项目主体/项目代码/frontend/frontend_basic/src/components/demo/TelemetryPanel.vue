<script setup lang="ts">
import type { DemoLogLine } from '@/composables/useDuplexDemo'

defineProps<{
  emotion: {
    status: string
    face: any
    voice: any
    text: any
    fused: { label: string | null; confidence: number; probs: Record<string, number> }
  }
  behavior: {
    audiotype: string | null
    ttsRate: string
    ttsEmotion: string
    intent: string
    source: string
    cooldownActive: boolean
    crisis: { level: string; score: number; flagged: boolean; reasons: string[] } | null
  }
  metrics: {
    turnId: number | null
    genId: number | null
    asrMs: number | null
    fusionMs: number | null
    llmFirstMs: number | null
    ttsFirstMs: number | null
    firstAudioMs: number | null
    interruptMs: number | null
    interrupted: boolean
  }
  logLines: DemoLogLine[]
}>()

const EMOTION_CN: Record<string, string> = {
  happy: '开心', sad: '悲伤', angry: '愤怒', surprised: '惊讶',
  fearful: '恐惧', disgusted: '厌恶', neutral: '中性',
}
const EMOTION_ORDER = ['happy', 'sad', 'angry', 'surprised', 'fearful', 'disgusted', 'neutral']

function faceLabel(face: any): string | null {
  const probs: Record<string, number> = face?.probs ?? {}
  const entries = Object.entries(probs)
  if (!entries.length) return null
  const [label, prob] = entries.reduce((a, b) => (b[1] > a[1] ? b : a))
  return `${label} (${(prob * 100).toFixed(0)}%)`
}

const crisisClass = (level?: string | null) => {
  if (level === 'MEDIUM' || level === 'HIGH') return 'text-red-400 border-red-500/40 bg-red-500/10'
  if (level === 'LOW') return 'text-amber-400 border-amber-500/40 bg-amber-500/10'
  return 'text-emerald-400 border-emerald-500/40 bg-emerald-500/10'
}
</script>

<template>
  <div class="space-y-4">
    <!-- 卡片1：多模态情感实时融合 -->
    <section class="rounded-xl border border-slate-700/60 bg-slate-900/60 p-4">
      <h3 class="mb-3 text-xs font-semibold tracking-wide text-slate-400">
        多模态情感实时融合
        <span
          class="ml-2 rounded px-1.5 py-0.5 text-[10px]"
          :class="emotion.status === 'OK' ? 'bg-emerald-500/15 text-emerald-400' : 'bg-slate-700/50 text-slate-400'"
        >{{ emotion.status === 'OK' ? 'OK' : 'NO_EVIDENCE' }}</span>
      </h3>
      <p class="text-2xl font-bold text-slate-100">
        {{ emotion.fused.label ? EMOTION_CN[emotion.fused.label] ?? emotion.fused.label : '—' }}
        <span v-if="emotion.fused.label" class="text-sm font-medium text-slate-400">
          {{ (emotion.fused.confidence * 100).toFixed(0) }}%
        </span>
      </p>
      <div class="mt-3 space-y-1.5">
        <div
          v-for="label in EMOTION_ORDER"
          :key="label"
          class="flex items-center gap-2 text-[11px] text-slate-400"
        >
          <span class="w-14 shrink-0">{{ EMOTION_CN[label] }}</span>
          <div class="h-1.5 flex-1 overflow-hidden rounded bg-slate-800">
            <div
              class="h-full rounded bg-gradient-to-r from-sky-500 to-violet-500 transition-all duration-300"
              :style="{ width: `${Math.round((emotion.fused.probs[label] ?? 0) * 100)}%` }"
            ></div>
          </div>
          <span class="w-8 text-right tabular-nums">
            {{ Math.round((emotion.fused.probs[label] ?? 0) * 100) }}%
          </span>
        </div>
      </div>
      <dl class="mt-3 grid grid-cols-3 gap-2 text-[11px]">
        <div class="rounded bg-slate-800/60 px-2 py-1.5">
          <dt class="text-slate-500">面部</dt>
          <dd class="truncate text-slate-300" :title="faceLabel(emotion.face) ?? undefined">
            {{ emotion.face ? faceLabel(emotion.face) : '—' }}
          </dd>
        </div>
        <div class="rounded bg-slate-800/60 px-2 py-1.5">
          <dt class="text-slate-500">语音</dt>
          <dd class="truncate text-slate-300">
            {{ emotion.voice?.emotion_cn ?? '—' }}
            <span v-if="emotion.voice?.confidence" class="text-slate-500">
              ({{ (emotion.voice.confidence * 100).toFixed(0) }}%)
            </span>
          </dd>
        </div>
        <div class="rounded bg-slate-800/60 px-2 py-1.5">
          <dt class="text-slate-500">文本</dt>
          <dd class="truncate text-slate-300">
            {{ emotion.text?.emotion_cn ?? '—' }}
          </dd>
        </div>
      </dl>
    </section>

    <!-- 卡片2：行为控制 & 安全护栏 -->
    <section class="rounded-xl border border-slate-700/60 bg-slate-900/60 p-4">
      <h3 class="mb-3 text-xs font-semibold tracking-wide text-slate-400">行为控制 & 安全护栏</h3>
      <dl class="space-y-1.5 text-xs text-slate-300">
        <div class="flex justify-between">
          <dt class="text-slate-500">数字人姿态</dt>
          <dd class="font-mono">
            {{ behavior.audiotype ?? '—' }}
            <span v-if="behavior.cooldownActive" class="ml-1 text-amber-400">(冷却中)</span>
          </dd>
        </div>
        <div class="flex justify-between">
          <dt class="text-slate-500">TTS 风格</dt>
          <dd>{{ behavior.ttsEmotion }} · 语速 {{ behavior.ttsRate }}</dd>
        </div>
        <div class="flex justify-between">
          <dt class="text-slate-500">策略来源</dt>
          <dd class="font-mono text-[11px]">{{ behavior.source || '—' }}</dd>
        </div>
      </dl>
      <div
        class="mt-3 flex items-center justify-between rounded border px-2.5 py-1.5 text-xs"
        :class="crisisClass(behavior.crisis?.level)"
      >
        <span>危机护栏</span>
        <span class="font-semibold">
          {{ behavior.crisis ? `${behavior.crisis.level} · ${behavior.crisis.score}分` : 'NONE · 0分' }}
        </span>
      </div>
      <p v-if="behavior.crisis?.flagged" class="mt-1.5 text-[11px] text-red-300">
        ⚠ {{ behavior.crisis.reasons.slice(0, 2).join('；') }}
      </p>
    </section>

    <!-- 卡片3：全双工遥测 & 延迟 -->
    <section class="rounded-xl border border-slate-700/60 bg-slate-900/60 p-4">
      <h3 class="mb-3 text-xs font-semibold tracking-wide text-slate-400">全双工遥测 & 延迟</h3>
      <p class="mb-2 text-[11px] text-slate-500">
        Turn #{{ metrics.turnId ?? '—' }} · Gen #{{ metrics.genId ?? '—' }}
        <span v-if="metrics.interrupted" class="ml-1 rounded bg-amber-500/15 px-1 py-0.5 text-amber-400">已打断</span>
      </p>
      <div class="grid grid-cols-3 gap-2 text-[11px]">
        <div class="rounded bg-slate-800/60 px-2 py-1.5">
          <p class="text-slate-500">ASR</p>
          <p class="tabular-nums text-slate-200">{{ metrics.asrMs ?? '—' }}ms</p>
        </div>
        <div class="rounded bg-slate-800/60 px-2 py-1.5">
          <p class="text-slate-500">融合</p>
          <p class="tabular-nums text-slate-200">{{ metrics.fusionMs ?? '—' }}ms</p>
        </div>
        <div class="rounded bg-slate-800/60 px-2 py-1.5">
          <p class="text-slate-500">LLM 首字</p>
          <p class="tabular-nums text-slate-200">{{ metrics.llmFirstMs ?? '—' }}ms</p>
        </div>
        <div class="rounded bg-slate-800/60 px-2 py-1.5">
          <p class="text-slate-500">TTS 首块</p>
          <p class="tabular-nums text-slate-200">{{ metrics.ttsFirstMs ?? '—' }}ms</p>
        </div>
        <div class="rounded bg-slate-800/60 px-2 py-1.5">
          <p class="text-slate-500">首音</p>
          <p class="tabular-nums text-slate-200">{{ metrics.firstAudioMs ?? '—' }}ms</p>
        </div>
        <div class="rounded bg-slate-800/60 px-2 py-1.5">
          <p class="text-slate-500">打断</p>
          <p class="tabular-nums text-slate-200">{{ metrics.interruptMs ?? '—' }}ms</p>
        </div>
      </div>
      <!-- 微型事件日志 -->
      <div class="mt-3 max-h-36 space-y-0.5 overflow-y-auto rounded bg-slate-950/70 p-2 font-mono text-[10px] leading-relaxed">
        <p v-for="(line, i) in logLines" :key="i" class="text-slate-400">
          <span class="text-slate-600">{{ line.time }}</span> {{ line.text }}
        </p>
      </div>
    </section>
  </div>
</template>
