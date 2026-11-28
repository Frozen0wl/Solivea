import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

// Dev: proxy the media server. Local by default (pipeline/server/app.py on :8100);
// set MEDIA_URL (e.g. a shared https://….trycloudflare.com from ops/share.sh) in web/.env.local to use a teammate's.
export default defineConfig(({ mode }) => {
  const media = loadEnv(mode, process.cwd(), '').MEDIA_URL || 'http://127.0.0.1:8100'
  const http = { target: media, changeOrigin: true }
  return {
    plugins: [react()],
    server: {
      proxy: {
        '/media': http,
        '/faces': http,
        '/idle': http,
        '/ws': { target: media.replace(/^http/, 'ws'), ws: true, changeOrigin: true },
      },
    },
  }
})
