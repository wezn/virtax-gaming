// Preserve the original origin-scoped keys. Browsers can reject reads as well
// as writes. Retain only changed preferences for this page if storage fails.
const pending = new Map()
let blocked = false

export function saved(key) {
  if (pending.has(key)) return pending.get(key)
  try { return localStorage.getItem('virtax-' + key) }
  catch { blocked = true; return null }
}

export function remember(key, value) {
  try {
    if (value == null) localStorage.removeItem('virtax-' + key)
    else localStorage.setItem('virtax-' + key, value)
    pending.delete(key)
  } catch {
    pending.set(key, value)
  }
}

export function temporary() { return blocked || pending.size > 0 }
