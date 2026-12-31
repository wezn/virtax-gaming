// The server can switch between PCM and low-delay Opus on this connection.
// Audio and input stay live through video encoder restarts.
const button = document.querySelector('#audio'), label = document.querySelector('#audioStatus')
const canvas = document.querySelector('canvas')
const config = {codec:'opus', sampleRate:48000, numberOfChannels:2}
const sources = new Set()
let context, send, decoder, muted = false, economy, next = 0, timestamp, failed, expiry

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
  if (muted || context?.state !== 'running' || next > context.currentTime + .10) return
  const source = context.createBufferSource()
  source.buffer = buffer
  source.connect(context.destination)
  sources.add(source)
  source.onended = () => sources.delete(source)
  next = Math.max(next, context.currentTime + .015)
  source.start(next)
  next += buffer.duration
}
function clear() {
  for (const source of sources) source.stop()
  sources.clear()
  next = 0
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
export function connect(transmit, lowBandwidth) {
  send = transmit
  failed = false
  label.textContent = '—'
  select(lowBandwidth)
}
export function disconnect() {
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
