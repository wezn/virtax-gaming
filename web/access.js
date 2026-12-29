import { cmd, dialogHTML, escapeHTML as e, i } from './views.js'

export function roomControls(room, viewerURL) {
  const { access, waiting } = room
  const remote = viewerURL.startsWith('https://')
  const seats = room.seats.filter((seat) => seat.name)
  const toggle = access.paused
    ? cmd('resume', 'Resume joins', 'play', 'primary')
    : cmd('pause', 'Pause joins', 'pause', 'sub')
  const mode = access.private
    ? cmd('public', remote ? 'Open to chat' : 'Create local link', 'link', 'sub')
    : cmd('private', 'Passes only', 'lock', 'sub')
  const clock = (deadline) => `<span class="timer" data-until="${deadline}"></span>`
  const status = (p) =>
    p.offered
      ? '<span class="small">Waiting to start</span>'
      : p.connected
        ? ''
        : '<span class="small">Reconnecting</span>'
  const pass = (p) => `<li><span class="mono">${e(p.id)}</span>${clock(p.expires)}
       ${cmd('revoke', 'Revoke', '', 'plain push', false, `data-id="${e(p.id)}"`)}</li>`
  const place = (p, n) => `<li><span class="mono">#${n + 1}</span><strong>${e(p.name)}</strong>${status(p)}
      ${cmd('remove-confirm', 'Remove', '', 'plain push', false, `data-name="${e(p.name)}"`)}</li>`
  const seat = (
    p,
  ) => `<li>${i('screen', 16)}<strong>${e(p.name)}</strong>${p.reported ? '<span class="small">Run sent</span>' : status(p)}
    <span class="push">${clock(p.deadline)}</span>
    ${p.can_extend ? cmd('extend-turn', '+2 min', '', 'sub', false, `data-name="${e(p.name)}" data-seat="${p.number}" aria-label="+2 min for ${e(p.name)}"`) : ''}</li>`
  return dialogHTML(
    'Room controls',
    `<div class="roomControls">
      <div class="line"><strong>${access.paused ? 'New arrivals paused' : access.private ? 'Single-use passes only' : remote ? 'Open to chat' : 'Open on this computer'}</strong>
        <div class="push">${toggle}</div></div>
      <p class="hint">${access.paused ? 'New arrivals must wait. ' : ''}Players already in the room keep their turns and places in line when you change access.</p>
      <div class="line decisions">${mode}${cmd('rotate-confirm', 'Reset links', 'reset', 'plain')}</div>
      <section>
        <div class="line"><strong>Room time</strong><span class="push">${clock(room.expires)}</span>
        ${room.can_extend ? cmd('extend-room', '+10 min', 'clock', 'sub', false, 'aria-label="+10 min for the room"') : ''}</div>
        <p class="hint">Up to three hours per room and 30 minutes per turn. Pass expiry stays the same.</p>
      </section>
      <section><div class="line"><strong>Unused passes · ${access.passes.length}</strong>
        <div class="push">${cmd('new-pass', 'New pass', 'share', 'sub', access.paused)}</div></div>
        <p class="hint">One person per link. Valid for up to 10 minutes.</p>
        ${access.passes.length ? `<ul>${access.passes.map(pass).join('')}</ul>` : ''}
      </section>
      ${seats.length ? `<section><strong>${room.ready_seconds ? 'Seats in use' : 'Playing'} · ${seats.length}</strong><ul>${seats.map(seat).join('')}</ul></section>` : ''}
      <section><strong>In line · ${waiting.length} of ${room.queue_limit}</strong>
        ${room.ready_seconds && room.queue_limit ? `<p class="hint">Queued players have up to ${room.ready_seconds} seconds to start when a seat opens. The turn clock starts when they accept.</p>` : ''}
        ${waiting.length ? `<ul>${waiting.map(place).join('')}</ul>` : `<p class="hint">${room.queue_limit ? 'No one is waiting.' : 'Queue disabled for this studio.'}</p>`}
      </section>
    </div>`,
  )
}

export function confirmAccess(action, name) {
  const rotate = action === 'rotate-confirm'
  return dialogHTML(
    rotate ? 'Reset all play links?' : `Remove ${e(name)} from the queue?`,
    rotate
      ? '<p>This revokes the chat link and all unused passes. It also hides the current round from the stream lobby. Players already seated or waiting can still reconnect.</p>'
      : '<p>Their place will be given up. They can join at the back of the queue with a valid link.</p>',
    cmd('access', 'Cancel', '', 'plain') +
      (rotate
        ? cmd('rotate', 'Reset links', 'reset', 'danger')
        : cmd('remove-waiter', 'Remove', 'exit', 'danger', false, `data-name="${e(name)}"`)),
  )
}
