import { blank, cmd, dialogHTML, escapeHTML as e, i } from './views.js'
import { tab } from './tab.js'
import { viewerCheck } from './operations.js'

export const lobbyURL = (s) => `${s.viewer_url || location.origin}/lobby#${s.lobby.key}`

export function lobbyControls(s, maskedLink) {
  const { lobby, room } = s
  if (!lobby)
    return dialogHTML(
      'Stream lobby',
      `<div data-lobby><p>${s.viewer_url.startsWith('https://') ? 'Pin one link in chat for the whole stream.' : 'Test a lobby on this computer. You’ll need an HTTPS viewer site to invite chat.'} Viewers can wait here between rounds without using a seat.</p>
      <p class="hint">You choose which open rooms appear. Private rounds stay hidden. The lobby closes when you stop the studio.</p></div>`,
      cmd('close', 'Cancel', '', 'plain') + cmd('lobby-open', 'Create lobby link', 'link', 'primary'),
    )
  const url = lobbyURL(s)
  const retention = lobby.kept
    ? '<p class="hint positive">Link kept on this host. After a restart, visitors wait until you list a round.</p>'
    : lobby.inactive
      ? '<p class="attention">This link lasts for this session. A saved lobby for this studio port could not load. Check the viewer address and game backend. To retire the old link, stop the studio and run ptm close-lobby --offline on this port.</p>'
      : `<p class="hint">This link expires when the studio stops.</p>${cmd('lobby-keep-confirm', 'Keep across restarts…', 'layers', 'textButton')}`
  const canList = room?.active && !room.access.private && !room.access.paused && !s.warning
  const canShow = s.viewer_url.startsWith('https://') && !s.focus && (!room || (canList && lobby.listed))
  const onStream = lobby.card_until
    ? cmd('lobby-hide-card', 'Hide lobby QR', 'screen', 'sub')
    : canShow
      ? `<div class="cardPrompt">
        ${cmd('lobby-show-card', 'Show lobby QR', 'scan', 'sub', s.busy)}
        <p class="hint">Shows the link in OBS for two minutes. Anyone who scans it can see future rounds you list.</p>
       </div>`
      : ''
  const hint = lobby.listed
    ? 'Visitors can see the shared start and challenge. Hiding this round leaves direct play links and current turns alone.'
    : !room?.active
      ? 'Choose Share to lobby in the studio to list your next round.'
      : room.access.private
        ? 'Pass-only rounds stay private. Open the room to chat before listing it.'
        : canList
          ? 'Listing shows the starting image and challenge to anyone with the lobby link.'
          : 'Wait until the room is accepting new arrivals to list it.'
  return dialogHTML(
    'Stream lobby',
    `<div data-lobby>
    <p>${s.viewer_url.startsWith('https://') ? 'Pin this link for multiple rounds.' : 'This lobby works only on this computer.'} Only rounds you list appear here.</p>
    ${maskedLink('Lobby link', url, true)}
    ${retention}
    ${onStream}
    ${viewerCheck(s.viewer_url, true)}
    <div class="lobbyChoice">
      <strong class="line">${i(lobby.listed ? 'group' : 'lock', 17)}${lobby.listed ? 'Listed in the lobby' : 'No round listed'}</strong>
      <p class="hint">${hint}</p>
      ${lobby.listed ? cmd('lobby-hide', 'Hide round', 'lock', 'sub') : canList ? cmd('lobby-list', 'List this round', 'share', 'sub') : ''}
    </div>
    <div class="line lobbyLinks"><a href="${e(url)}" class="textButton" target="_blank" rel="noopener noreferrer">${i('external', 16)}Open lobby</a>
    ${cmd('lobby-confirm', 'Close lobby', '', 'plain push')}</div></div>`,
    cmd('copy-lobby', 'Copy lobby link', 'copy', 'primary'),
  )
}

export function keepLobby() {
  return dialogHTML(
    'Keep this lobby link?',
    '<div data-lobby><p>Keep the link pinned in chat through studio restarts. Anyone with this link can see and join future rounds you list here.</p><p class="hint">Only the waiting link is saved on this host. Players need new tickets after a restart. Close the lobby to revoke the link.</p></div>',
    cmd('lobby', 'Cancel', '', 'plain') + cmd('lobby-keep', 'Keep link', 'layers', 'primary'),
  )
}

