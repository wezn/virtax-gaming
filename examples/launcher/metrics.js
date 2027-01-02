import {saved, remember} from './preferences.js'

// All durations use one browser clock. Only an explicit response test
// reads a pixel. The normal stream stays on its accelerated canvas.
const $ = selector => document.querySelector(selector)
const button = $('#metrics'), panel = $('#performance'), canvas = $('#screen canvas')
const test = $('#measure'), note = $('#responseNote'), intro = note.textContent
const about = $('#vmInfo')
const pin = $('#pinStats input'), overlay = $('#liveStats')
pin.checked = saved('show-stats') === 'on'
const format = ms => (ms < 10 ? ms.toFixed(1) : Math.round(ms)) + ' ms'
const pending = new Map()
const inputs = [], gaps = []
let send, fps, trace, probe, ping, interval, decodeTotal, decoded, previousDraw

// Describe the decoded picture and intended viewport separately. The
// backing canvas can be larger than the video on accelerated browsers.
let sourceWidth, sourceHeight, viewportWidth, viewportHeight
export function viewport(width, height) {
  viewportWidth = width
  viewportHeight = height
  if (!sourceHeight || !width || !height) return
  const label = $('#pictureScale')
  const up = width > sourceWidth || height > sourceHeight
  const match = width === sourceWidth && height === sourceHeight
  const action = match ? 'Pixel match at ' : up ? 'Upscaled to ' : 'Downscaled to '
  label.textContent = action + width + ' × ' + height + ' viewport pixels'
  label.hidden = false
  $('#pinnedScale').hidden = !up
}

function requestPing() {
  if (ping == null) {
    ping = performance.now()
    send('ping')
  } else if (performance.now() - ping > 2000) {
    $('#rtt').textContent = $('#pinnedPing').textContent = 'Waiting…'
  }
}
export function pong() {
  if (ping != null) {
    const text = format(performance.now() - ping)
    $('#rtt').textContent = text
    $('#pinnedPing').textContent = text + ' RTT'
  }
  ping = null
}

function showStats() {
  overlay.hidden = !send || !pin.checked || !panel.hidden
  if (send && (!panel.hidden || pin.checked)) {
    if (!interval) {
      requestPing()
      interval = setInterval(requestPing, 1200)
    }
  } else {
    clearInterval(interval)
    interval = ping = null
  }
}
pin.onchange = () => {
  remember('show-stats', pin.checked ? 'on' : 'off')
  if (pin.checked) close()
  canvas.focus({preventScroll:true})
}

function subscribe() {
  if (!send || about.hidden) return
  const enabled = about.open && !panel.hidden
  if (!enabled) $('#vmLive').hidden = true
  send('usage', enabled)
}
about.ontoggle = subscribe
export function usage(view) {
  if (panel.hidden || about.hidden || !about.open || view.byteLength !== 4) return
  const percent = view.getUint8(1)
  $('#vmCPU').textContent = percent <= 100 ? percent + '%' : 'Measuring…'
  $('#vmRAM').textContent = view.getUint16(2, true) + ' MiB'
  $('#vmLive').hidden = false
}

function close() {
  finish()
  pending.clear()
  previousDraw = null
  gaps.length = 0
  decoded = decodeTotal = 0
  $('#frameTime').textContent = $('#decodeTime').textContent = '—'
  panel.hidden = true
  showStats()
  if (about.open) subscribe()
  button.setAttribute('aria-expanded', 'false')
}
button.onclick = () => {
  if (panel.hidden) {
    button.setAttribute('aria-expanded', 'true')
    panel.hidden = false
    if (about.open) subscribe()
    showStats()
  } else close()
  canvas.focus({preventScroll:true})
}
panel.querySelector('.metrics-title button').onclick = () => {
  close()
  canvas.focus({preventScroll:true})
}
document.addEventListener('keydown', event => {
  if (event.code === 'Escape' && !panel.hidden && !document.pointerLockElement &&
      !document.fullscreenElement && !$('dialog[open]')) {
    event.preventDefault()
    event.stopPropagation()
    close()
    canvas.focus({preventScroll:true})
  } else if (event.code === 'Space' && probe) finish('Test cancelled')
}, true)
document.addEventListener('pointerlockchange', () => { if (document.pointerLockElement) close() })
window.addEventListener('blur', () => finish('Test interrupted'))
document.addEventListener('visibilitychange', () => { if (document.hidden) close() })

