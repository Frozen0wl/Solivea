/**
 * Case creator ("Patient Constructor"): describe -> Claude drafts the case -> review/edit -> save ->
 * face (photo or an existing one) + voice -> optional self-test -> practise.
 * Backend contract: lib/cases.js / backend/cases_api.py.
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  BadgeCheck,
  Camera,
  Check,
  ChevronDown,
  ClipboardList,
  FlaskConical,
  Loader2,
  MessageSquareQuote,
  Plus,
  Sparkles,
  Trash2,
  Upload,
  UserRound,
  X,
} from 'lucide-react'
import {
  listFaces,
  listVoices,
  pollDraft,
  pollSelftest,
  pollUntilDone,
  saveCase,
  startDraft,
  startSelftest,
  uploadPhoto,
  setExistingFace,
} from '../lib/cases.js'

const STEPS = ['Describe', 'Draft', 'Review', 'Face & voice', 'Try it']
const LEVELS = ['easy', 'medium', 'hard']
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : '')
const human = (k) => cap(String(k).replace(/_/g, ' '))

/** immutable set at a path like ['facts', 'pain'] */
function setIn(obj, path, value) {
  if (!path.length) return value
  const [k, ...rest] = path
  const copy = Array.isArray(obj) ? [...obj] : { ...(obj || {}) }
  copy[k] = setIn(obj?.[k], rest, value)
  return copy
}

function Stepper({ step }) {
  return (
    <ol className="stepper">
      {STEPS.map((s, i) => (
        <li key={s} className={i < step ? 'done' : i === step ? 'on' : ''}>
          <span>{i < step ? <Check size={13} /> : i + 1}</span>
          {s}
        </li>
      ))}
    </ol>
  )
}

/* ---------------------------------- 1. Describe ---------------------------------- */

function Describe({ initial, onSubmit, busy, error }) {
  const [f, setF] = useState(initial)
  const set = (k) => (e) => setF((x) => ({ ...x, [k]: e.target.value }))
  const ok = f.diagnosis.trim() && f.age && f.sex
  return (
    <form
      className="creator-card"
      onSubmit={(e) => {
        e.preventDefault()
        if (ok) onSubmit({ ...f, age: Number(f.age) })
      }}
    >
      <h2>Who is your patient?</h2>
      <p className="modal-sub">A few lines are enough. Claude writes the full history, how they talk, what they hide, and the grading checklist. You check everything before it's used.</p>

      <div className="form-grid">
        <label className="field wide">
          <span>Diagnosis *</span>
          <input value={f.diagnosis} onChange={set('diagnosis')} placeholder="e.g. Acute appendicitis" autoFocus required />
        </label>
        <label className="field">
          <span>Age *</span>
          <input type="number" min="1" max="110" value={f.age} onChange={set('age')} required />
        </label>
        <label className="field">
          <span>Sex *</span>
          <select value={f.sex} onChange={set('sex')}>
            <option value="female">Female</option>
            <option value="male">Male</option>
          </select>
        </label>
        <label className="field">
          <span>Name</span>
          <input value={f.name} onChange={set('name')} placeholder="leave empty to let Claude choose" />
        </label>
        <label className="field">
          <span>Occupation</span>
          <input value={f.occupation} onChange={set('occupation')} placeholder="e.g. nursing student" />
        </label>
        <label className="field wide">
          <span>Personality</span>
          <textarea value={f.personality} onChange={set('personality')} rows={2} placeholder="e.g. chatty, jokes when nervous, a bit embarrassed about doctors" />
        </label>
        <label className="field wide">
          <span>Hidden fact</span>
          <textarea value={f.hidden_fact} onChange={set('hidden_fact')} rows={2} placeholder="what the student has to find out, e.g. is afraid she might be pregnant" />
        </label>
        <label className="field wide">
          <span>Anything else</span>
          <textarea value={f.notes} onChange={set('notes')} rows={2} placeholder="setting, red flags you want trained, language level…" />
        </label>
      </div>

      {error && <p className="talk-error">{error}</p>}
      <div className="creator-foot">
        <span className="sub">Drafting takes about 3 minutes.</span>
        <button className="primary-btn" type="submit" disabled={!ok || busy}>
          <Sparkles size={16} /> Draft the case
        </button>
      </div>
    </form>
  )
}