export function confirmLobby() {
  return dialogHTML(
    'Close the lobby?',
    '<p data-lobby>This stops new arrivals from this lobby and retires its link. Players keep their turns, queue places and direct play links.</p>',
    cmd('lobby', 'Cancel', '', 'plain') + cmd('lobby-close', 'Close lobby', 'exit', 'danger'),
  )
}

const checkLink = `<a class="deviceLink" href="/check" target="_blank" rel="noopener noreferrer" aria-label="Check my connection in a new tab">Check my connection ${i('external', 14)}</a>`

function waiting() {
  return `<section class="lobbyWait" role="status">
    <div class="lobbyArt" aria-hidden="true"><div class="lobbyOrbit">${i('group', 42)}</div></div>
    <div class="eyebrow">Stream lobby</div>
    <h1>Waiting for the next round</h1>
    <p>Keep this tab open. When the creator shares a playtest here, you can choose to join.</p>
    <div class="lobbyPolling line"><i></i> Checking for a new round</div>
    ${checkLink}
  </section>`
}

function round(room) {
  const played = tab.getItem('ptm.played') === room.id
  return `<section class="lobbyRound">
    <div class="lobbyPoster">
      <span class="lobbyPlaceholder">Loading preview…</span>
      <img alt="Starting position for ${e(room.title)}" hidden>
      <span class="lobbyTick">START / TICK ${room.tick}</span>
    </div>
    <div class="lobbyContent">
      <div class="line"><span class="eyebrow">Stream playtest</span><span class="push line">${i('clock', 15)}<span class="timer" data-until="${room.expires}"></span></span></div>
      <h1>${e(room.title)}</h1>
      <p>${e(room.prompt)}</p>
      ${played ? `<p class="lobbySent">${i('check', 16)} Run sent. Stay here for the next round or play again.</p>` : ''}
      <div class="lobbyCounts line" role="status"></div>
      <button type="button" class="btn primary" id="enterRound" disabled></button>
      <p class="lobbyFine">Your game can appear on stream. Your controls affect only your copy. No download required.</p>
      ${checkLink}
    </div>
  </section>`
}

