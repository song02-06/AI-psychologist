import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'
import { fileURLToPath, URL } from 'node:url'

export default defineConfig({
  plugins: [vue(), tailwindcss()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    host: '0.0.0.0',
    port: 5173,
    proxy: {
      // brain-server（全双工主脑 + Socket.IO）
      '/api': {
        target: 'http://127.0.0.1:8100',
        changeOrigin: true,
      },
      '/socket.io': {
        target: 'http://127.0.0.1:8100',
        changeOrigin: true,
        ws: true,
      },
      // render-worker 信令代理（/offer、/release_session 等 JSON 接口）
      '/lt-api': {
        target: 'http://127.0.0.1:8120',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/lt-api/, ''),
      },
    },
  },
})
