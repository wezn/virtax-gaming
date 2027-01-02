// A viewer can come and go without owning the lifetime of the game.
import * as keyboard from './keyboard.js'
import * as metrics from './metrics.js'
import * as flight from './flight.js'
import * as controls from './controls.js'
import * as sound from './audio.js'

const $ = selector => document.querySelector(selector)
const panel = $('#player'), canvas = $('canvas')
const microsoft = $('#microsoft'), signInHelp = $('#signInHelp')
const ctx = canvas.getContext('2d', {alpha:false, desynchronized:true})
// Browsers stretch a small canvas with a soft filter. On a GPU, draw straight
// into the screen's own pixels with a sharper one instead. A software renderer
// would spend longer on that than on decoding, so it keeps the plain stretch.
let screenHeight = 0, pictureHeight = 0
const sharp = hasGPU()
if (window.ResizeObserver) {
  const resize = new ResizeObserver(([entry]) => {
    // Estimate the intended viewport, including browser zoom. Emulated
    // screens can report the host scale in devicePixelContentBoxSize.
    const width = Math.round(entry.contentRect.width * devicePixelRatio)
    const height = Math.round(entry.contentRect.height * devicePixelRatio)
    if (sharp) screenHeight = height
    metrics.viewport(width, height)
  })
  // A change in display scale can leave the CSS box unchanged.
  try { resize.observe(canvas, {box:'device-pixel-content-box'}) }
  catch { resize.observe(canvas) }
}
function hasGPU() {
  const probe = document.createElement('canvas').getContext('webgl', {failIfMajorPerformanceCaveat:true})
  probe?.getExtension('WEBGL_lose_context')?.loseContext()
  return !!probe
}
function show(frame) {
  pictureHeight = frame.displayHeight
  const height = Math.min(2160, screenHeight) > pictureHeight ? Math.min(2160, screenHeight) : pictureHeight
  const width = Math.round(frame.displayWidth * height / pictureHeight)
  if (canvas.width !== width || canvas.height !== height) {
    // Resizing also resets the filter.
    canvas.width = width
    canvas.height = height
    ctx.imageSmoothingQuality = 'high'
  }
  ctx.drawImage(frame, 0, 0, width, height)
}
// A second draw before the next animation callback can overwrite a picture
// the compositor never saw. On a sufficiently fast screen, retain just that
// second frame until the callback has run or 36% of a frame period elapses.
// Never drop a decoder output or acknowledge a picture before drawing it.
export function paceFrames(fps, draw) {
  let pending, timer, tick, first, ticks = 0, drawn = false, enabled = false, stopped = false
  function paint(frame) {
    drawn = true
    draw(frame)
  }
  function flush() {
    if (!pending) return
    clearTimeout(timer)
    const frame = pending
    pending = null
    paint(frame)
  }
  function refresh() {
    tick = requestAnimationFrame(refresh)
    const now = performance.now()
    ticks++
    if (now - first >= 400) {
      enabled = 1000 * ticks >= .9 * fps * (now - first)
      ticks = 0
      first = now
    }
    drawn = false
    // Let all callbacks for this refresh see the previous picture.
    if (pending) {
      clearTimeout(timer)
      timer = setTimeout(flush, 0)
    }
  }
  return {
    output(frame) {
      if (stopped) return frame.close()
      if (tick == null) {
        first = performance.now()
        tick = requestAnimationFrame(refresh)
      }
      flush()
      // A draw can itself cause a reconnect on a slow decoder.
      if (stopped) return frame.close()
      if (enabled && drawn && !document.hidden) {
        pending = frame
        timer = setTimeout(flush, 360 / fps)
      } else paint(frame)
    },
    stop() {
      stopped = true
      if (tick != null) cancelAnimationFrame(tick)
      clearTimeout(timer)
      pending?.close()
      pending = null
    }
  }
}
let codec, video, target, lastStall, capped, software, tuning, fastSocket, pacing
let av1Failed = false, deepFailed = false, avc52Failed = false
let mouseMode = 'auto', freeAim = false, previousPoint = null
// The host reports when the game hides its cursor. After the player chooses
// Lock mouse, menus and inventories free the pointer and play locks it again.
let gameAims = null, follow = false, yielding = false, requesting = false, relockTimer
let escapeKey = false  // Fullscreen delivers short Esc presses to the page.
let escapeDown = false
export const currentMouse = () => mouseMode
export function setMouse(mode) {
  raw = false
  mouseMode = mode
  if (mode !== 'auto') setFollow(false)
}
export const currentVideo = () => video
export const usingCPU = () => software
export const isH264 = () => codec?.codec.startsWith('avc1')
function codecMode(config, options) {
  if (!config?.codec.startsWith('avc1')) return config?.codec.endsWith('.10') ? 'av1-10' : 'av1'
  return options.virtual && config.codec === 'avc1.640034' ? 'h264-52' : 'h264'
}
export const currentCodec = () => codecMode(codec, video)
export const maxFps = () => currentCodec() === 'h264' ? Math.min(60, video.baseFps || 60) : 120
// Only a viewer may negotiate the extra fps. The desktop starts with a
// rate understood by existing viewers and older session processes.
const fast = (options, fps = options.fps) => !!options.baseFps && fps > options.baseFps
export const startFps = () => fast(video) ? video.baseFps : video.fps
function av1Name({height, fps, quality, rates}, depth = codec?.codec.endsWith('.10') ? '10' : '08') {
  const level = height === 2160 || (height === 1440 && fps > 60) || rates[fps][quality] > 48 ? '13' : '12'
  return 'av01.0.' + level + 'H.' + depth
}
const streamCodec = () => isH264() ? codec : {...codec, codec:av1Name(video)}
async function chooseCodec(options, skipAV1 = av1Failed) {
  if (!window.VideoDecoder) return null
  const avc = options.height >= 1440 ? 'avc1.640034' : 'avc1.64002a'
  const names = [avc]
  if (options.virtual && !avc52Failed) names.unshift('avc1.640034')
  if (!skipAV1) names.unshift(...(deepFailed ? [] : [av1Name(options, '10')]), av1Name(options, '08'))
  for (const name of names) {
    const candidate = {codec:name, codedWidth:options.height * 16 / 9,
      codedHeight:options.height, optimizeForLatency:true}
    try {
      if ((await VideoDecoder.isConfigSupported(candidate)).supported) return candidate
    } catch { /* Another codec may be available. */ }
  }
  return null
}
export async function preferredCodec(options, app) {
  if (app === 'range') sound.prepare()
  return codecMode(await chooseCodec(options), options)
}
const locked = () => document.pointerLockElement === canvas
let socket, decoder, retryTimer, tipTimer, timeout, watchdog, waiting
let session, credential, retry = 0, ready = false, raw = false
let reconnectOnReturn = false
let ended = () => {}

