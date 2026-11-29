import { createReadStream, statSync } from 'node:fs'
import { extname, join, normalize } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const here = (p) => fileURLToPath(new URL(p, import.meta.url))

const TYPES = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json',
  '.png': 'image/png', '.jpg': 'image/jpeg', '.webp': 'image/webp', '.svg': 'image/svg+xml',
  '.mp4': 'video/mp4', '.mov': 'video/quicktime', '.webm': 'video/webm',
}

/**
 * Serve the presentation (../presentation) at /presentation/ and the avatar files it uses
 * (../pipeline/assets) at /pipeline/assets/, on the same origin as the app, so the presentation can
 * embed the live app. Supports Range requests (the intro video is ~45 MB).
 */
function serveDirs(mounts) {
  return {
    name: 'solivea-serve-dirs',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const url = decodeURIComponent((req.url || '').split('?')[0])
        // The pitch deck reads demo.json for the demo's address; pointing it at this server makes the
        // deck embed the local app (same origin, no login, local Whisper) instead of the live site.
        if (url === '/presentation/demo.json') {
          res.writeHead(200, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' })
          return res.end(JSON.stringify({ url: `http://${req.headers.host}` }))
        }
        const mount = Object.keys(mounts).find((m) => url.startsWith(m))
        if (!mount) return next()
        let rel = url.slice(mount.length) || 'intro.html'
        const root = mounts[mount]
        const file = normalize(join(root, rel))
        if (!file.startsWith(root)) return next()
        let st
        try {
          st = statSync(file)
          if (st.isDirectory()) return res.writeHead(302, { Location: url.replace(/\/?$/, '/') + 'intro.html' }).end()
        } catch {
          return next()
        }
        const type = TYPES[extname(file).toLowerCase()] || 'application/octet-stream'
        const range = /bytes=(\d*)-(\d*)/.exec(req.headers.range || '')
        if (range) {
          const start = range[1] ? +range[1] : 0
          const end = range[2] ? Math.min(+range[2], st.size - 1) : st.size - 1
          res.writeHead(206, {
            'Content-Type': type, 'Accept-Ranges': 'bytes', 'Content-Length': end - start + 1,
            'Content-Range': `bytes ${start}-${end}/${st.size}`,
          })
          createReadStream(file, { start, end }).pipe(res)
        } else {
          res.writeHead(200, { 'Content-Type': type, 'Accept-Ranges': 'bytes', 'Content-Length': st.size })
          createReadStream(file).pipe(res)
        }
      })
    },
  }
}

export default defineConfig({
  plugins: [
    react(),
    // SOLIVEA_DECK_DIR: serve another checkout's presentation/ (e.g. the pitch-deck branch in a worktree)
    serveDirs({
      '/presentation/': process.env.SOLIVEA_DECK_DIR || here('../presentation'),
      '/pipeline/assets/': here('../pipeline/assets'),
    }),
  ],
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
