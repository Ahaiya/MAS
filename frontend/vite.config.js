import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 开发态用 proxy 把 /api 转给后端（同源），**不开 CORS**——放开跨域比同源代理脏，
// 而且一个开发期的宽松配置很容易留到教师的机器上。
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  server: {
    proxy: { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false } },
  },
  test: {
    environment: 'node',
    include: ['src/**/*.test.js'],
  },
})