export function start(transmit, session, frame, codec, target, elapsed) {
  const {displayWidth:width, displayHeight:height} = frame
  send = transmit
  const deadline = probe?.deadline
  finish()
  pending.clear()
  fps = target
  trace = []
  ping = null
  decoded = decodeTotal = 0
  previousDraw = null
  gaps.length = 0
  button.hidden = false
  $('#streamMode').textContent = (session.virtual ? 'Virtax VM' : 'Host') + ' · ' +
    height + 'p · ' + codec + ' · ' + fps + ' fps target'
  $('#responseTest').hidden = !(session.virtual && session.app === 'range')
  $('#flightResponse').hidden = !(session.virtual && session.app === 'slipstream')
  $('#audioRow').hidden = !$('#flightResponse').hidden
  const machine = session.machine
  $('#vmInfo').hidden = !session.virtual || !machine
  if (!$('#vmInfo').hidden) {
    if (!panel.hidden && about.open) subscribe()
    $('#vmHardware').textContent = machine.cpus + ' virtual CPUs · ' + machine.memoryMiB + ' MiB RAM'
    $('#vmGraphics').textContent = machine.graphics
    $('#vmSource').textContent = machine.start
    $('#vmTime').textContent = 'Prepared in ' + (session.preparationMs / 1000).toFixed(2) + ' s'
  }
  inputs.length = 0
  $('#flightDelay').textContent = '—'
  if (elapsed != null) $('#firstFrame').textContent = elapsed < 1000 ? format(elapsed) : (elapsed / 1000).toFixed(2) + ' s'
  $('#liveFps').textContent = $('#liveRate').textContent = $('#decodeTime').textContent = $('#rtt').textContent = '—'
  $('#frameTime').textContent = '—'
  $('#pinnedFps').textContent = '— fps'
  $('#pinnedSize').textContent = height + 'p'
  sourceWidth = width
  sourceHeight = height
  viewport(viewportWidth, viewportHeight)
  $('#pinnedRate').textContent = '— Mbps'
  $('#pinnedPing').textContent = '— RTT'
  showStats()
  $('#fpsLine').removeAttribute('d')
  $('#measured').textContent = ''
  note.textContent = intro
  // An encoder change can land between a press and its visible response.
  // Measure only the new mode, within the original test's time limit.
  if (deadline && !panel.hidden && !$('#responseTest').hidden) beginTest(deadline)
}
export function stop() {
  close()
  button.hidden = true
  send = null
  showStats()
}
export function flightInput(elapsed) {
  if (inputs.length === 20) inputs.shift()
  inputs.push(elapsed)
  const times = [...inputs].sort((a,b) => a - b)
  const middle = Math.floor(times.length / 2)
  $('#flightDelay').textContent = format(times.length % 2 ? times[middle] : (times[middle-1] + times[middle]) / 2)
}
export function receive(timestamp) {
  if (panel.hidden) return
  if (pending.size >= 128) pending.clear()
  pending.set(timestamp, performance.now())
}
export function draw(frame, now) {
  if (panel.hidden) return
  if (previousDraw != null && gaps.length < 300) gaps.push(now - previousDraw)
  previousDraw = now
  const before = pending.get(frame.timestamp)
  if (before != null) {
    decodeTotal += now - before
    decoded++
    pending.delete(frame.timestamp)
  }
  if (probe && !probe.delay) observe(frame, now)
}
export function sample(rate, mbps) {
  if (trace.length === 30) trace.shift()
  trace.push(rate)
  $('#liveFps').textContent = rate
  $('#liveRate').textContent = mbps + ' Mbps'
  $('#pinnedFps').textContent = rate + ' fps'
  $('#pinnedRate').textContent = mbps + ' Mbps'
  if (gaps.length) {
    gaps.sort((a,b) => a - b)
    $('#frameTime').textContent = format(gaps[Math.ceil(gaps.length * .95) - 1])
    gaps.length = 0
  }
  if (decoded) $('#decodeTime').textContent = format(decodeTotal / decoded)
  decoded = decodeTotal = 0
  $('#fpsLine').setAttribute('d', trace.map((value, i) =>
    (i ? 'L' : 'M') + (260 - (trace.length - 1 - i) * 260 / 29).toFixed(1) +
    ' ' + (36 - Math.min(1, value / fps) * 32).toFixed(1)).join(' '))
}

