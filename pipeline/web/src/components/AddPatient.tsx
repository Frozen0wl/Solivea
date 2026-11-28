import { useState } from 'react'
import { mediaToken } from '../lib/patientClient'

/** Add a character to the shared renderer from one photo (any framing; the face is found and cropped). */
export function AddPatient({ onAdded }: { onAdded: (id: string) => void }) {
  const [open, setOpen] = useState(false)
  const [name, setName] = useState('')
  const [voice, setVoice] = useState('voice_485')
  const [file, setFile] = useState<File | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const id = name.toLowerCase().trim().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 32)
  const tok = mediaToken()
  const q = tok ? `?token=${encodeURIComponent(tok)}` : ''

  const submit = async () => {
    if (!id || !file) return
    setBusy(true)
    setMsg('uploading…')
    try {
      let r = await fetch(`/media/patients${q}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id, name: name.trim(), voice_id: voice }),
      })
      if (!r.ok) throw new Error((await r.json()).detail ?? `HTTP ${r.status}`)
      r = await fetch(`/media/patients/${id}/faces/neutral${q}`, { method: 'PUT', body: file })
      const j = await r.json()
      if (!r.ok) throw new Error(j.detail ?? `HTTP ${r.status}`)
      setMsg(`added ${id} (renderer: ${j.renderer})`)
      onAdded(id)
    } catch (e) {
      setMsg(`failed: ${(e as Error).message}`)
    } finally {
      setBusy(false)
    }
  }

  if (!open) return <button className="ghost" onClick={() => setOpen(true)}>+ add character</button>
  return (
    <div className="addpatient">
      <input placeholder="name" value={name} onChange={(e) => setName(e.target.value)} />
      <select value={voice} onChange={(e) => setVoice(e.target.value)} title="Voxtral voice">
        <option value="voice_485">Rob (US, male)</option>
        <option value="voice_3150">James (US, male)</option>
        <option value="voice_478">Sheila (US, female)</option>
        <option value="voice_447">Margaret (US, female)</option>
        <option value="voice_1788">David (UK, male)</option>
        <option value="voice_1787">Mary (UK, female)</option>
      </select>
      <input type="file" accept="image/*" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
      <button onClick={submit} disabled={busy || !id || !file}>add</button>
      <button className="ghost" onClick={() => setOpen(false)}>close</button>
      {msg && <span className={msg.startsWith('failed') ? 'err' : ''}>{msg}</span>}
    </div>
  )
}
