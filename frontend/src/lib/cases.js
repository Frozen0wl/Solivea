/**
 * Case creator + case list API (backend/cases_api.py). Contract agreed with the backend session:
 * draft (Opus, 1-2 min, polled) -> review/edit -> save -> photo or existing face -> optional self-test.
 */
import { getDeviceId } from './device.js'

async function json(r) {
  let body = null
  try {
    body = await r.json()
  } catch {
    /* no body */
  }
  if (!r.ok) {
    const msg = body?.detail ? (typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)) : `HTTP ${r.status}`
    const err = new Error(msg)
    err.status = r.status
    throw err
  }
  return body
}

const post = (url, body) =>
  fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body ?? {}) }).then(json)

export const device = () => getDeviceId()

export const listCases = () => fetch(`/api/cases?device=${encodeURIComponent(device())}`).then(json)

export const listPlanned = () => fetch('/api/cases/planned').then(json)

export const getCase = (id) => fetch(`/api/cases/${id}?device=${encodeURIComponent(device())}`).then(json)

export const deleteCase = (id) =>
  fetch(`/api/cases/${id}?device=${encodeURIComponent(device())}`, { method: 'DELETE' }).then(json)

export const startDraft = (form) => post('/api/cases/draft', { ...form, device: device() })

export const pollDraft = (job) => fetch(`/api/cases/draft/${job}`).then(json)

export const saveCase = (c) => post('/api/cases', { case: c, device: device() })

export const uploadPhoto = (id, file, voice) =>
  fetch(`/api/cases/${id}/photo${voice ? `?voice=${encodeURIComponent(voice)}` : ''}`, {
    method: 'PUT',
    headers: { 'Content-Type': file.type || 'application/octet-stream' },
    body: file,
  }).then(json)

export const setExistingFace = (id, avatar, voice) =>
  fetch(`/api/cases/${id}/avatar`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ avatar, device: device(), ...(voice ? { voice } : {}) }),
  }).then(json)

export const startSelftest = (id) => post(`/api/cases/${id}/selftest`, { device: device() })

export const pollSelftest = (job) => fetch(`/api/cases/selftest/${job}`).then(json)

export const listVoices = () => fetch('/media/voices').then(json)

export const listFaces = () => fetch('/media/patients').then(json)

/** Poll `fn` every `ms` until it returns status done/error; onTick gets every response. */
export async function pollUntilDone(fn, onTick, { ms = 1500, signal } = {}) {
  for (;;) {
    if (signal?.aborted) throw new DOMException('aborted', 'AbortError')
    const r = await fn()
    onTick?.(r)
    if (r.status === 'done' || r.status === 'error') return r
    await new Promise((res) => setTimeout(res, ms))
  }
}
