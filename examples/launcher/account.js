// Sign-in and device management for invited players. Credentials stay in
// HttpOnly cookies. Invite codes arrive in the URL fragment, which never
// reaches the server's logs, and are removed from the address bar at once.
import {notify, openSession, signedOut} from './session.js'

const $ = selector => document.querySelector(selector)
const failures = {
  expired: 'This sign-in expired or started in another browser. Try again.',
  cancelled: 'Sign-in was cancelled.',
  provider: 'The sign-in could not be verified. Try again.',
  uninvited: 'This account hasn\u2019t been invited. Ask the host for an invite link.',
  used: 'This invite was already used. Sign in with the account that used it.',
  enrolled: 'This account is already registered. To join as a new player, reopen the invite and choose a different account. Returning players can sign in below.',
  invite: 'This invite link is no longer valid. Ask for a new one.',
  revoked: 'This account no longer has access.',
  storage: 'Private storage is unavailable. Ask the host to check it and try again.',
  mismatch: 'Confirm with the same account you used to sign in.',
  signedout: 'You were signed out of this tab. Sign in again to continue.',
  verify: 'Could not check this sign-in. Check your connection before continuing.'
}

async function post(path, body, csrf) {
  const response = await fetch(path, {
    method:'POST', cache:'no-store', signal:AbortSignal.timeout(15000),
    headers:{'Content-Type':'application/json', ...(csrf ? {'X-Virtax-CSRF':csrf} : {})},
    body:JSON.stringify(body)
  })
  let result = {}
  try { result = await response.json() } catch {}
  if (!response.ok) {
    const error = new Error(result.error || 'Something went wrong. Try again.')
    error.reauth = !!result.reauth
    error.status = response.status
    throw error
  }
  return result
}

function show(element, text) {
  element.textContent = text
  element.hidden = !text
}

async function signinPage() {
  const account = new URLSearchParams(location.search).get("account") === "1"
  const invitationPage = location.pathname === '/invite'
  let invite = null
  if (invitationPage && location.hash.length > 1) {
    const fragment = location.hash.slice(1)
    history.replaceState(null, '', '/invite')
    // Even a truncated escape must be cleared before showing the error.
    try { invite = decodeURIComponent(fragment) } catch {}
  }
  const params = new URLSearchParams(location.search)
  const problem = failures[params.get('error')] || ''
  if (params.has('error')) history.replaceState(null, '', location.pathname)
  show($('#problem'), problem)
  $('#invited').hidden = !invite
  $('#intro').hidden = !!invite
  if (invitationPage && !invite && !problem) {
    show($('#problem'), 'Open the whole invite link you received, or sign in if you already accepted it.')
  }
  // A different player may now have a valid cookie in another tab.
  if (!invitationPage && !problem) {
    const current = await fetch('/account/session', {cache:'no-store'})
    if (current.ok) return location.replace(account ? '/account' : '/')
  }
  $('#start').onclick = async () => {
    $('#start').disabled = true
    show($('#problem'), '')
    try {
      const {url} = await post('/account/start', {remember:$('#remember').checked, account, ...(invite ? {invite} : {})})
      invite = null
      location.assign(url)
    } catch (error) {
      show($('#problem'), error.message)
      $('#start').disabled = false
    }
  }
}

function when(seconds) {
  return new Date(seconds * 1000).toLocaleString([], {dateStyle:'medium', timeStyle:'short'})
}

