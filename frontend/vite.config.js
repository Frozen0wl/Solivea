import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const here = (p) => fileURLToPath(new URL(p, import.meta.url))

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      // Patient media layer lives in pipeline/web; we use its browser libs directly.
      '@pipeline': here('../pipeline/web/src/lib'),
      '@mediapipe/tasks-vision': here('./node_modules/@mediapipe/tasks-vision'),
    },
  },
  server: {
    port: 5173,
    fs: { allow: [here('..')] },
    proxy: {
      '/api': 'http://localhost:8000',
      // Media server (pipeline/server/app.py): patient voice + face.
      // Trailing slash: '/media' alone would also catch /mediapipe (face model files).
      '/media/': 'http://127.0.0.1:8100',
      '/faces/': 'http://127.0.0.1:8100',
      '/idle/': 'http://127.0.0.1:8100',
      '/ws/': { target: 'ws://127.0.0.1:8100', ws: true },
    },
  },
})
