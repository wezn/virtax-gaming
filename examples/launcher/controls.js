import {saved, remember} from './preferences.js'

// Only the two VM games opt in. Each source owns its held keys, so letting go
// of a trigger cannot release Space while a physical keyboard still holds it.
const $ = selector => document.querySelector(selector)
const canvas = $('canvas'), guide = $('#guide'), touch = $('#touch')
const stick = $('#stick'), knob = $('#stick span'), trigger = $('#trigger')
const show = $('#showTouch'), help = $('#flightHelp'), keyboardHelp = help.textContent
const held = new Map()
let send, flight, gameWidth, drag, steer, fire, pad, animation, last, dx, dy, neutral
let browsing = false

function hold(owner, type, code, down) {
  const key = type + code
  let sources = held.get(key)
  if (down) {
    if (!sources) held.set(key, sources = new Set())
    if (sources.has(owner)) return
    sources.add(owner)
    if (sources.size > 1) return
  } else {
    if (!sources?.delete(owner) || sources.size) return
    held.delete(key)
  }
  send(type, code, down)
}
export function input(...event) {
  if (!send || !['button','key'].includes(event[0])) return false
  hold('browser', ...event)
  return true
}
function steerWith(owner, x, y) {
  hold(owner, 'key', 'ArrowLeft', x < -.3)
  hold(owner, 'key', 'ArrowRight', x > .3)
  hold(owner, 'key', 'ArrowUp', y < -.3)
  hold(owner, 'key', 'ArrowDown', y > .3)
}
function action(owner, down) {
  if (flight) hold(owner, 'key', 'Space', down)
  else hold(owner, 'button', 0, down)
}
function showTouch() {
  touch.hidden = !show.checked
  stick.hidden = !flight
  trigger.textContent = flight ? 'Boost' : 'Fire'
  help.textContent = show.checked ? 'Drag the stick to steer · Hold Boost for speed' : keyboardHelp
}
$('#controls').onclick = () => guide.showModal()
guide.onclose = () => { if (send) canvas.focus({preventScroll:true}) }
show.onchange = () => {
  remember('touch', show.checked ? 'on' : 'off')
  showTouch()
}

export function start(active, transmit) {
  if (!active.virtual || !['slipstream','range'].includes(active.app)) return
  send = transmit
  neutral = true
  flight = active.app === 'slipstream'
  // The stream may drop to 360p on Wi-Fi. Its CSS size and the game's
  // mouse coordinate system stay the same through every video change.
  gameWidth = active.height * 16 / 9
  $('#controls').hidden = false
  $('#flyGuide').hidden = !flight
  $('#aimGuide').hidden = flight
  const preference = saved('touch')
  show.checked = preference === 'on' || (!preference && matchMedia('(pointer:coarse)').matches)
  showTouch()
  findPad()
}
export function release() {
  // The caller sends a single release-all packet on blur or disconnect.
  held.clear()
  steer = drag = fire = null
  knob.style.transform = ''
  trigger.classList.remove('pressed')
  neutral = true
  dx = dy = 0
  last = null
}
export function stop() {
  send = pad = null
  cancelAnimationFrame(animation)
  $('#controls').hidden = touch.hidden = true
  if (guide.open) guide.close()
}
export function browse(enabled) {
  browsing = enabled
  if (enabled) findPad()
  else if (!send && pad != null) dropPad()
  $('#padHint').hidden = !enabled || pad == null
}
function findPad() {
  if ((!send && !browsing) || pad != null || !navigator.getGamepads) return
  let pads
  try { pads = navigator.getGamepads() } catch { return }
  const found = Array.from(pads).find(p => p?.connected && p.mapping === 'standard')
  if (!found) return
  pad = found.index
  $('#padHint').hidden = !browsing
  $('#padGuide').hidden = false
  neutral = true
  animation = requestAnimationFrame(readPad)
}
function dropPad() {
  cancelAnimationFrame(animation)
  pad = null
  $('#padHint').hidden = $('#padGuide').hidden = true
  if (!send) return
  steerWith('pad', 0, 0)
  action('pad', false)
  hold('pad', 'key', 'KeyR', false)
  dx = dy = 0
  last = null
}
function highlight(item) {
  if (!item || item.classList.contains('pad-focus')) return
  item.classList.add('pad-focus')
  item.addEventListener('blur', () => item.classList.remove('pad-focus'), {once:true})
  item.focus({preventScroll:true})
  item.scrollIntoView({block:'nearest'})
}
function navigate(device, pressed, dialog) {
  const prev = pressed(14) || pressed(12) || device.axes[0] < -.55 || device.axes[1] < -.55
  const next = pressed(15) || pressed(13) || device.axes[0] > .55 || device.axes[1] > .55
  const select = pressed(0), cancel = pressed(1) || pressed(8)
  if (neutral) {
    neutral = prev || next || select || cancel || pressed(4) || pressed(7)
    return
  }
  if (!prev && !next && !select && !cancel) return
  neutral = true
  if (cancel) return dialog?.close()
  // Keep launchers, host desktops and destructive actions out of pad navigation.
  const targets = dialog ? dialog.querySelectorAll('#gameChoices button, #confirmAction.accent') :
    document.querySelectorAll('#games.vm-games .card')
  const index = Array.from(targets).indexOf(document.activeElement)
  if (select && index >= 0) return targets[index].click()
  const offset = index < 0 ? 0 : (index + (prev ? -1 : 1) + targets.length) % targets.length
  highlight(targets[offset])
}
function readPad(now) {
  let device
  try { device = navigator.getGamepads()[pad] } catch { /* Access revoked. */ }
  if (!device?.connected || device.mapping !== 'standard') return dropPad()
  animation = requestAnimationFrame(readPad)
  if (document.hidden || !document.hasFocus()) return
  const pressed = index => !!device.buttons[index]?.pressed
  const dialog = $('dialog[open]')
  if (dialog || (browsing && !$('#shell').hidden)) return navigate(device, pressed, dialog)
  if (!send || document.activeElement !== canvas) return
  const dt = last == null ? 0 : Math.min(32, now - last)
  last = now
  const axis = flight ? 0 : 2
  const x = (pressed(15) - pressed(14)) || device.axes[axis] || 0
  const y = (pressed(13) - pressed(12)) || device.axes[axis+1] || 0
  const length = Math.hypot(x,y)
  const primary = pressed(0) || pressed(7)
  const reset = pressed(flight ? 9 : 3)
  // Wait for a resting controller on each focus change. A trigger held on
  // the previous tab should never shoot into a new game.
  if (neutral) {
    neutral = length > .18 || primary || reset || pressed(4) || pressed(8)
    return
  }
  if (pressed(8)) return $('#leave').click()
  if (pressed(4) && !$('#switchGame').hidden) {
    neutral = true
    if (document.pointerLockElement) document.exitPointerLock()
    $('#switchGame').click()
    highlight($('#gameChoices button'))
    return
  }
  if (flight) steerWith('pad', x, y)
  else if (length > .18) {
    const rate = Math.pow((Math.min(length,1) - .18) / .82, 2) * 1.35 * dt / length
    dx += x * rate
    dy += y * rate
    const mx = Math.trunc(dx), my = Math.trunc(dy)
    if (mx || my) send('move', mx, my)
    dx -= mx
    dy -= my
  } else dx = dy = 0
  action('pad', primary)
  hold('pad', 'key', 'KeyR', reset)
}
window.addEventListener('gamepadconnected', findPad)
window.addEventListener('gamepaddisconnected', e => {
  if (e.gamepad.index === pad) {
    dropPad()
    findPad()
  }
})