// A VM claim and decoder setup can run together. No picture is accepted
// until the owner checks succeed and connect() attaches the viewer.
const starting = new WeakMap()
function prepareDecoder(ws, config) {
  const route = {}
  try {
    route.decoder = new VideoDecoder({
      output(frame) { if (route.output) route.output(frame); else frame.close() },
      error() { route.error?.() }
    })
    route.decoder.configure(config)
    starting.set(ws, route)
    ws.addEventListener('close', () => {
      if (starting.delete(ws) && route.decoder.state !== 'closed') route.decoder.close()
    }, {once:true})
  } catch {
    if (route.decoder && route.decoder.state !== 'closed') route.decoder.close()
  }
}

function streamURL(id) {
  const url = new URL('/stream/' + id, location.href)
  url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
  return url
}
// Open the authenticated channel in advance. The host waits for a separate
// Play or Resume command before it claims any VM or sends a single frame.
export function preconnect(token, enabled) {
  if (!enabled || document.hidden) {
    waiting?.close()
    waiting = null
  } else if (!waiting || waiting.readyState >= WebSocket.CLOSING) {
    const ws = waiting = new WebSocket(streamURL('ready'))
    ws.binaryType = 'arraybuffer'
    if (panel.hidden) {
      // Allocate the backing store while the library is visible. It is
      // cleared on leave and never substitutes for a decoded picture.
      ctx.fillStyle = '#030405'
      ctx.fillRect(0, 0, canvas.width, canvas.height)
    }
    ws.onopen = () => ws.send(token)
    ws.onclose = () => { if (waiting === ws) waiting = null }
  }
}
export function claim(token, request) {
  preconnect(token, true)
  if (!waiting) throw new DOMException('Tab hidden', 'AbortError')
  const ws = waiting
  waiting = null
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      ws.close()
      reject(Error('The VM did not respond. Try again from the library.'))
    }, 12000)
    ws.onclose = event => {
      clearTimeout(timer)
      reject(Error(event.code === 4009 ? 'Another tab is playing.' :
        event.code === 1008 ? 'Open the private library link and try again.' :
        'The VM is no longer ready. Check the library and try again.'))
    }
    ws.onmessage = event => {
      clearTimeout(timer)
      const state = JSON.parse(event.data)
      resolve({state, ws})
    }
    const start = () => ws.send(JSON.stringify({...request, fps:video.fps, quality:video.quality,
      codec:currentCodec()}))
    if (ws.readyState === WebSocket.OPEN) start()
    else ws.addEventListener('open', start, {once:true})
    prepareDecoder(ws, streamCodec())
  })
}

function send(...event) {
  if (!controls.input(...event)) transmit(...event)
}
function transmit(...event) {
  if (socket?.readyState !== WebSocket.OPEN) return
  if (session?.virtual && session.app === 'slipstream') {
    if (!['key','release','ack','ping','video','usage'].includes(event[0])) return
    flight.mark(event)
  }
  socket.send(JSON.stringify(event))
}
keyboard.init(send, tip)

function message(title, detail = '', again = false) {
  if (again) hideBoot()
  $('#connecting').hidden = false
  $('#connecting h2').textContent = title
  $('#connecting p').textContent = detail
  $('.spinner').hidden = again
  $('#retry').hidden = !again
}

export function tip(text) {
  clearTimeout(tipTimer)
  $('#tip').textContent = text
  $('#tip').hidden = !text
  tipTimer = setTimeout(() => $('#tip').hidden = true, 7200)
}

