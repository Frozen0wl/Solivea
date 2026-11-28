// Webcam emotion runs fully in the browser: copy MediaPipe's wasm runtime and the face model into public/.
// Not committed (~30 MB); runs on npm install.
import { cpSync, mkdirSync } from 'node:fs'
mkdirSync('public/mediapipe', { recursive: true })
cpSync('node_modules/@mediapipe/tasks-vision/wasm', 'public/mediapipe', { recursive: true })
cpSync('../pipeline/web/public/mediapipe/face_landmarker.task', 'public/mediapipe/face_landmarker.task')
