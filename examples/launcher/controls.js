import {saved, remember} from './preferences.js'
import {highlight, navigate} from './navigation.js'

// Only the two VM games opt in. Each source owns its held keys, so letting go
// of a trigger cannot release Space while a physical keyboard still holds it.
const $ = selector => document.querySelector(selector)
const canvas = $('canvas'), guide = $('#guide'), touch = $('#touch')
const stick = $('#stick'), knob = $('#stick span'), trigger = $('#trigger')
const show = $('#showTouch'), help = $('#flightHelp'), keyboardHelp = help.textContent
const held = new Map()
let send, flight, gameWidth, drag, steer, fire, pad, animation, last, dx, dy, neutral
let browsing = false, pollTimer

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

// With only pointer handlers, Chromium can defer incoming video while it
// waits to see whether a new touch starts a scroll. Claim only touches on
// the active game surfaces. Pointer capture still handles all input.
function claimTouch(e) {
  if (e.cancelable) e.preventDefault()
}

export function start(active, transmit) {
  if (!active.virtual || !['slipstream','range'].includes(active.app)) return
  send = transmit
  neutral = true
  flight = active.app === 'slipstream'
  // The stream may drop to 360p on Wi-Fi. Its CSS size and the game's
  // mouse coordinate system stay the same through every video change.
  gameWidth = active.height * 16 / 9
  trigger.addEventListener('touchstart', claimTouch, {passive:false})
  const surface = flight ? stick : canvas
  surface.addEventListener('touchstart', claimTouch, {passive:false})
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
  trigger.removeEventListener('touchstart', claimTouch)
  stick.removeEventListener('touchstart', claimTouch)
  canvas.removeEventListener('touchstart', claimTouch)
  send = pad = null
  clearTimeout(pollTimer)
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
  clearTimeout(pollTimer)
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
function menu(device, pressed, dialog) {
  const x = (pressed(15) || device.axes[0] > .55) - (pressed(14) || device.axes[0] < -.55)
  const y = (pressed(13) || device.axes[1] > .55) - (pressed(12) || device.axes[1] < -.55)
  const accept = pressed(0), cancel = pressed(1) || pressed(8)
  const tab = pressed(5) - pressed(4), favorite = pressed(2), settings = pressed(3)
  const input = x || y || accept || cancel || tab || favorite || settings
  if (neutral) {
    neutral = !!input || pressed(7)
    return
  }
  if (!input) return
  neutral = true
  // A chord or a held direction must never activate a newly focused choice.
  if (accept && (x || y || tab || favorite || settings)) return
  navigate({x, y, accept, cancel, tab, favorite, settings}, dialog)
}
function readPad() {
  let device
  try { device = navigator.getGamepads()[pad] } catch { /* Access revoked. */ }
  if (!device?.connected || device.mapping !== 'standard') {
    // Polling can see removal before gamepaddisconnected. Release this
    // owner's controls before looking for an already connected replacement.
    dropPad()
    if (send) findPad()
    return
  }
  const focused = !document.hidden && document.hasFocus()
  const pressed = index => !!device.buttons[index]?.pressed
  const dialog = $('dialog[open]')
  const inMenu = dialog || (browsing && (!$('#shell').hidden || (!send && !$('#connecting').hidden)))
  if (!focused || inMenu || !send || document.activeElement !== canvas) {
    animation = requestAnimationFrame(readPad)
    if (!focused && !send) neutral = true
    if (focused && inMenu) menu(device, pressed, dialog)
    return
  }
  // A 60 Hz browser can skip an entire 120 Hz game tick between polls.
  // Only sample faster in focused play. Keep the existing curve in units
  // per millisecond, independent of the poll and display rates.
  pollTimer = setTimeout(readPad, 4)
  const now = performance.now()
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
    highlight($('#gameChoices button[data-pad=play]') || $('#switcher .close'))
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