function disconnect() {
  pacing?.stop()
  pacing = null
  metrics.stop()
  sound.disconnect()
  flight.close()
  clearTimeout(retryTimer)
  clearTimeout(timeout)
  clearInterval(watchdog)
  clearTimeout(tuning)
  $('#tune').disabled = false
  reconnectOnReturn = false
  ready = false
  gameAims = null
  clearTimeout(relockTimer)
  release()
  controls.stop()
  keyboard.disconnect()
  if (socket) {
    socket.onmessage = socket.onopen = socket.onclose = null
    socket.close()
    socket = null
  }
  if (decoder && decoder.state !== 'closed') decoder.close()
  decoder = null
  unlock()
}

export async function tune(fps, quality) {
  if (!session?.tunable || !video.rates[fps]?.[quality]) return
  if (!software && !video.scaled && !video.adjusted && fps === video.fps && quality === video.quality) return
  // A legacy connection cannot request a faster mode in-band. Probe the
  // precise AV1 configuration before opening a new authenticated stream.
  if (fast(video, fps) && !fastSocket) {
    const prior = video, ws = socket
    const choice = await chooseCodec({...video, fps, quality})
    if (video !== prior || socket !== ws || !session || panel.hidden) return
    if (!choice?.codec.startsWith('av01')) return tip('Fast AV1 video is unavailable in this browser.')
    codec = choice
    target = {fps, quality}
    return reconnect(fps, quality)
  }
  target = {fps, quality}
  applyRate(fps, quality)
}
function applyRate(fps, quality) {
  if (session.liveTune && ready && socket?.readyState === WebSocket.OPEN) {
    $('#tune').disabled = true
    $('#restore').hidden = true
    $('#stats').textContent = ''
    send('video', fps, quality)
    // If a mode change races a dead stream, reconnect with the new target.
    clearTimeout(tuning)
    tuning = setTimeout(() => reconnect(fps, quality), 3500)
    return
  }
  reconnect(fps, quality)
}
$('#restore').onclick = () => {
  if (ready) tune(target.fps, target.quality)
  canvas.focus({preventScroll:true})
}
function reconnect(fps, quality) {
  video = {...video, fps, quality}
  retry = lastStall = 0
  disconnect()
  $('#stats').textContent = ''
  message('Updating stream…', session.name)
  // Give the single-viewer gateway time to close the old encoder.
  retryTimer = setTimeout(connect, 250)
}

function handleStall() {
  // Two actual playback stalls in quick succession warrant a lower target.
  // Leave the user's saved choice intact for the next visit.
  const now = performance.now()
  if (!lastStall || now - lastStall > 15000) { lastStall = now; return }
  const lower = {ultra:'high', high:'balanced', balanced:'economy'}
  if (fast(video)) video.fps = video.baseFps
  else if (video.fps > 60) video.fps = 60
  else if (lower[video.quality]) video.quality = lower[video.quality]
  else if (video.fps > 30) video.fps = 30
  else return
  video.adjusted = true
  retry = lastStall = 0
  tip('Playback stalled. Trying ' + video.fps + ' fps at ' +
    video.rates[video.fps][video.quality] + ' Mbps for this connection.')
}

