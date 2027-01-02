// Inject only into the disposable game page. Keep timing, counters and a bit
// for the response marker. No URLs, media, arbitrary key events or text.
{
  const job = window.fieldJob
  const now = () => performance.now()
  const wait = ms => new Promise(resolve => setTimeout(resolve, Math.max(0, ms)))
  const packets = new Map(), formats = new Set()
  const data = {frames:[], edges:[], sync:[], audio_packets:0, format_ok:true}
  let generation = 0, active, lamp, brightness, current, videoOK = true, ready
  window.fieldReady = new Promise(resolve => { ready = resolve })
  localStorage.setItem('virtax-fps', String(job.fps))
  localStorage.setItem('virtax-quality', 'balanced')
  const check = VideoDecoder.isConfigSupported.bind(VideoDecoder)
  VideoDecoder.isConfigSupported = config =>
    config.codec.startsWith('av01') && (job.codec !== 'av1' || config.codec.endsWith('.10'))
      ? Promise.resolve({supported:false}) : check(config)

  const Base = WebSocket
  window.WebSocket = class extends Base {
    constructor(...args) {
      super(...args)
      this.addEventListener('message', ({data:message}) => {
        if (!(message instanceof ArrayBuffer)) return
        const received = now(), packet = new DataView(message), type = packet.getUint8(0)
        if (type === 2 || type === 9) data.audio_packets++
        if (type !== 1 && type !== 8) return
        const id = packet.getUint32(1, true)
        if (id === 1) {
          generation++
          packets.clear()
        }
        const row = {id, generation, received}
        if (type === 8) {
          row.ack = packet.getUint32(5, true)
          row.down = !!(packet.getUint8(19) & 16)
          if (!job.simulate) row.serial = packet.getUint32(13, true)
        }
        packets.set(id, row)
        data.frames.push(row)
      })
    }
  }
  const configure = VideoDecoder.prototype.configure
  VideoDecoder.prototype.configure = function(config) {
    videoOK &&= job.codec === 'av1' ? config.codec.startsWith('av01') && config.codec.endsWith('.08')
      : config.codec.startsWith('avc1')
    return configure.call(this, config)
  }
  const decode = VideoDecoder.prototype.decode
  VideoDecoder.prototype.decode = function(chunk) {
    const row = packets.get(chunk.timestamp)
    if (row) row.submit = now()
    return decode.call(this, chunk)
  }

  async function observe(row, frame, request) {
    const down = row.down ?? await lamp(frame)
    row.down = down
    if (down === false && ready) { ready(); ready = null }
    if (request && current === request && row.received >= request.at && down === request.down) {
      data.edges.push({at:request.at, down, generation:row.generation, id:row.id})
      current = null
      request.done()
    }
  }
  async function serial(row, frame) {
    try {
      const line = await brightness(frame, {x:0, y:8, width:224, height:2})
      if (!line || line[200] >= 60 || line[216] <= 190) return
      let code = 0
      for (let bit = 0; bit < 8; bit++) {
        const y = line[72 + bit * 16]
        if (y >= 60 && y <= 190) return
        code |= Number(y > 190) << bit
      }
      row.serial = code
    } catch { /* Unknown motion when a decoder hides its luma plane. */ }
  }
  const draw = CanvasRenderingContext2D.prototype.drawImage
  CanvasRenderingContext2D.prototype.drawImage = function(frame, ...args) {
    const decoded = now()
    const result = draw.call(this, frame, ...args)
    const drawn = now()
    if (!(frame instanceof VideoFrame) || this.canvas !== document.querySelector('#screen canvas')) return result
    const row = packets.get(frame.timestamp)
    if (!row || row.submit == null) throw Error('Missing decoded packet')
    packets.delete(frame.timestamp)
    Object.assign(row, {decoded, draw:drawn})
    formats.add(frame.format)
    const [width, height] = [frame.displayWidth, frame.displayHeight]
    if (!Object.hasOwn(data, 'decoded_size')) data.decoded_size = [width, height]
    if (data.decoded_size?.[0] !== width || data.decoded_size?.[1] !== height) data.decoded_size = null
    videoOK &&= width === 1920 && height === 1080
    if (lamp && (ready || current)) observe(row, frame, current)
    if (job.stages && job.game === 'range' && brightness) serial(row, frame)
    if (window.hitProbe) {
      // The GPU canvas may be scaled to more pixels than the video.
      window.hitProbe.picture({getImageData:(x,y) => this.getImageData(
        Math.floor(x*this.canvas.width/1920), Math.floor(y*this.canvas.height/1080), 1, 1)}, drawn)
    }
    return result
  }
  const play = AudioBufferSourceNode.prototype.start
  AudioBufferSourceNode.prototype.start = function(at, ...args) {
    const scheduled = now() + (at - this.context.currentTime) * 1000
    const result = play.call(this, at, ...args)
    window.hitProbe?.audio(this, scheduled)
    return result
  }

  document.addEventListener('DOMContentLoaded', async () => {
    const metrics = await import('/metrics.js')
    lamp = metrics.lamp
    brightness = metrics.brightness
  })
  const ticks = []
  function tick(time) {
    if (active) ticks.push(time)
    requestAnimationFrame(tick)
  }
  if (!job.headless) {
    requestAnimationFrame(tick)
    window.addEventListener('blur', () => { if (active) videoOK = false })
    document.addEventListener('fullscreenchange', () => { if (active) videoOK = false })
  }
  document.addEventListener('visibilitychange', () => { if (active && document.hidden) videoOK = false })

  // The browser opens on whichever screen was last in use. Both viewers
  // must fill the primary one, or their refresh rates can differ.
  let screens
  const request = Element.prototype.requestFullscreen
  Element.prototype.requestFullscreen = function(options) {
    const primary = screens?.screens.find(s => s.isPrimary)
    return request.call(this, primary ? {...options, screen:primary} : options)
  }
  window.fieldPrimary = async () => { screens = await window.getScreenDetails() }
  const placement = () => !document.hasFocus() ? 'focus'
    : !document.fullscreenElement || !screens?.currentScreen.isPrimary ? 'screen' : null
  window.fieldSettled = async (limit = 15000, steady = 1000) => {
    const began = now()
    let since
    for (;;) {
      const problem = placement()
      if (!problem) {
        since ??= now()
        if (now() - since >= steady) return null
      } else {
        since = undefined
        if (now() - began > limit) return problem
      }
      await wait(50)
    }
  }

  function change(down) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(Error('No visible response')), 4000)
      current = {down, at:now(), done() { clearTimeout(timer); resolve() }}
      document.dispatchEvent(new KeyboardEvent(down ? 'keydown' : 'keyup',
        {code:'Space', key:' ', bubbles:true, cancelable:true}))
    })
  }
  async function sync(nonce, count = 8) {
    for (let i = 0; i < count; i++) {
      const tx = now()
      const reply = await fetch('/field/time', {cache:'no-store', redirect:'error'})
      const [proof, arrived, sent] = await reply.json()
      const rx = now()
      if (proof !== nonce) throw Error('Test port changed')
      data.sync.push([tx, arrived, sent, rx])
    }
  }
  window.fieldWarm = async nonce => {
    document.querySelector('#screen canvas').focus({preventScroll:true})
    await change(true)
    await change(false)
    await wait(1000)
    await sync(nonce)
  }
  window.fieldMeasure = async ([nonce, schedule]) => {
    if (!job.headless && placement()) videoOK = false
    active = true
    let nextSync = 10000
    data.start = now()
    for (const [i, at] of schedule.entries()) {
      if (at >= nextSync) {
        await sync(nonce, 1)
        nextSync += 10000
      }
      await wait(data.start + at - now())
      await change(!(i % 2))
    }
    await wait(data.start + job.seconds * 1000 - now())
    data.end = now()
    active = false
  }
  window.fieldCollect = async nonce => {
    await sync(nonce)
    if (!job.headless && (placement() || document.hidden)) videoOK = false
    data.output = [Math.round(screen.width * devicePixelRatio), Math.round(screen.height * devicePixelRatio)]
    data.hz = ticks.length > 30 ? 1000 * (ticks.length - 1) / (ticks.at(-1) - ticks[0]) : null
    data.formats = [...formats]
    data.format_ok = videoOK && formats.size === 1 && ['I420','NV12'].includes(data.formats[0])
    return data
  }
}
