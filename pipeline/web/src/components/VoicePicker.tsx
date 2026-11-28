import { useEffect, useState } from 'react'
import { mediaToken, type PatientClient, type Voice } from '../lib/patientClient'

type VoiceInfo = { provider: Voice['provider']; id: string; name: string; description?: string; gender?: string; age?: string; accent?: string }
type Catalog = {
  default_provider: string
  elevenlabs: VoiceInfo[]
  elevenlabs_library?: VoiceInfo[]
  voxtral: VoiceInfo[]
  elevenlabs_models: Record<string, string>
  elevenlabs_quota: { characters_used: number; characters_limit: number } | null
}

/** Pick the patient's voice: preview it in this session, then save it to the patient. */
export function VoicePicker({ client, patientId, current, onSaved, previewText, previewEmotion }: {
  client: PatientClient
  patientId: string
  current?: Voice
  onSaved?: (v: Voice) => void
  previewText: string
  previewEmotion: string
}) {
  const [cat, setCat] = useState<Catalog | null>(null)
  const [voice, setVoice] = useState<Voice | null>(current ?? null)
  const [msg, setMsg] = useState<string | null>(null)
  const [addId, setAddId] = useState('')
  const [reload, setReload] = useState(0)
  const tok = mediaToken()
  const q = tok ? `?token=${encodeURIComponent(tok)}` : ''

  useEffect(() => {
    fetch(`/media/voices${q}`).then((r) => r.json()).then(setCat).catch(() => setMsg('could not load voices'))
  }, [q, reload])
  useEffect(() => setVoice(current ?? null), [current?.provider, current?.id, current?.model])

  if (!cat || !voice) return null
  const key = (v: { provider: string; id: string }) => `${v.provider}:${v.id}`
  const lib = cat.elevenlabs_library ?? []
  const all = [...cat.elevenlabs, ...lib, ...cat.voxtral]
  const label = (v: VoiceInfo) => {
    const meta = [v.gender, v.age?.replace('_', ' '), v.accent].filter(Boolean).join(', ')
    return `${v.name}${v.description ? ` – ${v.description}` : ''}${meta ? ` (${meta})` : ''}`
  }

  const pick = (k: string) => {
    const v = all.find((x) => key(x) === k)
    if (!v) return
    setVoice(v.provider === 'elevenlabs' ? { provider: 'elevenlabs', id: v.id, model: voice.model ?? 'eleven_v3' } : { provider: 'voxtral', id: v.id })
  }
  const preview = async () => {
    await client.unlockAudio()
    client.setVoice(voice)
    client.speak([{ text: previewText, emotion: previewEmotion }])
  }
  const save = async () => {
    const r = await fetch(`/media/patients${q}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: patientId, voice }),
    })
    setMsg(r.ok ? 'saved for this patient' : `save failed: ${(await r.json()).detail ?? r.status}`)
    if (r.ok) { client.setVoice(voice); onSaved?.(voice) }
  }
  const quota = cat.elevenlabs_quota

  return (
    <div className="voicepicker">
      <select value={key(voice)} onChange={(e) => pick(e.target.value)} title="patient voice">
        {cat.elevenlabs.length > 0 && (
          <optgroup label="ElevenLabs">{cat.elevenlabs.map((v) => <option key={key(v)} value={key(v)}>{label(v)}</option>)}</optgroup>
        )}
        {lib.length > 0 && (
          <optgroup label="ElevenLabs library">{lib.map((v) => <option key={key(v)} value={key(v)}>{label(v)}</option>)}</optgroup>
        )}
        <optgroup label="Mistral Voxtral">{cat.voxtral.map((v) => <option key={key(v)} value={key(v)}>{label(v)}</option>)}</optgroup>
      </select>
      {voice.provider === 'elevenlabs' && (
        <select value={voice.model ?? 'eleven_v3'} onChange={(e) => setVoice({ ...voice, model: e.target.value as Voice['model'] })}
          title={cat.elevenlabs_models[voice.model ?? 'eleven_v3']}>
          {Object.entries(cat.elevenlabs_models).map(([m, d]) => <option key={m} value={m} title={d}>{m === 'eleven_v3' ? 'v3 (expressive)' : 'flash (fastest)'}</option>)}
        </select>
      )}
      <button className="ghost" onClick={preview}>preview</button>
      <button className="ghost" onClick={save}>save for patient</button>
      <input placeholder="add ElevenLabs voice id or link" value={addId} onChange={(e) => setAddId(e.target.value)} style={{ width: 230 }} />
      <button className="ghost" disabled={!addId.trim()} onClick={async () => {
        const v = addId.trim()
        const r = await fetch(`/media/voices${q}`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(v.includes('/') ? { url: v } : { id: v }) })
        const j = await r.json()
        if (!r.ok) return setMsg(`add failed: ${j.detail ?? r.status}`)
        setAddId(''); setReload((n) => n + 1)
        setVoice({ provider: 'elevenlabs', id: j.voice.id, model: voice.model ?? 'eleven_v3' })
        setMsg(`added ${j.voice.name}; preview, then save for patient`)
      }}>add</button>
      {quota && <span className="quota">ElevenLabs {quota.characters_used.toLocaleString()} / {quota.characters_limit.toLocaleString()} chars</span>}
      {msg && <span>{msg}</span>}
    </div>
  )
}