/* ---------------------------------- 2. Drafting ---------------------------------- */

const DRAFT_STAGES = ['Writing the history', 'Deciding what the patient hides', 'Shaping how they talk', 'Building the grading checklist']

function Drafting({ elapsed, stage, progress, error, onRetry, onBack }) {
  // without a real stage from the backend, walk through the stages over ~90 s so the wait reads as work
  const shown = stage ?? DRAFT_STAGES[Math.min(DRAFT_STAGES.length - 1, Math.floor((elapsed || 0) / 50))]
  // Opus thinks for up to ~2 min before it writes anything (progress stays 0): creep forward with time
  // and animate the bar so the wait never looks frozen; real progress takes over once writing starts.
  const thinking = !progress
  const pct = Math.max(progress || 0, Math.min(thinking ? 0.12 : 0.95, (elapsed || 0) / 1000))
  return (
    <div className="creator-card drafting">
      {error ? (
        <>
          <AlertTriangle size={30} className="warn-icon" />
          <h2>The draft didn't work</h2>
          <p className="modal-sub">{error}</p>
          <div className="creator-foot center">
            <button className="ghost-btn" onClick={onBack}>
              <ArrowLeft size={16} /> Change the description
            </button>
            <button className="primary-btn" onClick={onRetry}>
              Try again
            </button>
          </div>
        </>
      ) : (
        <>
          <Loader2 size={34} className="spin-icon" />
          <h2>Claude is writing your case…</h2>
          <p className="drafting-stage">{shown}</p>
          <div className={`bar wide-bar ${thinking ? 'thinking' : ''}`}>
            <i style={{ width: `${Math.round(pct * 100)}%` }} />
          </div>
          <p className="sub">
            {Math.floor((elapsed || 0) / 60)}:{String(Math.round(elapsed || 0) % 60).padStart(2, '0')} · usually about 3 minutes. You can leave this page open and come back.
          </p>
        </>
      )}
    </div>
  )
}

/* ---------------------------------- 3. Review ---------------------------------- */

function Text({ value, onChange, rows = 2, placeholder }) {
  return <textarea className="auto" rows={rows} value={value ?? ''} onChange={(e) => onChange(e.target.value)} placeholder={placeholder} />
}

function Section({ id, icon: Icon, title, hint, children }) {
  return (
    <section className="rev-section" id={`rev-${id}`}>
      <h3>
        {Icon && <Icon size={18} />} {title}
      </h3>
      {hint && <p className="sub">{hint}</p>}
      {children}
    </section>
  )
}

