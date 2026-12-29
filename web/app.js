import {
  blank,
  creator,
  player,
  wall,
  dialogHTML,
  details,
  cmd,
  i,
  escapeHTML as e,
  loading,
} from './views.js'

const $ = (selector) => document.querySelector(selector)
const main = $('#main'),
  popup = $('#dialog'),
  notice = $('#toast')
const playing = location.pathname === '/play'
const studio = location.pathname === '/studio'
const broadcast = location.pathname === '/wall'
const key = playing ? 'ptm.invite' : broadcast ? 'ptm.wall' : 'ptm.creator'
let defaultPrompt = 'I fixed the gate. Can you still dash through it?'
let promptKey = 'ptm.prompt'
let prompt = sessionStorage.getItem(promptKey) || defaultPrompt
let credential = location.hash.slice(1) || sessionStorage.getItem(key)
let ticket,
  state,
  timer,
  socket,
  fingerprint,
  pending,
  retry = 0
let power = 55
let compare = 'run'
let finished = false
const channels = new Map()
const digits = (n) => String(n).padStart(2, '0')
const invitation = () => `${state.viewer_url || location.origin}/play#${state.room.invite}`
const headers = (token) => ({ Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' })

$('#shortcuts').innerHTML = i('key', 20)
$('#place').textContent = playing ? 'Playtest' : 'Studio'
if (broadcast) document.body.classList.add('broadcast')
if (location.hash) {
  history.replaceState(null, '', location.pathname)
  if (playing && sessionStorage.getItem(key) !== credential) sessionStorage.removeItem('ptm.seat')
  sessionStorage.setItem(key, credential)
}

function toast(text, sticky = false) {
  clearTimeout(timer)
  notice.textContent = text
  notice.hidden = false
  if (!sticky) timer = setTimeout(() => (notice.hidden = true), 3600)
}

function modal(html) {
  $('#modal').innerHTML = html
  if (!popup.open) popup.showModal()
  const input = popup.querySelector('textarea, input:not([type="password"])')
  if (input) {
    input.focus()
    input.select()
  }
}

function clocks() {
  for (const elem of document.querySelectorAll('[data-until]')) {
    const t = Math.max(0, Math.ceil((Number(elem.dataset.until) - Date.now()) / 1000))
    elem.textContent = `${digits(Math.floor(t / 60))}:${digits(t % 60)}`
  }
}
setInterval(clocks, 1000)

function paint(channel, url) {
  for (const img of main.querySelectorAll(`img[data-frame="${channel}"]`)) img.src = url
}

function render(s) {
  if (s.ended) return end()
  const before = state
  state = s
  if (playing && popup.open) updateReportForm()
  if (!before && s.game) {
    document.title = s.game.title + ' · Play This Moment'
    defaultPrompt = s.game.challenge
    promptKey = 'ptm.prompt.' + s.game.title
    prompt = sessionStorage.getItem(promptKey) || defaultPrompt
  }
  if (before?.room && !s.room && popup.open) popup.close()
  if (s.room?.prompt && studio) prompt = s.room.prompt
  if (s.focus !== before?.focus) compare = 'run'
  if (s.busy === 'test') compare = 'patch'
  if (s.busy === 'control') compare = 'tide'
  if (s.presenting) compare = s.presenting
  // Image updates never replace the range control as someone is dragging.
  const next =
    JSON.stringify(s, (k, v) =>
      ['frames', 'sha', 'deadline', 'expires', 'timings'].includes(k) ? undefined : v,
    ) +
    prompt +
    compare
  if (fingerprint === next) return
  fingerprint = next
  if (!before || before.hardware !== s.hardware) {
    $('#hardware').innerHTML = `<span class="engine ${s.hardware ? 'gpu' : ''}" title="${e(s.engine)}">
        ${i(s.hardware ? 'chip' : 'screen', 16)}${s.hardware ? 'Virtax GPU' : 'Software replay'}</span>`
  }
  let html
  if (s.stage === 'error') html = blank('Startup failed', s.error)
  else if (s.stage !== 'ready') html = loading(s.stage, s.hardware, s.game?.title || 'Neon Quay')
  else html = broadcast ? wall(s) : playing ? player(s, power) : creator(s, prompt, power, compare)
  const active = main.contains(document.activeElement) && document.activeElement
  const focus =
    active &&
    (active.id
      ? '#' + active.id
      : active.dataset.do &&
        [
          `[data-do="${active.dataset.do}"]`,
          ...['button', 'seat', 'view', 'id']
            .filter((k) => active.dataset[k])
            .map((k) => `[data-${k}="${active.dataset[k]}"]`),
        ].join(''))
  const wasFull = document.fullscreenElement
  const content = document.createElement('template')
  content.innerHTML = html
  const updated = content.content.querySelector('.monitor')
  if (wasFull?.matches('.monitor') && updated) {
    // Exiting and requesting fullscreen again would require another user gesture.
    wasFull.replaceChildren(...updated.childNodes)
    for (const elem of main.querySelectorAll('.under, .dataStrip, .tools, aside, .pageTitle')) {
      const replacement =
        content.content.querySelector('.' + elem.classList[0]) || content.content.querySelector('aside')
      if (replacement) elem.replaceWith(replacement)
    }
  } else main.replaceChildren(content.content)
  for (const [n, url] of channels) {
    // When OBS cuts to a new scene, don't flash a previous return while waiting for the new JPEG.
    if (broadcast && !main.querySelector(`img[data-frame="${n}"]`)) {
      URL.revokeObjectURL(url)
      channels.delete(n)
    } else paint(n, url)
  }
  if (focus) main.querySelector(focus)?.focus({ preventScroll: true })
  clocks()
  if (playing && before?.room && !before.room.seat && s.room?.seat)
    toast('Your turn! You have a private copy.')
  if (studio && before?.room?.reports?.length < s.room?.reports?.length)
    toast(s.room.reports[0].author + ' sent a run.')
}

function end() {
  if (finished) return
  finished = true
  popup.close()
  notice.hidden = true
  if (playing) sessionStorage.removeItem('ptm.seat')
  const sent = state?.room?.reported
  const left = pending === 'leave'
  main.innerHTML = sent
    ? blank('Thanks for playing', 'Your run was sent to the creator.')
    : left
      ? blank('You left the playtest', 'Open the shared link to play again.')
      : playing
        ? blank(
            'Session closed',
            'Your seat expired or the creator ended this room. Ask for a new play link.',
          )
        : blank(
            'Studio disconnected',
            'Run ./ptm link in the project directory to get the current studio URL.',
          )
  for (const url of channels.values()) URL.revokeObjectURL(url)
  channels.clear()
  socket?.close()
}

function connect() {
  if (finished) return
  socket = new WebSocket(
    `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/${broadcast ? 'wall' : 'live'}`,
  )
  socket.binaryType = 'arraybuffer'
  socket.onopen = () => socket.send(ticket)
  socket.onmessage = (event) => {
    if (finished) return
    if (retry) {
      retry = 0
      notice.hidden = true
      main.inert = false
    }
    if (typeof event.data === 'string') return render(JSON.parse(event.data))
    const n = new Uint8Array(event.data)[0]
    const url = URL.createObjectURL(new Blob([event.data.slice(1)], { type: 'image/jpeg' }))
    const prior = channels.get(n)
    channels.set(n, url)
    paint(n, url)
    if (prior) URL.revokeObjectURL(prior)
  }
  socket.onclose = () => {
    if (finished) return
    main.inert = true
    toast('Connection lost. Reconnecting…', true)
    if (++retry > 10) return end()
    setTimeout(connect, Math.min(4000, 400 * retry))
  }
}

async function api(path, token, data) {
  const response = await fetch(path, {
    method: data ? 'POST' : 'GET',
    headers: headers(token),
    redirect: 'error',
    body: data ? JSON.stringify(data) : undefined,
  })
  const result = await response.json()
  if (!response.ok) throw Error(result.error || 'The studio is unavailable.')
  return result
}

function maskedLink(text, url) {
  return `<label for="invite">${text}</label>
   <div class="line"><input type="password" id="invite" readonly autocomplete="off" value="${e(url)}">
    ${cmd('reveal', 'Show', '', 'sub')}</div>`
}

function link() {
  if (!state?.room?.invite) return
  const url = invitation()
  const local = ['127.0.0.1', 'localhost'].includes(new URL(url).hostname)
  modal(
    dialogHTML(
      'Play link ready',
      `<p>Three private copies start at tick ${state.room.tick}. Anyone with the link can play. Extra viewers join a queue.</p>
     ${maskedLink('Player link', url)}
     <p class="hint">${local ? 'This link works on this computer. To invite remote viewers, configure the viewer port and HTTPS origin.' : 'Share this link in chat. Ending the room revokes it for everyone.'}</p>`,
      `<a href="${e(url)}" class="btn sub" target="_blank" rel="noopener noreferrer">${i('external', 16)}Open player</a>` +
        cmd('copy', 'Copy play link', 'copy', 'primary'),
    ),
  )
}

function help() {
  if (state?.game)
    return modal(
      dialogHTML(
        'Playing ' + e(state.game.title),
        `<p>${e(state.game.challenge)}</p><dl>
    ${state.game.controls.map((key, n) => `<div><dt>${e(key)}</dt><dd><kbd>${n + 1}</kbd></dd></div>`).join('')}
    <div><dt>Try again</dt><dd><kbd>R</kbd></dd></div>
    <div><dt>Fullscreen</dt><dd><kbd>F</kbd></dd></div></dl>
    <p>${playing ? 'Send a run at any time after your first move.' : 'Share your current move with S. A player’s route can be replayed while the room is open.'}</p>`,
      ),
    )
  modal(
    dialogHTML(
      'Playing Neon Quay',
      `<p>Get the robot past the pink gate. Choose a dash power and try to reach the crystal.</p>
    <dl><div><dt>Change power</dt><dd><kbd>←</kbd> <kbd>→</kbd></dd></div>
    <div><dt>Dash or jump</dt><dd><kbd>Space</kbd></dd></div>
    <div><dt>Try again</dt><dd><kbd>R</kbd></dd></div>
    ${playing ? '' : '<div><dt>Share with chat</dt><dd><kbd>S</kbd></dd></div>'}
    <div><dt>Fullscreen</dt><dd><kbd>F</kbd></dd></div>
    <div><dt>Help</dt><dd><kbd>?</kbd></dd></div></dl>
    <p>${
      playing
        ? 'Each retry restores the same start. Send your best run back with a note. Your seat will open up for the next player.'
        : 'Stir the tide to change the wind. Share when ready. Your source stays independent while players try the challenge. Select a returned run to take over and check the patch.'
    }</p>`,
    ),
  )
}

function updateReportForm() {
  const button = $('#modal [data-do="report"]')
  if (!button) return
  button.disabled = !!state.room?.returns_full
  $('#inboxMessage').hidden = !button.disabled
}

function editor(creator) {
  modal(
    dialogHTML(
      creator ? 'Edit challenge' : 'Send your run',
      `<p>${creator ? 'Give players one thing to try. This question stays with the shared moment.' : 'The creator gets a playable copy of your game and the inputs you used. This ends your turn.'}</p>
      <label for="message">${creator ? 'Challenge' : 'Note to the creator (optional)'}</label>
      <textarea id="message" rows="3" maxlength="${creator ? 112 : 240}" placeholder="What happened?">${creator ? e(prompt) : ''}</textarea>
      ${creator ? '' : '<p class="hint" id="inboxMessage" role="status" hidden>The creator’s inbox is full. Keep this window open. Send run will be available when a place opens.</p>'}`,
      cmd('close', 'Cancel', '', 'plain') +
        cmd(
          creator ? 'save' : 'report',
          creator ? 'Save changes' : 'Send run',
          creator ? 'check' : 'flag',
          'primary',
        ),
    ),
  )
  if (!creator) updateReportForm()
}

async function act(op, button) {
  if (op === 'help') return help()
  if (op === 'close') return popup.close()
  if (!state || finished) return
  if (op === 'info') return modal(details(state))
  if (op === 'wall') {
    const url = location.origin + '/wall#' + state.wall_key
    return modal(
      dialogHTML(
        'Stream view',
        `<p>Use this read-only view in a browser window or an OBS Browser Source at 1920 × 1080. During a playtest it shows your source and each player’s copy.</p>
       ${maskedLink('Private OBS link', url)}
       <p class="hint">Keep this link private. Select Show on stream in a returned run to show the takeover and comparisons. Player notes, controls and links stay private.</p>`,
        `<a href="${e(url)}" class="btn primary" target="_blank" rel="noopener noreferrer">${i('external', 16)}Open stream view</a>`,
      ),
    )
  }
  if (op === 'expand') {
    if (document.fullscreenElement) return document.exitFullscreen()
    const node = button.closest('.monitor') || $('.monitor')
    if (node?.requestFullscreen) return node.requestFullscreen()
    return toast('Fullscreen is unavailable on this device.')
  }
  if (op === 'edit') return editor(true)
  if (op === 'present' || (op === 'show' && state.presenting)) {
    if (retry) return
    const report = state.room.reports.find((r) => r.id === state.focus)
    const mode = report.results.diverged || !report.results.original ? 'run' : compare
    const view = op === 'show' ? button.dataset.view : state.presenting ? '' : mode
    return api('/api/action', ticket, { op: 'present', id: state.focus, view })
  }
  if (op === 'show') {
    compare = button.dataset.view
    return render(state)
  }
  if (op === 'report-note') return editor(false)
  if (op === 'save') {
    prompt = $('#message').value.trim().replace(/\s+/g, ' ') || defaultPrompt
    sessionStorage.setItem(promptKey, prompt)
    popup.close()
    return render(state)
  }
  if (op === 'link') return link()
  if (op === 'dismiss-confirm') {
    const report = state.room.reports.find((r) => r.id === button.dataset.id)
    if (!report) return
    return modal(
      dialogHTML(
        'Remove ' + e(report.author) + '’s run?',
        '<p>This frees a place for another return. ' +
          (report.kept
            ? 'The saved copy stays on this host. Reopen it with ./ptm saved and ./ptm review.'
            : 'This permanently removes the returned game and note from the room. Downloaded files stay on disk.') +
          '</p>',
        cmd('close', 'Cancel', '', 'plain') +
          cmd('dismiss', 'Remove run', 'trash', 'danger', false, `data-id="${report.id}"`),
      ),
    )
  }
  if (op === 'reveal') {
    const input = $('#invite')
    input.type = input.type === 'text' ? 'password' : 'text'
    button.textContent = input.type === 'text' ? 'Hide' : 'Show'
    if (input.type === 'text') input.select()
    return
  }
  if (op === 'copy') {
    try {
      await navigator.clipboard.writeText(invitation())
      popup.close()
      toast('Play link copied')
    } catch {
      link()
      const hint = $('#modal .hint')
      hint.textContent = 'Select Show and copy the link manually. ' + hint.textContent
    }
    return
  }
  if (op === 'end-confirm')
    return modal(
      dialogHTML(
        'End this room?',
        '<p>This revokes the link and removes every player copy and unsaved return. Saved runs and downloaded tests stay on disk.</p>',
        cmd('close', 'Keep playing', '', 'plain') + cmd('end', 'End room', 'trash', 'danger'),
      ),
    )
  if (op === 'keep-confirm') {
    const run = state.room.reports.find((r) => r.id === state.focus)
    const estimate = ((state.room.start.allocated + run.handoff.allocated) / 2 ** 30).toFixed(1)
    return modal(
      dialogHTML(
        'Keep this run privately?',
        `<p>The shared start and player return take about ${estimate} GiB together. They include full VM disks, memory, graphics and the player note.</p>
       <p class="hint">Both files stay on the worker host until you delete them. Never post the archive or put it in Git.</p>`,
        cmd('close', 'Cancel', '', 'plain') + cmd('keep', 'Save locally', 'layers', 'primary'),
      ),
    )
  }
  if (op === 'saved-link') {
    return modal(
      dialogHTML(
        'Run saved on this host',
        `<p>After closing the studio, run this command in the same checkout to reopen the private review.</p>
       <label for="invite">Review command</label><input readonly id="invite" value="./ptm review ${state.focus}">
       <p class="hint">Use ./ptm saved to list runs. Remove this one with ./ptm forget ${state.focus}.</p>`,
      ),
    )
  }
  if (op === 'release') {
    const n = Number(button.dataset.seat)
    const seat = state.room.seats[n - 1]
    return modal(
      dialogHTML(
        'Release ' + e(seat.name) + '’s seat?',
        '<p>Their game will close. The next player will start from the shared moment.</p>',
        cmd('close', 'Cancel', '', 'plain') +
          cmd(
            'free',
            'Release seat',
            'exit',
            'danger',
            false,
            `data-seat="${n}" data-name="${e(seat.name)}"`,
          ),
      ),
    )
  }
  if (op === 'export') {
    const result = await api('/api/case/' + state.focus, ticket)
    const anchor = document.createElement('a')
    anchor.href = URL.createObjectURL(
      new Blob([JSON.stringify(result, null, 2) + '\n'], { type: 'application/json' }),
    )
    anchor.download = (state.game ? 'inputs-' : 'neon-quay-') + state.focus + '.json'
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(anchor.href), 2000)
    return
  }
  if (pending || retry) return
  const data = { op }
  if (op === 'dismiss') data.id = button.dataset.id
  if (op === 'recover') data.seat = Number(button.dataset.seat)
  if (op === 'free')
    Object.assign(data, { op: 'release', seat: Number(button.dataset.seat), name: button.dataset.name })
  if (op === 'share') data.prompt = prompt
  if (op === 'dash') data.power = power
  if (op === 'move') data.button = Number(button.dataset.button)
  if (op === 'report') data.note = $('#message').value
  if (op === 'take') {
    data.id = button.dataset.id
    compare = 'run'
  }
  if (op === 'test' || op === 'control' || op === 'keep') data.id = state.focus
  popup.close()
  pending = op
  try {
    await api('/api/action', ticket, data)
    if (op === 'share') {
      if (!state?.room?.invite) render(await api('/api/state', ticket))
      link()
    }
    if (op === 'leave') end()
    if (op === 'dismiss') toast('Run removed from the room.')
    if (op === 'keep') return act('saved-link')
    if (op === 'end') toast('Room closed. The play link has expired.')
  } catch (err) {
    // Two people can submit the last free place before the socket update arrives.
    if (op === 'report' && !finished && state.room?.seat && !state.room.reported) {
      editor(false)
      $('#message').value = data.note
      $('#inboxMessage').textContent = err.message
      $('#inboxMessage').hidden = false
      return
    }
    throw err
  } finally {
    pending = null
  }
}

function updatePower(input) {
  power = Number(input.value)
  $('#strength').value = power + '%'
  $('#fill').value = power - 10
}

document.addEventListener('input', (ev) => {
  if (ev.target.id === 'power') updatePower(ev.target)
})
document.addEventListener('click', (ev) => {
  const button = ev.target.closest('[data-do]')
  if (button && !button.disabled) act(button.dataset.do, button).catch((err) => toast(err.message))
  if (ev.target === popup) popup.close()
})
document.addEventListener('fullscreenchange', () => {
  if (!document.fullscreenElement && state && !finished) {
    fingerprint = ''
    render(state)
  }
})
document.addEventListener('keydown', (ev) => {
  if (broadcast || popup.open || ev.ctrlKey || ev.metaKey || ev.altKey || retry) return
  const input = $('#power')
  if (input && !input.disabled && ['ArrowLeft', 'ArrowRight'].includes(ev.key)) {
    if (ev.target === input) return
    ev.preventDefault()
    ev.key === 'ArrowRight' ? input.stepUp() : input.stepDown()
    return updatePower(input)
  }
  if (
    ev.repeat ||
    (ev.code === 'Space' && ev.target.closest('button') && ev.target.matches(':focus-visible'))
  )
    return
  if (state?.game) {
    let n = Number(ev.key)
    if (ev.key.startsWith('Arrow'))
      n = 1 + state.game.controls.findIndex((c) => c.toLowerCase() === ev.key.slice(5).toLowerCase())
    if (n > 0) {
      const btn = main.querySelector(`[data-button="${n}"]:not(:disabled)`)
      if (btn) {
        ev.preventDefault()
        btn.click()
        return
      }
    }
  }
  const action = {
    ' ': state?.focus ? 'jump' : 'dash',
    f: 'expand',
    r: playing ? 'retry' : 'reset',
    s: 'share',
    '?': 'help',
  }[ev.key.toLowerCase()]
  if (action) {
    const target = document.querySelector(`[data-do="${action}"]:not(:disabled)`)
    if (target) {
      ev.preventDefault()
      target.click()
    }
  }
})

async function start() {
  if ((!studio && !playing && !broadcast) || !credential) {
    main.innerHTML = blank(
      'Play This Moment',
      playing
        ? 'Open a complete play link from the creator.'
        : 'Open the creator link printed by ./ptm link or use a play link from a live room.',
    )
    return
  }
  if (playing) {
    const player = await api('/api/join', credential, { resume: sessionStorage.getItem('ptm.seat') })
    ticket = player.ticket
    sessionStorage.setItem('ptm.seat', ticket)
  } else ticket = credential
  connect()
}
start().catch((err) => {
  main.innerHTML = blank('Unable to join', err.message)
})