// The two lamps beside the score in Vector Range turn white on Space.
// Transmit five presses and five releases, waiting for each visible change.
function finish(result) {
  if (!probe) return
  clearTimeout(probe.delay)
  clearTimeout(probe.timeout)
  if (probe.down) send('key', 'Space', false)
  probe = null
  test.disabled = false
  $('#measure span').textContent = 'Test again'
  note.textContent = result || intro
}
// Brightness of a frame's pixels from 0 to 255, for one or more rows at even
// positions, or nothing if the browser keeps them in another format.
export async function brightness(frame, rect) {
  const bytes = {I420:1, NV12:1, I420P10:2}[frame.format]
  if (!bytes) return null
  const data = new Uint8Array(rect.width * rect.height * 1.5 * bytes)
  const [plane] = await frame.copyTo(data, {rect})
  const row = data.subarray(plane.offset, plane.offset + rect.width * bytes)
  return bytes === 1 ? row : Uint8Array.from({length:rect.width},
    (_, x) => (row[2 * x] | row[2 * x + 1] << 8) >> 2)
}
let fallbackPixel, useCanvas = false
export async function lamp(frame) {
  // Read just one 2×2 block of the decoded frame. Drawing a second copy of
  // the whole video to a CPU canvas for each probe can itself stall playback.
  const rect = frame.visibleRect
  if (!useCanvas && rect) {
    try {
      const x = (rect.x + Math.floor(rect.width / 3)) & ~1
      const y = (rect.y + Math.floor(rect.height * 75 / 1080)) & ~1
      const block = await brightness(frame, {x, y, width:2, height:2})
      if (block) return block[0] > 190 ? true : block[0] < 60 ? false : undefined
    } catch {
      // Some hardware decoders don't expose their backing plane.
      useCanvas = true
      return
    }
  }
  if (!fallbackPixel) {
    const pixel = document.createElement('canvas')
    pixel.width = pixel.height = 1
    fallbackPixel = pixel.getContext('2d', {willReadFrequently:true})
  }
  const x = Math.floor(frame.displayWidth / 3), y = Math.floor(frame.displayHeight * 75 / 1080)
  fallbackPixel.drawImage(frame, x, y, 1, 1, 0, 0, 1, 1)
  const red = fallbackPixel.getImageData(0, 0, 1, 1).data[0]
  if (red > 195 || red < 60) return red > 195
}
async function observe(frame, now) {
  const p = probe
  const sent = p.sent
  const down = await lamp(frame)
  if (p !== probe || p.delay || sent !== p.sent || down !== p.down) return
  if (p.sent != null) p.samples.push(now - p.sent)
  if (p.samples.length === 10) {
    const times = p.samples.sort((a,b) => a - b)
    $('#measured').textContent = format((times[4] + times[5]) / 2)
    finish('Median of 10 changes from sending the key to drawing the game frame. Excludes the physical keyboard and display.')
    return
  }
  // Vary the gap to avoid always landing on the same part of a frame.
  p.delay = setTimeout(() => {
    p.delay = null
    p.down = !p.down
    p.sent = performance.now()
    send('key', 'Space', p.down)
  }, 80 + (p.samples.length * 17) % 51)
}
function beginTest(deadline) {
  if (probe || panel.hidden || $('#responseTest').hidden || !send) return
  probe = {samples:[], down:false, deadline,
    timeout:setTimeout(() => finish('No response detected. Release Space and try again.'), deadline - performance.now())}
  test.disabled = true
  $('#measured').textContent = ''
  $('#measure span').textContent = 'Testing…'
  note.textContent = 'Watch the lights beside your score. Leave Space released until the test finishes.'
}
test.onclick = () => beginTest(performance.now() + 8000)