function connect(started = performance.now(), existing) {
  disconnect()
  if (!session || panel.hidden) { existing?.close(); return }
  if (session.virtual && document.hidden) {
    existing?.close()
    reconnectOnReturn = true
    return
  }
  software = false
  video.scaled = null
  video.adjusted = target.fps !== video.fps || target.quality !== video.quality
  if (panel.classList.contains('starting-vm')) preparingVM('Starting the stream…', 'connecting')
  else message(retry ? 'Reconnecting…' : 'Connecting…', session.name)
  const url = streamURL(session.sid)
  fastSocket = fast(video) && session.fastDesktop === true && !session.virtual && !isH264()
  if (fastSocket) url.searchParams.set('fast', '1')
  if (fastSocket || currentCodec() !== 'av1') url.searchParams.set('codec', currentCodec())
  if (session.tunable) {
    url.searchParams.set('fps', video.fps)
    url.searchParams.set('quality', video.quality)
  }
  const ws = socket = existing || new WebSocket(url)
  const flying = session.virtual && session.app === 'slipstream'
  if (flying) flight.open(send)
  ws.binaryType = 'arraybuffer'
  let count = -1, bytes = 0, start, lastDraw, badDecoder = false
  let marker, timedFrame, delivery, behind = 0, consecutive = 0
  const arrivals = fastSocket ? new Map() : null
  const callbacks = {
    output(frame) {
      try {
        if (socket !== ws) return
        if (count < 0) {
          start = performance.now()
          bytes = 0
        }
        if (!ready) {
          if (!session.virtual) keyboard.connect()
          controls.start(session, transmit)
          ready = true
          clearTimeout(timeout)
          hideBoot()
          $('#connecting').hidden = true
          canvas.focus({preventScroll:true})
          followGame()
        }
        const before = pacing ? performance.now() : 0
        show(frame)
        const now = performance.now()
        if (pacing) {
          // A slow game or link also delivers fewer frames. Measure time
          // spent here, even if the host has already limited the stream to
          // one outstanding picture and the decoder queue looks empty.
          const received = arrivals.get(frame.timestamp)
          arrivals.delete(frame.timestamp)
          const period = 1000 / video.fps
          const late = !document.hidden && now - lastDraw > period &&
            (now - received >= 2 * period || now - before >= period)
          behind = late ? behind + 1 : Math.max(0, behind - 1)
          // At 120 fps a run of six very late outputs can look like
          // congestion on the host. Ask for fewer pictures before it
          // starts another 120 fps encoder at a lower bitrate.
          consecutive = late && now - lastDraw > 1.25 * period ? consecutive + 1 : 0
          if ((behind >= video.fps / 10 || consecutive >= 6) && !$('#tune').disabled) {
            tip('Playback fell behind. Trying ' + video.baseFps + ' fps.')
            applyRate(video.baseFps, video.quality)
            if (socket !== ws) return
          }
        }
        lastDraw = now
        if (frame.timestamp === timedFrame) {
          send('ack', frame.timestamp, delivery)
          timedFrame = null
        } else send('ack', frame.timestamp)
        if (count < 0) {
          $('#restore').hidden = !software && !video.adjusted
          $('#restore').textContent = software ? 'Retry GPU video' : 'Restore my settings'
          metrics.start(send, session, frame, software ? 'H.264 CPU' : isH264() ? 'H.264' : 'AV1',
            software ? 30 : video.fps, started == null ? null : now - started)
          started = null
        }
        metrics.draw(frame, now)
        if (flying) flight.draw(frame.timestamp, now)
        count++
        if (now - start >= 1000) {
          if (count > 5) retry = 0
          const fps = Math.round(1000 * count / (now - start))
          const mbps = (bytes * 8 / (now - start) / 1000).toFixed(1)
          metrics.sample(fps, mbps)
          $('#stats').textContent = pictureHeight + 'p · ' + fps + ' fps · ' +
            (software ? 'H.264 CPU' : isH264() ? 'H.264' : 'AV1') + ' · ' + mbps + ' Mbps'
          count = bytes = 0
          start = now
        }
      } finally { frame.close() }
    },
    error:decoderError
  }
  const draw = callbacks.output
  if (fastSocket) callbacks.output = frame => {
    if (pacing && socket === ws) pacing.output(frame)
    else draw(frame)
  }
  const prepared = starting.get(ws)
  starting.delete(ws)
  const decode = decoder = prepared?.decoder.state === 'configured' ?
    Object.assign(prepared, callbacks).decoder : new VideoDecoder(callbacks)
  function decoderError() {
    if (socket !== ws || badDecoder) return
    badDecoder = true
    lostVideo()
  }
  function configure(config) {
    pacing?.stop()
    pacing = fastSocket && fast(video) && !software && !video.scaled ? paceFrames(video.fps, draw) : null
    arrivals?.clear()
    behind = consecutive = 0
    try {
      if (decode.state === 'configured') decode.reset()
      decode.configure(config)
    } catch { decoderError() }
  }
  function connected() {
    if (!existing) ws.send(credential)
    if (!flying) sound.connect(send, video.quality === 'economy', fastSocket)
  }
  if (existing) connected()
  else ws.onopen = connected
  ws.onmessage = ({data}) => {
    if (badDecoder) return
    const view = new DataView(data)
    if (view.getUint8(0) === (flying ? 8 : 1)) {
      const offset = flying ? 21 : 5
      bytes += data.byteLength - offset
      const timestamp = view.getUint32(1, true)
      if (marker != null) {
        timedFrame = timestamp
        delivery = Math.round((performance.now() - marker) * 1000)
        marker = null
      }
      if (flying) flight.receive(timestamp, data)
      metrics.receive(timestamp)
      try {
        if (pacing) {
          if (arrivals.size >= 128) arrivals.clear()
          arrivals.set(timestamp, performance.now())
        }
        decode.decode(new EncodedVideoChunk({
          type:timestamp === 1 ? 'key' : 'delta', timestamp, data:new Uint8Array(data, offset)
        }))
      } catch { decoderError() }
    } else if (view.getUint8(0) === 13) {
      metrics.usage(view)
    } else if (view.getUint8(0) === 12) {
      marker = performance.now()
    } else if ([7,10,11].includes(view.getUint8(0))) {
      marker = timedFrame = null
      // This ordered message ends the old decoder's references. The new
      // encoder starts with a keyframe while input and sound stay connected.
      const scaled = view.getUint8(0) === 10 ? view.getUint16(1, true) : null
      // A running desktop may still send the original 30 Hz scale packet.
      const fps = scaled ? (view.byteLength > 4 ? view.getUint8(4) : 30) : view.getUint8(1)
      const quality = scaled ? 'economy' : new TextDecoder().decode(new Uint8Array(data, 2))
      if (!video.rates[fps]?.[quality] || scaled > video.height) return ws.close()
      const height = scaled || video.height
      const rate = scaled ? view.getUint8(3) : video.rates[fps][quality]
      // A rejected high-rate encoder may have recovered only to its
      // lower hardware limit. Keep the viewer's manual retry available.
      const adjusted = view.getUint8(0) !== 11 || (fastSocket && fps !== target.fps)
      video = {...video, fps, quality, scaled, adjusted}
      if (view.getUint8(0) === 11) {
        clearTimeout(tuning)
        $('#tune').disabled = false
      }
      if (!flying) sound.select(adjusted || quality === 'economy')
      $('#stats').textContent = ''
      count = -1
      retry = lastStall = 0
      software = false
      configure({...streamCodec(),
        codedHeight:height, codedWidth:height * 16 / 9})
      tip((adjusted ? 'Adjusted to ' : 'Streaming at ') + height + 'p at ' + fps + ' fps · ' + rate + ' Mbps.')
    } else if (view.getUint8(0) === 14) cursorChanged(view.getUint8(1) === 1)
    else if (view.getUint8(0) === 6) metrics.pong()
    else if (view.getUint8(0) === 2 || view.getUint8(0) === 9) sound.receive(data, view.getUint8(0) === 9)
    else if (view.getUint8(0) === 3 && session?.prism) {
      unlock()
      tip('')
      signInHelp.hidden = false
      signInHelp.querySelector('a').focus({preventScroll:true})
    } else if (view.getUint8(0) === 4) {
      keyboard.failed(...JSON.parse(new TextDecoder().decode(new Uint8Array(data, 1))))
    } else if (view.getUint8(0) === 5) {
      software = true
      const height = data.byteLength >= 3 ? view.getUint16(1, true) : video.height
      $('#stats').textContent = ''
      count = -1
      configure({...codec, codec:height >= 1440 ? 'avc1.42c034' : 'avc1.42c02a',
        codedHeight:height, codedWidth:height * 16 / 9})
      tip('GPU encoder unavailable. Using CPU video at 30 fps. Apply stream settings to retry the GPU.')
    }
  }
  function lostVideo() {
    clearInterval(watchdog)
    clearTimeout(timeout)
    ws.close()
    // A broken link may never deliver the closing handshake.
    timeout = setTimeout(() => { if (socket === ws) ws.onclose({code:1006}) }, 1200)
  }
  timeout = setTimeout(lostVideo, 11000)
  watchdog = setInterval(() => {
    // Audio, in-band pings or a healthy TCP socket can outlive the encoder.
    if (ready && !document.hidden && performance.now() - lastDraw > 5000) lostVideo()
  }, 1000)
  ws.onclose = async event => {
    disconnect()
    $('#stats').textContent = ''
    if (!session || panel.hidden) return
    if (event.code === 4004) return ended()
    // A player session was signed out or removed from the account page.
    if (event.code === 4401) return location.replace('/signin?error=signedout')
    if (session.virtual && event.code === 4010) return ended('Game moved to your other screen.')
    if (session.virtual && event.code === 4009) return ended('Another screen is playing. Choose Move here to take control.')
    if (session.tunable && !document.hidden && event.code === 1013 && event.reason === 'Playback stalled') {
      handleStall()
    }
    if (event.code === 1008) {
      message('Access expired', 'Open the private library link and choose Resume.', true)
    } else if (badDecoder) {
      // A positive capability query can still be followed by a device
      // failure. Keep the running game and step down the codec. Refreshing
      // the page retries AV1. The user's saved frame rate stays unchanged.
      if (fastSocket && fast(video) && !software) {
        tip('Fast AV1 decoding failed. Trying ' + video.baseFps + ' fps.')
        return reconnect(video.baseFps, video.quality)
      }
      if (!software && currentCodec() !== 'h264') {
        const highAvc = isH264(), deep = currentCodec() === 'av1-10'
        if (highAvc) avc52Failed = true
        else if (deep) deepFailed = true
        const id = session.sid
        const alternative = await chooseCodec(video, !deep)
        if (socket || panel.hidden || id !== session?.sid) return
        if (alternative) {
          av1Failed = !deep
          codec = alternative
          target = {...target, fps:Math.min(maxFps(), target.fps)}
          video = {...video, fps:Math.min(maxFps(), video.fps)}
          retry = 0
          message(isH264() ? 'Switching to H.264…' : 'Changing video format…', 'Your game is still open.')
          if (isH264()) tip(highAvc ? 'Trying H.264 at up to 60 fps.' : 'This browser stopped decoding AV1. Switching to H.264.')
          retryTimer = setTimeout(connect, 350)
          return
        }
      }
      message('Video unavailable', 'Try a recent browser with AV1 or H.264 support.', true)
    } else if (session.prism && document.hidden && event.code !== 4009) {
      // Browsers may suspend the decoder in the background during Microsoft sign-in.
      // Save the retry budget until the user returns to the game tab.
      reconnectOnReturn = true
    } else if (retry++ < 5) {
      message('Reconnecting…', session.virtual ? 'Your game stays in its VM.' : 'Your session stays on the host.')
      retryTimer = setTimeout(connect, Math.min(350 * 2 ** retry, 4800))
    } else {
      message(event.code === 4009 ? 'Another tab is playing' : 'Stream disconnected',
        event.code === 4009 ? 'Return to the library in that tab, then reconnect here.' :
          'Check your connection and reconnect to the running game.', true)
    }
  }
  if (decode.state !== 'configured') configure(streamCodec())
}

