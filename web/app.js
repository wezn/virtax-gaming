import {
  blank,
  creator,
  player,
  sharingDetails,
  wall,
  dialogHTML,
  details,
  hotkey,
  keyLabel,
  cmd,
  i,
  escapeHTML as e,
  loading,
} from './views.js'
import { confirmAccess, roomControls } from './access.js'
import { libraryList, libraryRows, savedDetail, forgetConfirm, saveStartDialog } from './library.js'
import {
  healthPanel,
  runViewerCheck,
  storageNotices,
  streamSetup,
  streamStatus,
  viewerCheck,
} from './operations.js'
import { chooseGame, gameDetails } from './games.js'
import { checkProgress } from './checks.js'
import { confirmEnd, discardHeld, liveResults, resultsController } from './results.js'
import { tab } from './tab.js'
import { aimKey, bindTap, tapPosition } from './tap.js'
import { sourceChoice } from './sources.js'
import { lobbyControls, confirmLobby, keepLobby, lobbyURL, watchLobby } from './lobby.js'

const $ = (selector) => document.querySelector(selector)
const main = $('#main'),
  popup = $('#dialog'),
  connection = $('#connection'),
  notice = $('#toast')
const playing = location.pathname === '/play'
const studio = location.pathname === '/studio'
const broadcast = location.pathname === '/wall'
const inLobby = location.pathname === '/lobby'
const key = inLobby ? 'ptm.lobby' : playing ? 'ptm.invite' : broadcast ? 'ptm.wall' : 'ptm.creator'
let defaultPrompt = 'I fixed the gate. Can you still dash through it?'
let promptKey = 'ptm.prompt'
let prompt = tab.getItem(promptKey) || defaultPrompt
let credential = location.hash.slice(1) || tab.getItem(key)
let ticket,
  state,
  timer,
  socket,
  fingerprint,
  pending,
  retry = 0
