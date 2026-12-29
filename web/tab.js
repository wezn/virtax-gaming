// A blocked or full sessionStorage must never prevent a pass from opening.
// The fallback has exactly this page's lifetime. Never put a ticket back in a URL.
const memory = new Map()
export const tab = {
  temporary: false,
  getItem(key) {
    if (!memory.has(key)) {
      try {
        memory.set(key, window.sessionStorage.getItem(key))
      } catch {
        this.temporary = true
      }
    }
    return memory.get(key) ?? null
  },
  setItem(key, value) {
    memory.set(key, value)
    try {
      window.sessionStorage.setItem(key, value)
    } catch {
      this.temporary = true
    }
  },
  removeItem(key) {
    memory.set(key, null)
    try {
      window.sessionStorage.removeItem(key)
    } catch {
      this.temporary = true
    }
  },
}