let launchStart
export async function prepare(title, options, app) {
  launchStart = performance.now()
  $('#shell').hidden = true
  panel.hidden = false
  $('#playing').textContent = title
  $('#stats').textContent = ''
  $('#action').hidden = true
  $('#tune').hidden = true
  microsoft.hidden = signInHelp.hidden = true
  message('Opening ' + title + '…', options.virtual ? 'Connecting to your Virtax VM' : 'Preparing the game desktop')
  // Slipstream has no audio stream. Avoid opening a device for a silent
  // flight, including when switching from a game with sound.
  if (options.virtual && app === 'slipstream') sound.close()
  else sound.enable()
  const [choice] = await Promise.all([chooseCodec(options), options.virtual ? null : keyboard.detect()])
  codec = choice
  video = {...options}
  capped = ''
  if (fast(video) && !codec?.codec.startsWith('av01')) {
    video.fps = video.baseFps
    codec = await chooseCodec(video)
    capped = 'Fast AV1 decoding is unavailable. Trying ' + video.fps + ' fps.'
  }
  mouseMode = options.virtual && !options.portable ? 'aim' : 'auto'
  setFollow(false)
  lastStall = 0
  if (!codec) {
    throw new Error('Use a browser with WebCodecs and AV1 or H.264 support to play.')
  }
  if (video.fps > maxFps()) {
    video.fps = maxFps()
    capped = 'This browser is using H.264 at up to ' + video.fps + ' fps.'
  }
  target = {fps:video.fps, quality:video.quality}
}

