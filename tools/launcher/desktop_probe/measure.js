// Injected only into the private Chromium test. Never record URLs or credentials.
{
  const now = () => performance.now()
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms))
  const packets = new Map(), reads = new Set(), outputs = new WeakMap()
  const result = {startup:[], received:0, decoded:0, videoBytes:0, audioBytes:0, modes:[], configs:[], frames:[], inputs:[], sound:[], sockets:0, raf:[], sampledAt:[], callbacks:0}
  let active = false, decodeInterval, brightness, key, measured, latest, down = false
  window.WebSocket = class extends WebSocket {
    constructor(...args) {
      super(...args)
      result.sockets++
      this.addEventListener('message', ({data}) => {
        if (!(data instanceof ArrayBuffer)) return
        const view = new DataView(data), kind = view.getUint8(0)
        if ([5,7,10,11].includes(kind)) {
          result.modes.push({at:now(), kind, height:[5,10].includes(kind) ? view.getUint16(1,true) : null,
            fps:kind === 5 || (kind === 10 && view.byteLength < 5) ? 30 : view.getUint8(kind === 10 ? 4 : 1)})
          packets.clear()
        }
        if (active && [2,9].includes(kind)) result.audioBytes += data.byteLength
        if (kind !== 1) return
        if (active) {
          result.received++
          result.videoBytes += data.byteLength - 5
        }
        packets.set(view.getUint32(1,true), [now(), data.byteLength - 5])
      })
    }
  }
  // Timestamp the actual decoder output. A player can wait before drawing
  // it or close a queued picture when another encoder takes over.
  window.VideoDecoder = class extends VideoDecoder {
    constructor({output, error}) {
      const delayed = new Map()
      let due = 0
      super({error, output(frame) {
        const at = now()
        outputs.set(frame, at)
        if (active) result.decoded++
        // Optional client simulation. Keep the real decoder timestamp.
        // This additional wait appears in output_to_canvas_ms.
        // Preserve order while the last delayed pictures drain after
        // measurement. reset() and close() must discard the old sequence.
        if (!decodeInterval || (!active && !delayed.size) || at < result.start + 3000 ||
            frame.displayHeight !== measured) return output(frame)
        if (active) result.delayed_outputs++
        due = Math.max(due, at) + decodeInterval
        delayed.set(frame, setTimeout(() => {
          delayed.delete(frame)
          output(frame)
        }, due - at))
      }})
      this.discardDelayed = () => {
        for (const [frame, timer] of delayed) {
          clearTimeout(timer)
          frame.close()
        }
        delayed.clear()
        due = 0
      }
    }
    reset() { this.discardDelayed(); super.reset() }
    close() { this.discardDelayed(); super.close() }
  }
  const configure = VideoDecoder.prototype.configure
  VideoDecoder.prototype.configure = function(config) {
    result.configs.push([config.codec, config.codedWidth, config.codedHeight])
    return configure.call(this, config)
  }
  const start = AudioBufferSourceNode.prototype.start
  AudioBufferSourceNode.prototype.start = function(when = 0, ...args) {
    if (active && this.buffer) {
      const samples = this.buffer.getChannelData(0)
      let peak = 0
      for (const value of samples) peak = Math.max(peak, Math.abs(value))
      result.sound.push([now(), when, this.context.currentTime, this.buffer.duration / this.playbackRate.value, peak])
    }
    return start.call(this, when, ...args)
  }
  async function read(frame, row) {
    const scale = frame.displayHeight / measured
    const width = Math.ceil(18 * 24 * scale / 2) * 2
    const bytes = await brightness(frame, {x:0, y:2*Math.floor(6*scale), width, height:2})
    if (!bytes) return
    let bits = 0
    for (let i = 0; i < 18; i++) bits |= Number(bytes[Math.floor((24*i + 12)*scale)] > 128) << i
    if (!(bits & 0x20000)) return
    row[5] = bits & 65535
    row[6] = !!(bits & 65536)
    if (key && key.at <= row[0] && key.down === row[6]) {
      result.inputs.push([key.at, row[0] - key.at])
      key = null
    }
  }
  const draw = CanvasRenderingContext2D.prototype.drawImage
  CanvasRenderingContext2D.prototype.drawImage = function(frame, ...args) {
    const before = now()
    const value = draw.call(this, frame, ...args)
    if (!(frame instanceof VideoFrame) || this.canvas !== document.querySelector('#screen canvas')) return value
    const at = now(), packet = packets.get(frame.timestamp)
    packets.delete(frame.timestamp)
    if (!active) {
      if (!result.end && packet && result.startup.length < 1000)
        result.startup.push([at, frame.timestamp, packet[0], at - before, frame.displayHeight])
      return value
    }
    result.format ??= {pixel:frame.format, coded:[frame.codedWidth,frame.codedHeight],
      visible:[frame.visibleRect.width,frame.visibleRect.height], display:[frame.displayWidth,frame.displayHeight],
      color:frame.colorSpace.toJSON()}
    const row = [at, frame.timestamp, ...packet, frame.displayHeight, null, null, at - before, outputs.get(frame)]
    result.frames.push(row)
    latest = row
    const job = read(frame, row)
    reads.add(job)
    job.finally(() => reads.delete(job))
    return value
  }
  function refresh() {
    if (!active) return
    result.callbacks++
    if (latest) {
      result.raf.push(latest[0])
      result.sampledAt.push(now())
    }
    requestAnimationFrame(refresh)
  }
  function press(down) {
    document.dispatchEvent(new KeyboardEvent(down ? 'keydown' : 'keyup', {code:'Space', key:' ', bubbles:true}))
  }
  window.measureDesktop = async ({height, seconds, interval}) => {
    decodeInterval = interval
    result.delayed_outputs = 0
    measured = height
    brightness = (await import('/metrics.js')).brightness
    const canvas = document.querySelector('#screen canvas'), box = canvas.getBoundingClientRect()
    canvas.focus()
    result.presentation = {backing:[canvas.width, canvas.height], css:[box.width, box.height],
      dpr:devicePixelRatio, pixels:[Math.round(box.width*devicePixelRatio),Math.round(box.height*devicePixelRatio)],
      screen:[screen.width,screen.height], hdr:matchMedia('(dynamic-range: high)').matches,
      full:!!document.fullscreenElement}
    result.start = now()
    active = true
    requestAnimationFrame(refresh)
    let i = 0
    while (now() < result.start + seconds*1000 - 350) {
      if (!key) {
        down = !down
        key = {down, at:now()}
        press(down)
      }
      await wait(97 + (++i % 7)*11)
    }
    await wait(Math.max(0, result.start + seconds*1000 - now()))
    active = false
    result.end = now()
    result.missing = !!key
    await Promise.all(reads)
    if (down) press(false)
    return result
  }
}
