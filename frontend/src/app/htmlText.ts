/**
 * @fileoverview React 帮助文本展示前的 HTML 纯文本化。
 */
const PLAIN_TEXT_CACHE_LIMIT = 500
const plainTextCache = new Map<string, string>()

/**
 * 将仅用于 React 文本节点展示的 HTML 帮助文本转换为纯文本。
 *
 * 纯文本直接短路返回；含 HTML 的文案走有界缓存避免渲染时重复创建 DOMParser。
 * 浏览器环境使用 DOMParser 读取 textContent；SSR / Node 环境没有 DOMParser 时
 * 直接返回原字符串，由 React 文本节点负责转义。该函数不承担 HTML 清洗职责。
 */
export function htmlToPlainText(value: string): string {
  if (!value || (!value.includes('<') && !value.includes('&')) || typeof DOMParser === 'undefined') return value
  const cached = plainTextCache.get(value)
  if (cached !== undefined) return cached
  const document = new DOMParser().parseFromString(value, 'text/html')
  const text = document.body.textContent ?? ''
  if (plainTextCache.size >= PLAIN_TEXT_CACHE_LIMIT) plainTextCache.clear()
  plainTextCache.set(value, text)
  return text
}