export function showBoot(image) {
  panel.classList.add('starting-vm')
  $('#bootArt').replaceChildren(...(image ? [image] : []))
}
function hideBoot() {
  panel.classList.remove('starting-vm')
  $('#bootArt').replaceChildren()
}
export function preparingVM(stage, phase) {
  const index = {booting:0, shaders:1, loading:2, resetting:0, connecting:3}[phase]
  $('#bootSteps').querySelectorAll('li').forEach((step, i) => {
    if (index === i) step.setAttribute('aria-current', 'step')
    else step.removeAttribute('aria-current')
    step.classList.toggle('done', i < index)
  })
  $('#loadInLibrary').hidden = phase === 'connecting'
  message(stage, phase === 'connecting' ? 'Waiting for the first frame.' :
    'You can return to the library while your private VM gets ready.')
}

export function sync(active) {
  const flying = active?.virtual && active.app === 'slipstream'
  $('#lock').hidden = !!flying || (!!active?.virtual && !matchMedia('(any-pointer:fine)').matches)
  $('#audio').hidden = !!flying
  $('#keys').hidden = !!active?.virtual
  $('#esc').hidden = !!active?.virtual && !active.portable
  $('#tune').hidden = !active?.tunable
  microsoft.hidden = !active?.prism
  if (microsoft.hidden) signInHelp.hidden = true
  const action = $('#action')
  action.hidden = !active?.action || active.running
  action.textContent = active?.action || ''
  if (active?.message && session?.message !== active.message) tip(active.message)
  session = active
}

export function watch(active, token, hint, onEnded, existing) {
  credential = token
  ended = onEnded
  sync(active)
  if (video.baseFps && active.fastDesktop !== true) {
    if (fast(video)) {
      target.fps = video.fps = video.baseFps
      capped = 'This desktop supports up to ' + video.fps + ' fps.'
    }
    video.rates = Object.fromEntries(Object.entries(video.rates).filter(([hz]) => hz <= video.baseFps))
    video.baseFps = null
  }
  retry = 0
  connect(launchStart, existing)
  if (active.virtual && !active.portable && matchMedia('(pointer:coarse)').matches) hint = active.app === 'range' ?
    'Drag to aim. Tap to fire.' : 'Steer with the left stick. Hold Boost for speed.'
  tip(capped || hint)
}

// A small, tab-local preview of a built-in game on an explicit pause.
// Never sample a desktop, a portable application or a connecting screen.
export function preview(sid, done) {
  if (!ready || !session?.virtual || session.portable || session.sid !== sid ||
      !['slipstream','range'].includes(session.app)) return
  const copy = document.createElement('canvas')
  copy.width = 608
  copy.height = 342
  copy.getContext('2d', {alpha:false}).drawImage(canvas, 0, 0, copy.width, copy.height)
  copy.toBlob(done, 'image/webp', 0.86)
}
export function pauseForSwitch() {
  disconnect()
  panel.classList.remove('reveal')
  session = null
  $('#switchGame').hidden = true
  $('#tip').hidden = true
  ctx.clearRect(0, 0, canvas.width, canvas.height)
}
export function leave() {
  disconnect()
  hideBoot()
  if ($('#switcher').open) $('#switcher').close()
  $('#switchGame').hidden = true
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {})
  sound.close()
  session = null
  if ($('#quality').open) $('#quality').close()
  keyboard.hide()
  microsoft.hidden = signInHelp.hidden = true
  $('#tip').hidden = true
  ctx.clearRect(0, 0, canvas.width, canvas.height)
  panel.hidden = true
  $('#shell').hidden = false
}

