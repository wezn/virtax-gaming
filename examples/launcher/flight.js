// A status packet and its encoded scanout share a sequence number.
// Show what happened on that game frame, including after a reconnect.
import * as metrics from './metrics.js'

const $ = selector => document.querySelector(selector)
const hud = $('#flight'), course = $('#course'), start = $('#fly')
const gates = Array.from({length:24}, () => course.appendChild(document.createElement('i')))
const keys = new Set(['KeyW','KeyA','KeyS','KeyD','ArrowUp','ArrowLeft','ArrowDown','ArrowRight','Space','KeyR'])
const events = new Map(), frames = new Map()
let sequence, previous, transmit

export function open(send) {
  transmit = send
  sequence = 0
  previous = {}
  start.disabled = true
}
export function close() {
  hud.hidden = true
  events.clear()
  frames.clear()
  transmit = null
}
export function mark(event) {
  if (!transmit || event[0] !== 'key' || !keys.has(event[1])) return
  if (events.size >= 128) events.delete(events.keys().next().value)
  events.set(++sequence, performance.now())
  event.push(sequence)
}
export function receive(timestamp, data) {
  // Copy out just the header, without retaining a reference to the encoded frame.
  if (frames.size >= 128) frames.clear()
  frames.set(timestamp, new DataView(data.slice(5, 21)))
}
export function draw(timestamp, now) {
  const data = frames.get(timestamp)
  if (!data) return
  frames.delete(timestamp)
  const ack = data.getUint32(0, true)
  if (events.has(ack)) {
    metrics.flightInput(now - events.get(ack))
    for (const number of events.keys()) if (number <= ack) events.delete(number)
  }
  const mask = data.getUint32(4, true), time = data.getUint32(8, true)
  const count = data.getUint8(12), speed = data.getUint8(13)
  const controls = data.getUint8(14), flash = data.getUint8(15)
  const playing = !!(controls & 64), boost = !!(controls & 16)
  if (speed !== previous.speed) $('#speed').textContent = speed
  if (boost !== previous.boost) $('#speed').classList.toggle('boost', boost)
  if (count !== previous.count || mask !== previous.mask) {
    course.setAttribute('aria-valuenow', count)
    let hits = 0
    gates.forEach((g,i) => {
      const hit = !!(mask & (1 << i))
      if (hit) hits++
      g.className = i >= count ? '' : hit ? 'hit' : 'miss'
    })
    $('#hits').textContent = hits
    $('#flightResult').textContent = count === 24 ? hits + ' of 24 gates · ' + (time / 1000).toFixed(2) + ' s' :
      'Fly through the turquoise rings'
    start.textContent = count === 24 ? 'Fly again' : 'Start flight'
  }
  if (flash !== previous.flash || playing !== previous.playing) {
    $('#gateFeedback').textContent = !playing ? '' : flash === 1 ? '+1 gate' : flash === 2 ? 'Missed' : ''
    $('#gateFeedback').classList.toggle('miss', flash === 2)
    $('#flightPrompt').hidden = playing
    start.disabled = playing
  }
  previous = {count, mask, speed, playing, boost, flash}
  if (hud.hidden) hud.hidden = false
}
start.onclick = () => {
  if (!transmit || hud.hidden) return
  $('canvas').focus({preventScroll:true})
  transmit('key', 'KeyR', true)
  transmit('key', 'KeyR', false)
}
