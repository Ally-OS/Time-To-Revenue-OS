import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowRight, Check, CircleAlert, Loader2 } from 'lucide-react'
import {
  answerQuestion, approveReview, attachLogo, buildCandidates, chooseValue, confirmValues, getOnboarding, makeFirstPackage,
  readWebsite, saveProfile, skipItem, uploadSource, useWebsiteLogo,
} from '../onboardingApi'
import {
  COLOUR_FIELDS, STEP_HELP, approvalSummary, canBuildPreview, checkUpload, conflictRows, currentStep, deliverableLinks, draftKey,
  errorText, isImage, needsPolling, progress, shortHash, sourceLabel, stateLabel, toConfirm,
} from '../onboardingState'
import './Onboarding.css'

const COUNTRIES = [['GB', 'United Kingdom'], ['IE', 'Ireland'], ['US', 'United States'], ['CA', 'Canada'], ['AU', 'Australia'], ['NZ', 'New Zealand'],
  ['DE', 'Germany'], ['FR', 'France'], ['NL', 'Netherlands'], ['ES', 'Spain'], ['IT', 'Italy'], ['ZA', 'South Africa'], ['IN', 'India'], ['SG', 'Singapore']]
const ZONES = ['Europe/London', 'Europe/Dublin', 'Europe/Paris', 'Europe/Berlin', 'America/New_York', 'America/Chicago', 'America/Denver', 'America/Los_Angeles',
  'America/Toronto', 'Australia/Sydney', 'Australia/Perth', 'Pacific/Auckland', 'Africa/Johannesburg', 'Asia/Kolkata', 'Asia/Singapore', 'UTC']

const readDraft = key => { try { return window.sessionStorage.getItem(draftKey(key)) || '' } catch { return '' } }
const writeDraft = (key, value) => { try { value ? window.sessionStorage.setItem(draftKey(key), value) : window.sessionStorage.removeItem(draftKey(key)) } catch { /* optional convenience */ } }

function useOnboarding() {
  const [status, setStatus] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const alive = useRef(true)
  const refresh = useCallback(async (checkModel = false) => {
    try {
      const next = await getOnboarding(checkModel)
      if (alive.current) { setStatus(next); setError('') }
      return next
    } catch (e) { if (alive.current) setError(errorText(e)) }
    return null
  }, [])
  useEffect(() => { alive.current = true; refresh(); return () => { alive.current = false } }, [refresh])
  useEffect(() => {
    if (!needsPolling(status)) return undefined
    const timer = window.setInterval(() => refresh(), 4000)
    return () => window.clearInterval(timer)
  }, [status, refresh])
  const act = useCallback(async (label, action, done = '') => {
    setBusy(label); setError(''); setNotice('')
    try { const result = await action(); await refresh(); if (done) setNotice(done); return result }
    catch (e) { setError(errorText(e)); return null }
    finally { if (alive.current) setBusy('') }
  }, [refresh])
  return { status, error, busy, notice, refresh, act }
}

const Field = ({ id, label, hint, children }) => <div className="ob-field"><label htmlFor={id}>{label}</label>{children}{hint && <small id={`${id}-hint`}>{hint}</small>}</div>

function StepCard({ step, open, onToggle, children, number }) {
  return (
    <section className={`ob-step ob-${step.state}`} aria-labelledby={`ob-h-${step.id}`} data-step={step.id}>
      <button className="ob-step-head" aria-expanded={open} aria-controls={`ob-b-${step.id}`} onClick={onToggle}>
        <span className="ob-badge" aria-hidden="true">{step.state === 'done' ? <Check size={16} /> : number}</span>
        <span className="ob-step-title"><strong id={`ob-h-${step.id}`}>{step.title}</strong><small>{step.detail}</small></span>
        <span className="ob-state">{stateLabel(step.state)}</span>
      </button>
      {open && <div className="ob-step-body" id={`ob-b-${step.id}`}><p className="ob-help">{STEP_HELP[step.id]}</p>{children}</div>}
    </section>
  )
}