function Review({ draft, setDraft, onSave, saving, error, warnings }) {
  const set = (path) => (v) => setDraft((d) => setIn(d, path, v))
  const [gradingOpen, setGradingOpen] = useState(false)
  const sections = [
    ['basics', 'Basics'],
    ['person', 'Person'],
    ['facts', 'Medical facts'],
    ['disclosure', 'What they hide'],
    ['voice', 'How they talk'],
    ['questions', 'Their questions'],
    ['reactions', 'Reactions'],
    ['sheet', 'Patient sheet'],
    ['grading', 'Grading'],
  ]
  const emotions = (draft.emotions || []).map((e) => (typeof e === 'string' ? e : e.name))
  const missing = !draft.title?.trim() || !draft.door_note?.trim() || !draft.diagnosis?.trim()
  const gen = draft.generator_notes
  const notes = Array.isArray(gen) ? gen : gen ? [gen] : []

  return (
    <div className="review">
      <nav className="rev-nav" aria-label="Sections">
        {sections.map(([id, label]) => (
          <a key={id} href={`#rev-${id}`} onClick={(e) => { e.preventDefault(); document.getElementById(`rev-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }}>
            {label}
          </a>
        ))}
      </nav>

      <div className="rev-main">
        {notes.length > 0 && (
          <section className="gen-notes">
            <h3>
              <Sparkles size={16} /> Notes from Claude
            </h3>
            <p className="sub">What it assumed or corrected while writing. Worth a look.</p>
            <ul>
              {notes.map((n, i) => (
                <li key={i}>{n}</li>
              ))}
            </ul>
          </section>
        )}
        <Section id="basics" title="Basics" hint="The door note is all a student sees before an exam; the title is shown in Practice.">
          <div className="form-grid">
            <label className="field wide">
              <span>Title</span>
              <input value={draft.title ?? ''} onChange={(e) => set(['title'])(e.target.value)} />
            </label>
            <label className="field wide">
              <span>Door note</span>
              <input value={draft.door_note ?? ''} onChange={(e) => set(['door_note'])(e.target.value)} />
            </label>
            <label className="field wide">
              <span>Diagnosis (revealed after the conversation)</span>
              <input value={draft.diagnosis ?? ''} onChange={(e) => set(['diagnosis'])(e.target.value)} />
            </label>
            {emotions.length > 0 && (
              <label className="field">
                <span>Starting mood</span>
                <select value={draft.default_emotion ?? ''} onChange={(e) => set(['default_emotion'])(e.target.value)}>
                  {emotions.map((e) => (
                    <option key={e} value={e}>
                      {cap(e)}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
        </Section>

        <Section id="person" icon={UserRound} title="Person">
          <label className="field">
            <span>Who they are</span>
            <Text value={draft.identity} onChange={set(['identity'])} rows={3} />
          </label>
          <label className="field">
            <span>Personality</span>
            <Text value={draft.personality} onChange={set(['personality'])} rows={3} />
          </label>
        </Section>

        <Section id="facts" icon={ClipboardList} title="Medical facts" hint="The truth. The patient only tells what is asked, as the difficulty allows.">
          {Object.entries(draft.facts || {}).map(([k, v]) => (
            <label key={k} className="field">
              <span>{human(k)}</span>
              <Text value={v} onChange={set(['facts', k])} />
            </label>
          ))}
        </Section>

        <Section id="disclosure" title="What they hide" hint="When each hidden fact comes out, per difficulty.">
          {Object.entries(draft.disclosure || {}).map(([k, v]) => (
            <div key={k} className="disc">
              <h4>{human(k)}</h4>
              <div className="disc-grid">
                {LEVELS.map((l) => (
                  <label key={l} className="field">
                    <span className={`lvl ${l}`}>{cap(l)}</span>
                    <Text value={v?.[l]} onChange={set(['disclosure', k, l])} rows={3} />
                  </label>
                ))}
              </div>
            </div>
          ))}
        </Section>

        <Section id="voice" icon={MessageSquareQuote} title="How they talk" hint="Example lines in their own words. The model copies the tone, not the content.">
          {(draft.voice_examples || []).map((v, i) => (
            <div key={i} className="list-row">
              <Text value={v} onChange={set(['voice_examples', i])} rows={1} />
              <button className="icon-btn" aria-label="Remove line" onClick={() => setDraft((d) => ({ ...d, voice_examples: d.voice_examples.filter((_, j) => j !== i) }))}>
                <X size={16} />
              </button>
            </div>
          ))}
          <button className="ghost-btn small" onClick={() => setDraft((d) => ({ ...d, voice_examples: [...(d.voice_examples || []), ''] }))}>
            <Plus size={14} /> Add a line
          </button>
        </Section>

        <Section id="questions" title="Questions the patient asks" hint="And when they ask them.">
          {(draft.patient_questions || []).map((q, i) => (
            <div key={i} className="pq">
              <Text value={q.q} onChange={set(['patient_questions', i, 'q'])} rows={1} placeholder="Question" />
              <Text value={q.when} onChange={set(['patient_questions', i, 'when'])} rows={1} placeholder="When" />
              <button className="icon-btn" aria-label="Remove question" onClick={() => setDraft((d) => ({ ...d, patient_questions: d.patient_questions.filter((_, j) => j !== i) }))}>
                <X size={16} />
              </button>
            </div>
          ))}
          <button className="ghost-btn small" onClick={() => setDraft((d) => ({ ...d, patient_questions: [...(d.patient_questions || []), { q: '', when: '' }] }))}>
            <Plus size={14} /> Add a question
          </button>
        </Section>

        <Section id="reactions" title="Reactions">
          {Object.entries(draft.reactions || {}).map(([k, v]) => (
            <label key={k} className="field">
              <span>{human(k)}</span>
              <Text value={v} onChange={set(['reactions', k])} />
            </label>
          ))}
        </Section>

        <Section id="sheet" title="Patient sheet" hint="What the student may see on the admission form.">
          <div className="form-grid">
            {['name', 'date_of_birth', 'sex', 'reason_for_visit'].map((k) => (
              <label key={k} className={`field ${k === 'reason_for_visit' ? 'wide' : ''}`}>
                <span>{human(k)}</span>
                <input value={draft.patient_sheet?.[k] ?? ''} onChange={(e) => set(['patient_sheet', k])(e.target.value)} />
              </label>
            ))}
            {Object.entries(draft.patient_sheet?.vitals || {}).map(([k, v]) => (
              <label key={k} className="field">
                <span>{human(k)}</span>
                <input value={v ?? ''} onChange={(e) => set(['patient_sheet', 'vitals', k])(e.target.value)} />
              </label>
            ))}
          </div>
        </Section>

        <Section id="grading" title="Grading checklist" hint="What the report checks. Generated from the case; read-only for now.">
          <button className="ghost-btn small" onClick={() => setGradingOpen((o) => !o)}>
            <ChevronDown size={14} className={gradingOpen ? 'flip' : ''} /> {gradingOpen ? 'Hide' : 'Show'} {draft.rubric?.items?.length ?? 0} items
          </button>
          {gradingOpen && (
            <table className="rubric">
              <thead>
                <tr>
                  <th>Group</th>
                  <th>Item</th>
                  <th>Part</th>
                  <th>Weight</th>
                </tr>
              </thead>
              <tbody>
                {(draft.rubric?.items || []).map((it) => (
                  <tr key={it.id}>
                    <td>{it.group}</td>
                    <td>
                      {it.label}
                      {it.hidden && <span className="tag hidden">hidden fact</span>}
                    </td>
                    <td>{it.part === 'safety' ? <span className="tag safety">red flag</span> : 'history'}</td>
                    <td>{it.weight}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Section>
      </div>

      <div className="rev-bar">
        {warnings?.filter((w) => !w.startsWith('note:')).length > 0 && (
          <span className="rev-warn">{warnings.filter((w) => !w.startsWith('note:')).join(' · ')}</span>
        )}
        {error && <span className="rev-err">{error}</span>}
        <button className="primary-btn" onClick={onSave} disabled={saving || missing}>
          {saving ? <Loader2 size={16} className="spin-icon" /> : <Check size={16} />} Save and continue
        </button>
      </div>
    </div>
  )
}

/* ------------------------------- 4. Face and voice ------------------------------- */

function FaceVoice({ caseId, sex, onDone, onSkip }) {
  const [voices, setVoices] = useState([])
  const [voice, setVoice] = useState('')
  const [faces, setFaces] = useState([])
  const [file, setFile] = useState(null)
  const [preview, setPreview] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const input = useRef(null)

  useEffect(() => {
    listVoices()
      .then((v) => {
        const all = [...(v.elevenlabs || []), ...(v.elevenlabs_library || [])]
        setVoices(all)
        const match = all.find((x) => !sex || !x.gender || x.gender === sex)
        if (match) setVoice(match.id)
      })
      .catch(() => {})
    listFaces()
      .then((ps) => setFaces(ps.map((p) => ({ id: p.id, name: p.name, url: p.emotions?.[p.default_emotion] || p.emotions?.neutral }))))
      .catch(() => {})
  }, [sex])

  useEffect(() => {
    if (!file) return
    const u = URL.createObjectURL(file)
    setPreview(u)
    return () => URL.revokeObjectURL(u)
  }, [file])

  const run = async (fn) => {
    setBusy(true)
    setError('')
    try {
      const r = await fn()
      onDone(r)
    } catch (e) {
      setError(e.status === 422 ? `That photo didn't work: ${e.message}` : e.status === 404 ? 'This option is not available yet.' : e.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="creator-card">
      <h2>Give them a face and a voice</h2>
      <p className="modal-sub">Any photo with one face works: a portrait, a selfie, a frame from a video. It's cropped and animated automatically.</p>

      <div
        className={`drop ${preview ? 'has' : ''}`}
        onClick={() => input.current?.click()}
        onDragOver={(e) => e.preventDefault()}
        onDrop={(e) => {
          e.preventDefault()
          const f = e.dataTransfer.files?.[0]
          if (f?.type.startsWith('image/')) setFile(f)
        }}
        role="button"
        tabIndex={0}
      >
        {preview ? <img src={preview} alt="Selected photo" /> : (
          <>
            <Upload size={26} />
            <strong>Drop a photo here</strong>
            <span>or click to choose one</span>
          </>
        )}
        <input ref={input} type="file" accept="image/*" hidden onChange={(e) => e.target.files?.[0] && setFile(e.target.files[0])} />
      </div>

      {voices.length > 0 && (
        <label className="field">
          <span>Voice</span>
          <select value={voice} onChange={(e) => setVoice(e.target.value)}>
            {voices.map((v) => (
              <option key={v.id} value={v.id}>
                {v.name}
                {v.description ? ` · ${v.description}` : ''}
              </option>
            ))}
          </select>
        </label>
      )}

      {faces.length > 0 && (
        <div className="existing">
          <span className="sub">No photo? Use an existing face:</span>
          <div className="existing-faces">
            {faces.map((f) => (
              <button key={f.id} disabled={busy} onClick={() => run(() => setExistingFace(caseId, f.id, voice))} title={`Use ${f.name}'s face`}>
                <img src={f.url} alt="" />
                <span>{f.name}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      {error && <p className="talk-error">{error}</p>}
      <div className="creator-foot">
        <button className="ghost-btn" onClick={onSkip} disabled={busy}>
          Skip for now
        </button>
        <button className="primary-btn" disabled={!file || busy} onClick={() => run(() => uploadPhoto(caseId, file, voice))}>
          {busy ? <Loader2 size={16} className="spin-icon" /> : <Camera size={16} />} Use this photo
        </button>
      </div>
    </div>
  )
}

/* ---------------------------------- 5. Try it ---------------------------------- */

function TryIt({ saved, face, onPlay }) {
  const [level, setLevel] = useState('medium')
  const [test, setTest] = useState(null) // {status, result}
  const runTest = async () => {
    setTest({ status: 'running' })
    try {
      const { job } = await startSelftest(saved.id)
      const r = await pollUntilDone(() => pollSelftest(job), setTest, { ms: 2500 })
      setTest(r)
    } catch (e) {
      setTest({ status: 'error', error: e.message })
    }
  }
  const res = test?.result
  return (
    <div className="creator-card ready">
      <div className="ready-head">
        {face ? <img src={face} alt="" className="case-face" /> : <div className="case-face empty"><UserRound size={34} /></div>}
        <div>
          <p className="eyebrow">Saved</p>
          <h2>{saved.title}</h2>
          {saved.warnings?.filter((w) => !w.startsWith('note:')).length > 0 && (
            <p className="rev-warn">{saved.warnings.filter((w) => !w.startsWith('note:')).join(' · ')}</p>
          )}
        </div>
      </div>

      <div className="selftest">
        <div>
          <strong>
            <FlaskConical size={16} /> Self-test
          </strong>
          <p className="sub">A test student interviews the patient and checks they stay in character and follow the case. About 1–2 minutes. New cases are for practice until they pass.</p>
        </div>
        {!test && (
          <button className="ghost-btn" onClick={runTest}>
            Run test
          </button>
        )}
        {test?.status === 'running' && (
          <span className="sub">
            <Loader2 size={14} className="spin-icon" /> Testing…
          </span>
        )}
        {test?.status === 'error' && <span className="rev-err">{test.error || 'The test failed to run.'}</span>}
        {test?.status === 'done' && res && (
          <div className={`test-result ${res.ok === false || res.fails?.length || res.judge_problems?.length ? 'bad' : 'good'}`}>
            {res.ok === false || res.fails?.length || res.judge_problems?.length ? <AlertTriangle size={16} /> : <BadgeCheck size={16} />}
            <strong>{res.ok === false ? 'Needs another look before it can be used in exams' : 'Passed: this case can also be used in exams'}</strong>
            <span>
              {res.turns} questions · {res.fails?.length || 0} rule problems · {res.judge_problems?.length || 0} judge notes · replies {(res.median_ms / 1000).toFixed(1)} s
            </span>
            {[...(res.fails || []), ...(res.judge_problems || [])].slice(0, 4).map((p, i) => (
              <small key={i}>{typeof p === 'string' ? p : p.detail || p.label || JSON.stringify(p)}</small>
            ))}
          </div>
        )}
      </div>

      <div className="creator-foot">
        <div className="seg" role="radiogroup" aria-label="Difficulty">
          {LEVELS.map((l) => (
            <button key={l} role="radio" aria-checked={level === l} className={level === l ? 'on' : ''} onClick={() => setLevel(l)}>
              {cap(l)}
            </button>
          ))}
        </div>
        <button className="primary-btn" onClick={() => onPlay(level)}>
          Start practice <ArrowRight size={16} />
        </button>
      </div>
    </div>
  )
}

/* ---------------------------------- the flow ---------------------------------- */

const EMPTY = { diagnosis: '', age: '', sex: 'female', name: '', occupation: '', personality: '', hidden_fact: '', notes: '' }

export default function CaseCreator({ onBack, onPlay, demoDraft }) {
  const [step, setStep] = useState(demoDraft ? 2 : 0)
  const [form, setForm] = useState(EMPTY)
  const [job, setJob] = useState(null)
  const [tick, setTick] = useState({})
  const [draft, setDraft] = useState(demoDraft ?? null)
  const [saved, setSaved] = useState(null)
  const [face, setFace] = useState(null)
  const [avatar, setAvatar] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const abort = useRef(null)

  useEffect(() => () => abort.current?.abort(), [])
  useEffect(() => {
    window.scrollTo(0, 0)
  }, [step])

  const beginDraft = async (f) => {
    setForm(f)
    setError('')
    setBusy(true)
    try {
      const { job } = await startDraft(f)
      setJob(job)
      setTick({ status: 'running', elapsed_sec: 0 })
      setStep(1)
      abort.current = new AbortController()
      const r = await pollUntilDone(() => pollDraft(job), setTick, { signal: abort.current.signal })
      if (r.status === 'done') {
        setDraft(r.case)
        setStep(2)
      }
    } catch (e) {
      if (e.name !== 'AbortError') {
        setError(e.message)
        if (step === 0) setStep(0)
      }
    } finally {
      setBusy(false)
    }
  }

  const save = async () => {
    setBusy(true)
    setError('')
    try {
      const r = await saveCase(draft)
      setSaved(r)
      setStep(3)
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  const title = useMemo(() => draft?.title || form.diagnosis, [draft, form.diagnosis])

  return (
    <div className={`page creator ${step === 2 ? 'wide' : ''}`}>
      <nav className="report-nav">
        <button className="ghost-btn" onClick={onBack}>
          <ArrowLeft size={16} /> Practice
        </button>
        <Stepper step={step} />
      </nav>

      {step === 2 && (
        <header className="report-head">
          <p className="eyebrow">Check the draft</p>
          <h1>{title}</h1>
          <p className="modal-sub">Read it like a tutor would: change anything that's medically off or doesn't sound like a real person.</p>
        </header>
      )}

      {step === 0 && <Describe initial={form} onSubmit={beginDraft} busy={busy} error={error} />}
      {step === 1 && (
        <Drafting
          elapsed={tick.elapsed_sec}
          stage={tick.stage}
          progress={tick.progress}
          error={tick.status === 'error' ? tick.error || 'Drafting failed.' : error}
          onRetry={() => beginDraft(form)}
          onBack={() => setStep(0)}
        />
      )}
      {step === 2 && draft && <Review draft={draft} setDraft={setDraft} onSave={save} saving={busy} error={error} warnings={saved?.warnings} />}
      {step === 3 && saved && (
        <FaceVoice
          caseId={saved.id}
          sex={draft?.patient_sheet?.sex || form.sex}
          onDone={(r) => {
            setFace(r.face_url || null)
            setAvatar(r.avatar || r.patient || saved.id)
            setStep(4)
          }}
          onSkip={() => setStep(4)}
        />
      )}
      {step === 4 && saved && (
        <TryIt saved={saved} face={face} onPlay={(level) => onPlay({ id: saved.id, title: saved.title, avatar }, level)} />
      )}
    </div>
  )
}