export function watchLobby(main, key, api, syncClock) {
  document.title = 'Stream lobby · Play This Moment'
  if (!key) {
    main.innerHTML = blank('Stream lobby', 'Open the full lobby link from the creator.')
    return
  }
  const headers = { Authorization: 'Bearer ' + key }
  let timer,
    picture,
    fetchingPoster,
    selected,
    nextCheck = 0,
    nextPoster = 0,
    loading = false,
    entering = false,
    closed = false

  function clearPoster() {
    if (picture) URL.revokeObjectURL(picture)
    picture = null
    nextPoster = 0
    fetchingPoster = null
  }

  function closeLobby() {
    closed = true
    clearTimeout(timer)
    clearPoster()
    tab.removeItem('ptm.lobby')
    main.innerHTML = blank('Lobby closed', 'The creator can share a fresh lobby link for another stream.')
  }

  function retryTime(error, fallback) {
    const seconds = Number(error.retryAfter)
    const delay = seconds > 0 ? Math.min(seconds, 60) * 1000 : fallback
    return Date.now() + delay + Math.random() * 1500
  }

  function show(room) {
    const id = room?.id ?? null
    if (selected !== id) {
      clearPoster()
      selected = id
      main.innerHTML = room ? round(room) : waiting()
      document.title = (room ? room.title + ' · ' : '') + 'Stream lobby'
      main.querySelector('#enterRound')?.addEventListener('click', join)
    }
    if (!room) return
    const full = !room.free && room.waiting >= room.limit
    const btn = main.querySelector('#enterRound')
    const status = main.querySelector('.lobbyCounts')
    const played = tab.getItem('ptm.played') === room.id
    const seats =
      room.seats === 1
        ? room.free
          ? '1 seat free'
          : 'Seat taken'
        : `${room.free} of ${room.seats} seats free`
    const counts = `${seats} · ${room.limit ? room.waiting + ' in line' : 'No queue'}`
    if (status.textContent !== counts) status.textContent = counts
    btn.disabled = entering || room.paused || full
    if (!entering)
      btn.innerHTML = room.paused
        ? 'New arrivals paused'
        : full
          ? 'Round full · Checking for space'
          : room.free
            ? i('play', 17) + (played ? 'Play again' : 'Play this moment')
            : i('group', 17) + (played ? 'Join the queue again' : 'Join the queue')
  }

  async function join() {
    if (!selected || entering || closed || Date.now() < nextCheck) return
    const id = selected
    clearTimeout(timer)
    entering = true
    const btn = main.querySelector('#enterRound')
    btn.disabled = true
    btn.textContent = 'Opening your game…'
    try {
      const { entry } = await api('/api/lobby/enter', key, { id })
      if (id !== selected || closed) throw Error('The creator changed rounds. Choose again.')
      tab.setItem('ptm.from-lobby', entry)
      tab.setItem('ptm.listing', id)
      location.assign('/play#' + entry)
    } catch (error) {
      entering = false
      if (error.status === 410) return closeLobby()
      btn.textContent = error.message
      nextCheck = retryTime(error, 1200)
      schedule(0)
    }
  }

  function schedule(delay) {
    clearTimeout(timer)
    if (!closed && !entering && !document.hidden)
      timer = setTimeout(refresh, Math.max(delay, nextCheck - Date.now()))
  }

  async function read(path) {
    const response = await fetch(path, { headers, redirect: 'error', signal: AbortSignal.timeout(8000) })
    if (!response.ok) {
      const error = Error()
      error.status = response.status
      error.retryAfter = response.headers.get('Retry-After')
      throw error
    }
    return response
  }

  // A picture is optional. It must never hold up availability checks or
  // replace a newer round if this response arrives after the next poll.
  async function preview(id) {
    if (picture || fetchingPoster || Date.now() < nextPoster) return
    const image = main.querySelector('.lobbyPoster img')
    const label = main.querySelector('.lobbyPlaceholder')
    fetchingPoster = image
    try {
      const response = await read('/api/lobby/poster/' + id)
      const blob = await response.blob()
      if (fetchingPoster !== image) return
      picture = URL.createObjectURL(blob)
      image.src = picture
      await image.decode()
      if (fetchingPoster !== image) return
      image.hidden = false
      label.hidden = true
    } catch (error) {
      if (fetchingPoster !== image || entering) return
      if (error.status === 410) return closeLobby()
      if (error.status === 409) return show(null)
      clearPoster()
      image.removeAttribute('src')
      label.textContent = 'Preview unavailable'
      nextPoster = retryTime(error, 2500)
    } finally {
      if (fetchingPoster === image) fetchingPoster = null
    }
  }

  async function refresh() {
    if (closed || entering || loading || document.hidden) return
    if (Date.now() < nextCheck) return schedule(0)
    loading = true
    try {
      const { room, server_time } = await (await read('/api/lobby')).json()
      if (entering || closed || Date.now() < nextCheck) return
      show(room)
      syncClock(server_time)
      if (room) preview(room.id)
    } catch (error) {
      if (closed || entering || Date.now() < nextCheck) return
      if (error.status === 410) return closeLobby()
      nextCheck = retryTime(error, 3000)
      if (error.status === 429 && selected) {
        main.querySelector('.lobbyCounts').textContent = 'Checking availability…'
        const button = main.querySelector('#enterRound')
        button.disabled = true
        button.textContent = 'Waiting for an update'
        return
      }
      clearPoster()
      selected = undefined
      const message =
        error.status === 429
          ? 'Busy right now. Checking again shortly.'
          : 'Waiting for the studio to reconnect.'
      main.innerHTML = blank('Checking the lobby', message, true)
    } finally {
      loading = false
      schedule(3000 + Math.random() * 1500)
    }
  }

  document.addEventListener('visibilitychange', () => schedule(0))
  window.addEventListener('online', () => schedule(0))
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) {
      entering = false
      schedule(0)
    }
  })
  refresh()
}
