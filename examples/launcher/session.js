// An HttpOnly cookie belongs to the whole browser profile. A tab must
// keep using its original session or leave the private page altogether.
// Send only a wake-up signal between tabs, never an ID or a credential.
let channel, leaving = false
export function notify() { channel?.postMessage('check') }

// Only the public sign-in page can look for any existing browser session.
// Private pages always supply the tag from their own original response.
export async function readSession(csrf) {
  const reply = await fetch('/account/session', {
    cache:'no-store', headers:csrf ? {'X-Virtax-CSRF':csrf} : {}, signal:AbortSignal.timeout(10000)
  })
  if (reply.status === 401 || reply.status === 403) return null
  if (!reply.ok) throw new Error()
  const me = await reply.json()
  if (!me?.csrf) throw new Error()
  return csrf && me.csrf !== csrf ? null : me
}

export async function openSession() {
  const tag = document.querySelector('meta[name=virtax-session]')
  if (!tag?.content) return signedOut()
  const csrf = tag.content
  tag.remove()
  async function check(initial = false) {
    try {
      const me = await readSession(csrf)
      if (leaving) return
      if (!me) return signedOut()
      document.documentElement.hidden = false
      return me
    } catch {
      // A restored page stays covered until the session can be verified.
      if (!leaving && (initial || document.documentElement.hidden)) location.replace('/signin?error=verify')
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

export function signedOut(othersUnconfirmed = false) {
  leaving = true
  document.documentElement.hidden = true
  location.replace(othersUnconfirmed ? '/signin?error=otherdevices' : '/signin?error=signedout')
}
