// pcmUplink.js 的类型声明。
// 为什么需要这个文件：tsconfig 未开 allowJs，VideoCallPanel.vue 直接 import .js
// 会触发 TS7016（无法找到模块声明）导致 vue-tsc 构建失败；用同名 .d.ts 补齐类型，
// 运行时仍由 Vite 解析到 pcmUplink.js。
//
// 为什么 socket 用结构类型而不是直接 import socket.io-client 的 Socket 类：
// vue-tsc 与声明文件可能各自解析到该包不同构建产物的 .d.ts（esm/cjs 或不同版本），
// 两个名义 class 会因私有成员不同而报 TS2740。本模块运行时只需要
// connected 与 emit 两个成员，用最小结构类型最稳。
export interface PcmSocketLike {
  readonly connected: boolean
  emit(event: string, ...args: unknown[]): unknown
}

export interface PcmUplinkOptions {
  socket: PcmSocketLike
  audioContext: AudioContext
  mediaStream: MediaStream
  onState?: (state: string, detail?: string) => void
  isActive?: () => boolean
}

export declare function startPcmUplink(options: PcmUplinkOptions): Promise<{ stop: () => void }>
