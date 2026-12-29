// A standalone audience check. Never read the studio or player tab's credentials.
if (location.hash || location.search) history.replaceState(null, '', location.pathname)
const studio = document.getElementById('studioResult')
const live = document.getElementById('liveResult')
const button = document.getElementById('testConnection')
const result = document.getElementById('checkResult')

function show(element, message, state = '') {
  element.textContent = message
  element.dataset.state = state
}

async function readiness() {
  const response = await fetch('/ready', {
    credentials: 'omit',
    redirect: 'error',
    cache: 'no-store',
    signal: AbortSignal.timeout(8000),
  })
  if (!response.headers.get('Content-Type')?.startsWith('application/json')) throw Error()
  const data = await response.json()
  if (response.status === 200 && data?.ready === true) return true
  if (response.status === 503 && data?.ready === false) return false
  throw Error()
}

function liveCheck() {
  // Use the same anonymous handshake as the operator's check. Only a rejection
  // of the fixed, invalid ticket proves the round trip. No player is created.
  return new Promise((resolve, reject) => {
    const start = performance.now()
    const socket = new WebSocket(
      (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/api/live',
    )
    const timeout = setTimeout(() => finish(false), 8000)
    function finish(ok) {
      clearTimeout(timeout)
      socket.onopen = socket.onmessage = socket.onclose = socket.onerror = null
      socket.close()
      if (ok) resolve(Math.round(performance.now() - start))
      else reject(Error())
    }
    socket.onopen = () => socket.send('viewer-health-check')
    socket.onclose = socket.onerror = () => finish(false)
    socket.onmessage = ({ data }) => {
      try {
        const reply = JSON.parse(data)
        finish(reply?.ended === true && Object.keys(reply).length === 1)
      } catch {
        finish(false)
      }
    }
  })
}

async function check() {
  if (button.disabled) return
  button.disabled = true
  button.textContent = 'Checking…'
  show(studio, 'Checking…')
  show(live, 'Waiting')
  show(result, 'Contacting the studio…')
  try {
    let ready
    try {
      ready = await readiness()
    } catch {
      show(studio, 'Unreachable', 'error')
      show(live, 'Skipped')
      show(result, 'Could not reach the studio. Check your connection or try again later.', 'error')
      return
    }
    if (!ready) {
      show(studio, 'Not ready', 'error')
      show(live, 'Skipped')
      show(result, 'The studio is online but cannot host games yet. Try again in a moment.', 'error')
      return
    }
    show(studio, 'Ready', 'ok')
    show(live, 'Checking…')
    show(result, 'Opening the live connection…')
    try {
      const elapsed = await liveCheck()
      show(live, 'Connected', 'ok')
      show(
        result,
        'Connection passed. The first reply took ' +
          elapsed +
          ' ms. Use the creator’s link to join a round.',
        'ok',
      )
    } catch {
      show(live, 'Failed', 'error')
      show(
        result,
        'The studio is ready but the live connection failed. Try your regular browser or another network.',
        'error',
      )
    }
  } finally {
    button.textContent = 'Check again'
    button.disabled = false
  }
}

button.addEventListener('click', check)
show(result, 'Run the check on the network you plan to play on.')
button.disabled = false