async function accountPage() {
  const me = await openSession()
  if (!me) return
  const status = $('#status')
  $('#name').textContent = me.name
  $('#thisDevice').textContent = me.remembered ?
    'This device is remembered until ' + when(me.expires) + ' unless you sign out.' :
    'This is a temporary sign-in. It ends when you close the browser.'
  if (new URLSearchParams(location.search).has('confirmed')) {
    history.replaceState(null, '', '/account')
    status.textContent = 'Confirmed. You can now manage devices for the next 10 minutes.'
  }
  async function confirm(error) {
    if (!error.reauth && (error.status === 401 || error.status === 403)) return signedOut()
    if (!error.reauth) return status.textContent = error.message
    status.textContent = 'Sign in again to confirm this change.'
    const again = document.createElement('button')
    again.className = 'accent'
    again.textContent = 'Confirm it\u2019s you'
    again.onclick = async () => {
      try {
        const {url} = await post('/account/start', {reauth:true}, me.csrf)
        location.assign(url)
      } catch (failure) { status.textContent = failure.message }
    }
    status.append(' ', again)
    again.focus()
  }
  async function signOut(everywhere = false) {
    const path = everywhere ? '/account/signout-everywhere' : '/account/signout'
    try {
      const reply = await post(path, {}, me.csrf)
      if (reply.ok !== true) throw new Error()
      notify()
      location.replace('/signin')
    } catch (error) {
      if (error.reauth) return confirm(error)
      status.textContent = 'Could not confirm sign-out. Keep this browser private. Try again or remove this device from another trusted browser.'
      status.scrollIntoView({block:'nearest'})
    }
  }
  $('#signout').onclick = () => signOut()
  $('#everywhere').onclick = () => signOut(true)
  function render({devices}) {
    $('#devices').replaceChildren(...devices.map(device => {
      const row = document.createElement('li')
      const label = document.createElement('span')
      label.textContent = device.name + (device.current ? ' (this device)' : '') +
        ' · ' + (device.remembered ? 'remembered' : 'temporary') + ' · last used ' + when(device.seen)
      const remove = document.createElement('button')
      remove.textContent = device.current ? 'Sign out' : 'Remove'
      remove.setAttribute('aria-label', (device.current ? 'Sign out of ' : 'Remove ') + device.name)
      remove.onclick = async () => {
        if (device.current) return signOut()
        try {
          const next = await post('/account/devices/remove', {id:device.id}, me.csrf)
          status.textContent = 'Removed ' + device.name + '.'
          render(next)
        } catch (error) { confirm(error) }
      }
      row.append(label, remove)
      return row
    }))
  }
  async function refreshDevices() {
    try {
      const reply = await fetch('/account/devices', {cache:'no-store', headers:{'X-Virtax-CSRF':me.csrf}})
      if (reply.status === 401 || reply.status === 403) return signedOut()
      if (!reply.ok) throw new Error()
      render(await reply.json())
    } catch {
      status.textContent = 'Could not load your devices. Check your connection and reload this page.'
    }
  }
  await refreshDevices()
  if (me.pairing) {
    const codeInput = $('#pairCode')
    let code = ''
    $('#pairing').hidden = false
    function resetPairing() {
      code = codeInput.value = $('#compareCode').textContent = ''
      $('#pairEntry').hidden = false
      $('#consent').hidden = true
    }
    window.addEventListener('pagehide', resetPairing)
    $('#review').onclick = async () => {
      const raw = codeInput.value.trim().toUpperCase().replace('-', '')
      if (!/^[A-Z]{8}$/.test(raw)) {
        status.textContent = 'Enter the eight letters shown on your desktop.'
        return codeInput.focus()
      }
      const value = raw.slice(0, 4) + '-' + raw.slice(4)
      $('#review').disabled = true
      codeInput.disabled = true
      try {
        const review = await post('/account/pair', {code:value}, me.csrf)
        status.textContent = ''
        code = value
        codeInput.value = ''
        $('#compareCode').textContent = value
        $('#access').textContent = 'This desktop can play games, move a running game, update favorites and manage game saves as ' + me.name + '.'
        $('#duration').textContent = review.remember ?
          'Trust this desktop for up to 30 days. Only pair a device you control. Remove it here at any time.' :
          'Temporary access ends when the app signs out, after 2 hours without use or after 12 hours in total.'
        $('#pairEntry').hidden = true
        $('#consent').hidden = false
        $('#deny').focus()
      } catch (error) {
        resetPairing()
        confirm(error)
      } finally {
        $('#review').disabled = codeInput.disabled = false
      }
    }
    codeInput.onkeydown = event => {
      if (event.key === 'Enter') $('#review').click()
    }
    const decide = async approve => {
      if (!code) return
      const value = code
      resetPairing()
      try {
        await post('/account/pair', {code:value, approve}, me.csrf)
        status.textContent = approve ? 'Approved. Return to your desktop to finish pairing.' : 'Access denied.'
        if (approve) setTimeout(refreshDevices, 6500)
      } catch (error) { confirm(error) }
    }
    $('#approve').onclick = () => decide(true)
    $('#deny').onclick = () => decide(false)
    $('#switch').onclick = async () => {
      resetPairing()
      try {
        const {url} = await post('/account/start', {choose:true, account:true}, me.csrf)
        location.assign(url)
      } catch (error) { confirm(error) }
    }
  }
}

if ($('#signin')) {
  // Opening another invite link in this tab only changes the fragment.
  // Reload so it is read once and removed from the address bar again.
  window.addEventListener('hashchange', () => { if (location.hash.length > 1) location.reload() })
  signinPage()
} else accountPage()
