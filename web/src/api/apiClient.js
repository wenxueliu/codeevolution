export class HttpError extends Error {
  constructor(message, { status = 0, url = '', body = null, cause = null } = {}) {
    super(message, { cause })
    this.name = 'HttpError'
    this.status = status
    this.url = url
    this.body = body
  }
}

export function encodeQuery(values = {}) {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== null && value !== '') query.set(key, String(value))
  }
  return query.toString()
}

function describeErrorDetail(body, response) {
  const detail = body?.detail ?? body?.error?.message ?? body?.error?.code ?? body?.message
  if (Array.isArray(detail)) {
    const parts = detail.map((item) => {
      if (typeof item === 'string') return item
      const location = Array.isArray(item?.loc) ? item.loc.join('.') : ''
      return [location, item?.msg].filter(Boolean).join(': ')
    }).filter(Boolean)
    if (parts.length) return parts.join('; ')
  }
  if (detail && typeof detail === 'object') {
    try { return JSON.stringify(detail) } catch { /* ignore unserialisable detail */ }
  }
  if (typeof detail === 'string' && detail.trim()) return detail
  return response.statusText || 'Request failed'
}

export function createApiClient(fetchAdapter = globalThis.fetch) {
  if (typeof fetchAdapter !== 'function') throw new TypeError('A fetch adapter is required')

  async function request(path, { query, ...options } = {}) {
    const suffix = encodeQuery(query)
    const url = suffix ? `${path}${path.includes('?') ? '&' : '?'}${suffix}` : path
    let response
    try {
      response = await fetchAdapter(url, options)
    } catch (cause) {
      const message = cause?.name === 'AbortError'
        ? `Request cancelled: ${url}`
        : `Network request failed: ${url}`
      throw new HttpError(message, { url, cause })
    }
    let body
    try {
      const contentType = response.headers?.get?.('content-type') || ''
      if (response.status === 204 || response.status === 205) {
        body = null
      } else if (contentType.includes('application/json')) {
        body = await response.json()
      } else if (typeof response.text === 'function') {
        body = await response.text()
      } else {
        body = null
      }
    } catch (cause) {
      throw new HttpError('Response could not be read', { status: response.status, url, cause })
    }
    if (!response.ok) {
      throw new HttpError(describeErrorDetail(body, response), { status: response.status, url, body })
    }
    return body
  }

  return {
    get(path, query) { return request(path, { query }) },
    delete(path) { return request(path, { method: 'DELETE' }) },
    request,
  }
}

export const apiClient = createApiClient()