function dismissSignIn() {
  signInHelp.hidden = true
  canvas.focus()
}
microsoft.onclick = dismissSignIn
signInHelp.querySelector('a').onclick = dismissSignIn
signInHelp.querySelector('button').onclick = dismissSignIn
function enableAudio() {
  if (!session?.virtual || session.app !== 'slipstream') sound.enable()
}
$('#retry').onclick = () => { retry = 0; enableAudio(); connect() }
$('#full').onclick = async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen()
    else await panel.requestFullscreen()
  } catch { tip('Fullscreen is unavailable in this browser.') }
  canvas.focus()
}
$('#lock').onclick = async () => {
  if (!ready) return
  enableAudio()
  canvas.focus()
  if (locked() || follow) {
    setFollow(false)
    unlock()
    return tip('Mouse lock is off.')
  }
  setFollow(automatic())
  if (follow && !gameAims) {
    return tip('The mouse will lock when the game hides its cursor. If it never does, choose Free aim in the player gear.')
  }
  if (!await lock()) tip('Click the game, then try Lock mouse again.')
}
const automatic = () => mouseMode === 'auto' && !!session?.autoMouse && gameAims !== null
function setFollow(enabled) {
  follow = enabled
  clearTimeout(relockTimer)
  $('#lock').setAttribute('aria-pressed', String(follow))
}
async function lock() {
  if (requesting) return false
  requesting = true
  try {
    // Keep the system pointer speed. Raw movement would change sensitivity
    // whenever the game switches between the locked and the free mouse.
    await canvas.requestPointerLock()
    return true
  } catch { return false }
  finally { requesting = false }
}
function unlock() {
  if (!locked()) return
  yielding = true
  document.exitPointerLock()
}
async function followGame(again = true) {
  clearTimeout(relockTimer)
  if (!ready || !follow || !automatic()) return
  if (!gameAims) return unlock()
  // Never take the pointer from a dialog, the toolbar or another window.
  // The Esc that closed a menu would also release a lock taken before keyup.
  if (locked() || requesting || escapeDown || !document.hasFocus() || document.activeElement !== canvas) return
  if (await lock() || !again) return
  // Browsers refuse a lock for about a second after Esc. Free aim works
  // meanwhile, and the next click or key press also tries again.
  relockTimer = setTimeout(() => followGame(false), 1300)
}
function cursorChanged(hidden) {
  gameAims = hidden
  if (follow && hidden) freeAim = true
  followGame()
}
canvas.addEventListener('focus', () => followGame())
document.addEventListener('pointerlockchange', () => {
  raw = false
  panel.classList.toggle('locked', locked())
  const chosen = yielding
  yielding = false
  if (follow && ready && automatic() && document.hasFocus()) {
    previousPoint = null
    if (locked()) {
      keyboard.hide()
      // The game may have opened a menu before the browser granted the lock.
      if (!gameAims) unlock()
    } else if (!chosen && gameAims) {
      // Browsers use up the Esc that releases the mouse. Pass it on so one
      // press opens the game's menu, which then keeps the pointer free.
      release()
      keyboard.escape()
    } else followGame()
    return
  }
  release()
  if (locked()) {
    keyboard.hide()
    tip('Press Esc to release the mouse.')
  } else if (ready) {
    tip(mouseMode === 'menu' ? 'Mouse released.' : 'Mouse released. Click in the game to aim again.')
  }
})
document.addEventListener('fullscreenchange', () => {
  previousPoint = null
  const full = !!document.fullscreenElement
  // Ctrl+Shift+L can already have focused the toolbar by the time this
  // event arrives. Hiding it now would send the next key to the page.
  if (!full || !document.activeElement?.closest('.bar')) panel.classList.remove('reveal')
  const label = full ? 'Exit fullscreen' : 'Fullscreen'
  $('#full').title = label
  $('#full').setAttribute('aria-label', label)
  // Where supported, a short Esc press reaches the game and holding it exits.
  const holdEscape = full && !!session?.autoMouse && !!navigator.keyboard?.lock
  if (holdEscape) {
    navigator.keyboard.lock(['Escape']).then(() => { escapeKey = !!document.fullscreenElement }, () => {})
  } else if (escapeKey) navigator.keyboard.unlock()
  escapeKey = false
  if (full) tip(matchMedia('(pointer:coarse)').matches ? 'Tap the top handle for controls.' :
    holdEscape ? 'Move to the top for controls. Hold Esc to exit fullscreen.' :
    locked() ? 'Press Esc to release the mouse.' : 'Move to the top for controls. Esc exits fullscreen.')
})
$('#showBar').onclick = () => panel.classList.add('reveal')
$('#screen').addEventListener('pointerdown', event => {
  if (event.pointerType === 'touch') panel.classList.remove('reveal')
})
function point(event) {
  if (session?.virtual && session.app === 'slipstream') return
  // Only local travel can turn the camera. A click, re-entry or unlock
  // starts a new sample, regardless of the stream resolution and scaling.
  // movementX has the same units and pointer speed as it does while locked,
  // unlike clientX on a zoomed or high density screen.
  const {clientX, clientY} = event
  const current = {x:Math.round(clientX), y:Math.round(clientY)}
  let dx = 0, dy = 0
  if (freeAim && previousPoint && (event.type === 'mousemove' || event.type === 'pointermove')) {
    if (event.type === 'mousemove') [dx, dy] = travel(event)
    else {
      dx = current.x - previousPoint.x
      dy = current.y - previousPoint.y
    }
    if (Math.max(Math.abs(dx), Math.abs(dy)) > 256) dx = dy = 0
  }
  previousPoint = current
  if (mouseMode === 'aim') {
    if (dx || dy) send('move', dx, dy)
    return
  }
  const rect = canvas.getBoundingClientRect()
  const scale = (v, length, width) => Math.min(width - 1, Math.max(0, Math.floor(v * width / length)))
  // CPU recovery can scale the picture without resizing the game desktop.
  const x = scale(clientX - rect.left, rect.width, video.height * 16 / 9)
  const y = scale(clientY - rect.top, rect.height, video.height)
  if (mouseMode === 'auto' && session?.autoMouse) send('point', x, y, dx, dy)
  else send('point', x, y)
}
canvas.addEventListener('pointerleave', () => {
  previousPoint = null
  if (!locked()) raw = false
})
// Browsers can report fractions of a pixel. Carry them so slow aim keeps up.
let restX = 0, restY = 0
function travel(event) {
  restX += event.movementX
  restY += event.movementY
  const x = Math.round(restX), y = Math.round(restY)
  restX -= x
  restY -= y
  return [x, y]
}
function aim(event, free = false) {
  // Reject discontinuities in free aim. A large coalesced movement can
  // still be local travel. Keep each packet inside the guest's limit.
  const size = e => Math.max(Math.abs(e.movementX), Math.abs(e.movementY))
  const limit = free ? 256 : 4096
  if (size(event) > limit) {
    const samples = event.getCoalescedEvents?.()
    if (!samples?.length || samples.some(e => size(e) > limit)) return
    if (size(event) > 4096) {
      for (const sample of samples) aim(sample)
      return
    }
  }
  const [x, y] = travel(event)
  if (x || y) send('move', x, y)
}
// Use the browser's accelerated movement, just as in pointer lock. The
// compatibility mousemove can wait until the next display refresh and
// contains the same travel. Keep absolute menu positioning on mousemove.
document.addEventListener('pointerrawupdate', event => {
  if (!ready || event.pointerType !== 'mouse') return
  if (locked()) {
    raw = true
    aim(event)
  } else if (event.target === canvas && freeAim && mouseMode === 'aim') {
    raw = true
    const anchored = previousPoint
    previousPoint = {x:event.clientX, y:event.clientY}
    if (anchored) aim(event, true)
  }
})
document.addEventListener('mousemove', event => {
  if (!ready) return
  if (locked()) {
    if (!raw) aim(event)
  } else {
    if (event.target === canvas && !(raw && mouseMode === 'aim')) point(event)
    if (document.fullscreenElement && !$('#switcher').open) {
      if (event.clientY < 8) panel.classList.add('reveal')
      if (event.clientY > 72) panel.classList.remove('reveal')
    }
  }
})
const buttons = new Set()
function pointer(event) {
  if (!ready || event.button > 2 || event.button < 0) return
  const down = event.type === 'mousedown' || event.type === 'pointerdown'
  if (down) {
    if (!locked() && event.target !== canvas) return
    event.preventDefault()
    canvas.focus()
    enableAudio()
    if (!locked()) {
      freeAim = true
      point(event)
      followGame()
    }
    buttons.add(event.button)
  } else if (!buttons.delete(event.button)) return
  send('button', event.button, down)
}
// Pointer events suppress additional buttons while another button is held.
// Keep individual mouse events for aiming and firing at the same time.
canvas.addEventListener('mousedown', pointer)
document.addEventListener('mouseup', pointer)
canvas.addEventListener('pointerdown', e => {
  if (!controls.touchAim(e) && e.isPrimary && e.pointerType !== 'mouse') pointer(e)
})
document.addEventListener('pointerup', e => {
  if (!controls.touchAim(e) && e.isPrimary && e.pointerType !== 'mouse') pointer(e)
})
canvas.addEventListener('pointermove', e => {
  if (ready && !locked() && e.pointerType === 'touch' && !controls.touchAim(e) && e.isPrimary) point(e)
})
canvas.addEventListener('contextmenu', e => e.preventDefault())
canvas.addEventListener('wheel', event => {
  if (!ready || !event.deltaY) return
  event.preventDefault()
  send('wheel', Math.sign(event.deltaY))
}, {passive:false})

