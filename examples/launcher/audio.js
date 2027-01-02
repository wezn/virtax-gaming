// The server can switch between PCM and low-delay Opus on this connection.
// Audio and input stay live through video encoder restarts.
const button = document.querySelector('#audio'), label = document.querySelector('#audioStatus')
const canvas = document.querySelector('canvas')
const config = {codec:'opus', sampleRate:48000, numberOfChannels:2}
const sources = new Set()
let context, send, decoder, muted = false, economy, next = 0, timestamp, failed, expiry
// Start with little delay. The burst after a pause refills the queue by
// itself. Only a link which stays late needs a longer cushion.
const SMALLEST = .015, LARGEST = .08, WINDOW = 3000
let fast = false, early = false
let cushion = SMALLEST, lateAt = -1, lowest = Infinity, count = 0, excess = 0, silent = true

// Only an explicit Keep ready for the range may prepare playback. A
// suspended context has no stream and cannot play the guest's audio.
export function prepare() {
  if (context || muted || !window.AudioContext) return
  try {
    const prepared = context = new AudioContext({latencyHint:'interactive'})
    expiry = setTimeout(close, 60000)
    prepared.suspend().then(() => {
      // Play may have arrived while suspend() still reported 'running'.
      // A late completion must never wake a muted or abandoned context.
      if (prepared === context && !expiry && !muted) return prepared.resume()
    }).catch(() => {})
  } catch { /* Retry on Play if the browser needs another gesture. */ }
}

export function enable() {
  clearTimeout(expiry)
  expiry = null
  if (muted || !window.AudioContext) return
  context ??= new AudioContext({latencyHint:'interactive'})
  if (context.state !== 'running') context.resume().catch(() => {})
}
function schedule(buffer) {
  if (muted || context?.state !== 'running') return
  const now = context.currentTime
  // The host skips silence, so only a gap inside audible sound is late.
  const late = next && next < now && !silent
  silent = quiet(buffer)
  if (late) {
    cushion = now - lateAt < .3 ? Math.min(LARGEST, cushion * 1.6) : SMALLEST
    lateAt = now
    excess = 0
    if (fast) {
      early = true
      count = 0
    }
  }
  if (next > now + .10) return
  next = Math.max(next, now + (next < now ? cushion : 0))
  // Large video frames can leave sound behind the picture. On fast
  // desktops also check seconds two and three after a hold. Repeated
  // holds restart the timer so a jittery link keeps its cushion.
  // Remove unused delay at most 1.5% faster than real time.
  if (early && count === 100) lowest = Infinity
  lowest = Math.min(lowest, next - now)
  if (++count === (early ? 300 : WINDOW)) {
    early = false
    excess = Math.max(0, lowest - SMALLEST - .01)
    lowest = Infinity
    count = 0
  }
  const source = context.createBufferSource()
  source.buffer = buffer
  if (excess > 0) {
    source.playbackRate.value = 1.015
    excess -= buffer.duration - buffer.duration / 1.015
  }
  source.connect(context.destination)
  sources.add(source)
  source.onended = () => sources.delete(source)
  source.start(next)
  next += buffer.duration / source.playbackRate.value
}
function quiet(buffer) {
  const samples = buffer.getChannelData(0)
  for (let i = 0; i < samples.length; i += 7) if (Math.abs(samples[i]) > .0005) return false
  return true
}
function clear() {
  for (const source of sources) source.stop()
  sources.clear()
  early = fast
  next = count = excess = 0
  cushion = SMALLEST
  lateAt = -1
  lowest = Infinity
  silent = true
  if (decoder && decoder.state !== 'closed') decoder.close()
  decoder = null
}
function fallback(current) {
  if (current !== decoder) return
  failed = true
  if (current.state !== 'closed') current.close()
  decoder = null
  send?.('audio', 'pcm')
}
function opus() {
  if (!window.AudioDecoder || failed) return false
  let current
  try {
    current = decoder = new AudioDecoder({
      output(frame) {
        try {
          if (current !== decoder || muted || !context) return
          if (frame.numberOfFrames !== 480 || frame.numberOfChannels !== 2) return fallback(current)
          const buffer = context.createBuffer(2,480,48000)
          for (let ch=0; ch<2; ch++) {
            frame.copyTo(buffer.getChannelData(ch), {planeIndex:ch, format:'f32-planar'})
          }
          schedule(buffer)
        } catch { fallback(current) }
        finally { frame.close() }
      },
      error() { fallback(current) }
    })
    current.configure(config)
    timestamp = 0
    return true
  } catch {
    if (current && current.state !== 'closed') current.close()
    decoder = null
    return false
  }
}
export function select(lowBandwidth) {
  economy = lowBandwidth
  if (!send) return
  if (muted || !context) {
    clear()
    send('audio', 'mute')
    label.textContent = muted ? 'Muted' : 'Unavailable'
  } else if (economy && (decoder || opus())) send('audio', 'opus')
  else send('audio', 'pcm')
}
export function connect(transmit, lowBandwidth, fastDesktop = false) {
  fast = early = fastDesktop
  send = transmit
  failed = false
  label.textContent = '—'
  select(lowBandwidth)
}
export function disconnect() {
  fast = false
  send = null
  clear()
}
export function close() {
  clearTimeout(expiry)
  expiry = null
  disconnect()
  if (context) context.close().catch(() => {})
  context = null
}
export function receive(data, compressed) {
  if (muted || !context) return
  if (compressed) {
    if (!decoder) return
    if (label.textContent !== 'Opus') label.textContent = 'Opus'
    try {
      if (decoder.decodeQueueSize > 8) return fallback(decoder)
      decoder.decode(new EncodedAudioChunk({type:'key', timestamp, data:new Uint8Array(data, 1)}))
      timestamp += 10000
    } catch { fallback(decoder) }
  } else {
    if (data.byteLength !== 1922 || context.state !== 'running') return
    if (label.textContent !== 'PCM') label.textContent = 'PCM'
    const samples = new Int16Array(data, 2)
    const buffer = context.createBuffer(2, 480, 48000)
    for (let ch = 0; ch < 2; ch++) {
      const out = buffer.getChannelData(ch)
      for (let i = 0; i < 480; i++) out[i] = samples[i * 2 + ch] / 32768
    }
    schedule(buffer)
  }
}
button.onclick = () => {
  muted = !muted
  if (muted) context?.suspend().catch(() => {})
  else enable()
  select(economy)
  button.title = muted ? 'Unmute' : 'Mute'
  button.setAttribute('aria-label', button.title)
  button.querySelector('use').setAttribute('href', muted ? '#i-mute' : '#i-volume')
  canvas.focus()
}