function AccountStep({ status, onCheck, busy }) {
  const model = status.model
  return <>
    <p>{status.steps.find(s => s.id === 'account')?.detail}</p>
    <p>David uses your connected model account for conversation. The forms on this page work without it.</p>
    <p className={`ob-note ${model.state === 'ready' ? 'ok' : model.state === 'not_checked' ? '' : 'warn'}`} role="status">
      {model.state === 'ready' ? 'Model connection is ready.' : model.state === 'not_checked' ? 'Model connection not checked yet.' : model.detail || 'Model connection needs attention.'}
    </p>
    <button onClick={onCheck} disabled={!!busy}>{busy === 'model' ? 'Checking…' : 'Check model connection'}</button>
  </>
}

function CompanyStep({ status, act }) {
  const p = status.profile || {}
  const [form, setForm] = useState({ company_name: p.company_name || '', website: p.website ? p.website.replace(/^https?:\/\//, '').replace(/\/$/, '') : '', no_website: !!p.no_website,
    country: p.country || 'GB', timezone: p.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'Europe/London', industry: p.industry || '' })
  const set = key => event => setForm(f => ({ ...f, [key]: event.target.type === 'checkbox' ? event.target.checked : event.target.value }))
  return <form className="ob-form" onSubmit={event => { event.preventDefault(); act('profile', () => saveProfile(form), 'Business details saved.') }}>
    <Field id="ob-name" label="Business name"><input id="ob-name" value={form.company_name} onChange={set('company_name')} required maxLength={80} autoComplete="organization" /></Field>
    <Field id="ob-site" label="Website" hint="We only read public pages."><input id="ob-site" value={form.website} onChange={set('website')} disabled={form.no_website} inputMode="url" placeholder="example.com" autoComplete="url" /></Field>
    <label className="ob-check"><input type="checkbox" checked={form.no_website} onChange={set('no_website')} /> I do not have a website yet</label>
    <Field id="ob-country" label="Country"><select id="ob-country" value={form.country} onChange={set('country')}>{COUNTRIES.map(([code, name]) => <option key={code} value={code}>{name}</option>)}</select></Field>
    <Field id="ob-zone" label="Time zone" hint="Used for summaries and dates."><select id="ob-zone" value={form.timezone} onChange={set('timezone')}>{[...new Set([form.timezone, ...ZONES])].map(z => <option key={z}>{z}</option>)}</select></Field>
    <Field id="ob-industry" label="What kind of business is it?"><input id="ob-industry" value={form.industry} onChange={set('industry')} required maxLength={80} placeholder="For example: workplace training" /></Field>
    <button type="submit" className="ob-primary">Save and continue</button>
  </form>
}

function SourcesStep({ status, act, busy }) {
  const [problem, setProblem] = useState('')
  const input = useRef(null)
  const src = status.sources
  const onFile = async event => {
    const file = event.target.files?.[0]; event.target.value = ''
    const issue = checkUpload(file)
    setProblem(issue)
    if (!issue) await act('upload', () => uploadSource(file), `${file.name} added.`)
  }
  return <>
    <div className="ob-actions">
      <button onClick={() => act('website', () => readWebsite(''), 'Website read.')} disabled={!!busy || !status.profile?.website}>{busy === 'website' ? 'Reading…' : status.sources.website ? 'Read the website again' : 'Read my website'}</button>
      <button onClick={() => input.current?.click()} disabled={!!busy}>Add a file</button>
      <input ref={input} type="file" hidden onChange={onFile} accept=".txt,.md,.markdown,.html,.htm,.pdf,.png,.jpg,.jpeg" aria-label="Choose a file to add" />
      <button onClick={() => act('skip', () => skipItem('sources'), 'Skipped for now.')} disabled={!!busy}>Skip for now</button>
    </div>
    {!status.profile?.website && <p className="ob-note">Add your website in the previous step to read it.</p>}
    {problem && <p className="ob-note warn" role="alert">{problem}</p>}
    {src.website && <p className="ob-note ok">Read {src.website.pages} page(s) from {src.website.host}.</p>}
    {src.total > 0 && <>
      <p className="ob-count" role="status">{src.counts.ingested} saved to your Brain · {src.counts.pending} waiting · {src.counts.failed} could not be saved yet. You can carry on while this finishes.</p>
      <ul className="ob-list">{src.items.map(item => <li key={item.id}><span>{item.name || item.url}</span><small>{item.kind === 'upload' ? 'Your file' : 'Website page'} · {item.intake}{item.ignored_instructions ? ' · ignored text that tried to give instructions' : ''}</small></li>)}</ul>
    </>}
  </>
}

function InterviewStep({ status, act, busy, navigate }) {
  const [drafts, setDrafts] = useState(() => Object.fromEntries(status.interview.map(i => [i.key, readDraft(i.key)])))
  const save = (key, value) => act('answer:' + key, async () => { await answerQuestion(key, value); writeDraft(key, ''); setDrafts(d => ({ ...d, [key]: '' })) }, 'Answer saved.')
  return <>
    {navigate && <p><button className="ob-link" onClick={() => navigate('cockpit')}>Prefer to talk? Tell David</button>. What he notes appears here for you to confirm.</p>}
    {status.interview.map(item => {
      const id = `ob-q-${item.key}`
      const suggestion = item.status === 'observed' ? item.candidates?.[0] : null
      return <div className="ob-q" key={item.key}>
        <label htmlFor={id}>{item.prompt}{!item.required && <small> (optional)</small>}</label>
        {item.status === 'confirmed' && <p className="ob-answer"><Check size={14} aria-hidden="true" /> {item.value}</p>}
        {suggestion && <p className="ob-note">{suggestion.origin === 'david' ? 'David noted' : 'Found'}: “{suggestion.value}” <button className="ob-link" onClick={() => act('c:' + item.key, () => confirmValues([item.key]), 'Confirmed.')}>Use this</button></p>}
        <textarea id={id} rows={item.key === 'voice_sample' ? 4 : 2} value={drafts[item.key] || ''} maxLength={1200}
          placeholder={item.status === 'confirmed' ? 'Type to replace your answer' : ''}
          onChange={event => { setDrafts(d => ({ ...d, [item.key]: event.target.value })); writeDraft(item.key, event.target.value) }} />
        <div className="ob-actions">
          <button disabled={!!busy || !(drafts[item.key] || '').trim()} onClick={() => save(item.key, drafts[item.key])}>Save answer</button>
          {!item.required && item.status !== 'confirmed' && item.status !== 'deferred' && <button className="ob-link" onClick={() => act('d:' + item.key, () => skipItem(item.key), 'Skipped for now.')}>Skip for now</button>}
        </div>
      </div>
    })}
  </>
}

function ColourInputs({ status, act, busy }) {
  const [values, setValues] = useState({})
  return <fieldset className="ob-colours"><legend>Brand colours</legend>
    <p className="ob-help">Pick the colours your business really uses. Muted and line colours are worked out for readable contrast.</p>
    {COLOUR_FIELDS.map(({ key, label }) => {
      const fact = status.facts[key]
      const shown = values[key] || (fact?.status === 'confirmed' ? fact.value : fact?.status === 'observed' ? fact.candidates[0].value : '')
      return <div className="ob-colour" key={key}>
        <label htmlFor={`ob-c-${key}`}>{label}</label>
        <input id={`ob-c-${key}`} type="color" value={/^#[0-9a-fA-F]{6}$/.test(shown) ? shown : '#888888'} onChange={e => setValues(v => ({ ...v, [key]: e.target.value.toUpperCase() }))} />
        <code>{shown || 'not set'}</code>
        <button disabled={!!busy || !values[key]} onClick={() => act('colour', () => answerQuestion(key, values[key]), 'Colour saved.')}>Save</button>
      </div>
    })}
  </fieldset>
}

function LogoInputs({ status, act, busy }) {
  const [rights, setRights] = useState('')
  const [provenance, setProvenance] = useState('')
  const input = useRef(null)
  const ready = rights && provenance.trim().length > 2
  const logo = status.assets?.logo
  return <fieldset className="ob-logo"><legend>Logo (optional)</legend>
    {logo ? <p className="ob-note ok">Logo saved ({logo.rights}, {logo.provenance}).</p> : <p className="ob-help">Without a logo we use your business name as the masthead. We never invent one.</p>}
    <Field id="ob-rights" label="Your right to use it"><select id="ob-rights" value={rights} onChange={e => setRights(e.target.value)}>
      <option value="">Choose…</option><option value="owned">I own it</option><option value="licensed">I hold a licence</option><option value="owner_approved">I approve its use</option></select></Field>
    <Field id="ob-prov" label="Where it came from" hint="For example: my brand folder, 2024."><input id="ob-prov" value={provenance} onChange={e => setProvenance(e.target.value)} maxLength={120} /></Field>
    <div className="ob-actions">
      <button disabled={!ready || !!busy} onClick={() => input.current?.click()}>Upload a logo</button>
      <input ref={input} type="file" hidden accept=".png,.jpg,.jpeg" aria-label="Choose a logo file" onChange={async e => { const f = e.target.files?.[0]; e.target.value = ''; if (f) await act('logo', () => attachLogo(f, rights, provenance), 'Logo saved.') }} />
      {(status.logo_candidates || []).slice(0, 1).map(url => <button key={url} disabled={!ready || !!busy} onClick={() => act('logo', () => useWebsiteLogo(url, rights, provenance), 'Logo saved.')}>Use the logo from my website</button>)}
    </div>
  </fieldset>
}

function ReviewStep({ status, act, busy }) {
  const pending = toConfirm(status)
  const conflicts = conflictRows(status)
  const preview = status.brand?.preview
  const summary = approvalSummary(status)
  if (status.review) return <p className="ob-note ok">Approved by {status.review.approved_by}. Brand {shortHash(status.review.brand_revision)} and voice {shortHash(status.review.hlp_revision)} are now in use.</p>
  return <>
    {conflicts.map(row => <fieldset className="ob-conflict" key={row.key}><legend>{row.label}: two different answers</legend>
      {row.candidates.map(c => <label key={c.id} className="ob-choice"><input type="radio" name={`c-${row.key}`} onChange={() => act('choose', () => chooseValue(row.key, c.id), 'Choice saved.')} /> <span>{c.value}</span><small>{sourceLabel(c)}</small></label>)}
    </fieldset>)}
    {pending.length > 0 && <div className="ob-confirm"><h3>Is this right?</h3>
      <ul className="ob-list">{pending.map(item => <li key={item.key}><span>{item.label}</span><strong>{item.value}</strong></li>)}</ul>
      <button onClick={() => act('confirm', () => confirmValues(null), 'Confirmed.')} disabled={!!busy}>Yes, these are right</button></div>}
    <ColourInputs status={status} act={act} busy={busy} />
    <LogoInputs status={status} act={act} busy={busy} />
    <div className="ob-actions"><button className="ob-primary" disabled={!!busy || !canBuildPreview(status)}
      onClick={() => act('candidates', buildCandidates, 'Preview ready.')}>{busy === 'candidates' ? 'Preparing…' : 'Show me the brand and voice'}</button></div>
    {status.brand.missing?.length > 0 && <p className="ob-note warn">Still needed for the preview: {status.brand.missing.join(', ')}.</p>}
    {preview && <div className="ob-preview" aria-label="Brand preview">
      <h3>{preview.name}</h3><p>{preview.positioning}</p><p><small>{preview.domain} · {preview.direction}</small></p>
      <div className="ob-swatches">{Object.entries(preview.palette).map(([k, v]) => <span key={k} className="ob-swatch"><i style={{ background: v }} aria-hidden="true" /><code>{v}</code><small>{k === 'olive' ? 'main' : k === 'gold' ? 'accent' : k}</small></span>)}</div>
      {preview.gaps.length > 0 && <ul className="ob-gaps">{preview.gaps.map(g => <li key={g}>{g}</li>)}</ul>}
      {(status.brand.readiness?.blocking || []).map(b => <p className="ob-note warn" key={b} role="alert">{b}</p>)}
      <p><small>Brand version {shortHash(preview.revision)} · voice version {shortHash(status.hlp.candidate)}</small></p>
    </div>}
    {!summary.ready && summary.reasons.length > 0 && <ul className="ob-gaps">{summary.reasons.map(r => <li key={r}>{r}</li>)}</ul>}
    <button className="ob-primary" disabled={!!busy || !summary.ready} onClick={() => act('approve', () => approveReview(status.brand.candidate, status.hlp.candidate), 'Approved. Your brand and voice are saved.')}>
      {busy === 'approve' ? 'Approving…' : 'Approve this brand and voice'}</button>
    <p className="ob-help">Approving saves your business facts to your Brain and lets David use this brand and voice. You can change them later.</p>
  </>
}

function ConnectionsStep({ status, act, busy, navigate }) {
  return <>
    <p>{status.connections.connected.length ? `Connected: ${status.connections.connected.join(', ')}.` : 'Nothing connected yet.'}</p>
    <p>Use accounts that belong to the business only. Skipping does not stop setup; you can connect later in Settings.</p>
    <div className="ob-actions">
      <button onClick={() => navigate('settings')}>Open connections <ArrowRight size={14} aria-hidden="true" /></button>
      {!status.connections.connected.length && !status.connections.deferred && <button onClick={() => act('defer', () => skipItem('connections'), 'Skipped for now.')} disabled={!!busy}>Skip for now</button>}
    </div>
  </>
}

function DeliverableStep({ status, act, busy }) {
  const d = status.deliverable
  const links = deliverableLinks(d)
  return <>
    {d.state === 'not_started' && <button className="ob-primary" onClick={() => act('deliverable', makeFirstPackage, 'Started.')} disabled={!!busy || !status.review}>{status.review ? 'Make my first package' : 'Approve your brand first'}</button>}
    {d.state === 'working' && <p className="ob-note" role="status"><Loader2 size={14} className="ob-spin" aria-hidden="true" /> Preparing your package. This page updates by itself.</p>}
    {['failed', 'unverified', 'lost'].includes(d.state) && <p className="ob-note warn" role="alert">{d.detail || 'The package could not be made.'} {d.failure_class ? `(${d.failure_class})` : ''}
      <button onClick={() => act('deliverable', makeFirstPackage, 'Started.')} disabled={!!busy}>Try again</button></p>}
    {d.state === 'ready' && <>
      <p className="ob-note ok">Ready for your review. Held: nothing has been sent or published. Reference {d.job_id}.</p>
      <div className="ob-files">{links.filter(f => isImage(f.name)).slice(0, 1).map(f => <img key={f.name} src={f.href} alt="First slide of your package" />)}</div>
      <ul className="ob-list">{links.map(f => <li key={f.name}><a href={f.href} target="_blank" rel="noreferrer">{f.name}</a><small>{f.sha256.slice(0, 10)}</small></li>)}</ul>
    </>}
  </>
}

export default function Onboarding({ onNavigate }) {
  const { status, error, busy, notice, refresh, act } = useOnboarding()
  const [open, setOpen] = useState('')
  const initial = useRef(false)
  useEffect(() => { if (status && !initial.current) { initial.current = true; setOpen(currentStep(status) || '') } }, [status])
  if (!status) return <section className="ob-page"><h1>Set up your business assistant</h1>{error ? <p className="ob-note warn" role="alert">{error}</p> : <p role="status">Loading…</p>}</section>
  const p = progress(status)
  const bodies = {
    account: <AccountStep status={status} busy={busy} onCheck={() => act('model', () => refresh(true).then(() => null))} />,
    company: <CompanyStep status={status} act={act} />, sources: <SourcesStep status={status} act={act} busy={busy} />,
    interview: <InterviewStep status={status} act={act} busy={busy} navigate={onNavigate} />, review: <ReviewStep status={status} act={act} busy={busy} />,
    connections: <ConnectionsStep status={status} act={act} busy={busy} navigate={onNavigate} />, deliverable: <DeliverableStep status={status} act={act} busy={busy} />,
  }
  return <section className="ob-page" aria-labelledby="ob-title">
    <h1 id="ob-title">Set up your business assistant</h1>
    <p className="ob-lede">We use your website and the materials you choose, check we understand your services and voice, let you skip connections and let you review first work before it goes anywhere.</p>
    <div className="ob-progress" role="progressbar" aria-valuenow={p.percent} aria-valuemin={0} aria-valuemax={100} aria-label="Setup progress"><span style={{ width: `${p.percent}%` }} /></div>
    <p className="ob-count">{status.complete ? 'Setup complete. Anything skipped can be finished later.' : `${p.done} of ${p.total} essential steps done`}</p>
    <div className="ob-live" role="status" aria-live="polite">{busy ? 'Working…' : notice}</div>
    {error && <p className="ob-note warn" role="alert"><CircleAlert size={14} aria-hidden="true" /> {error}</p>}
    {status.steps.map((step, index) => <StepCard key={step.id} step={step} number={index + 1} open={open === step.id} onToggle={() => setOpen(open === step.id ? '' : step.id)}>{bodies[step.id]}</StepCard>)}
  </section>
}
