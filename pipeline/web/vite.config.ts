import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Dev: proxy the media server (pipeline/server/app.py on :8100).
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/media': 'http://127.0.0.1:8100',
      '/faces': 'http://127.0.0.1:8100',
      '/idle': 'http://127.0.0.1:8100',
      '/ws': { target: 'ws://127.0.0.1:8100', ws: true },
    },
  },
})
