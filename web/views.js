import { icon as i } from './icons.js'

export const escapeHTML = (value) =>
  String(value).replace(
    /[&<>"']/g,
    (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch],
  )
const e = escapeHTML
const lock = (b) => (b ? 'disabled' : '')
const short = (str) => e(str.slice(0, 8))
const digits = (n) => String(n).padStart(2, '0')
const sec = (ms) => (ms / 1000).toFixed(2) + 's'
const dots = () => '<span class="progress" aria-hidden="true"></span>'
const cmd = (action, txt, svg, klass = '', disabled = false, extra = '') =>
  `<button type="button" class="btn ${klass}" data-do="${action}" ${lock(disabled)} ${extra}>${svg ? i(svg, 17) : ''}${txt}</button>`
const tool = (action, title, svg, disabled = false, extra = '') =>
  `<button type="button" class="square" data-do="${action}" title="${title}" aria-label="${title}" ${lock(disabled)} ${extra}>${i(svg, 17)}</button>`
const timer = (until) => `<span class="timer" data-until="${until}"></span>`
const label = (txt, type = '') => `<span class="tag ${type}">${txt}</span>`

export function avatar(n, empty = false) {
  const color = ['#88f3d2', '#a9b5ff', '#ffb376', '#ff99b7'][(n - 1) % 4]
  return `<svg width="32" height="32" class="avatar ${empty ? 'empty' : ''}" viewBox="0 0 32 32" aria-hidden="true">
  <rect width="32" height="32" rx="8" fill="${color}" opacity=".13"/>
  <path fill="${color}" d="M10 6h12v2h2v2h2v11h-2v2h-3v3H11v-3H8v-2H6V10h2V8h2z"/>
  <path fill="#15202b" d="M9 12h14v2h2v6h-2v2H9v-2H7v-6h2z"/>
  <path fill="${color}" d="M12 15h2v4h-2zm7 0h2v4h-2z"/>
  <path fill="white" fill-opacity=".5" d="M10 8h6v2h-6z"/>
 </svg>`
}

export function blank(title, detail, busy = false, button = '') {
  return `<div class="blank" role="status"><div class="blankSymbol">${busy ? dots() : i('play', 32)}</div>
  <h1>${e(title)}</h1><p>${e(detail)}</p>${button}</div>`
}

export function loading(stage, hardware, name) {
  if (stage === 'checking')
    return blank('Checking the studio', 'Verifying the game and available space before you play.', true)
  if (stage === 'recovering')
    return blank(
      'Recovering the playtest',
      'Checking the shared game and preparing fresh player copies. Joins will stay paused.',
      true,
    )
  if (stage === 'reopen')
    return blank(
      'Reopening saved game',
      'Importing the two private snapshots and checking their monitor frames.',
      true,
    )
  const task = stage === 'capture' ? 'Saving the starting point' : 'Starting ' + name
  return blank(
    task,
    hardware
      ? 'Starting a private Virtax game and checking the GPU display.'
      : 'Starting the local Mesa renderer.',
    true,
  )
}

function display(channel, label, attributes = '') {
  return `<canvas data-frame="${channel}" ${attributes} role="img" aria-label="${e(label)}" width="1280" height="720"></canvas>`
}

function pointerLabel(coords) {
  if (coords.length === 2) return 'Tap ' + coords.join(', ')
  return 'Drag ' + coords.slice(0, 2).join(', ') + ' → ' + coords.slice(2).join(', ')
}

function monitor(channel, title, game, options = {}) {
  const { tone = '', mask = '', buttons = '', small = false, tap = false } = options
  const pilot =
    game?.pilot && buttons && !small ? `data-pilot="${game.pilot.join(',')}" draggable="false"` : ''
  return `<section class="monitor ${tone}">
   <div class="screen">
    ${display(channel, title + ' game monitor', pilot)}
    ${
      tap && game?.window_size
        ? `<button type="button" data-do="move" data-tap="${game.window_size.join(',')}" ${tap.drag ? 'data-drag' : ''} ${lock(tap.locked)}><span></span>${tap.drag ? '<i aria-hidden="true"></i>' : ''}</button>`
        : `<div class="hud"><span class="osd"><span class="signal"></span>${e(title)}</span>
    ${small || mask ? '' : tool('expand', 'Toggle fullscreen', 'expand')}</div>`
    }
    ${mask}
   </div>
   ${buttons}
   </section>`
}

function controller(g, busy, own, power, attempts = 0, max = 12) {
  if (g.broken)
    return `<div class="controller result"><strong>Last move unconfirmed</strong>
    ${cmd(own ? 'reset' : 'retry', 'Restore start', 'reset', 'sub', busy || attempts >= max)}</div>`
  const ready = g.outcome === 'ready'
  const escaped = g.outcome === 'escaped'
  const show = g.busy || !!busy
  if (!ready) {
    const again = own ? 'reset' : 'retry'
    return `<div class="controller result ${escaped ? 'win' : ''}">
   <div class="line"><span class="iconbox">${i(escaped ? 'power' : 'reset')}</span>
    <div><strong>${escaped ? 'Gate bypassed!' : 'Gate held'}</strong>
    <div class="small">${g.power}% power · Tick ${g.tick}</div></div>
   </div>
   <div class="line actions">
    ${cmd(own ? 'reset' : 'retry', busy === again ? 'Restoring…' : own ? 'Reset source' : 'Try again', 'reset', 'sub', show || attempts >= max)}
    ${own ? '' : cmd('report-note', 'Send run', 'flag', 'primary', show)}
   </div>
  </div>`
  }
  return `<div class="controller">
  <div class="power-group">
   <label for="power"><span>Dash power</span><output for="power" id="strength">${power}%</output></label>
   <div class="powerAdjust">
   ${tool('power-down', 'Decrease power by 5%', 'minus', show || power <= 10, 'aria-controls="power"')}
   <div class="slider">
    <progress aria-hidden="true" id="fill" max="90" value="${power - 10}"></progress>
    <input id="power" type="range" aria-valuetext="${power}%" min="10" max="100" step="5" value="${power}" ${lock(show)}>
   </div>
   ${tool('power-up', 'Increase power by 5%', 'plus', show || power >= 100, 'aria-controls="power"')}
   </div>
  </div>
  <button type="button" data-do="dash" class="btn dash" ${lock(show)}>
   ${busy === 'dash' || (g.busy && busy !== 'pulse' && busy !== 'share') ? dots() + 'Dashing' : i('power') + 'Dash <kbd>Space</kbd>'}
  </button>
 </div>`
}

const undoButton = (unavailable) =>
  cmd('undo', 'Undo', 'undo', 'sub', unavailable, 'aria-label="Undo move" title="Undo move (Z)"')

function starProgress(score) {
  const stars = [1, 2, 3]
    .map((n) => `<span class="${n <= score ? 'lit' : ''}">${i('star', 16)}</span>`)
    .join('')
  return `<div class="starProgress">${stars}<span>${score === 3 ? 'Portal open' : score + ' of 3 stars'}</span></div>`
}

const directions = new Map([
  ['arrowleft', '←'],
  ['arrowup', '↑'],
  ['arrowright', '→'],
  ['arrowdown', '↓'],
])
const windowNames = {
  pygame: 'Pygame',
  love: 'LÖVE',
  godot3: 'Godot 3',
  godot4: 'Godot 4',
  'godot4-web': 'Godot 4 Web',
  native: 'Linux',
  web: 'HTML5',
}

// Browser navigation keys stay available. Every button retains its number,
// including when the guest key is Tab, Escape or a modifier.
export function hotkey(pack, n) {
  const key = pack.keys?.[n]
  const arrow = 'arrow' + (key ?? pack.controls[n]).toLowerCase()
  if (directions.has(arrow)) return arrow
  if (key === 'space') return ' '
  if (key === 'Return') return 'enter'
  if (key && /^[a-z07-9]$/.test(key)) return key
  return String(n + 1)
}

export function keyLabel(pack, n) {
  const key = hotkey(pack, n)
  return directions.get(key) || (key === ' ' ? 'Space' : key === 'enter' ? 'Enter' : key.toUpperCase())
}

function gameControls(pack, g, busy, limit) {
  const locked = g.broken || g.outcome !== 'ready' || g.tick >= limit
  const status = g.broken
    ? 'Restore the start'
    : g.outcome === 'won'
      ? 'You won!'
      : g.outcome === 'over'
        ? 'Run over'
        : g.tick >= limit
          ? 'Move limit reached'
          : 'Move ' + g.tick
  const keys = pack.controls
    .map((key, n) =>
      cmd(
        'move',
        `<kbd>${keyLabel(pack, n)}</kbd>${e(key)}`,
        '',
        'sub',
        busy || locked,
        `data-button="${n + 1}"`,
      ),
    )
    .join('')
  const tap = pack.tap && { locked: !!busy || locked, drag: pack.drag }
  const hint = tap?.drag ? ' · Tap or drag' : tap ? ' · Tap the game' : ''
  const buttons = `<div class="controller gamepad">
   <div class="padInfo"><strong>${status}</strong>${pack.explore ? starProgress(g.score) : `<div class="small">${pack.window ? windowNames[pack.window] + hint : 'Score ' + g.score}</div>`}</div>
   ${keys ? `<div class="buttons">${keys}</div>` : ''}
   ${tap ? tool('expand', 'Toggle fullscreen', 'expand') : ''}
 </div>`
  return { buttons, tap }
}

function dataStrip(g, hardware) {
  return `<div class="dataStrip"><span>${i('layers', 15)}Tick <b>${g.tick}</b></span>
  ${g.pulses == null ? '' : `<span>${i('water', 16)}Tide <b>${digits(g.pulses + 1)}</b></span>`}
  <span class="field">Field <b>${short(g.field)}</b></span>
  <button class="textButton push" type="button" data-do="info">${i('info', 15)}${hardware ? 'VM details' : 'Replay details'}</button>
 </div>`
}

function reportList(room, busy, pack) {
  const reports = room?.reports || []
  return `<section class="panel returns">
  <div class="panelHead"><h2>${i('flag')}Returned runs</h2><span class="count">${reports.length}</span>
    <button type="button" class="textButton push" data-do="results" ${lock(busy)}>Results ${i('arrow', 14)}</button></div>
  ${
    room?.collection.failed
      ? '<p role="status" class="capacity">Save failed. Check storage in Results. The studio will retry a full batch.</p>'
      : room?.collection.enabled
        ? `<p role="status" class="batchNotice">${i('layers', 15)} Automatic batches · ${room.returns_full ? 'Saving six returns…' : room.collection.collected + ' reports saved'}</p>`
        : room?.returns_full
          ? '<p role="status" class="capacity">Full. Remove a run or open Results to save and clear this batch. Keep playable copies first.</p>'
          : ''
  }
  ${
    reports.length
      ? reports
          .map(
            (
              r,
            ) => `<div class="returnedItem"><button type="button" class="return" data-do="take" data-id="${r.id}" ${lock(busy)}>
   <div class="line"><strong>${e(r.author)}</strong><span class="mono">${r.route.length ? moveCount(r.route.length) : r.power + '%'}</span>
    <span class="push small">${r.kept ? 'Saved' : pack?.window ? 'Take over' : r.route.length ? 'Score ' + r.score : r.results.patched?.passed ? 'Tested' : r.outcome === 'escaped' ? 'Bypass' : 'Blocked'}</span>
    ${i('arrow', 16)}</div>
   ${r.note ? `<p>${e(r.note)}</p>` : ''}</button>
   ${tool('dismiss-confirm', 'Remove ' + e(r.author) + '’s run from room', 'trash', busy, `data-id="${r.id}"`)}</div>`,
          )
          .join('')
      : `<div class="shelf"><span class="shelfArt">${i('layers', 25)}</span>
   <p>When a player sends a run, open it here and take over their game.</p></div>`
  }
 </section>`
}

const moveCount = (n) => n + (n === 1 ? ' move' : ' moves')
function seatRow(n, s, shared, busy, pack) {
  const active = s?.name
  let status = shared ? 'Ready for a player' : 'Waiting for a link'
  const game = s?.game
  if (active)
    status = s.reported
      ? 'Run sent'
      : s.attempts === 0
        ? 'Choosing power'
        : game.outcome === 'ready'
          ? 'Trying again'
          : game.power + '% · ' + (game.outcome === 'escaped' ? 'Escaped' : 'Blocked')
  if (active && game.score != null && !s.reported)
    status =
      game.outcome === 'won' ? 'Won' : `Move ${game.tick}${pack?.window ? '' : ' · Score ' + game.score}`
  if (s?.offered) status = 'Waiting to start'
  if (s?.op)
    status =
      {
        dash: 'Dashing…',
        report: 'Saving…',
        retry: 'Restoring…',
        restoring: 'Resetting…',
        offline: s?.retry_at ? 'Restoring soon' : 'Unavailable',
      }[s.op] || status
  return `<div class="seat ${active ? 'active' : ''}" data-seat="${n}">
   ${s ? `<div class="mini">${display(s.channel, 'Seat ' + n)}</div>` : avatar(n, true)}
   <div><strong>${e(active || 'Seat ' + digits(n))}</strong><span class="small ${game?.outcome === 'escaped' ? 'positive' : ''}">${status}</span></div>
   ${
     active
       ? tool('release', 'Release seat ' + n, 'exit', busy || !!s.op, `data-seat="${n}"`)
       : s?.op === 'offline'
         ? tool('recover', 'Restore seat ' + n, 'reset', busy, `data-seat="${n}"`)
         : `<span class="vacant ${shared && !s?.op ? 'ready' : ''}"></span>`
   }
 </div>`
}

// Keep S bound to an unlisted link. Publishing to everyone waiting in a
// lobby always takes an explicit click, even if it is the main action.
function invitations(s) {
  const local = !s.viewer_url.startsWith('https://')
  const disabled = s.busy || s.source.broken || s.source.outcome !== 'ready'
  const main = s.lobby ? 'share-lobby' : local ? 'practice' : 'share'
  const choices = [
    [
      'practice',
      'Try as player',
      'play',
      s.game?.explore
        ? 'Find your own route. You can send back an unfinished board.'
        : 'Play a copy and send it back to this studio.',
    ],
    [
      'share',
      local ? 'Create local link' : s.lobby ? 'Direct play link' : 'Share with chat',
      'link',
      s.lobby
        ? 'Open a round outside the lobby.'
        : local
          ? 'Open another player on this computer.'
          : 'Anyone with the link can join this round.',
    ],
    ['share-private', 'Start privately', 'lock', 'Invite one person per pass.'],
  ]
  if (s.lobby)
    choices.push(['share-lobby', 'Share to lobby', 'group', 'Everyone in your lobby will see this round.'])
  const primary = choices.find(([op]) => op === main)
  return {
    local,
    action: cmd(
      main,
      s.busy === 'share' ? dots() + 'Preparing…' : primary[1],
      primary[2],
      'primary',
      disabled || (main === 'share-lobby' && s.warning),
      main === 'share-lobby' ? `data-list-in="${e(s.lobby.id)}"` : '',
    ),
    guide: disabled && !s.busy ? 'Restart the source to open a new round.' : primary[3],
    options: choices
      .filter(([op]) => op !== main)
      .map(
        ([op, name, icon, detail]) =>
          `<button class="inviteOption" type="button" data-do="${op}" ${lock(disabled)}>
        ${i(icon, 18)}<span><strong>${name}</strong><small>${detail}</small></span>${i('arrow', 16)}
      </button>`,
      )
      .join(''),
  }
}

function roomPanel(s, prompt, invite) {
  const r = s.room
  const live = !!r?.active
  const n = r?.seats.filter((seat) => !!seat.name).length || 0
  const turn = s.turn_seconds % 60 ? s.turn_seconds + ' sec' : s.turn_seconds / 60 + ' min'
  const status = !r
    ? label(invite.local ? 'Local only' : 'HTTPS', invite.local ? '' : 'on')
    : r.preparing
      ? label(`${r.seats.length} / ${s.capacity}`, 'warm')
      : label(`${n} / ${s.capacity} playing`, live ? 'on' : '')
  return `<aside>
 <section class="panel room">
  <div class="panelHead"><h2>${i('group')}Playtest room</h2>
  ${status}</div>
  <div class="prompt">
   <div class="line"><span class="eyebrow">Challenge</span>${r ? '' : tool('edit', 'Edit challenge', 'pen', s.busy)}</div>
   <p>“${e(r?.prompt || prompt)}”</p>
  </div>
  ${
    !r
      ? `<div class="roomPlan">
    <div class="roomFacts"><span>${i('group', 15)}${s.capacity} ${s.capacity === 1 ? 'seat' : 'seats'}</span><span>${i('clock', 15)}${turn} turns</span>
    <span>${s.queue_limit ? 'Queue of ' + s.queue_limit : 'No queue'}</span></div>
    <p class="guide">${invite.guide}</p>
    ${invite.options}
  </div>`
      : `<div class="seats">${Array.from({ length: s.capacity }, (_, n) => seatRow(n + 1, r.seats[n], live, s.busy, s.game)).join('')}</div>`
  }
  <div class="roomFoot">
  ${r?.recovered && r.access.paused ? '<p class="resumeNotice" role="status">Recovered from the shared start. Previous play links have expired. Choose Room controls to reopen.</p>' : ''}
  ${
    live
      ? `<div class="line"><span>${r.queued} queued</span><em></em><span>${r.runs} ${r.runs === 1 ? 'run' : 'runs'}</span>
     <span class="push line">${i('clock', 14)}${timer(r.expires)}</span></div>
     <div class="line accessLine"><span>${r.access.paused ? 'Joins paused' : r.access.private ? 'Passes only' : s.lobby?.listed ? 'Listed in lobby' : invite.local ? 'Open on this computer' : 'Open to chat'}</span>
     <button class="textButton push" type="button" data-do="access">Room controls ${i('arrow', 14)}</button></div>`
      : r?.preparing
        ? `<div class="line" role="status">${dots()} Checking copies against tick ${r.tick}</div>
          <progress class="copyProgress" aria-label="Copies ready" value="${r.seats.length}" max="${s.capacity}"></progress>`
        : `<button type="button" class="textButton streamSetup" data-do="setup">
            ${i('screen', 17)}Stream setup ${i('arrow', 15)}</button>
          <p>${invite.local ? 'Links work only on this computer.' : e(new URL(s.viewer_url).host)}</p>`
  }
  </div>
 </section>
 ${reportList(r, s.busy, s.game)}
 </aside>`
}

function title(title, extra, right) {
  return `<div class="pageTitle"><div class="line title"><h1>${e(title)}</h1>${extra}</div><div class="line actions">${right}</div></div>`
}

export function creator(s, prompt, power, compare, mine = null) {
  if (s.room?.closing)
    return blank(
      'Room closed',
      s.busy
        ? 'Removing the player copies and temporary checkpoints.'
        : 'The worker could not finish cleanup. The studio will try again automatically.',
      !!s.busy,
      s.busy ? '' : cmd('end', 'Retry cleanup', 'reset', 'sub'),
    )
  if (s.room?.collection.holding) {
    const { reports, access } = s.room
    return blank(
      'Play ended · Reports waiting',
      `The studio could not save ${reports.length === 1 ? 'the last report' : 'the last ' + reports.length + ' reports'}. Player access has ended. Free space or remove old results. The studio will retry every 30 seconds.`,
      !!s.busy,
      cmd('end', 'Retry saving', 'layers', 'primary', s.busy, `data-room="${e(access.id)}"`) +
        cmd('results', 'Manage results', 'flag', 'sub', s.busy) +
        cmd('discard-confirm', 'Discard unsaved reports…', 'trash', 'plain', s.busy),
    )
  }
  if (s.focus && s.room) return s.game ? reviewMoves(s, compare) : review(s, compare)
  const r = s.room,
    g = s.source,
    b = s.busy,
    live = r?.active
  const invite = invitations(s)
  const rehearsal = live && r.access.private && mine !== null
  const ownRun = rehearsal && r.reports.find((report) => report.author === mine)
  const privateAction = ownRun
    ? cmd(
        'take',
        s.game && ownRun.outcome !== 'ready' ? 'Review my run' : 'Take over my run',
        'play',
        'primary',
        b,
        `data-id="${e(ownRun.id)}"`,
      )
    : rehearsal
      ? cmd('practice-again', 'Try as player', 'play', 'primary', b)
      : cmd('new-pass', 'New pass', 'lock', 'primary', b === 'end')
  const actions =
    (!r && s.games?.length > 1 ? cmd('games', 'Games', 'games', 'sub', b) : '') +
    tool('wall', 'Stream view for OBS', 'screen', false) +
    (live
      ? cmd('end-confirm', 'End room', '', 'sub', b) +
        (r.access.paused
          ? cmd('access', 'Joins paused', 'pause', 'sub')
          : r.access.private
            ? privateAction
            : (s.lobby?.listed
                ? cmd('copy-pinned', 'Copy lobby link', 'copy', 'primary', b === 'end')
                : cmd('copy', 'Copy play link', 'copy', 'primary', b === 'end')) +
              tool('link', 'Link options', 'link', b === 'end'))
      : invite.action)
  const status = live
    ? label(
        r.access.paused
          ? 'Joins paused'
          : rehearsal
            ? 'Practice'
            : r.access.private
              ? 'Passes only'
              : '<i></i> Room live',
        r.access.paused ? 'warm' : 'on',
      )
    : label(r ? 'Starting' : invite.local ? 'This computer' : 'Private', r ? 'warm' : '')
  const controls = s.game
    ? gameControls(s.game, g, b, s.game.source_limit)
    : { buttons: controller(g, b, true, power) }
  return (
    title(s.game?.title || 'Neon Quay', status, actions) +
    (s.lobby?.card_until
      ? `<div class="cardLive"><span class="line">${i('scan')} Lobby QR on stream ${timer(s.lobby.card_until)}</span>${cmd('lobby-hide-card', 'Hide lobby QR', 'screen', 'onAir')}</div>`
      : r?.card_until
        ? `<div class="cardLive"><span class="line">${i('scan')} QR on stream ${timer(r.card_until)}</span>${cmd('hide-card', 'Back to grid', 'screen', 'onAir')}</div>`
        : '') +
    `<div class="workspace">
   <div class="primaryCol">
    ${s.game?.explore && !r ? `<p class="question boardGoal">${i('star', 17)}<span>${e(prompt)}</span></p>` : ''}
    ${monitor(0, 'Source', g, controls)}
    ${s.previous ? `<div class="sourceUndo line"><span>${b === 'undo-source' ? 'Restoring previous game…' : 'Previous source · Tick ' + s.previous.tick}</span>${cmd('source-choice', 'Undo switch', 'reset', 'plain', b, 'data-which="undo"')}</div>` : ''}
    <div class="tools${s.game?.explore ? ' boardTools' : ''}">
     ${s.game?.explore ? undoButton(b || !s.can_undo) : ''}
     ${s.game?.explore && !r ? cmd('new-board', b === 'new-board' ? 'Shuffling…' : 'New board', 'shuffle', 'sub', b) : ''}
     ${s.game ? '' : cmd('pulse', 'Stir tide', 'water', 'sub', b || g.broken || g.pulses >= 6 || g.outcome !== 'ready')}
     ${cmd('reset', 'Restart', 'reset', 'plain', b)}
     ${s.start_options?.length ? tool('new-start', 'Save a starting position', 'layers', b) : ''}
     <div class="push subtle">${r ? `Shared at tick ${r.tick} · ${r.preparing ? 'Preparing seats' : 'Source stays independent'}` : s.game?.explore ? 'Tap a neighboring tile or use the arrow keys.' : s.game ? 'Make a move or share this start.' : 'Try to dash past the pink gate.'}</div>
    </div>
    ${dataStrip(g, s.hardware)}
    ${
      live
        ? `<div class="runFacts">
     <span>${i('check', 14)}${r.seats.length} starts verified</span>
     <span>Capture ${r.start.capture_ms} ms</span><span>Seats ready ${sec(r.warm_ms)}</span>
     ${s.recoverable ? `<span>${i('layers', 14)} Crash recovery on</span>` : ''}
     </div>`
        : ''
    }
   </div>
   ${roomPanel(s, prompt, invite)}
 </div>`
  )
}

function reviewTitle(s, report) {
  const live = !!s.presenting
  const present = cmd(
    'present',
    live ? 'Back to grid' : 'Show on stream',
    'screen',
    live ? 'onAir' : 'sub',
    !live && s.busy,
    `aria-pressed="${live}" title="${live ? 'OBS is showing this review. Return to the player grid.' : 'Send the game and comparisons to OBS. The note stays private.'}"`,
  )
  const right = s.archived
    ? cmd('take', 'Reset takeover', 'reset', 'sub', s.busy, `data-id="${report.id}"`) +
      (s.return_to_studio ? cmd('close-save', 'Back to studio', 'back', 'primary', s.busy) : '')
    : tool('access', 'Room controls', 'group') +
      present +
      (s.hardware
        ? report.kept
          ? cmd('saved-link', 'Saved locally', 'check', 'plain', s.busy)
          : cmd(
              'keep-confirm',
              s.busy === 'keep' ? dots() + 'Saving…' : 'Keep run',
              'layers',
              'sub',
              s.busy,
            )
        : '') +
      cmd('back', 'Back to studio', 'back', 'sub', s.busy)
  return title(
    report.author + '’s run',
    label(s.archived ? 'Saved review' : live ? '<i></i> On stream' : 'Takeover', 'on'),
    right,
  )
}
function reviewMoves(s, compare) {
  const report = s.room.reports.find((x) => x.id === s.focus)
  const g = s.inspection,
    b = s.busy,
    res = report.results
  if (!g)
    return blank('Restoring the returned run', 'Checking the game state and every monitor pixel.', true)
  const replay = compare !== 'run' && res.original
  const trial = res.diverged
    ? 'Route diverged. The returned copy is still playable.'
    : res.original?.passed
      ? s.game.window
        ? 'The replay matched every monitor pixel.'
        : 'Same score, game state and monitor pixels.'
      : 'Replaying the route…'
  const controls = gameControls(s.game, g, b, report.handoff.tick + s.game.review_limit)
  const side = replay
    ? `<section class="panel testView">
    <span class="eyebrow">Same starting snapshot · ${moveCount(report.route.length)}</span>
    <div class="pair">
      <div class="testcol"><h3>Returned</h3>${monitor(8, 'Returned', null, { small: true })}</div>
      <div class="testcol"><h3>Replayed</h3>${monitor(5, 'Replayed', null, { small: true })}</div>
    </div>
    <div class="verdict ${res.original.passed ? 'pass' : ''}">${res.original.passed ? i('check') : res.diverged ? i('info') : dots()}${trial}</div></section>`
    : monitor(4, 'Returned run', g, controls)
  return (
    reviewTitle(s, report) +
    `<div class="workspace">
   <div class="primaryCol">
    ${
      res.original
        ? `<div class="tabs">
       ${cmd('show', 'Takeover', '', replay ? '' : 'current', b, 'data-view="run"')}
       ${cmd('show', 'Replay', '', replay ? 'current' : '', b, 'data-view="patch"')}</div>`
        : ''
    }
    ${side}
    ${!replay && s.game.explore && (s.can_undo || g.outcome === 'ready') ? `<div class="tools boardTools">${undoButton(b || !s.can_undo)}<span class="subtle">The original run stays intact.</span></div>` : ''}
    ${dataStrip(g, s.hardware)}
    ${!replay && s.use_view ? `<div class="sourceChoice line"><span>Start the next playtest here</span>${cmd('source-choice', b === 'use-view' ? 'Switching…' : 'Use as source', 'play', 'sub', b, 'data-which="view"')}</div>` : ''}
   </div>
   <aside>
    <section class="panel details">
     <div class="panelHead"><h2>${i('flag')}Player report</h2>${label(s.game.window ? moveCount(report.route.length) : 'Score ' + report.score)}</div>
     ${report.note ? `<p class="quote">“${e(report.note)}”</p>` : ''}
     <dl><div><dt>At capture</dt><dd>Move ${s.room.tick}</dd></div>
      <div><dt>Returned</dt><dd>Move ${report.handoff.tick}</dd></div>
      <div><dt>Restored in</dt><dd>${sec(g.ready_ms)}</dd></div></dl>
    </section>
    <section class="panel testbox">
     <h2>${i('compare')}Input trace</h2>
     <p>${report.route.map((n) => e(Array.isArray(n) ? pointerLabel(n) : s.game.controls[n - 1])).join(' · ')}</p>
     ${cmd('test', b === 'test' ? dots() + 'Replaying…' : 'Replay moves', 'play', 'primary wide', b)}
     ${s.game.replay ? cmd('export-replay', 'Download replay test', 'download', 'sub wide', b) : ''}
     ${cmd('export', 'Download inputs', 'download', 'plain wide', b)}
     <p class="small">${s.game.replay ? 'The replay test includes the initial game variant, setup and moves for a fresh build. Inputs alone record the route.' : 'Replay uses the starting snapshot. The input file records the route.'} ${s.hardware && !report.kept ? 'Keep the run to reopen it after the room closes.' : ''}</p>
    </section>
   </aside>
  </div>`
  )
}
function review(s, compare) {
  const report = s.room.reports.find((x) => x.id === s.focus),
    g = s.inspection
  const r = report.results,
    b = s.busy
  const testing = b === 'test'
  if (!g)
    return blank(
      'Restoring the returned run',
      'Checking the original process and matching the monitor frame.',
      true,
    )
  const buttons = `<div class="controller result">
   <div><strong>${report.outcome === 'escaped' ? 'Beyond the gate' : 'Stopped at the gate'}</strong><div class="small">Tick ${g.tick} · Field ${short(g.field)}</div></div>
   ${cmd('jump', b === 'jump' ? 'Jumping…' : 'Jump', 'run', 'primary', b)}</div>`
  const rows = [
    ['Power', report.power + '%'],
    ['Shared at', 'Tick ' + s.room.tick],
    ['Returned at', 'Tick ' + report.handoff.tick],
    ['Loaded in', sec(g.ready_ms)],
  ]
  const done = r.patched?.passed && r.patched?.blocked === r.patched?.tested && !r.diverged
  const isControl = compare === 'tide' && r.cleared
  const tabs = r.original
    ? `<div class="tabs" role="group" aria-label="Review mode">
   ${[['run', 'Takeover'], ['patch', 'Gate fix'], ...(r.cleared ? [['tide', 'Tide test']] : [])]
     .map(([view, text]) =>
       cmd(
         'show',
         text,
         '',
         compare === view ? 'current' : '',
         b,
         `data-view="${view}" aria-pressed="${compare === view}"`,
       ),
     )
     .join('')}
   </div>`
    : ''
  return (
    reviewTitle(s, report) +
    `<div class="workspace">
  <div class="primaryCol">
   ${tabs}
   ${compare === 'run' || (!r.original && !r.diverged) ? monitor(4, 'Returned run', g, { buttons }) : testView(r, report, isControl)}
   <div class="dataStrip"><span>${i('check', 15)}Start verified</span>
    <span>Frame <b>${short(report.handoff.sha)}</b></span>
    <button type="button" class="textButton push" data-do="info">${i('info', 15)}Details</button></div>
  </div>
  <aside>
   <section class="panel details">
    <div class="panelHead"><h2>${i('flag')}Player report</h2>${label(report.outcome === 'escaped' ? 'Bypass' : 'Blocked', report.outcome === 'escaped' ? 'warm' : '')}</div>
    ${report.note ? `<p class="quote">“${e(report.note)}”</p>` : ''}
    <dl>${rows.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('')}</dl>
   </section>
   <section class="panel testbox">
    <h2>${i('compare')}Regression test</h2>
    <p>${done ? 'The patched rule checked the entire path between ticks.' : 'Replay the same input with the original gate and a patch that checks the entire dash path.'}</p>
    ${cmd('test', testing ? dots() + 'Replaying…' : r.original ? 'Rerun test' : 'Test patch', testing ? '' : 'play', 'primary wide', b)}
    ${r.patched?.tested && !r.diverged ? cmd('control', b === 'control' ? dots() + 'Clearing tide…' : 'Replay without tide', b === 'control' ? '' : 'water', 'sub wide', b) : ''}
    ${cmd('export', 'Download test', 'download', 'plain wide', b)}
   </section>
  </aside>
 </div>`
  )
}
function testView(r, report, control) {
  const row = (key, n, name) => {
    let res = r[key]
    let status = !res ? 'Queued' : res.testing ? 'Replaying' : res.passed ? 'Blocked' : 'Escaped'
    return `<div class="testcol"><div class="line"><h3>${name}</h3>
    ${label(status, res?.testing ? 'warm' : res?.passed ? 'on' : res ? 'bad' : '')}</div>
    ${res ? monitor(n, name, null, { small: true }) : '<div class="waitScreen">' + dots() + '</div>'}
    <p>${!res?.tested ? 'Waiting for the result…' : control ? `Wind ${res.wind} · End tick ${res.tick}` : `${res.blocked} of ${res.tested} power levels blocked`}</p>
   </div>`
  }
  const final = r.patched?.passed && r.patched?.blocked === 19
  if (control)
    return `<section class="panel testView">
   <div class="line"><span class="eyebrow">Same rule · ${report.power}% power</span>${label('GPU tide')}</div>
   <div class="pair">${row('original', 5, 'Restored tide') + row('cleared', 7, 'Empty tide')}</div>
   <div class="verdict">${
     control.testing
       ? dots() + 'Clearing the restored textures…'
       : i('water') +
         (r.original.passed === control.passed
           ? 'Same outcome with an empty tide.'
           : 'Clearing the GPU tide changed the outcome.')
   }</div>
   <p class="controlHelp">Same starting tick, robot position and gate code. Only the water textures were cleared before the robot sampled the wind.</p>
 </section>`
  return `<section class="panel testView">
   <div class="line"><span class="eyebrow">Same input · ${report.power}% power</span>
    ${label('Tick ' + report.handoff.tick)}</div>
   <div class="pair">${row('original', 5, 'Original') + row('patched', 6, 'Patched')}</div>
   <div class="verdict ${final ? 'pass' : ''}">${
     r.diverged
       ? 'Replay could not be verified. Check the studio log.'
       : final
         ? i('check') +
           (r.original.passed ? 'Both runs held the gate.' : 'Reproduced the bypass. The patch held.')
         : r.patched?.tested
           ? 'The patch failed the gate check.'
           : dots() + 'Restoring the same start for each rule…'
   }</div>
 </section>`
}

export function player(s, power, returnTo) {
  return (
    playerView(s, power, returnTo) +
    `<div class="watching playDisclosure">${i('screen', 16)}
    <span>Your game may appear on stream.</span>
    <button type="button" data-do="sharing" aria-haspopup="dialog">What’s shared?</button>
  </div>`
  )
}

export function sharingDetails() {
  return dialogHTML(
    'What’s shared?',
    `<div class="sharingInfo"><p><strong>On stream</strong><br>The creator can show your game, progress and assigned player name. This page doesn’t use your camera, microphone or desktop.</p>
     <p><strong>When you send a run</strong><br>The creator can continue your game, save a copy and use your moves in a test. Leaving the room does not delete saved copies.</p>
     <p><strong>Your note</strong><br>The creator can read and save it. It stays out of the stream view and exported tests. Please leave out personal information.</p></div>`,
    cmd('close', 'Got it', 'check', 'primary'),
  )
}

function playerView(s, power, returnTo) {
  const r = s.room
  const name = s.game?.title || 'Neon Quay'
  if (!r.seat)
    return `<div class="watching">
  ${title(name, label('Queued', 'warm'), cmd('leave', 'Leave queue', 'exit', 'plain'))}
  ${monitor(0, 'Shared moment', null, { mask: `<div class="queue" role="status"><strong>You’re #${r.position} in line</strong><p>Keep this tab open. ${r.ready_seconds ? 'When a seat opens, you’ll have up to ' + r.ready_seconds + ' seconds to start.' : 'Your turn starts here automatically.'}</p></div>` })}
  <div class="under"><span>${e(r.player)} · ${r.queued} waiting</span>${r.next_turn ? `<span class="line">Next turn limit in ${timer(r.next_turn)}</span>` : '<span>Preparing a fresh game</span>'}</div>
  <p class="question">${i('chat')}<span>“${e(r.prompt)}”</span></p></div>`
  if (r.offered)
    return `<div class="watching">
  ${title(name, label('Ready', 'warm'), cmd('leave', 'Pass seat', 'exit', 'plain'))}
  ${monitor(0, 'Shared moment', null, { mask: `<div class="queue turnOffer"><strong>Your seat is ready</strong><p>Start within ${timer(r.deadline)}</p>${cmd('start-turn', 'Start my turn', 'play', 'primary')}</div>` })}
  <div class="under"><span>${e(r.player)} · Seat ${digits(r.seat)}</span><span>When time runs out, this seat goes to the next player.</span></div>
  <p class="question">${i('chat')}<span>“${e(r.prompt)}”</span></p></div>`
  const g = r.game
  const capacity =
    r.returns_full && !r.reported && r.op !== 'report'
      ? '<p role="status" class="capacity">The creator’s inbox is full. You can keep playing or draft a note while you wait.</p>'
      : ''
  const badge = `<span class="identity">${avatar(r.seat)}${e(r.player)}</span>`
  const head = title(
    name,
    badge,
    r.reported
      ? ''
      : returnTo
        ? cmd('leave', 'Back to ' + returnTo, 'back', 'plain', !!r.op)
        : cmd('leave', 'Leave seat', 'exit', 'plain', !!r.op),
  )
  if (r.reported) {
    const practice = returnTo === 'studio'
    const resume = practice && s.game?.explore
    const complete = s.game && g.outcome !== 'ready'
    const advice = resume
      ? complete
        ? 'You can replay your moves in the studio.'
        : 'Pick up exactly where you stopped. Your original board stays intact.'
      : practice
        ? complete
          ? 'Open your run in the studio to replay your moves.'
          : 'Take over your run when you get back to the studio.'
        : returnTo
          ? 'The creator has your run. You can wait in the lobby for the next round.'
          : complete
            ? 'The creator can replay your moves. You can close this tab.'
            : 'The creator can take over your game. You can close this tab.'
    const receipt = `<div class="controller submitted">
      <span class="iconbox">${i('check')}</span><div role="status"><strong>Run sent</strong><p>${advice}</p></div>
      ${cmd('leave', resume ? (complete ? 'Review in studio' : 'Continue in studio') : returnTo ? 'Back to ' + returnTo : 'Done', returnTo ? 'back' : 'check', returnTo ? 'primary' : 'sub', !!r.op)}</div>`
    return `<div class="watching">${head}${monitor(0, 'Your run', g, { buttons: receipt })}</div>`
  }
  if (s.game) {
    const moved = g.tick - r.tick
    const limit = Math.min(
      r.tick + s.game.path_limit,
      g.tick + r.limit - r.attempts,
      s.game.turn_limit ?? Infinity,
    )
    const progress =
      g.outcome === 'ready'
        ? `${moved} of ${limit - r.tick} ${limit - r.tick === 1 ? 'move' : 'moves'} this run`
        : `${moved} ${moved === 1 ? 'move' : 'moves'} this run`
    return `<div class="watching">${head}
    <p class="question">${i('chat')}<span>“${e(r.prompt)}”</span></p>
    ${monitor(0, 'Your run', g, gameControls(s.game, g, r.op, limit))}${capacity}
    <div class="under${s.game.explore ? ' trailActions' : ''}"><div class="line actions">
     ${s.game.explore ? undoButton(!!r.op || !moved || g.broken || r.attempts >= r.limit) : ''}
     ${cmd('retry', 'Try again', 'reset', 'sub', !!r.op || (!moved && !g.broken) || r.attempts >= r.limit)}
     ${cmd('report-note', 'Send run', 'flag', 'primary', !!r.op || !moved || g.broken)}
    </div><div class="line">${progress}<em></em>${i('clock', 14)}${timer(r.deadline)}</div></div>
    ${s.game.explore ? `<p class="routeTip">${trailAdvice(g, r, moved, limit, returnTo === 'studio')}</p>` : ''}
   </div>`
  }
  const bottom = controller(g, r.op, false, power, r.attempts, r.limit)
  const detail =
    r.attempts >= r.limit
      ? 'Attempt limit reached. Send this run or leave your seat.'
      : g.outcome === 'ready'
        ? 'Choose a power and dash past the pink gate to grab the crystal.'
        : g.outcome === 'escaped'
          ? 'You got through. Send this run so the creator can try it.'
          : 'Try another power or send this attempt back to the studio.'
  return `<div class="watching">${head}
   <p class="question">${i('chat')}<span>“${e(r.prompt)}”</span></p>
   ${monitor(0, 'Your run', g, { buttons: bottom })}${capacity}
   <div class="under"><span>${detail}</span>
    <div class="line"><span>Attempt ${Math.max(1, r.attempts + (g.outcome === 'ready' && !r.op ? 1 : 0))}</span><em></em>${i('clock', 14)}${timer(r.deadline)}</div></div>
 </div>`
}

function trailAdvice(game, room, moved, limit, practice) {
  if (game.broken) return 'Choose Try again to restore the shared board.'
  if (room.attempts >= room.limit) return 'Turn limit reached. Send this run or leave the seat.'
  if (!moved) return 'Tap a neighboring tile or use the arrow keys. Undo takes back one move.'
  if (game.outcome === 'won') return 'You made it! Send your route or try another way.'
  if (game.outcome === 'over' || game.tick >= limit)
    return 'No moves left. Undo a move, try again or send this route.'
  return practice
    ? 'Send an unfinished run to keep playing it in the studio.'
    : 'You can send this run unfinished. The creator can take the next move.'
}

export function dialogHTML(heading, content, footer = '') {
  return `<div class="panelHead"><h2 id="dialogTitle">${heading}</h2>${tool('close', 'Close dialog', 'cross')}</div>
   <div class="dialogBody">${content}</div>${footer ? `<div class="modalActions">${footer}</div>` : ''}`
}
export function details(s) {
  const r = s.room
  const rows = [
    ['Backend', s.engine],
    [s.game?.window ? 'Monitor renderer' : 'Renderer', s.source.renderer],
    ...(s.game?.window ? [['Game window', windowNames[s.game.window] + ' · Private X11 display']] : []),
    ['Source', s.source.name],
    ['Process nonce', s.source.process],
    ['Current field', s.source.field],
  ]
  if (r)
    rows.push(
      ['Point', r.start.id],
      ['Shared field', r.start.field],
      ['Shared frame', r.start.sha],
      ['Capture', r.start.capture_ms + ' ms'],
      ...(s.hardware ? [['VirGL state', (r.start.gpu_bytes / 1048576).toFixed(1) + ' MiB']] : []),
      ...r.seats.map((seat) => ['Seat ' + seat.number, seat.machine + ' · ' + seat.ready_ms + ' ms']),
    )
  if (s.recoverable) rows.push(['Crash recovery', 'Shared start and returns'])
  if (s.inspection) rows.push(['Returned copy', s.inspection.name], ['Current tick', s.inspection.tick])
  return dialogHTML(
    'Session details',
    `<dl class="facts">${rows.map(([k, v]) => `<div><dt>${k}</dt><dd>${e(v)}</dd></div>`).join('')}</dl>
  <p>${s.hardware ? (s.game?.window ? 'Each restore checks the adapter process, move count and every monitor pixel. Hidden game variables are not inspected.' : 'Each restore checks the process, simulation tick, game fingerprint and every monitor pixel before admitting a player.') : 'Software preview reconstructs each start by replaying inputs in an independent native process. No VM is captured.'}</p>`,
  )
}

function onStream(s) {
  const { mode, author, moves, power, left, right, start, playing } = s.review
  const run = mode === 'run'
  const tide = mode === 'tide'
  const kit = !!s.game
  const heading = run
    ? 'Developer takeover'
    : kit
      ? 'Route replay'
      : tide
        ? 'Does the tide matter?'
        : 'Did the fix work?'
  const action = kit ? moveCount(moves) : `${power}% power`
  const source = run || kit ? e(author) + '’s return' : tide ? 'Restored tide' : 'Original gate'
  const target = run ? 'Live game' : kit ? 'Replayed route' : tide ? 'Empty tide' : 'Patched gate'
  const monitor = (data, name) => {
    const waiting = !data.outcome && !data.tested
    const status = waiting
      ? data.testing
        ? 'Replaying…'
        : 'Restoring…'
      : data.outcome === 'escaped'
        ? 'Bypass'
        : data.outcome === 'blocked'
          ? 'Blocked'
          : data.outcome === 'won'
            ? 'Won'
            : data.outcome === 'over'
              ? 'Run over'
              : data.passed
                ? 'Matched'
                : s.game?.window
                  ? 'Move ' + data.tick
                  : 'Score ' + data.score
    const caption = run
      ? `${kit ? 'Move' : 'Tick'} ${data.tick}`
      : waiting
        ? 'Shared start · ' + start
        : kit
          ? data.tested
            ? moveCount(data.tested) + ' replayed'
            : 'Move ' + data.tick
          : tide
            ? `Wind ${data.wind} · Tick ${data.tick}`
            : `${data.blocked} of ${data.tested} powers blocked`
    return `<section><div class="matchLabel"><strong>${name}</strong><span class="tag ${status === 'Bypass' ? 'warm' : waiting ? '' : 'on'}">${status}</span></div>
      <div class="tile">${display(data.channel, name)}</div>
      <div class="matchCount">${caption}</div></section>`
  }
  const result = run
    ? playing
      ? 'Playing from the returned game'
      : 'The original return stays intact'
    : !right.tested
      ? 'Replaying from the shared moment…'
      : kit
        ? s.game.window
          ? 'The returned and replayed pixels match'
          : 'The score, board and pixels match'
        : tide
          ? left.outcome === right.outcome
            ? 'The outcome stayed the same'
            : 'Clearing the tide changed the outcome'
          : right.passed && right.blocked === right.tested
            ? left.passed
              ? 'Both runs held the gate'
              : 'The patch stopped the bypass'
            : 'The patch failed the gate check'
  return `<div class="multiview comparison" data-mode="${mode}">
    <header><div class="brand"><img src="/icon.svg" alt="">Play This Moment</div>
      <span class="mission">${e(s.game?.title || 'Neon Quay')}</span>
      <span class="tag on"><i></i>${e(s.engine)}</span></header>
    <div class="matchTitle"><h1>${heading}</h1><div>${e(author)} · ${action} · Shared tick ${start}</div></div>
    <div class="tiles">${monitor(left, source) + monitor(right, target)}</div>
    <div class="matchResult">${i(run ? 'fork' : tide ? 'water' : 'compare')}${result}</div>
  </div>`
}

export function wall(s) {
  if (s.card) {
    const c = s.card
    const prompt = c.waiting
      ? 'Scan now and keep the lobby open. Choose to play when the next round starts.'
      : c.prompt
    const details = c.waiting
      ? '<strong>Between rounds</strong><span>Waiting uses no seat</span>'
      : `<strong>Tick ${c.tick}</strong><span>${c.playing} of ${c.seats} playing</span><span>${c.queued} in queue</span>`
    return `<div class="multiview joinCard">
     <header><div class="brand"><img src="/icon.svg" alt="">Play This Moment</div>
       <span class="tag on"><i></i> ${c.lobby ? 'Stream lobby' : 'Live playtest'}</span></header>
     <div class="cardScene">
       <div class="cardGame">
         <h1>${e(s.game?.title || 'Neon Quay')}</h1>
         <p>${e(prompt)}</p>
         ${display(0, c.waiting ? 'Current game' : 'Shared game')}
       </div>
       <div class="cardCode"><img src="${e(c.qr)}" alt="${c.lobby ? 'Scan the stream lobby link' : 'Scan the player invitation'}">
        <strong>${c.lobby ? 'Scan for the lobby' : 'Scan to play'}</strong><span>Join from your browser</span></div>
     </div>
     <footer>${details}<span class="push">Back to ${c.waiting ? 'game' : 'grid'} in ${timer(c.until)}</span></footer>
    </div>`
  }
  if (s.review) return onStream(s)
  const r = s.room
  const tile = (n, name, g, op, channel = n) => {
    const waiting = !name
    const outcome = {
      ready: s.game?.window ? 'Move ' + g.tick : g.score == null ? 'Ready' : 'Score ' + g.score,
      escaped: 'Bypass',
      blocked: 'Blocked',
      won: 'Won',
      over: 'Run over',
    }[g.outcome]
    const status =
      op === 'offered'
        ? 'Reserved'
        : op === 'report'
          ? 'Saving run'
          : op === 'restoring' || op === 'retry'
            ? 'Restoring'
            : op === 'offline'
              ? 'Offline'
              : g.busy
                ? 'Playing'
                : waiting
                  ? 'Open seat'
                  : outcome
    return `<div class="tile ${waiting ? 'available' : ''}">
    ${display(channel, 'Game monitor')}
    <div class="score"><strong>${n ? avatar(n) : i('screen', 21)}${e(name || 'Seat ' + digits(n))}</strong>
     <span class="push ${status === 'Bypass' ? 'gold' : ''}">${g.power && !waiting ? g.power + '% · ' : ''}${status}</span></div>
   </div>`
  }
  if (!r) return `<div class="solo">${display(0, 'Game monitor')}</div>`
  return `<div class="multiview">
   <header><div class="brand"><img src="/icon.svg" alt="">Play This Moment</div>
    <span class="mission">${e(r.prompt)}</span>
    <span class="tag on"><i></i>${e(s.engine)}</span></header>
   <div class="tiles ${r.seats.length > 3 ? 'many' : ''}">${tile(0, 'Source', s.source)}
    ${r.seats.map((seat) => tile(seat.number, seat.name, seat.game, seat.op, seat.channel)).join('')}
   </div>
   <footer><strong>${e(s.game?.title || 'Neon Quay')}</strong><span>Shared tick ${r.tick}</span>
    <span>Field ${short(r.field)}</span><span class="push">${r.runs} ${r.runs === 1 ? 'run' : 'runs'}</span>
    <span>${r.queued} in queue</span></footer>
 </div>`
}
export { cmd, i }
