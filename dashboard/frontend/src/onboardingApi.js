// Owner onboarding requests. Same-origin only; the server decides who the owner is. Credentials never enter the browser.
import { connectionRequest } from './connectionsApi'

const base = '/api/onboarding'

export const getOnboarding = (checkModel = false) => connectionRequest(`${base}/status${checkModel ? '?check_model=true' : ''}`)
export const saveProfile = body => connectionRequest(`${base}/profile`, body)
export const readWebsite = (url = '') => connectionRequest(`${base}/website`, { url })
export const answerQuestion = (key, value) => connectionRequest(`${base}/answer`, { key, value })
export const chooseValue = (key, candidate_id) => connectionRequest(`${base}/choose`, { key, candidate_id })
export const confirmValues = (keys = null) => connectionRequest(`${base}/confirm`, { keys })
export const skipItem = item => connectionRequest(`${base}/defer`, { item })
export const buildCandidates = () => connectionRequest(`${base}/candidates`, {})
export const approveReview = (brand_revision, hlp_revision) => connectionRequest(`${base}/approve`, { brand_revision, hlp_revision })
export const makeFirstPackage = () => connectionRequest(`${base}/deliverable`, {})
export const resumeIntake = () => connectionRequest(`${base}/intake`, {})

export function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(Error('That file could not be read.'))
    reader.onload = () => resolve(String(reader.result).split(',', 2)[1] || '')
    reader.readAsDataURL(file)
  })
}

export const uploadSource = async file => connectionRequest(`${base}/upload`, { filename: file.name, content_base64: await fileToBase64(file) })
export const attachLogo = async (file, rights, provenance) =>
  connectionRequest(`${base}/asset`, { role: 'logo', filename: file.name, content_base64: await fileToBase64(file), rights, provenance })
export const useWebsiteLogo = (candidate_url, rights, provenance) =>
  connectionRequest(`${base}/asset`, { role: 'logo', candidate_url, rights, provenance })
