// Copies MediaPipe's wasm runtime into public/ so webcam emotion works offline (not committed: ~30 MB).
import { cpSync, mkdirSync } from 'node:fs'
mkdirSync('public/mediapipe', { recursive: true })
cpSync('node_modules/@mediapipe/tasks-vision/wasm', 'public/mediapipe', { recursive: true })
