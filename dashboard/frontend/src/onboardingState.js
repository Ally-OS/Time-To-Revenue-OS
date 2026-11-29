// Pure helpers for the owner onboarding page. No network, no storage: everything shown comes from /api/onboarding/status.
export const STEP_HELP = {
  account: 'Confirm who you are and that David can work for you.',
  company: 'Tell us the basics. You can change them later.',
  sources: 'We read your public website and any files you choose. Nothing leaves your installation.',
  interview: 'A few plain questions. Answer here, or tell David and confirm what he noted.',
  review: 'Check what we understood. Nothing is used until you approve it.',
  connections: 'Optional. Connect mail, calendar or files when you are ready.',
  deliverable: 'A held package in your brand. Nothing is sent or published.',
}

export const STATE_LABEL = { done: 'Done', todo: 'To do', blocked: 'Needs attention', working: 'In progress', deferred: 'Skipped for now' }

export const COLOUR_FIELDS = [
  { key: 'brand.primary', label: 'Main brand colour' },
  { key: 'brand.accent', label: 'Accent colour (optional)' },
  { key: 'brand.ink', label: 'Text colour' },
  { key: 'brand.paper', label: 'Background colour' },
]

export const FACT_LABEL = {
  company_name: 'Business name', positioning: 'Short public description', 'brand.primary': 'Main brand colour', 'brand.accent': 'Accent colour',
  'brand.ink': 'Text colour', 'brand.paper': 'Background colour', 'brand.muted': 'Muted colour', 'brand.rule': 'Line colour',
  'brand.heading_font': 'Heading font', 'brand.body_font': 'Body font', services: 'Services',
}

export const HEX = /^#[0-9a-fA-F]{6}$/
export const MAX_UPLOAD = 8 * 1024 * 1024
export const UPLOAD_TYPES = /\.(txt|md|markdown|html?|pdf|png|jpe?g)$/i

export const stateLabel = state => STATE_LABEL[state] || 'To do'

export function currentStep(status) {
  if (!status) return null
  return status.next_step || (status.steps || []).find(step => step.state !== 'done' && step.required)?.id || null
}

export function progress(status) {
  const steps = (status?.steps || []).filter(step => step.required)
  const done = steps.filter(step => step.state === 'done').length
  return { done, total: steps.length, percent: steps.length ? Math.round(done / steps.length * 100) : 0 }
}

// Values the owner still has to confirm: found on the website or a file, or noted by David, and not yet chosen.
export function toConfirm(status) {
  const out = []
  for (const [key, fact] of Object.entries(status?.facts || {})) {
    if (fact.status === 'observed') out.push({ key, label: FACT_LABEL[key] || key, value: fact.candidates?.[0]?.value || '', origin: fact.candidates?.[0]?.origin })
  }
  for (const item of status?.interview || []) {
    if (item.status === 'observed') out.push({ key: item.key, label: item.prompt, value: item.candidates?.[0]?.value || '', origin: item.candidates?.[0]?.origin })
  }
  return out
}

export const conflictRows = status => (status?.conflicts || []).map(key => {
  const fact = status.facts?.[key]
  return { key, label: FACT_LABEL[key] || key, candidates: fact?.candidates || [] }
})

export function sourceLabel(candidate) {
  const names = (candidate?.sources || []).map(source => source.source).filter(Boolean)
  return [...new Set(names)].slice(0, 2).join(' and ') || 'Unknown source'
}

export function canBuildPreview(status) {
  return !!status && !status.review && !(status.brand?.missing || []).length && !(status.conflicts || []).length
}

export function canApprove(status) {
  const preview = status?.brand?.preview
  const blocking = status?.brand?.readiness?.blocking || []
  return !!(preview && preview.status === 'candidate' && status.brand.candidate === preview.revision && status.hlp?.candidate && !blocking.length
    && !(status.conflicts || []).length && !(status.review_blockers || []).length && !status.review)
}

export function approvalSummary(status) {
  const blocking = status?.brand?.readiness?.blocking || []
  const reasons = [...(status?.review_blockers || []), ...(status?.brand?.missing || []).map(item => `Provide ${item}.`), ...blocking]
  return { ready: canApprove(status), reasons }
}

export function checkUpload(file) {
  if (!file) return 'Choose a file.'
  if (!UPLOAD_TYPES.test(file.name || '')) return 'Use a text, Markdown, HTML, PDF, PNG or JPEG file.'
  if (file.size > MAX_UPLOAD) return 'That file is larger than 8 MB.'
  if (file.size === 0) return 'That file is empty.'
  return ''
}

export function errorText(error) {
  const detail = error?.detail
  if (detail && typeof detail === 'object' && detail.message) return detail.message
  return error?.message || 'Something went wrong. Nothing was changed.'
}

export function deliverableLinks(deliverable) {
  if (deliverable?.state !== 'ready') return []
  const rank = name => (name.endsWith('.pdf') ? 0 : name.startsWith('cover') ? 1 : name.endsWith('.md') ? 2 : 3)
  return [...(deliverable.files || [])].filter(file => file.href === `/api/david/jobs/${deliverable.job_id}/artifacts/${file.name}`)
    .sort((a, b) => rank(a.name) - rank(b.name) || a.name.localeCompare(b.name))
}

export const isImage = name => /\.(png|jpe?g)$/i.test(name)
export const shortHash = value => (value ? String(value).slice(0, 8) : '')
export const needsPolling = status => !!status && !!(status.sources?.counts?.pending > 0 || status.deliverable?.state === 'working' || status.intake_running)

export const draftKey = key => `aos.onboarding.draft.v1.${key}`

// First-run banner on Company Home: shown while setup is unfinished, and never to an installation whose company is already configured
// and that has not started onboarding.
export function showSetupBanner(setup) {
  const onboarding = setup?.onboarding
  return !!onboarding && !onboarding.complete && (onboarding.started || setup.company_configured === false)
}
