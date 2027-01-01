// Sign-in and device management for invited players. Credentials stay in
// HttpOnly cookies. Invite codes arrive in the URL fragment, which never
// reaches the server's logs, and are removed from the address bar at once.
const $ = selector => document.querySelector(selector)
const failures = {
  expired: 'This sign-in expired or started in another browser. Try again.',
  cancelled: 'Sign-in was cancelled.',
  provider: 'The sign-in could not be verified. Try again.',
  uninvited: 'This account hasn\u2019t been invited. Ask the host for an invite link.',
  used: 'This invite was already used. Sign in with the account that used it.',
  invite: 'This invite link is no longer valid. Ask for a new one.',
  revoked: 'This account no longer has access.',
  mismatch: 'Confirm with the same account you used to sign in.',
  signedout: 'You were signed out on this device. Sign in again to continue.'
}

async function post(path, body, csrf) {
  const response = await fetch(path, {
    method:'POST', cache:'no-store',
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
  let invite = null
  if (location.pathname === '/invite' && location.hash.length > 1) {
    invite = decodeURIComponent(location.hash.slice(1))
    history.replaceState(null, '', '/invite')
  }
  const params = new URLSearchParams(location.search)
  const problem = failures[params.get('error')] || ''
  if (params.has('error')) history.replaceState(null, '', location.pathname)
  show($('#problem'), problem)
  $('#invited').hidden = !invite
  $('#intro').hidden = !!invite
  if (location.pathname === '/invite' && !invite && !problem) {
    show($('#problem'), 'Open the whole invite link you received, or sign in if you already accepted it.')
  }
  if (!invite) {
    const current = await fetch('/account/session', {cache:'no-store'})
    if (current.ok) return location.replace('/')
  }
  $('#start').onclick = async () => {
    $('#start').disabled = true
    show($('#problem'), '')
    try {
      const {url} = await post('/account/start', {remember:$('#remember').checked, ...(invite ? {invite} : {})})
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
  const response = await fetch('/account/session', {cache:'no-store'})
  if (!response.ok) return location.replace('/signin')
  const me = await response.json()
  const status = $('#status')
  $('#name').textContent = me.name
  $('#thisDevice').textContent = me.remembered ?
    'This device is remembered until ' + when(me.expires) + ' unless you sign out.' :
    'This is a temporary sign-in. It ends when you close the browser.'
  if (new URLSearchParams(location.search).has('confirmed')) {
    history.replaceState(null, '', '/account')
    status.textContent = 'Confirmed. For the next 10 minutes you can remove devices or sign out everywhere.'
  }
  async function confirm(error) {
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
        try {
          const next = await post('/account/devices/remove', {id:device.id}, me.csrf)
          if (device.current) return location.replace('/signin')
          status.textContent = 'Removed ' + device.name + '.'
          render(next)
        } catch (error) { confirm(error) }
      }
      row.append(label, remove)
      return row
    }))
  }
  render(await (await fetch('/account/devices', {cache:'no-store'})).json())
  $('#signout').onclick = async () => {
    try { await post('/account/signout', {}, me.csrf) } finally { location.replace('/signin') }
  }
  $('#everywhere').onclick = async () => {
    try {
      await post('/account/signout-everywhere', {}, me.csrf)
      location.replace('/signin')
    } catch (error) { confirm(error) }
  }
}

// The app's request arrives in the fragment and stays in this page's memory.
function desktopRequest() {
  const given = new URLSearchParams(location.hash.slice(1))
  const port = Number(given.get('port'))
  const request = {challenge:given.get('challenge'), state:given.get('state'), port, system:given.get('system')}
  const value = /^[A-Za-z0-9_-]{43}$/
  return value.test(request.challenge) && value.test(request.state) &&
    Number.isInteger(port) && port >= 1024 && port <= 65535 &&
    ['linux', 'windows', 'macos'].includes(request.system) ? request : null
}

async function desktopPage() {
  const request = desktopRequest()
  let invite = new URLSearchParams(location.hash.slice(1)).get('invite')
  const status = $('#status')
  history.replaceState(null, '', '/desktop')
  if (!request) return status.textContent = 'Start signing in from the Virtax Gaming app to open this page.'
  const signIn = async (extra, csrf) => {
    const {url} = await post('/account/start', {desktop:request, ...extra}, csrf)
    location.assign(url)
  }
  // Only this computer's own app can receive the answer.
  const answer = result => location.replace(`http://127.0.0.1:${request.port}/callback?` +
    new URLSearchParams({...result, state:request.state}))
  const buttons = [...document.querySelectorAll('button')]
  const act = action => async () => {
    buttons.forEach(button => { button.disabled = true })
    try { await action() } catch (error) {
      status.textContent = error.status === 401 && !error.reauth ?
        'You were signed out. Start again from the app.' : error.message
      buttons.forEach(button => { button.disabled = false })
    }
  }
  const response = await fetch('/account/session', {cache:'no-store'})
  if (!response.ok) {
    $('#signedOut').hidden = false
    $('#invited').hidden = !invite
    $('#newHere').hidden = !!invite
    $('#start').onclick = act(async () => {
      try { await signIn(invite ? {invite} : {}) } catch (error) {
        // A spent or expired invite still leaves an ordinary sign-in.
        if (error.status === 410) {
          invite = null
          $('#invited').hidden = true
        }
        throw error
      }
    })
    return
  }
  const me = await response.json()
  $('#title').textContent = `Connect the desktop app as ${me.name}?`
  $('#approve').hidden = false
  $('#cancel').onclick = act(async () => answer({error:'denied'}))
  $('#switch').onclick = act(async () => {
    await post('/account/signout', {}, me.csrf)
    await signIn({})
  })
  $('#connect').onclick = act(async () => {
    const {challenge, system} = request
    try {
      const {code} = await post('/account/desktop/approve', {challenge, system, remember:$('#stay').checked}, me.csrf)
      answer({code})
    } catch (error) {
      if (!error.reauth) throw error
      status.textContent = 'Sign in again to stay signed in on this computer. Then choose Connect once more.'
      const again = document.createElement('button')
      again.className = 'accent'
      again.textContent = 'Confirm it\u2019s you'
      again.onclick = act(() => signIn({reauth:true}, me.csrf))
      status.append(' ', again)
      again.focus()
      buttons.forEach(button => { button.disabled = false })
    }
  })
}

// Opening another invite or app request in this tab only changes the fragment.
// Reload so it is read once and removed from the address bar again.
const reloadOnFragment = () =>
  window.addEventListener('hashchange', () => { if (location.hash.length > 1) location.reload() })
if ($('#signin')) {
  reloadOnFragment()
  signinPage()
} else if ($('#desktop')) {
  reloadOnFragment()
  desktopPage()
} else accountPage()
