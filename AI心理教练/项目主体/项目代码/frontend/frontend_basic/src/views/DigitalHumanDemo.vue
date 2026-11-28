<script setup lang="ts">
import { ref, onUnmounted } from 'vue'
import { useDuplexDemo } from '@/composables/useDuplexDemo'
import TelemetryPanel from '@/components/demo/TelemetryPanel.vue'

const dhVideoRef = ref<HTMLVideoElement | null>(null)
const {
  socketStatus, duplexState, dhStatus, micError,
  asr, aiText, emotion, behavior, metrics, logLines,
  start, stop, simulateDegrade, manualInterrupt,
} = useDuplexDemo(dhVideoRef)

const running = ref(false)

const toggle = async () => {
  if (running.value) {
    stop()
    running.value = false
  } else {
    running.value = true
    await start()
  }
}

const STATE_CN: Record<string, string> = {
  idle: '待机', listening: '倾听中', thinking: '思考中',
  speaking: '播报中', interrupted: '已打断',
}

onUnmounted(() => stop())
</script>

<template>
  <div class="min-h-screen bg-slate-950 px-4 py-6 text-slate-200">
    <div class="mx-auto max-w-6xl">
      <!-- 顶栏：状态灯 + 控制按钮 -->
      <header class="mb-4 flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-slate-900/60 px-4 py-3">
        <h1 class="mr-auto text-sm font-semibold">全双工数字人演示工作台</h1>
        <span class="flex items-center gap-1.5 text-xs">
          <span
            class="h-2 w-2 rounded-full"
            :class="socketStatus === 'connected' ? 'bg-emerald-400' : socketStatus === 'connecting' ? 'bg-amber-400' : 'bg-slate-600'"
          ></span>
          MindBasic WS
        </span>
        <span class="flex items-center gap-1.5 text-xs">
          <span
            class="h-2 w-2 rounded-full"
            :class="dhStatus === 'connected' ? 'bg-emerald-400' : dhStatus === 'connecting' ? 'bg-amber-400' : dhStatus === 'degraded' ? 'bg-red-400' : 'bg-slate-600'"
          ></span>
          LiveTalking WebRTC
        </span>
        <span class="rounded border border-sky-500/40 bg-sky-500/10 px-2 py-1 text-xs text-sky-300">
          全双工: {{ STATE_CN[duplexState] ?? duplexState }}
        </span>
        <button
          type="button"
          class="rounded-lg bg-sky-600 px-4 py-1.5 text-sm font-medium text-white transition hover:bg-sky-500"
          @click="toggle"
        >
          {{ running ? '停止演示' : '开始演示' }}
        </button>
        <button
          type="button"
          class="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-sm text-amber-300 transition hover:bg-amber-500/20"
          :disabled="!running"
          @click="manualInterrupt"
        >
          急停
        </button>
        <button
          type="button"
          class="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-1.5 text-sm text-red-300 transition hover:bg-red-500/20"
          :disabled="!running"
          @click="simulateDegrade"
        >
          模拟降级
        </button>
      </header>

      <!-- 主区：左数字人 + 右遥测 -->
      <main class="grid grid-cols-1 gap-4 lg:grid-cols-5">
        <section class="lg:col-span-3">
          <div class="relative overflow-hidden rounded-xl border border-slate-800 bg-slate-900">
            <video
              ref="dhVideoRef"
              class="aspect-video w-full bg-slate-950 object-contain"
              autoplay
              playsinline
            ></video>
            <div
              class="pointer-events-none absolute inset-x-0 bottom-0 bg-gradient-to-t from-slate-950/90 to-transparent p-4"
            >
              <!-- 实时字幕浮层 -->
              <p v-if="asr.partial" class="truncate text-xs text-slate-400">
                <span class="mr-2 rounded bg-sky-500/20 px-1.5 py-0.5 text-sky-300">你(实时)</span>
                {{ asr.partial }}
              </p>
              <p v-if="asr.final" class="mt-1 truncate text-sm text-slate-200">
                <span class="mr-2 rounded bg-slate-700/70 px-1.5 py-0.5 text-slate-300">你</span>
                {{ asr.final }}
              </p>
              <p v-if="aiText" class="mt-1 line-clamp-2 text-sm text-sky-200">
                <span class="mr-2 rounded bg-sky-600/30 px-1.5 py-0.5 text-sky-300">AI</span>
                {{ aiText }}
              </p>
            </div>
            <p v-if="dhStatus === 'connecting'" class="absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 rounded bg-slate-950/80 px-3 py-2 text-xs text-slate-300">
              正在连接数字人渲染…
            </p>
            <p v-if="dhStatus === 'degraded'" class="absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 rounded bg-red-950/80 px-3 py-2 text-xs text-red-300">
              渲染已降级：切回纯语音播报
            </p>
          </div>
          <p v-if="micError" class="mt-2 rounded bg-amber-500/10 px-3 py-2 text-xs text-amber-300">{{ micError }}</p>

          <!-- 可折叠对话流（最近 AI 回复 + 说明） -->
          <details class="mt-3 rounded-xl border border-slate-800 bg-slate-900/60 p-3 text-xs">
            <summary class="cursor-pointer font-medium text-slate-300">使用说明 / 验收场景</summary>
            <ul class="mt-2 list-disc space-y-1 pl-5 text-slate-400">
              <li>正常对话：直接说话，说完即答（VAD 判停 + 语义确认），无需按键。</li>
              <li>随时插话：AI 播报中开口 ≥120ms，旧回复立即停止并开新轮（Barge-in）。</li>
              <li>情感联动：低落表情/语调 → 三模态融合 → 数字人姿态与语速切换（需摄像头）。</li>
              <li>安全护栏：表达危机内容时右侧护栏灯变红，回复策略切换为安全协议。</li>
              <li>断线降级：点「模拟降级」→ 数字人画布隐藏，对话无感回退纯语音。</li>
            </ul>
          </details>
        </section>

        <aside class="lg:col-span-2">
          <TelemetryPanel
            :emotion="emotion"
            :behavior="behavior"
            :metrics="metrics"
            :log-lines="logLines"
          />
        </aside>
      </main>
    </div>
  </div>
</template>
