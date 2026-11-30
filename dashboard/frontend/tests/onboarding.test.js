import test from 'node:test'
import assert from 'node:assert/strict'
import {
  approvalSummary, canApprove, canBuildPreview, checkUpload, conflictRows, currentStep, deliverableLinks, errorText, needsPolling, progress,
  showSetupBanner, sourceLabel, toConfirm,
} from '../src/onboardingState.js'
import { shellPathForView, shellRouteFromPath, destinationForView } from '../src/shellState.js'

const steps = states => ['account', 'company', 'sources', 'interview', 'review', 'connections', 'deliverable']
  .map((id, i) => ({ id, title: id, required: id !== 'sources' && id !== 'connections', state: states[i] || 'todo', detail: '' }))

test('progress counts only essential steps and resume picks the first open one', () => {
  const status = { next_step: 'interview', steps: steps(['done', 'done', 'done']) }
  assert.deepEqual(progress(status), { done: 2, total: 5, percent: 40 })
  assert.equal(currentStep(status), 'interview')
  assert.equal(currentStep({ steps: steps(['done', 'done', 'done', 'done', 'done', 'deferred', 'done']) }), null)
})

test('only unconfirmed observations and David notes need the owner, and conflicts list every candidate with its source', () => {
  const status = {
    facts: { company_name: { status: 'confirmed', candidates: [{ value: 'A', origin: 'owner' }] },
      'brand.accent': { status: 'conflict', candidates: [{ id: 'x', value: '#2C786C', sources: [{ source: 'website example.com' }] }, { id: 'y', value: '#D95A30', sources: [{ source: 'upload brief.txt' }] }] },
      positioning: { status: 'observed', candidates: [{ value: 'Plain description', origin: 'observed' }] } },
    interview: [{ key: 'services', prompt: 'What do you offer?', status: 'observed', candidates: [{ value: 'Workshops', origin: 'david' }] }, { key: 'goals', prompt: 'Goals', status: 'confirmed' }],
    conflicts: ['brand.accent'],
  }
  assert.deepEqual(toConfirm(status).map(i => [i.key, i.origin]), [['positioning', 'observed'], ['services', 'david']])
  const rows = conflictRows(status)
  assert.equal(rows[0].candidates.length, 2)
  assert.equal(sourceLabel(rows[0].candidates[1]), 'upload brief.txt')
  assert.equal(canBuildPreview({ brand: { missing: [] }, conflicts: ['brand.accent'] }), false)
  assert.equal(canBuildPreview({ brand: { missing: [] }, conflicts: [] }), true)
  assert.equal(canBuildPreview({ brand: { missing: ['main brand colour'] }, conflicts: [] }), false)
})

test('approval needs the exact candidate preview, voice, no blockers, and is not offered twice', () => {
  const ready = { brand: { candidate: 'r1', preview: { revision: 'r1', status: 'candidate' }, readiness: { blocking: [] }, missing: [] }, hlp: { candidate: 'h1' }, conflicts: [], review_blockers: [], review: null }
  assert.equal(canApprove(ready), true)
  assert.equal(canApprove({ ...ready, brand: { ...ready.brand, candidate: 'r2' } }), false)
  assert.equal(canApprove({ ...ready, brand: { ...ready.brand, readiness: { blocking: ['contrast below 4.5:1'] } } }), false)
  assert.equal(canApprove({ ...ready, review: { approved_by: 'owner' } }), false)
  assert.equal(canApprove({ ...ready, hlp: {} }), false)
  const blocked = approvalSummary({ ...ready, review_blockers: ['Answer: goals'], brand: { ...ready.brand, missing: ['text colour'] } })
  assert.equal(blocked.ready, false)
  assert.deepEqual(blocked.reasons, ['Answer: goals', 'Provide text colour.'])
})

test('uploads are checked before sending and errors never leak internals', () => {
  assert.match(checkUpload({ name: 'run.exe', size: 10 }), /Use a text/)
  assert.match(checkUpload({ name: 'a.txt', size: 9 * 1024 * 1024 }), /8 MB/)
  assert.match(checkUpload({ name: 'a.txt', size: 0 }), /empty/)
  assert.equal(checkUpload({ name: 'brief.PDF', size: 100 }), '')
  assert.equal(errorText({ detail: { failure_class: 'review_blocked', message: 'Choose between values.' } }), 'Choose between values.')
  assert.equal(errorText({ message: 'Request failed' }), 'Request failed')
  assert.match(errorText(null), /Nothing was changed/)
})

test('deliverable links come only from the Job that produced them', () => {
  const job = 'AOS-2026-10100'
  const ready = { state: 'ready', job_id: job, files: [{ name: 'captions.md', href: `/api/david/jobs/${job}/artifacts/captions.md` }, { name: 'carousel.pdf', href: `/api/david/jobs/${job}/artifacts/carousel.pdf` },
    { name: 'cover.png', href: '/api/david/jobs/AOS-2026-0001/artifacts/cover.png' }] }
  assert.deepEqual(deliverableLinks(ready).map(f => f.name), ['carousel.pdf', 'captions.md'])
  assert.deepEqual(deliverableLinks({ ...ready, state: 'working' }), [])
})

test('polling continues only while intake or the Job is moving', () => {
  assert.equal(needsPolling({ sources: { counts: { pending: 1 } }, deliverable: { state: 'not_started' } }), true)
  assert.equal(needsPolling({ sources: { counts: { pending: 0 } }, deliverable: { state: 'working' } }), true)
  assert.equal(needsPolling({ sources: { counts: { pending: 0 } }, deliverable: { state: 'ready' } }), false)
})

test('Company Home nags only unfinished setup, never an already configured company that has not started', () => {
  assert.equal(showSetupBanner({ company_configured: false, onboarding: { started: false, complete: false } }), true)
  assert.equal(showSetupBanner({ company_configured: true, onboarding: { started: false, complete: false } }), false)
  assert.equal(showSetupBanner({ company_configured: true, onboarding: { started: true, complete: false } }), true)
  assert.equal(showSetupBanner({ company_configured: false, onboarding: { started: true, complete: true } }), false)
  assert.equal(showSetupBanner(null), false)
})

test('onboarding has a stable path that restores after a reload', () => {
  assert.equal(shellPathForView('onboarding', {}), '/onboarding')
  assert.deepEqual(shellRouteFromPath('/onboarding'), { view: 'onboarding', viewParams: {} })
  assert.equal(destinationForView('onboarding'), 'company-home')
})