function capture(element, event) {
  event.preventDefault()
  canvas.focus({preventScroll:true})
  element.setPointerCapture(event.pointerId)
}
function moveStick(event) {
  if (steer !== event.pointerId) return
  const {x,y,width} = stick.getBoundingClientRect()
  const u = (event.clientX - x - width/2) / (width * .33)
  const v = (event.clientY - y - width/2) / (width * .33)
  const scale = Math.max(1,Math.hypot(u,v))
  knob.style.transform = 'translate(' + 72*u/scale + '%, ' + 72*v/scale + '%)'
  steerWith('stick', u/scale, v/scale)
}
stick.onpointerdown = e => {
  if (!send || steer != null) return
  capture(stick, e)
  steer = e.pointerId
  moveStick(e)
}
stick.onpointermove = moveStick
stick.onlostpointercapture = e => {
  if (steer !== e.pointerId) return
  steer = null
  knob.style.transform = ''
  steerWith('stick', 0, 0)
}
trigger.onpointerdown = e => {
  if (!send || fire != null) return
  capture(trigger, e)
  fire = e.pointerId
  trigger.classList.add('pressed')
  action('touch', true)
}
trigger.onlostpointercapture = e => {
  if (fire !== e.pointerId) return
  fire = null
  trigger.classList.remove('pressed')
  action('touch', false)
}
trigger.onclick = e => {
  if (!send || e.detail !== 0) return
  canvas.focus()
  action('touch', true)
  action('touch', false)
}

// On the range a swipe turns the camera without firing. A second finger can
// fire while the first aims. Keep every delta in the game's pixel space.
export function touchAim(e) {
  if (!send || e.pointerType !== 'touch') return false
  if (e.type === 'pointerdown') {
    e.preventDefault()
    canvas.focus({preventScroll:true})
    if (!flight && !drag) {
      canvas.setPointerCapture(e.pointerId)
      drag = {id:e.pointerId, x:e.clientX, y:e.clientY, moved:false,
        scale:Math.min(4, gameWidth / canvas.getBoundingClientRect().width)}
    }
  } else if (drag?.id === e.pointerId) {
    // A finger can lift between move samples. Apply its final position
    // before classifying a tap, but never aim or shoot on cancellation.
    if (e.type === 'pointermove' || e.type === 'pointerup') {
      const x = e.clientX - drag.x, y = e.clientY - drag.y
      if (drag.moved || Math.hypot(x,y) >= 4) {
        drag.moved = true
        const mx = Math.round(x * drag.scale), my = Math.round(y * drag.scale)
        drag.x += mx / drag.scale
        drag.y += my / drag.scale
        if (mx || my) send('move', mx, my)
      }
    }
    if (e.type !== 'pointermove') {
      if (e.type === 'pointerup' && !drag.moved) {
        action('tap', true)
        action('tap', false)
      }
      drag = null
    }
  }
  return true
}
canvas.addEventListener('lostpointercapture', touchAim)
