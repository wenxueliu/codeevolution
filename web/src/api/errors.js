import { t } from '../i18n.js'

const STATUS_MESSAGES = {
  400: '请求参数有误。',
  401: '请求未授权，请检查服务配置。',
  403: '没有执行该操作的权限。',
  404: '请求的资源不存在，可能已被移除。',
  409: '操作与当前状态冲突，请刷新后重试。',
  422: '请求参数有误。',
  429: '请求过于频繁，请稍后重试。',
}

export function isAbortError(error) {
  return error?.name === 'AbortError' || /Request cancelled/.test(String(error?.message || ''))
}

export function isNetworkError(error) {
  const status = Number(error?.status || 0)
  return status === 0 && !isAbortError(error)
    && /network request failed|failed to fetch|load failed/i.test(String(error?.message || ''))
}

/**
 * Turn an API/fetch error into a localized sentence a user can act on.
 * The backend detail is kept after the friendly text so debugging is not lost.
 */
export function errorMessage(error, fallback = '') {
  const raw = String(error?.message || '').trim()
  const status = Number(error?.status || 0)
  let friendly = ''
  if (isAbortError(error)) friendly = t('请求已取消。')
  else if (isNetworkError(error)) friendly = t('无法连接到服务，请检查服务是否已启动或网络是否正常。')
  else if (STATUS_MESSAGES[status]) friendly = t(STATUS_MESSAGES[status])
  else if (status >= 500) friendly = t('服务内部错误，请稍后重试。')
  if (!friendly) return raw || fallback
  if (!raw || raw === friendly) return friendly
  return `${friendly} ${raw}`
}