let power = 55
let compare = 'run'
let switchingSource
let nextGame
let finished = false
let reconnectTimer
let expanded = false
let previousScroll = 0
let awaitingMove = null
const moves = new Set(['move', 'dash', 'pulse', 'jump', 'retry', 'undo'])
const moveControls = [...moves, 'report-note'].map((op) => `[data-do="${op}"]:enabled`).join(',')
let clockOffset = Date.now() - performance.now()
const channels = new Map()
const digits = (n) => String(n).padStart(2, '0')
const invitation = (token = state.room.invite) => `${state.viewer_url || location.origin}/play#${token}`
const headers = (token) => ({ Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' })
const results = resultsController({
  getState: () => state,
  api: (path, data) => api(path, ticket, data),
  modal,
  dialog: popup,
  render,
})

$('#shortcuts').innerHTML = i('key', 20)
$('#library').innerHTML = i('layers', 17) + '<span>Saved runs</span>'
$('#lobby').innerHTML = i('group', 17) + '<span>Lobby</span>'
$('#place').textContent = inLobby ? 'Stream lobby' : playing ? 'Playtest' : 'Studio'
if (inLobby) $('#shortcuts').hidden = true
if (broadcast) document.body.classList.add('broadcast')
if (location.hash) {
  history.replaceState(null, '', location.pathname)
  if (playing && tab.getItem(key) !== credential) clearSeat()
  if (playing && tab.getItem('ptm.from-lobby') !== credential) tab.removeItem('ptm.from-lobby')
  tab.setItem(key, credential)
}
// Only a rehearsal started in this exact tab can lead back to the private studio.
// A viewer URL, including one opened on the same computer, carries no return route.
const practice =
  playing && credential && tab.getItem('ptm.practice') === credential && !!tab.getItem('ptm.creator')
const fromLobby =
  playing && credential && tab.getItem('ptm.from-lobby') === credential && !!tab.getItem('ptm.lobby')
const returnTo = practice ? 'studio' : fromLobby ? 'lobby' : ''
if (playing && !practice) tab.removeItem('ptm.practice')
if (practice) $('#place').textContent = 'Practice'
window.addEventListener('hashchange', () => {
  if (location.hash) location.reload()
})

function clearSeat() {
  tab.removeItem('ptm.seat')
  tab.removeItem('ptm.draft')
  tab.removeItem('ptm.join')
}

function toast(text, sticky = false) {
  clearTimeout(timer)
  notice.removeAttribute('data-board')
  notice.textContent = text
  notice.hidden = false
  if (!sticky) timer = setTimeout(() => (notice.hidden = true), 3600)
}

function boardHint(text) {
  toast(text)
  notice.setAttribute('data-board', '')
}

function modal(html) {
  if (finished) return
  const switching = popup.open
  $('#modal').innerHTML = html
  if (studio) storageNotices(popup, state?.storage_warnings)
  if (!popup.open) popup.showModal()
  popup.scrollTop = 0
  clocks()
  const input = popup.querySelector('textarea, input:not([type="password"], [hidden], [type="checkbox"])')
  // Let touch players confirm without first dismissing the soft keyboard.
  if (input && !(playing && input.id === 'message' && matchMedia('(pointer: coarse)').matches)) {
    input.focus()
    input.select()
  } else if (switching) {
    const title = popup.querySelector('#dialogTitle')
    if (title) {
      title.tabIndex = -1
      title.focus({ preventScroll: true })
    }
  }
}

function clocks() {
  const now = performance.now() + clockOffset
  if (broadcast && state?.card && state.card.until <= now && main.querySelector('.joinCard')) {
    // Clear the scannable link even if a connection stalls at the deadline.
    fingerprint = ''
    main.innerHTML = blank('Returning to the game', 'Waiting for the stream view.', true)
  }
  for (const elem of document.querySelectorAll('[data-until]')) {
    const t = Math.max(0, Math.ceil((Number(elem.dataset.until) - now) / 1000))
    elem.textContent = `${digits(Math.floor(t / 60))}:${digits(t % 60)}`
    elem.classList.toggle('lastMinute', !broadcast && t <= 60)
  }
  const room = state?.room
  const warn =
    !finished &&
    !broadcast &&
    room &&
    !state.archived &&
    !room.reported &&
    (playing
      ? room.seat && !room.offered && room.deadline - now <= 60000
      : studio && room.active && room.expires - now <= 60000)
  const warning = $('#timeWarning')
  if (warn && warning.hidden) {
    warning.textContent = playing
      ? 'Less than a minute left. Send your run before your turn ends.'
      : room.collection.enabled
        ? 'Less than a minute left. Save any playable copies before the final batch.'
        : 'Less than a minute left. Save returns now or add time in Room controls.'
    warning.hidden = false
  } else if (!warn) warning.hidden = true
  if (warn && popup.open && !popup.contains(warning)) popup.prepend(warning)
  if (!popup.open && popup.contains(warning)) main.before(warning)
}
setInterval(clocks, 1000)
popup.addEventListener('close', clocks)

let allowWebP = true
async function decodePicture(bytes) {
  const type = bytes[0] === 0x89 ? 'image/png' : bytes[0] === 0x52 ? 'image/webp' : 'image/jpeg'
  const url = URL.createObjectURL(new Blob([bytes], { type }))
  const image = new Image()
  try {
    image.src = url
    await image.decode()
    return image
  } catch (err) {
    // Reconnect on a full PNG if this browser cannot decode lossless WebP.
    // Don't retry the input or build another crop on a missing picture.
    if (type === 'image/webp') allowWebP = false
    throw err
  } finally {
    URL.revokeObjectURL(url)
  }
}

function composite(canvas, { image, patch, rect, pan, gap }, prior) {
  const context = canvas.getContext('2d', { alpha: false })
  if (prior?.image !== image || pan || prior?.pan) {
    context.imageSmoothingEnabled = true
    context.drawImage(image, 0, 0, canvas.width, canvas.height)
    // Always scroll from the named reference. Earlier poses may have
    // been skipped. The new crop covers exposed edges and moving objects.
    if (pan) context.drawImage(image, pan[0], pan[1])
  } else if (prior.rect) {
    // Erase just the last visible pose, even if others were skipped.
    context.drawImage(image, ...prior.rect, ...prior.rect)
  }
  if (patch) {
    // A packed patch only uses 2x when every 2x2 block was identical.
    // Expand it exactly here, then let CSS scale the complete monitor.
    context.imageSmoothingEnabled = false
    if (gap) {
      // Exposed edge and overlay share one image. Keep the already correct
      // pixels in the gap, including any that came from scrolling.
      const [axis, at, skip] = gap
      const [x, y, w, h] = rect
      const first = axis ? [w, at] : [at, h]
      const end = axis ? [w, h - at] : [w - at, h]
      context.drawImage(patch, 0, 0, ...first, x, y, ...first)
      const dx = axis ? 0 : at
      const dy = axis ? at : 0
      context.drawImage(
        patch,
        dx,
        dy,
        ...end,
        x + (axis ? 0 : at + skip),
        y + (axis ? at + skip : 0),
        ...end,
      )
    } else context.drawImage(patch, ...rect)
  }
}

async function preparePicture(packet) {
  // Bind each crop to the named picture at receipt time. A decoder may
  // skip camera positions, including the entire preceding move.
  if (packet.ready) return packet.ready
  const { base, region, bytes } = packet
  packet.ready = Promise.all([base && preparePicture(base), decodePicture(bytes)]).then(
    ([prior, picture]) => {
      if (!prior) return { image: picture }
      const { x, y, scale, pan, gap } = region
      const width = picture.naturalWidth * scale
      const height = picture.naturalHeight * scale
      if (
        gap !== undefined &&
        (!pan ||
          scale !== 1 ||
          !Array.isArray(gap) ||
          gap.length !== 3 ||
          !gap.every(Number.isInteger) ||
          ![0, 1].includes(gap[0]) ||
          gap[1] <= 0 ||
          gap[1] >= (gap[0] ? height : width) ||
          gap[2] <= 0)
      ) {
        throw new Error('Invalid monitor strips')
      }
      if (
        (pan !== undefined &&
          (!Array.isArray(pan) ||
            pan.length !== 2 ||
            !pan.every(Number.isInteger) ||
            Math.abs(pan[0]) >= 1280 ||
            Math.abs(pan[1]) >= 720)) ||
        (scale !== 1 && scale !== 2) ||
        !Number.isInteger(x) ||
        !Number.isInteger(y) ||
        x < 0 ||
        y < 0 ||
        x + width + (gap?.[0] === 0 ? gap[2] : 0) > 1280 ||
        y + height + (gap?.[0] === 1 ? gap[2] : 0) > 720
      )
        throw new Error('Invalid monitor region')
      if (prior.patch) {
        // Flatten a landing or camera position once, when it becomes a
        // reference. Never read back from a scaled or stale canvas.
        const image = document.createElement('canvas')
        image.width = 1280
        image.height = 720
        composite(image, prior)
        prior.image = image
        prior.patch = prior.rect = prior.pan = prior.gap = null
      }
      return { image: prior.image, patch: picture, rect: [x, y, width, height], pan, gap }
    },
  )
  // The promise now owns the decode. Don't retain a chain of past turns.
  delete packet.base
  delete packet.bytes
  return packet.ready
}

let paintId = 0
const painted = new WeakMap()
function paint(channel, frame) {
  for (const canvas of main.querySelectorAll(`canvas[data-frame="${channel}"]`)) {
    frame.id ??= String(++paintId)
    if (canvas.dataset.painted === frame.id) continue
    composite(canvas, frame, painted.get(canvas))
    painted.set(canvas, frame)
    canvas.dataset.painted = frame.id
  }
}

function sizePlayer(open) {
  if (open && !expanded) previousScroll = window.scrollY
  const changed = open !== expanded
  expanded = open
  document.body.classList.toggle('expandedPlayer', open)
  const button = main.querySelector('[data-do="expand"]')
  if (button) {
    button.title = open ? 'Exit fullscreen' : 'Expand game'
    button.setAttribute('aria-label', button.title)
    button.setAttribute('aria-pressed', String(open))
    button.innerHTML = i(open ? 'shrink' : 'expand', 17)
  }
  if (changed) window.scrollTo(0, open ? 0 : previousScroll)
}

async function expandPlayer() {
  if (expanded) return sizePlayer(false)
  // Fullscreen the document so the timer, note editor and game controls
  // stay with the picture. The same layout also works in a browser tab.
  if (document.fullscreenEnabled) {
    try {
      await document.documentElement.requestFullscreen()
      return // fullscreenchange handles both entry and exit.
    } catch {
      // Some embedded browsers expose the API but decline the request.
    }
  }
  if (!finished) sizePlayer(true)
}

// The acknowledgement and the complete picture arrive on different connections.
// Disable only controls that were usable, leaving server-side restrictions intact.
function syncMoveControls() {
  if (awaitingMove !== null) {
    const current = playing ? state.room?.turn_version : state.source_version
    if (current !== awaitingMove) awaitingMove = null
  }
  if (moves.has(pending) || awaitingMove !== null) {
    for (const control of main.querySelectorAll(moveControls)) {
      control.dataset.awaitMove = ''
      control.disabled = true
    }
  } else {
    for (const control of main.querySelectorAll('[data-await-move]')) {
      delete control.dataset.awaitMove
      control.disabled = false
    }
  }
}

function render(s) {
  if (finished || (s.revision && s.revision < state?.revision)) return
  if (s.ended) return end()
  if (s.retry) return socket.close()
  const before = state
  state = s
  if (studio && s.stream_views !== before?.stream_views) {
    main.classList.toggle('streamConnected', !!s.stream_views)
    const status = $('#streamStatus')
    if (status) {
      status.textContent = streamStatus(s.stream_views)
      status.classList.toggle('positive', !!s.stream_views)
    }
    if (before?.stream_views && !s.stream_views && s.room?.active && s.wall_key === before.wall_key)
      toast('Stream view disconnected. Check your OBS source.')
  }
  if (studio && popup.open) storageNotices(popup, s.storage_warnings)
  if (studio && popup.open && $('#modal .setupSteps') && before?.lobby?.id !== s.lobby?.id)
    modal(streamSetup(s))
  if (studio && popup.open && $('#modal [data-stream-link]') && before?.wall_key !== s.wall_key)
    popup.close()
  if (playing && s.room?.reported) {
    if (practice && !before?.room?.reported) tab.setItem('ptm.handback', s.room.player)
    if (fromLobby && !before?.room?.reported && tab.getItem('ptm.listing'))
      tab.setItem('ptm.played', tab.getItem('ptm.listing'))
    tab.removeItem('ptm.draft')
    if (popup.open && $('#modal [data-do="report"], #modal [data-do="discard-turn"]')) popup.close()
  }
  if (playing && popup.open && !before?.room?.seat && s.room?.seat) popup.close()
  if (playing && popup.open) updateReportForm()
  if (studio && popup.open && before?.selected !== s.selected) popup.close()
  if (
    studio &&
    popup.open &&
    s.games &&
    before?.games &&
    s.games.map((g) => g.build).join() !== before.games.map((g) => g.build).join()
  ) {
    if ($('#modal .gameChoices, #modal .gameSummary')) {
      nextGame = null
      modal(chooseGame(s))
    } else results.buildsChanged().catch(() => toast('Reopen Results to see the available builds.'))
  }
  if (
    !before ||
    before.selected !== s.selected ||
    before.game?.title !== s.game?.title ||
    before.archived !== s.archived
  ) {
    document.title = (s.game?.title || 'Neon Quay') + ' · Play This Moment'
    defaultPrompt = s.game?.challenge || 'I fixed the gate. Can you still dash through it?'
    promptKey = s.game ? 'ptm.prompt.' + (s.selected || s.game.title) : 'ptm.prompt'
    prompt = tab.getItem(promptKey) || defaultPrompt
  }
  if (before?.room && !s.room && popup.open) popup.close()
  if (
    studio &&
    popup.open &&
    $('#modal [data-lobby]') &&
    (before?.lobby?.id !== s.lobby?.id ||
      before?.lobby?.kept !== s.lobby?.kept ||
      before?.lobby?.listed !== s.lobby?.listed ||
      !!before?.lobby?.card_until !== !!s.lobby?.card_until ||
      before?.room?.access?.paused !== s.room?.access?.paused ||
      before?.room?.invite !== s.room?.invite ||
      before?.warning !== s.warning)
  )
    popup.close()
  if (studio && s.room && popup.open) {
    if (
      before?.room?.access?.id !== s.room.access.id ||
      before?.room?.collection?.holding !== s.room.collection.holding
    )
      popup.close()
    else if ($('#resultLive')) {
      const key = (st) =>
        JSON.stringify([
          st.busy,
          st.room.pending,
          st.room.joined,
          st.room.runs,
          st.room.collection,
          st.room.reports.map((r) => r.id),
        ])
      if (key(s) !== key(before)) $('#resultLive').innerHTML = liveResults(s)
      if (before.room.collection.batches !== s.room.collection.batches)
        results.refresh().catch(() => toast('Reopen Results to load the latest batch.'))
    } else if ($('#modal .roomControls')) {
      const active = document.activeElement
      const focused = active?.dataset.do
      const pos = popup.scrollTop
      const roster = (r) =>
        JSON.stringify(
          [
            r.access,
            r.clock_revision,
            r.waiting,
            r.seats.map(({ name, connected, reported, offered }) => [name, connected, reported, offered]),
          ],
          (key, value) => (key === 'expires' ? undefined : value),
        )
      if (roster(s.room) !== roster(before.room)) {
        $('#modal').innerHTML = roomControls(s.room, s.viewer_url)
        const target = [...popup.querySelectorAll('[data-do]')].find(
          (n) =>
            n.dataset.do === focused &&
            n.dataset.id === active.dataset.id &&
            n.dataset.name === active.dataset.name,
        )
        target?.focus({ preventScroll: true })
        popup.scrollTop = pos
      }
    } else if (
      $('#modal [data-pass]') &&
      !s.room.access.passes.some((p) => p.id === $('#modal [data-pass]').dataset.pass)
    ) {
      modal(
        dialogHTML(
          'Pass closed',
          '<p>The pass was used, expired or revoked. It can no longer admit a new player.</p>',
          cmd('access', 'Room controls', 'group', 'sub'),
        ),
      )
    } else if ($('#modal [data-link]') && (s.room.invite !== before.room.invite || s.room.access.paused))
      popup.close()
  }
  if (s.room?.prompt && studio && !s.archived) prompt = s.room.prompt
  if (playing && s.room) {
    if (
      before?.room?.deadline &&
      !before.room.offered &&
      s.room.deadline > before.room.deadline + 1000 &&
      !s.room.reported
    )
      toast('The creator gave you more time.')
    const game = s.game?.title || 'Neon Quay'
    document.title = s.room.reported
      ? 'Run sent · ' + game
      : s.room.offered
        ? 'Start your turn · ' + game
        : s.room.seat
          ? 'Your turn · ' + game
          : `#${s.room.position} in line · ${game}`
  }
  if (s.focus !== before?.focus) compare = 'run'
  if (s.busy === 'test') compare = 'patch'
  if (s.busy === 'control') compare = 'tide'
  if (s.presenting) compare = s.presenting
  // Image updates never replace the range control as someone is dragging.
  const next =
    JSON.stringify(s, (k, v) =>
      ['frames', 'sha', 'deadline', 'expires', 'timings', 'revision', 'stream_views'].includes(k)
        ? undefined
        : v,
    ) +
    prompt +
    compare
  if (fingerprint === next) return
  fingerprint = next
  $('#library').hidden = !(studio && s.hardware && !s.archived && s.stage === 'ready')
  $('#library').disabled = !!s.busy
  $('#lobby').hidden = !(studio && !s.archived && s.stage === 'ready')
  $('#lobby').disabled = !!s.busy
  $('#lobby').classList.toggle('listed', !!s.lobby?.listed)
  $('#lobby').title = s.lobby?.listed ? 'Listed in stream lobby' : 'Stream lobby'
  const warning = s.warning || s.storage_warnings?.results
  if (
    !before ||
    before.hardware !== s.hardware ||
    (before.warning || before.storage_warnings?.results) !== warning
  ) {
    const kind = studio ? 'button' : 'span'
    $('#hardware').innerHTML =
      `<${kind} class="engine ${s.hardware ? 'gpu' : ''} ${warning ? 'attention' : ''}"
      ${studio ? `type="button" data-do="health" title="Studio health" aria-label="${s.hardware ? 'Virtax GPU' : 'Software replay'} · Studio health"` : ''}>
        ${i(warning ? 'info' : s.hardware ? 'chip' : 'screen', 16)}<span>${s.hardware ? 'Virtax GPU' : 'Software replay'}</span></${kind}>`
  }
  let html
  if (s.stage === 'error') html = blank('Startup failed', s.error)
  else if (studio && s.busy === 'run-tests') html = checkProgress(s.check_run)
  else if (s.busy === 'switch-game')
    html = blank(
      'Starting the next game',
      'Checking the build, opening the game and capturing its first frame.',
      true,
    )
  else if (s.busy === 'open-save') html = loading('reopen')
  else if (s.busy === 'use-save')
    html = blank(
      'Preparing the new source',
      'Checking the saved files and restoring the selected game.',
      true,
    )
  else if (s.busy === 'close-save')
    html = blank('Closing the review', 'Returning to your original game.', true)
  else if (s.stage !== 'ready') html = loading(s.stage, s.hardware, s.game?.title || 'Neon Quay')
  else if (broadcast) html = wall(s)
  else if (playing) html = player(s, power, returnTo)
  else {
    const rehearsal = s.room?.access.id === tab.getItem('ptm.rehearsal')
    const mine = rehearsal ? tab.getItem('ptm.handback') || '' : null
    html = creator(s, prompt, power, compare, mine)
  }
  if (studio && warning)
    html =
      `<button data-do="health" type="button" class="serviceWarning line">${i('info', 16)}${e(warning)} · View status</button>` +
      html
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
  const seatScroll = main.querySelector('.seats')?.scrollTop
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
  if (playing) sizePlayer(expanded)
  bindTap(main, (button, move) => {
    if (!popup.open && !retry) act('move', button, move).catch((error) => toast(error.message))
  })
  if (awaitingMove !== null || moves.has(pending)) syncMoveControls()
  if (seatScroll && main.querySelector('.seats')) main.querySelector('.seats').scrollTop = seatScroll
  for (const [n, frame] of channels) {
    // Don't flash a previous return when OBS cuts to a different scene.
    if (broadcast && !main.querySelector(`[data-frame="${n}"]`)) {
      channels.delete(n)
    } else paint(n, frame)
  }
  if (focus) main.querySelector(focus)?.focus({ preventScroll: true })
  if (playing && s.room?.reported && !before?.room?.reported)
    main.querySelector('.submitted button')?.focus({ preventScroll: true })
  clocks()
  if (playing && before?.room && !before.room.seat && s.room?.seat)
    toast(
      s.room.offered ? 'Your seat is ready. Start your turn now.' : 'Your turn! You have a private copy.',
    )
  if (studio && before?.room?.reports?.length < s.room?.reports?.length)
    toast(s.room.reports[0].author + ' sent a run.')
  if (studio && s.stage === 'ready' && tab.getItem('ptm.continue')) {
    // Consume this explicit, same-tab handback just once. A changed room,
    // missing return or busy studio falls back to the regular inbox.
    const room = tab.getItem('ptm.continue')
    tab.removeItem('ptm.continue')
    if (
      s.game?.explore &&
      room === s.room?.access.id &&
      room === tab.getItem('ptm.rehearsal') &&
      !s.focus &&
      !s.busy
    )
      main.querySelector('.pageTitle [data-do="take"]:enabled')?.click()
  }
  if (s.game?.explore && before?.game?.explore) {
    const current = (snapshot) => (playing ? snapshot.room?.game : snapshot.inspection || snapshot.source)
    const old = current(before),
      game = current(s)
    if (game && old && before.focus === s.focus && game.tick === old.tick + 1 && game.field === old.field)
      boardHint('That space is blocked.')
  }
}

function end() {
  if (finished) return
  finished = true
  if (expanded) {
    sizePlayer(false)
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {})
  }
  $('#timeWarning').hidden = true
  clearTimeout(reconnectTimer)
  main.inert = false
  connection.hidden = true
  $('#library').hidden = true
  $('#lobby').hidden = true
  $('#hardware').replaceChildren()
  tab.removeItem(key)
  popup.close()
  notice.hidden = true
  if (playing) clearSeat()
  if (practice) tab.removeItem('ptm.practice')
  const sent = state?.room?.reported
  const left = pending === 'leave'
  main.innerHTML = sent
    ? blank('Thanks for playing', 'Your run was sent to the creator.')
    : left
      ? blank('You left the playtest', 'Open the shared link to play again.')
      : playing && state?.room?.offered && state.room.deadline <= performance.now() + clockOffset + 1000
        ? blank(
            'Seat released',
            'The time to start ran out. Rejoin with the shared link or ask for a new pass.',
          )
        : playing
          ? blank(
              'Session closed',
              'Your seat expired or the creator ended this room. Ask for a new play link.',
            )
          : broadcast
            ? blank('Stream view closed', 'Waiting for the creator to update the stream link.')
            : blank(
                'Studio disconnected',
                'Run ./ptm link in the project directory to get the current studio URL.',
              )
  offerReturn()
  channels.clear()
  socket?.close()
  if (left && returnTo) {
    if (practice && sent && state.game?.explore) tab.setItem('ptm.continue', tab.getItem('ptm.rehearsal'))
    location.replace('/' + returnTo)
  }
}

function offerReturn() {
  if (returnTo)
    main
      .querySelector('.blank')
      ?.insertAdjacentHTML(
        'beforeend',
        `<a href="/${returnTo}" class="btn sub">${i('back', 17)}Back to ${returnTo}</a>`,
      )
}

function connectionStatus() {
  if (!retry || finished || broadcast) {
    connection.hidden = true
    return
  }
  const paused = retry > 10 || !navigator.onLine
  const submit = $('#modal [data-do="report"]')
  if (submit) submit.disabled = true
  connection.innerHTML = `<span>${
    !navigator.onLine
      ? 'Offline. Keep this tab open to reconnect.'
      : paused
        ? playing
          ? 'Connection lost. Your turn may have expired.'
          : 'Studio connection lost.'
        : 'Connection lost. Reconnecting…'
  }</span>${paused ? cmd('reconnect', 'Retry connection', 'reset', 'sub') : ''}`
  if (popup.open) popup.prepend(connection)
  else main.before(connection)
  connection.hidden = false
}
popup.addEventListener('close', connectionStatus)

function retryNow() {
  if (!retry || finished || socket?.readyState !== WebSocket.CLOSED) return
  clearTimeout(reconnectTimer)
  retry = 1
  connectionStatus()
  connect()
}
window.addEventListener('online', retryNow)
window.addEventListener('offline', () => {
  if (!finished) socket?.close()
})
window.addEventListener('pageshow', (event) => {
  if (event.persisted) retryNow()
})

function sameScene(a, b) {
  return (
    a.review?.mode === b.review?.mode &&
    a.review?.author === b.review?.author &&
    a.card?.qr === b.card?.qr &&
    !!a.room === !!b.room &&
    a.game?.title === b.game?.title
  )
}

function connect() {
  if (finished) return
  socket = new WebSocket(
    `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/${broadcast ? 'wall' : 'live'}?frames=png&pan=1${allowWebP ? '&webp=1' : ''}`,
  )
  const current = socket
  socket.binaryType = 'arraybuffer'
  socket.onopen = () => current.send(ticket)
  // A proxy can accept the socket without ever forwarding the first full frame.
  const opening = setTimeout(() => current.close(), 12000)
  let batch = null
  let decoding = false
  let queued = null
  const references = new Map()
  async function draw({ data, frames }) {
    // Decode offscreen for every role. A turn and its controls should appear
    // together, even on a slow device or during an OBS scene change.
    if (decoding) {
      if (!queued) queued = { frames: new Map() }
      queued.data = data
      // The socket sends changes only. Keep the newest picture per channel
      // while decoding, with at most one more batch waiting.
      for (const [n, picture] of frames) queued.frames.set(n, picture)
      return
    }
    const next = new Map()
    if (frames.size) {
      decoding = true
      try {
        await Promise.all(
          [...frames].map(async ([n, picture]) => {
            next.set(n, await preparePicture(picture))
          }),
        )
      } catch {
        current.close()
        return
      } finally {
        decoding = false
      }
      if (finished || current !== socket || current.readyState !== WebSocket.OPEN) return
    }
    clearTimeout(opening)
    if (retry) {
      retry = 0
      connectionStatus()
      notice.hidden = true
      main.inert = false
    }
    for (const [n, frame] of next) channels.set(n, frame)
    if (!state && tab.temporary && !broadcast)
      toast('Tab storage is blocked. Keep this page open and avoid reloading.')
    const latestScene = batch?.data || queued?.data
    if (broadcast && latestScene && !sameScene(data, latestScene)) {
      // The creator changed scenes while these images decoded. Keep the
      // channel updates for the next delta, but never show the withdrawn
      // scene. Rebuild even if we return to an otherwise identical grid.
      fingerprint = ''
    } else {
      render(data)
      for (const n of next.keys()) if (channels.has(n)) paint(n, channels.get(n))
    }
    if (queued) {
      const latest = queued
      queued = null
      return draw(latest)
    }
  }
  socket.onmessage = (event) => {
    if (finished || current !== socket) return
    // Never enable controls for a new turn against the previous turn's
    // picture. If a connection drops mid-batch, discard the partial update.
    if (typeof event.data === 'string') {
      const data = JSON.parse(event.data)
      if (data.ended || data.retry) return render(data)
      if (batch) return socket.close()
      if (data.server_time) {
        clockOffset = data.server_time - performance.now()
        delete data.server_time
      }
      batch = { data, waiting: new Set(data.updates), regions: data.regions, frames: new Map() }
      delete data.updates
      delete data.regions
    } else {
      const n = new Uint8Array(event.data)[0]
      if (!batch?.waiting.delete(n)) return socket.close()
      const bytes = new Uint8Array(event.data, 1)
      const region = batch.regions?.[n]
      const saved = references.get(n)
      const base = region && (region.previous ? saved?.last : saved?.base)
      if (region && !base) return socket.close()
      const packet = { bytes, region, base }
      references.set(n, { base: base || packet, last: packet })
      batch.frames.set(n, packet)
    }
    if (batch.waiting.size) return
    const complete = batch
    batch = null
    draw(complete)
  }
  socket.onclose = () => {
    clearTimeout(opening)
    references.clear()
    if (finished || current !== socket) return
    if (broadcast && state?.card) {
      fingerprint = ''
      main.innerHTML = blank('Reconnecting', 'Waiting for the game grid.', true)
    }
    main.inert = true
    ++retry
    connectionStatus()
    if ((broadcast || retry <= 10) && navigator.onLine)
      reconnectTimer = setTimeout(
        connect,
        Math.min(broadcast ? 15000 : 4000, 400 * retry) + Math.random() * 350,
      )
  }
}

function requestId() {
  return [...crypto.getRandomValues(new Uint8Array(16))]
    .map((n) => n.toString(16).padStart(2, '0'))
    .join('')
}

function actionTimeout(op) {
  // A combined run can boot as many as 64 fresh games. The creator can
  // stop after the current test or reopen the latest report after a reload.
  if (op === 'run-tests') return 2 * 60 * 60 * 1000
  if (
    ['keep', 'open-save', 'verify-save', 'close-save', 'use-save', 'switch-game', 'save-start'].includes(op)
  )
    return 25 * 60 * 1000
  if (['test', 'control', 'end', 'share'].includes(op)) return 4 * 60 * 1000
  return 75000
}

async function api(path, token, data) {
  const start = performance.now()
  const startedAt = Date.now()
  const command = path === '/api/action'
  const timeout = command ? actionTimeout(data.op) : path === '/api/check-viewer' ? 35000 : 12000
  const opts = {
    method: data ? 'POST' : 'GET',
    headers: headers(token),
    redirect: 'error',
    body: data ? JSON.stringify(data) : undefined,
  }
  if (command) opts.headers['Idempotency-Key'] = requestId()
  const send = async () => {
    const response = await fetch(path, { ...opts, signal: AbortSignal.timeout(timeout) })
    if (
      response.ok &&
      ((path.endsWith('/preview') && response.headers.get('Content-Type') === 'image/jpeg') ||
        (path.includes('/tests/') && response.headers.get('Content-Type') === 'application/json') ||
        (path.endsWith('/download') && response.headers.get('Content-Type') === 'application/zip') ||
        (path.endsWith('/junit') && response.headers.get('Content-Type') === 'application/xml'))
    )
      return response.blob()
    const result = await response.json().catch(() => null)
    if (!response.ok || !result) {
      const error = Error(result?.error || 'The studio is unavailable. Try again shortly.')
      error.status = response.status
      error.retryAfter = response.headers.get('Retry-After')
      throw error
    }
    return result
  }
  for (let attempt = 0; ; ++attempt) {
    try {
      return await send()
    } catch (error) {
      if (error.status && ![200, 502, 504].includes(error.status)) throw error
      if (!attempt && !['/api/rekey', '/api/check-viewer'].includes(path) && !finished) {
        await new Promise((resolve) => setTimeout(resolve, 350))
        // Completed actions are remembered for 120 s. A sleeping tab can
        // resume much later, even with a paused performance clock.
        const elapsed = Date.now() - startedAt
        if (!finished && elapsed >= 0 && elapsed < 90000 && performance.now() - start < 90000) continue
      }
      throw Error(
        command || path === '/api/rekey'
          ? 'Could not confirm that action. Check the current game before trying again.'
          : 'Could not reach the studio. Check your connection and try again.',
      )
    }
  }
}

function manualCopy(input) {
  const help = $('#copyHelp')
  if (input.type === 'text') {
    input.focus()
    input.select()
    if (help) help.textContent = 'Link selected. Use your device’s Copy command.'
  } else if (help) {
    help.textContent = 'Clipboard unavailable. Choose Show to select the link, then copy it manually.'
    $('#modal [data-do="reveal"]').focus()
  }
}

function maskedLink(text, url, shareable = false) {
  const offerShare = shareable && url.startsWith('https://') && typeof navigator.share === 'function'
  return `<label for="invite">${text}</label>
   <div class="line"><input type="password" id="invite" readonly autocomplete="off" value="${e(url)}">
    ${cmd('reveal', 'Show', '', 'sub')}
    ${offerShare ? cmd('share-link', 'Share…', 'share', 'sub') : ''}</div>`
}

function link() {
  if (!state?.room?.invite) return
  const url = invitation()
  const local = !state.viewer_url.startsWith('https://')
  modal(
    dialogHTML(
      local ? 'Local play link ready' : 'Play link ready',
      `<p data-link>${local ? 'Open a player on this computer.' : 'Share this link in chat. Anyone with it can play.'} ${state.capacity} private ${state.capacity === 1 ? 'copy starts' : 'copies start'} at tick ${state.room.tick}. ${state.room.queue_limit ? 'Extra players join a queue.' : 'There is no waiting list.'}</p>
     ${maskedLink('Player link', url, true)}
     <p class="hint">${local ? 'This link works on this computer only. ' : ''}Ending the room revokes it for everyone.</p>
     ${viewerCheck(state.viewer_url, true)}
     <div class="cardPrompt">${cmd('lobby', state.lobby?.listed ? 'Listed in lobby' : 'Stream lobby', 'group', 'sub')}
     <p class="hint">Use one pinned link for multiple rounds.</p></div>
     ${
       state.viewer_url.startsWith('https://') && !state.room.card_until
         ? `<div class="cardPrompt">
       ${cmd('show-card', 'Show QR in OBS', 'scan', 'sub')}
       <p class="hint">Replaces the grid for two minutes. Anyone watching can scan the link to join.</p></div>`
         : ''
     }`,
      `<a href="${e(url)}" class="btn ${local ? 'primary' : 'sub'}" target="_blank" rel="noopener noreferrer">${i('external', 16)}Open player</a>` +
        cmd('copy', 'Copy play link', 'copy', local ? 'sub' : 'primary'),
    ),
  )
}

async function manageLobby(op) {
  if (pending || retry || !studio) return
  if (op === 'lobby') return modal(lobbyControls(state, maskedLink))
  if (op === 'lobby-confirm') return modal(confirmLobby())
  if (op === 'lobby-keep-confirm') return modal(keepLobby())
  const action = op.slice('lobby-'.length)
  const data = { op: 'lobby', action, lobby: state.lobby?.id }
  if (['list', 'hide', 'show-card'].includes(action)) data.room = state.room?.access.id ?? null
  if (action === 'list') data.invite = state.room?.invite
  pending = op
  try {
    await api('/api/action', ticket, data)
    render(await api('/api/state', ticket))
    if (action === 'close') {
      popup.close()
      toast('Lobby link revoked')
    } else if (action === 'show-card' || action === 'hide-card') popup.close()
    else modal(lobbyControls(state, maskedLink))
  } finally {
    pending = null
  }
}

function showPass(result, rehearse = false) {
  if (!state.room?.access.passes.some((p) => p.id === result.id))
    return toast('This pass has expired or been revoked. Choose New pass to try again.')
  // Keep practice on the studio listener. The studio credential, player
  // pass and seat ticket stay in this tab and out of the address bar.
  if (rehearse && !tab.temporary && !tab.getItem('ptm.seat') && !tab.getItem('ptm.join')) {
    tab.removeItem('ptm.from-lobby')
    tab.removeItem('ptm.draft')
    tab.removeItem('ptm.handback')
    tab.setItem('ptm.rehearsal', state.room.access.id)
    tab.setItem('ptm.invite', result.pass)
    tab.setItem('ptm.practice', result.pass)
    if (!tab.temporary) {
      location.replace('/play')
      return
    }
    tab.removeItem('ptm.practice')
    tab.removeItem('ptm.invite')
  }
  const url = rehearse ? location.origin + '/play#' + result.pass : invitation(result.pass)
  const local = rehearse || !state.viewer_url.startsWith('https://')
  return modal(
    dialogHTML(
      rehearse ? 'Open your practice turn' : 'Single-use pass',
      `<p data-pass="${e(result.id)}">${
        rehearse
          ? 'Keep the studio open here. Play in a new tab, send your run and come back to this one.'
          : local
            ? 'One person can use this pass on this computer.'
            : 'Send this link privately to one player. They can reload in the same tab.'
      }
        The pass expires in <span class="timer" data-until="${result.expires}"></span>.</p>
      ${maskedLink('Player pass · ' + e(result.id), url)}
      <p class="hint">This is the only time the link will be shown. Revoke unused passes under Room controls.</p>`,
      `<a href="${e(url)}" class="btn ${local ? 'primary' : 'sub'}" target="_blank" rel="noopener noreferrer">${i('external', 16)}Open player</a>` +
        cmd('copy-pass', 'Copy pass', 'copy', local ? 'sub' : 'primary'),
    ),
  )
}

async function manage(action, button) {
  if (retry || !state?.room?.active || manage.busy) return
  const room = state.room.access.id
  const data =
    action === 'remove-waiter'
      ? { op: action, name: button.dataset.name, room }
      : {
          op: 'access',
          room,
          action: ['new-pass', 'practice-again'].includes(action) ? 'pass' : action,
          id: button?.dataset.id,
        }
  manage.busy = true
  try {
    const result = await api('/api/action', ticket, data)
    const fresh = await api('/api/state', ticket)
    render(fresh)
    if (state.room?.access.id !== room || !state.room.active) return
    if (result.pass) return showPass(result, action === 'practice-again')
    if (['public', 'rotate'].includes(action) && !state.room.access.paused && state.room.invite)
      return link()
    modal(roomControls(state.room, state.viewer_url))
  } finally {
    manage.busy = false
  }
}

let library,
  startOptions,
  search = ''
function showLibrary() {
  modal(libraryList(library, search, state.start_options?.length))
}
async function showSaved(run, message) {
  modal(savedDetail(run, !!state.room, message))
  const target = $('#startPicture')
  if (!target) return
  let url
  try {
    const bytes = await api('/api/library/' + run.id + '/start/preview', ticket)
    if (!target.isConnected || !popup.open) return
    const img = new Image()
    img.alt = run.game + ' at tick ' + run.tick
    url = img.src = URL.createObjectURL(bytes)
    await img.decode()
    if (target.isConnected && popup.open) target.replaceChildren(img)
  } catch {
    if (target.isConnected) target.textContent = 'Preview unavailable. Verify the saved file.'
  } finally {
    if (url) URL.revokeObjectURL(url)
  }
}
async function savedRuns(op, id) {
  if (retry || !studio || pending) return
  if (op === 'library' || op === 'saved-list') {
    if (op === 'library') search = ''
    library = await api('/api/library', ticket)
    return showLibrary()
  }
  if (op === 'new-start') {
    startOptions = state.start_options
    if (!startOptions?.length || state.busy) throw Error('Choose a playable position first.')
    return modal(saveStartDialog(startOptions, state.game?.title || 'Neon Quay'))
  }
  if (op === 'save-start') {
    const label = $('#startLabel').value.trim()
    if (!label) {
      $('#startLabel').focus()
      throw Error('Add a private name for this start.')
    }
    const which = $('#startChoice')?.value || startOptions[0].which
    const option = startOptions.find((item) => item.which === which)
    pending = op
    const dialog = $('#startLabel')
    const save = popup.querySelector('[data-do="save-start"]')
    save.disabled = dialog.disabled = true
    if ($('#startChoice')) $('#startChoice').disabled = true
    save.textContent = 'Saving…'
    try {
      const created = await api('/api/action', ticket, { op, label, ...option })
      search = ''
      library = await api('/api/library', ticket)
      const item = library.runs.find((r) => r.id === created.id)
      if (!popup.open || !dialog.isConnected || !item) return toast('Starting position saved.')
      return showSaved(item, 'Starting position saved.')
    } finally {
      pending = null
      if (dialog.isConnected) {
        save.disabled = dialog.disabled = false
        if ($('#startChoice')) $('#startChoice').disabled = false
        save.textContent = 'Save start'
      }
    }
  }
  const run = library?.runs.find((r) => r.id === id)
  if (!run) throw Error('This saved run is no longer available.')
  if (op === 'saved-detail') return showSaved(run)
  if (op === 'forget-confirm') return modal(forgetConfirm(run))
  const data = { op, id }
  if (op === 'open-save') data.version = state.source_version
  if (op === 'forget-save') data.confirm = id
  if (op === 'classify')
    Object.assign(data, { status: $('#runStatus')?.value || 'open', label: $('#runLabel').value })
  pending = op
  try {
    if (op === 'verify-save')
      modal(
        dialogHTML(
          'Verifying files',
          '<p role="status">Reading the private save and checking its contents.</p>',
        ),
      )
    if (op === 'open-save') popup.close()
    await api('/api/action', ticket, data)
    if (op === 'open-save' || !popup.open) return
    library = await api('/api/library', ticket)
    const updated = library.runs.find((r) => r.id === id)
    if (!updated) return showLibrary()
    return showSaved(
      updated,
      op === 'verify-save'
        ? updated.start_only
          ? 'File checksum matches.'
          : 'Both file checksums match.'
        : 'Details saved.',
    )
  } finally {
    pending = null
  }
}

function help() {
  if (state?.game) {
    const pack = state.game
    const shortcuts = pack.controls.map((_, n) => hotkey(pack, n))
    const buttons = pack.controls.map((key, n) => {
      const shortcut = shortcuts[n] === String(n + 1) ? '' : `<kbd>${keyLabel(pack, n)}</kbd> or `
      return `<div><dt>${e(key)}</dt><dd>${shortcut}<kbd>${n + 1}</kbd></dd></div>`
    })
    return modal(
      dialogHTML(
        'Playing ' + e(state.game.title),
        `<p>${e(state.game.challenge)}</p><dl>
    ${pack.tap ? '<div><dt>Click or tap the game</dt><dd>Tab to the screen, aim with arrows, then press Enter. Hold Shift for single pixels.</dd></div>' : ''}
    ${pack.drag ? '<div><dt>Drag</dt><dd>Swipe on the game. With the screen focused, press Space to pick up, aim with arrows and press Enter to drop. Escape cancels.</dd></div>' : ''}
    ${buttons.join('')}
    ${state.game.explore ? '<div><dt>Undo move</dt><dd><kbd>Z</kbd></dd></div>' : ''}
    ${(playing || !state.focus) && !shortcuts.includes('r') ? `<div><dt>${playing ? 'Try again' : 'Restart'}</dt><dd><kbd>R</kbd></dd></div>` : ''}
    ${shortcuts.includes('f') ? '' : '<div><dt>Fullscreen</dt><dd><kbd>F</kbd></dd></div>'}</dl>
    <p>${playing ? 'Send a run at any time after your first move.' : `Share your current move${shortcuts.includes('s') ? '' : ' with S'}. A player’s route can be replayed while the room is open.`}</p>`,
      ),
    )
  }
  modal(
    dialogHTML(
      'Playing Neon Quay',
      `<p>Get the robot past the pink gate. Choose a dash power and try to reach the crystal.</p>
    <dl><div><dt>Change power</dt><dd><kbd>←</kbd> <kbd>→</kbd></dd></div>
    <div><dt>Dash or jump</dt><dd><kbd>Space</kbd></dd></div>
    <div><dt>Try again</dt><dd><kbd>R</kbd></dd></div>
    ${playing ? '' : '<div><dt>Create a direct play link</dt><dd><kbd>S</kbd></dd></div>'}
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
  const stale = Number(button.dataset.version) !== state.room?.turn_version
  const hint = $('#inboxMessage')
  button.disabled = stale || !!state.room?.returns_full
  if (stale)
    hint.textContent =
      'This run changed in another tab. Close this note and check the game before sending. Your draft is still here.'
  hint.hidden = !button.disabled
}

function editor(creator, version = state.room?.turn_version) {
  modal(
    dialogHTML(
      creator ? 'Edit challenge' : 'Send your run',
      `<p>${creator ? 'Give players one thing to try. This question stays with the shared moment.' : 'Sending ends your turn. The creator can save your game, moves and note, and show the game on stream. Your note stays in the studio. Leave out personal information.'}</p>
      <label for="message">${creator ? 'Challenge' : 'Note to the creator (optional)'}</label>
      <textarea id="message" rows="3" maxlength="${creator ? 112 : 240}" placeholder="${creator ? 'What should players try?' : 'What happened?'}">${creator ? e(prompt) : ''}</textarea>
      ${creator ? '' : '<p class="hint" id="inboxMessage" role="status" hidden>The creator’s inbox is full. Keep this window open. Send run will be available when a place opens.</p>'}`,
      cmd('close', 'Cancel', '', 'plain') +
        cmd(
          creator ? 'save' : 'report',
          creator ? 'Save changes' : 'Send run',
          creator ? 'check' : 'flag',
          'primary',
          false,
          creator ? '' : `data-version="${version}"`,
        ),
    ),
  )
  if (!creator) {
    $('#message').value = tab.getItem('ptm.draft') || ''
    updateReportForm()
  }
}

async function act(op, button, tap) {
  if (op === 'reconnect') return retryNow()
  if (op === 'help') return help()
  if (op === 'sharing' && playing) return modal(sharingDetails())
  if (op === 'close') return popup.close()
  if (op === 'join-again') {
    clearSeat()
    return begin()
  }
  if (op === 'reload') return begin()
  if (retry) return
  if (!state || finished) return
  if (op === 'power-up' || op === 'power-down') {
    const input = $('#power')
    if (!input || input.disabled) return
    op === 'power-up' ? input.stepUp() : input.stepDown()
    return updatePower(input)
  }
  if (op === 'setup' && studio) return modal(streamSetup(state))
  if (op === 'lobby' || op.startsWith('lobby-')) return manageLobby(op)
  if (studio && ['games', 'game-details', 'new-board', 'game-confirm'].includes(op)) {
    if (pending || state.busy || !state.games || state.room) return
    if (op === 'games') {
      nextGame = null
      return modal(chooseGame(state))
    }
    if (op === 'game-details' || op === 'new-board') {
      const fresh = op === 'new-board'
      const choice = gameDetails(state, fresh ? state.selected : button.dataset.build, fresh)
      nextGame = choice.data
      if (!fresh || state.source.tick || state.previous || state.stream_views) return modal(choice.html)
    }
    if (!nextGame) return
    const data = nextGame
    nextGame = null
    popup.close()
    pending = data.op
    try {
      await api('/api/action', ticket, data)
      render(await api('/api/state', ticket))
      if (!finished && state.selected === data.build)
        toast(
          data.op === 'new-board'
            ? 'New board ready.'
            : 'New game ready. The lobby and OBS links are unchanged.',
        )
    } finally {
      pending = null
    }
    return
  }
  if (studio && (op === 'source-choice' || op === 'source-confirm')) {
    if (pending || state.busy) return
    if (op === 'source-choice') {
      const choice = sourceChoice(state, button, library)
      switchingSource = choice.data
      return modal(choice.html)
    }
    const data = switchingSource
    switchingSource = null
    if (!data) return
    popup.close()
    pending = data.op
    try {
      await api('/api/action', ticket, data)
      if (!finished) toast(data.op === 'undo-source' ? 'Previous source restored.' : 'New source ready.')
    } finally {
      pending = null
    }
    return
  }
  if (op === 'health' && studio) return modal(healthPanel(await api('/api/ops', ticket), state.viewer_url))
  if (op === 'check-viewer' && studio)
    return runViewerCheck(button, () => api('/api/check-viewer', ticket, {}))
  if (
    studio &&
    (op.startsWith('result-') ||
      ['results', 'save-results', 'collect-results', 'forget-results'].includes(op))
  )
    return results.act(op, button)
  if (
    [
      'library',
      'new-start',
      'save-start',
      'saved-list',
      'saved-detail',
      'forget-confirm',
      'forget-save',
      'classify',
      'verify-save',
      'open-save',
    ].includes(op)
  )
    return savedRuns(op, button.dataset.id)
  if (op === 'access' && state.room?.active) return modal(roomControls(state.room, state.viewer_url))
  if ((op === 'extend-room' || op === 'extend-turn') && studio && state.room?.active) {
    if (manage.busy) return
    const { access, clock_revision: revision } = state.room
    manage.busy = true
    try {
      const data = {
        op: 'extend',
        room: access.id,
        revision,
        target: op === 'extend-room' ? 'room' : 'turn',
      }
      if (data.target === 'turn')
        Object.assign(data, { seat: Number(button.dataset.seat), name: button.dataset.name })
      await api('/api/action', ticket, data)
      render(await api('/api/state', ticket))
    } finally {
      manage.busy = false
    }
    return
  }
  if (op === 'rotate-confirm' || op === 'remove-confirm')
    return modal(confirmAccess(op, button.dataset.name))
  if (
    [
      'pause',
      'resume',
      'public',
      'private',
      'new-pass',
      'practice-again',
      'revoke',
      'rotate',
      'remove-waiter',
    ].includes(op)
  )
    return manage(op, button)
  if (op === 'info') return modal(details(state))
  if (op === 'wall-reset-confirm')
    return modal(
      dialogHTML(
        'Replace the stream link?',
        '<p data-stream-link>This closes every connected stream view, including OBS. Update your browser source with the new link. Players and their links stay connected.</p>',
        cmd('wall', 'Cancel', '', 'plain') + cmd('wall-reset', 'Replace link', 'reset', 'danger'),
      ),
    )
  if (op === 'wall-reset' && studio && !pending) {
    pending = op
    try {
      await api('/api/rekey', ticket, { scope: 'wall' })
      render(await api('/api/state', ticket))
      return act('wall')
    } finally {
      pending = null
    }
  }
  if (op === 'wall') {
    const url = location.origin + '/wall#' + state.wall_key
    return modal(
      dialogHTML(
        'Stream view',
        `<p data-stream-link>Use this read-only view in a browser window or an OBS Browser Source at 1920 × 1080. During a playtest it shows your source and each player’s copy.</p>
       <p id="streamStatus" role="status" class="${state.stream_views ? 'positive' : ''}">${streamStatus(state.stream_views)}</p>
       <p class="hint">Includes browser previews. Check the picture in OBS before going live.</p>
       ${maskedLink('Private OBS link', url)}
       <p class="hint">Keep this link out of chat. Select Show on stream to show a takeover. Player notes and studio controls stay private.</p>
       ${cmd('wall-reset-confirm', 'Replace link', 'reset', 'textButton')}`,
        `<a href="${e(url)}" class="btn sub" target="_blank" rel="noopener noreferrer">${i('external', 16)}Open stream view</a>` +
          cmd('copy-wall', 'Copy OBS link', 'copy', 'primary'),
      ),
    )
  }
  if (op === 'expand') {
    if (document.fullscreenElement) return document.exitFullscreen()
    if (playing) return expandPlayer()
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
    return api('/api/action', ticket, {
      op: 'present',
      id: state.focus,
      view,
      version: state.source_version,
    })
  }
  if (op === 'show') {
    compare = button.dataset.view
    return render(state)
  }
  if (op === 'report-note') return editor(false)
  if (playing && op === 'send-first') return editor(false, Number(button.dataset.version))
  if (op === 'save') {
    prompt = $('#message').value.trim().replace(/\s+/g, ' ') || defaultPrompt
    tab.setItem(promptKey, prompt)
    popup.close()
    return render(state)
  }
  if (op === 'link') return link()
  if (op === 'show-card' || op === 'hide-card') {
    if (retry || !state.room?.active) return
    const { access, invite } = state.room
    await api('/api/action', ticket, { op: 'card', show: op === 'show-card', room: access.id, invite })
    popup.close()
    return
  }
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
    manualCopy(input)
    return
  }
  if (op === 'share-link' && studio && popup.open) {
    // The share sheet is only for the current public player or lobby link.
    const input = $('#invite')
    const url = input.value
    if (
      !url.startsWith('https://') ||
      !(
        (state.lobby && url === lobbyURL(state)) ||
        (state.room?.invite && !state.room.access.paused && url === invitation())
      )
    )
      return
    try {
      await navigator.share({ title: 'Play This Moment', url })
      if (input === $('#invite')) popup.close()
    } catch (err) {
      if (err.name !== 'AbortError' && input === $('#invite') && popup.open)
        throw Error('Sharing is unavailable. Use the copy button below to share this link.')
    }
    return
  }
  if (studio && ['copy', 'copy-pass', 'copy-lobby', 'copy-pinned', 'copy-wall'].includes(op)) {
    const pinned = op === 'copy-pinned'
    const url = op === 'copy' ? invitation() : pinned ? lobbyURL(state) : $('#invite').value
    const original = popup.open && $('#invite')
    try {
      await navigator.clipboard.writeText(url)
      if (original && original === $('#invite')) popup.close()
      const what =
        op === 'copy-pass'
          ? 'Single-use pass'
          : op === 'copy-wall'
            ? 'Private OBS link'
            : op === 'copy-lobby' || pinned
              ? 'Lobby link'
              : 'Play link'
      toast(what + ' copied')
    } catch {
      if (original && (!popup.open || original !== $('#invite'))) return
      if (!original && !popup.open) {
        if (op === 'copy' && state.room?.invite && invitation() === url) link()
        if (pinned && state.lobby && lobbyURL(state) === url) await manageLobby('lobby')
      }
      const input = $('#invite')
      if (!popup.open || input?.value !== url)
        return toast('Link changed. Open the latest link to copy it.')
      let message = $('#copyHelp')
      if (!message) {
        message = document.createElement('p')
        message.id = 'copyHelp'
        message.className = 'hint attention'
        message.setAttribute('role', 'status')
        input.parentElement.after(message)
      }
      manualCopy(input)
    }
    return
  }
  if (op === 'end-confirm') return modal(confirmEnd(state.room))
  if (op === 'discard-confirm') return modal(discardHeld(state.room))
  if (op === 'keep-confirm') {
    const run = state.room.reports.find((r) => r.id === state.focus)
    const estimate = ((state.room.start.allocated + run.handoff.allocated) / 2 ** 30).toFixed(1)
    return modal(
      dialogHTML(
        'Keep this run privately?',
        `<p>The shared start and player return take about ${estimate} GiB together. They include full VM disks, memory, graphics and the player note.</p>
       <p class="hint">Both files stay on the worker host until you delete them. Never post the archive or put it in Git.</p>`,
        cmd('close', 'Cancel', '', 'plain') +
          cmd(
            'keep',
            'Save locally',
            'layers',
            'primary',
            false,
            `data-id="${e(run.id)}" data-version="${state.source_version}"`,
          ),
      ),
    )
  }
  if (op === 'saved-link') {
    return modal(
      dialogHTML(
        'Run saved on this host',
        `<p>Open Saved runs in the studio to label, verify or reopen this game. You can also start a private review from the terminal.</p>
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
  if (op === 'export' || op === 'export-replay') {
    const id = state.focus
    const portable = op === 'export-replay'
    const result = await api((portable ? '/api/replay/' : '/api/case/') + id, ticket)
    const anchor = document.createElement('a')
    anchor.href = URL.createObjectURL(
      new Blob([JSON.stringify(result, null, 2) + '\n'], { type: 'application/json' }),
    )
    anchor.download = (portable ? 'replay-' : state.game ? 'inputs-' : 'neon-quay-') + id + '.json'
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(anchor.href), 2000)
    return
  }
  if (pending || retry) return
  if (playing && op === 'leave') {
    const r = state.room
    const canSend =
      r.game && !r.game.broken && (state.game ? r.game.tick > r.tick : r.game.outcome !== 'ready')
    if (!r.reported && (canSend || tab.getItem('ptm.draft')?.trim())) {
      const version = `data-version="${r.turn_version}"`
      return modal(
        dialogHTML(
          'Leave without sending?',
          '<p>Leaving gives up your seat and discards this turn and any unsent note.</p>',
          cmd('close', 'Keep playing', '', 'plain') +
            cmd('discard-turn', 'Discard turn', '', 'danger', false, version) +
            (canSend ? cmd('send-first', 'Send run', 'flag', 'primary', false, version) : ''),
        ),
      )
    }
  }
  if (playing && op === 'discard-turn') op = 'leave'
  const data = { op }
  if (playing && op === 'leave') data.version = Number(button.dataset.version ?? state.room.turn_version)
  if (state.room && ['free', 'recover'].includes(op)) data.room = state.room.access.id
  if (['end', 'save-end', 'discard-held'].includes(op)) {
    const { room, reports, revision } = button.dataset
    data.op = 'end'
    data.room = room || state.room.access.id
    if (reports != null) data.reports = reports ? reports.split(',') : []
    if (revision != null) data.revision = Number(revision)
    if (op === 'save-end') data.save = true
    if (op === 'discard-held') data.discard = room
  }
  if (op === 'dismiss') data.id = button.dataset.id
  if (op === 'recover') data.seat = Number(button.dataset.seat)
  if (op === 'free')
    Object.assign(data, { op: 'release', seat: Number(button.dataset.seat), name: button.dataset.name })
  if (op === 'share') data.prompt = prompt
  if (op === 'share-lobby') Object.assign(data, { op: 'share', list_in: button.dataset.listIn, prompt })
  if (op === 'share-private' || op === 'practice')
    Object.assign(data, { op: 'share', private: true, first_pass: true, prompt })
  if (
    studio &&
    [
      'share',
      'pulse',
      'dash',
      'move',
      'undo',
      'reset',
      'jump',
      'take',
      'back',
      'test',
      'control',
      'close-save',
    ].includes(data.op)
  )
    data.version = state.source_version
  if (playing && ['move', 'dash', 'retry', 'undo', 'report'].includes(data.op))
    data.version = op === 'report' ? Number(button.dataset.version) : state.room.turn_version
  if (op === 'dash') data.power = power
  if (op === 'move') {
    if (tap) data[tap.length === 4 ? 'drag' : 'tap'] = tap
    else data.button = Number(button.dataset.button)
  }
  if (op === 'report') data.note = $('#message').value
  if (op === 'take') {
    data.id = button.dataset.id
    compare = 'run'
  }
  if (op === 'test' || op === 'control') data.id = state.focus
  if (op === 'keep') Object.assign(data, { id: button.dataset.id, version: Number(button.dataset.version) })
  popup.close()
  pending = op
  if (moves.has(op)) {
    awaitingMove = data.version
    syncMoveControls()
  }
  try {
    const response = await api('/api/action', ticket, data)
    if (op === 'share') {
      if (!state?.room?.invite) render(await api('/api/state', ticket))
      link()
    }
    if (op === 'share-lobby') {
      render(await api('/api/state', ticket))
      const listed =
        state?.room?.access.id === response.listed_room &&
        state.lobby?.id === data.list_in &&
        state.lobby.listed
      toast(listed ? 'Round ready and listed in the lobby.' : 'The listing changed. Check the lobby.')
    }
    if (op === 'share-private' || op === 'practice') {
      render(await api('/api/state', ticket))
      if (!finished) return showPass(response, op === 'practice')
    }
    if (op === 'leave') end()
    if (op === 'dismiss') toast('Run removed from the room.')
    if (op === 'keep') return act('saved-link')
    if (data.op === 'end')
      toast(
        response.id ? 'Room closed. Reports saved in Results.' : 'Room closed. The play link has expired.',
      )
  } catch (err) {
    if (moves.has(op)) awaitingMove = null
    // Two people can submit the last free place before the socket update arrives.
    if (op === 'report' && !finished && state.room?.seat && !state.room.reported) {
      editor(false, data.version)
      $('#message').value = data.note
      $('#inboxMessage').textContent = err.message
      $('#inboxMessage').hidden = false
      return
    }
    throw err
  } finally {
    pending = null
    if (moves.has(op)) syncMoveControls()
  }
}

function updatePower(input) {
  power = Number(input.value)
  input.setAttribute('aria-valuetext', power + '%')
  $('#strength').value = power + '%'
  $('#fill').value = power - 10
  $('[data-do="power-down"]').disabled = power <= Number(input.min)
  $('[data-do="power-up"]').disabled = power >= Number(input.max)
}

document.addEventListener('input', (ev) => {
  if (ev.target.id === 'power') updatePower(ev.target)
  if (ev.target.id === 'resultSearch') results.search(ev.target)
  if (ev.target.id === 'savedSearch') {
    search = ev.target.value
    $('#savedRows').innerHTML = libraryRows(library.runs, search)
  }
  if (playing && ev.target.id === 'message') tab.setItem('ptm.draft', ev.target.value)
})
function tapTile(ev) {
  const img = ev.target
  const pad = img.closest('.monitor').querySelector('.gamepad')
  if (!pad?.querySelector('[data-do="move"]:enabled')) return
  // The screen uses object-fit: contain, including in portrait fullscreen.
  // Match the grid in examples/startrail/board.frag. Never plan a route.
  const box = img.getBoundingClientRect()
  const scale = Math.min(box.width / 640, box.height / 360)
  const x = (ev.clientX - box.left - box.width / 2) / scale + 320
  const y = (ev.clientY - box.top - box.height / 2) / scale + 180
  const col = Math.round((x - 158) / 62)
  const row = Math.round((y - 58) / 60)
  if (col < 0 || row < 0 || col > 6 || row > 4) return
  const [px, py] = img.dataset.pilot.split(',').map(Number)
  const dx = col - px,
    dy = row - py
  if (Math.abs(dx) + Math.abs(dy) !== 1) return boardHint('Choose a tile next to your astronaut.')
  const n = dx ? 2 + dx : 3 + dy
  pad.querySelector(`[data-button="${n}"]:enabled`)?.click()
}

document.addEventListener('click', (ev) => {
  if (notice.hasAttribute('data-board')) notice.hidden = true
  if (ev.target.matches('[data-pilot]') && state?.game?.explore && !popup.open) return tapTile(ev)
  const button = ev.target.closest('[data-do]')
  const tap = button?.hasAttribute('data-tap') && tapPosition(ev)
  if (button?.hasAttribute('data-tap') && (!tap || popup.open)) return
  if (button && !button.disabled)
    act(button.dataset.do, button, tap).catch((err) => {
      if (popup.open) {
        const error = popup.querySelector('[role=alert]') || document.createElement('p')
        error.setAttribute('role', 'alert')
        error.className = 'capacity'
        error.textContent = err.message
        $('#modal .dialogBody').prepend(error)
        popup.scrollTop = 0
      } else toast(err.message)
    })
  if (ev.target === popup) popup.close()
})
document.addEventListener('fullscreenchange', () => {
  if (playing) return sizePlayer(!!document.fullscreenElement && !finished)
  if (!document.fullscreenElement && state && !finished) {
    fingerprint = ''
    render(state)
  }
})
document.addEventListener('keydown', (ev) => {
  if (!broadcast && !popup.open && !ev.ctrlKey && !ev.metaKey && !ev.altKey && !retry && aimKey(ev)) return
  if (ev.key === 'Escape' && expanded && !document.fullscreenElement && !popup.open)
    return sizePlayer(false)
  if (broadcast || popup.open || ev.ctrlKey || ev.metaKey || ev.altKey || retry) return
  const input = $('#power')
  if (input && !input.disabled && ['ArrowLeft', 'ArrowRight'].includes(ev.key)) {
    if (ev.target === input) return
    ev.preventDefault()
    ev.key === 'ArrowRight' ? input.stepUp() : input.stepDown()
    return updatePower(input)
  }
  if (ev.isComposing || ev.target.closest('input, textarea, select, [contenteditable]')) return
  if (
    (ev.key === 'Enter' || ev.code === 'Space') &&
    ev.target.closest('button, a') &&
    ev.target.matches(':focus-visible')
  )
    return
  if (state?.game) {
    const key = ev.key.toLowerCase()
    const n = /^[1-6]$/.test(key)
      ? Number(key)
      : 1 + state.game.controls.findIndex((_, i) => hotkey(state.game, i) === key)
    if (n && main.querySelector('.gamepad')) {
      // A held or busy game key must never fall through to e.g. Share or Restart.
      ev.preventDefault()
      if (!ev.repeat) main.querySelector(`[data-button="${n}"]:enabled`)?.click()
      return
    }
  }
  if (ev.repeat) return
  const action = {
    ' ': state?.focus ? 'jump' : 'dash',
    f: 'expand',
    z: 'undo',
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
    if (broadcast) {
      main.innerHTML = blank('Stream view closed', 'Waiting for the creator to update the stream link.')
      return
    }
    main.innerHTML = blank(
      'Play This Moment',
      playing
        ? 'Open a complete play link from the creator.'
        : 'Open the creator link printed by ./ptm link or use a play link from a live room.',
    )
    return
  }
  if (playing) {
    const resume = tab.getItem('ptm.seat')
    const join_id = resume ? null : tab.getItem('ptm.join') || requestId()
    if (join_id) tab.setItem('ptm.join', join_id)
    const player = await api('/api/join', credential, { resume, join_id })
    ticket = player.ticket
    tab.setItem('ptm.seat', ticket)
    tab.removeItem('ptm.join')
  } else ticket = credential
  connect()
}
function begin() {
  if (inLobby)
    return watchLobby(main, credential, api, (t) => {
      clockOffset = t - performance.now()
      clocks()
    })
  main.innerHTML = blank('Connecting', 'Checking your link…', true)
  return start().catch((err) => {
    const closed = err.status === 410
    if (closed && practice) {
      // A consumed or revoked pass cannot start a second turn. Retain the
      // studio return route, without carrying a stale join into the next try.
      clearSeat()
      tab.removeItem(key)
      tab.removeItem('ptm.practice')
    }
    const stale = playing && closed && tab.getItem('ptm.seat')
    main.innerHTML = blank(
      closed
        ? practice
          ? 'Practice turn closed'
          : 'Link expired'
        : err.status === 429
          ? 'Room at capacity'
          : 'Unable to join',
      closed && practice ? 'Return to the studio and choose Try as player for a fresh turn.' : err.message,
      false,
      stale
        ? cmd('join-again', 'Try a new turn', 'reset', 'sub')
        : closed
          ? ''
          : cmd('reload', 'Try again', 'reset', 'sub'),
    )
    offerReturn()
  })
}
begin()