function release() {
  raw = false
  freeAim = false
  previousPoint = null
  restX = restY = 0
  buttons.clear()
  controls.release()
  keyboard.release()
  send('release')
}
window.addEventListener('blur', () => { escapeDown = false; release() })
canvas.addEventListener('blur', release)
document.addEventListener('pointercancel', release)
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    if (session?.virtual && socket) {
      // The VM service pauses when this viewer leaves. Keep the same
      // session so a hidden game cannot continue flying or wasting data.
      disconnect()
      reconnectOnReturn = true
      $('#stats').textContent = ''
      message('Paused', 'Your VM will resume when you return.')
    } else release()
  } else if (reconnectOnReturn) {
    reconnectOnReturn = false
    retry = 0
    message('Reconnecting…', session.name)
    // Let the host release the old viewer before opening a new stream.
    retryTimer = setTimeout(connect, 350)
  }
})
for (const type of ['keydown', 'keyup']) {
  document.addEventListener(type, event => {
    if (event.code === 'Escape') {
      escapeDown = type === 'keydown'
      if (!escapeDown) followGame()
    }
    if (!ready || (!locked() && document.activeElement !== canvas) || $('dialog[open]')) return
    if (event.metaKey && type === 'keydown') return
    if (event.code === 'Escape') {
      if (locked() && !(follow && automatic())) {
        if (type === 'keydown') unlock()
        return
      }
      if (!escapeKey && (locked() || document.fullscreenElement)) return
    } else if (type === 'keydown' && !event.repeat) followGame()
    event.preventDefault()
    keyboard.physical(event, session?.virtual || locked() || buttons.size > 0)
  })
}
