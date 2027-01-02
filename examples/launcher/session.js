// An HttpOnly cookie belongs to the whole browser profile. A tab must
// keep using its original session or leave the private page altogether.
// Send only a wake-up signal between tabs, never an ID or a credential.
let channel
export function notify() { channel?.postMessage('check') }

export async function openSession() {
  const tag = document.querySelector('meta[name=virtax-session]')
  if (!tag?.content) return signedOut()
  const csrf = tag.content
  tag.remove()
  async function check(initial = false) {
    try {
      const reply = await fetch('/account/session', {
        cache:'no-store', headers:{'X-Virtax-CSRF':csrf}, signal:AbortSignal.timeout(10000)
      })
      if (reply.status === 401 || reply.status === 403) return signedOut()
      if (!reply.ok) throw new Error()
      const me = await reply.json()
      if (me.csrf !== csrf) return signedOut()
      document.documentElement.hidden = false
      return me
    } catch {
      // A restored page stays covered until the session can be verified.
      if (initial || document.documentElement.hidden) location.replace('/signin?error=verify')
    }
  }
  const me = await check(true)
  if (!me) return
  if (window.BroadcastChannel) {
    channel = new BroadcastChannel('virtax-session')
    channel.onmessage = () => check()
  }
  window.addEventListener('focus', () => check())
  document.addEventListener('visibilitychange', () => { if (!document.hidden) check() })
  window.addEventListener('pagehide', event => {
    if (event.persisted) document.documentElement.hidden = true
  })
  window.addEventListener('pageshow', event => { if (event.persisted) check() })
  notify()
  return me
}

export function signedOut() {
  document.documentElement.hidden = true
  location.replace('/signin?error=signedout')
}
