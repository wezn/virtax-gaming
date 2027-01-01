// Injected only into disposable players. Retain frame evidence and timings,
// never a URL, credential, picture, audio sample or free-form key.
{
  const now = () => performance.now()
  const packets = new Map()
  const log = {request:null, changes:0, reconnects:0, errors:0, edges:[], frames:[],
    native_av1:true, motion:0, buttons:0, audioPackets:0}
  let start, end, latest, previousStrip, flight, edge, claimed = false
  let clicked, firstDraw = null
  window.capacityStartClick = () => document.addEventListener('click', () => {
    clicked = now()
  }, {capture:true, once:true})
  window.capacityFirstDraw = () => firstDraw
  let audioCount = 0
  window.capacityAudioCount = () => audioCount
  const recording = at => at >= start && at < end
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms))
  async function until(at) {
    while (now() < at) await wait(at - now())
  }
  const key = (code, down) => document.dispatchEvent(new KeyboardEvent(down ? 'keydown' : 'keyup',
    {code, key:code === 'Space' ? ' ' : code.slice(3).toLowerCase(), bubbles:true, cancelable:true}))
  const Base = window.WebSocket
  window.WebSocket = class extends Base {
    constructor(...args) {
      super(...args)
      if (claimed) log.reconnects++
      this.addEventListener('message', ({data}) => {
        if (!(data instanceof ArrayBuffer)) return
        const view = new DataView(data), kind = view.getUint8(0)
        if ([5,7,10,11].includes(kind)) log.changes++
        if (kind === 2 || kind === 9) {
          audioCount++
          if (recording(now())) log.audioPackets++
        }
        if (kind !== 1 && kind !== 8) return
        const packet = {at:now(), size:data.byteLength - (kind === 8 ? 21 : 5)}
        if (kind === 8) {
          packet.serial = view.getUint32(13, true)
          packet.ack = view.getUint32(5, true)
          packet.down = !!(view.getUint8(19) & 16)
          packet.flying = !!(view.getUint8(19) & 64)
        }
        packets.set(view.getUint32(1, true), packet)
        if (packets.size > 128) packets.delete(packets.keys().next().value)
      })
    }
    send(message) {
      if (typeof message === 'string' && message.startsWith('{')) {
        const {codec, fps, quality} = JSON.parse(message)
        if (codec) {
          if (claimed) log.reconnects++
          claimed = true
          log.request = {codec, fps, quality}
        }
      }
      if (typeof message === 'string' && recording(now())) {
        if (message.startsWith('["key","Space",')) {
          const [, , down, sequence] = JSON.parse(message)
          if (edge == null) log.errors++
          else log.edges.push([edge - start, down, sequence ?? 0, this.bufferedAmount])
          edge = null
        }
        if (message.startsWith('["move",') || message.startsWith('["key","Arrow')) log.motion++
        if (message.startsWith('["button",')) log.buttons++
      }
      return super.send(message)
    }
  }
  const configure = VideoDecoder.prototype.configure
  VideoDecoder.prototype.configure = function(config) {
    if (!config.codec.startsWith('av01')) log.native_av1 = false
    return configure.call(this, config)
  }
  const decode = VideoDecoder.prototype.decode
  VideoDecoder.prototype.decode = function(chunk) {
    const packet = packets.get(chunk.timestamp)
    if (packet) packet.queue = this.decodeQueueSize
    return decode.call(this, chunk)
  }
  async function evidence(frame, packet, at) {
    const height = flight ? 720 : 1080
    if (frame.displayHeight !== height || frame.displayWidth !== height * 16 / 9 ||
        !['I420','NV12'].includes(frame.format)) {
      log.native_av1 = false
      return
    }
    // Read just two luma rows. Slipstream removes its serial strip before
    // encoding. Require both advancing game time and changing terrain.
    const rect = flight ? {x:128,y:444,width:1024,height:2} : {x:0,y:8,width:192,height:2}
    const pixels = new Uint8Array(rect.width * 3)
    const [plane] = await frame.copyTo(pixels, {rect})
    const strip = pixels.subarray(plane.offset, plane.offset + rect.width)
    let {serial, down, ack} = packet
    if (flight) {
      if (previousStrip && latest && strip.every((v,i) => v === previousStrip[i])) serial = latest.serial
      previousStrip = strip
      if (recording(at) && !packet.flying) log.errors++
    } else {
      const bit = x => {
        const level = strip[x]
        if (level > 60 && level < 190) log.errors++
        return level >= 190
      }
      down = bit(8)
      serial = 0
      for (let i = 0; i < 8; i++) serial |= Number(bit(72 + 16 * i)) << i
    }
    if (latest && at < latest.at) log.errors++
    if (firstDraw === null && at >= clicked) firstDraw = at - clicked
    latest = {at, serial, down}
    if (at < start) log.before = [serial, down]
    if (recording(at)) {
      log.frames.push([at - start, serial, down, ack ?? 0, at - packet.at, packet.queue, packet.size])
    }
  }
  const draw = CanvasRenderingContext2D.prototype.drawImage
  CanvasRenderingContext2D.prototype.drawImage = function(frame, ...rest) {
    const value = draw.call(this, frame, ...rest)
    if (this.canvas !== document.querySelector('#screen canvas') || !(frame instanceof VideoFrame)) return value
    const packet = packets.get(frame.timestamp)
    packets.delete(frame.timestamp)
    if (packet?.queue == null) log.errors++
    else evidence(frame, packet, now()).catch(() => log.errors++)
    return value
  }

  window.capacityGame = game => { flight = game === 'slipstream' }
  window.capacityLamp = () => latest?.down
  window.capacityKey = down => key('Space', down)
  // Only the separate Range isolation diagnostic uses this unscored shot.
  window.capacityShot = () => {
    const canvas = document.querySelector('#screen canvas')
    canvas.focus({preventScroll:true})
    for (const type of ['mousedown','mouseup']) {
      canvas.dispatchEvent(new MouseEvent(type, {button:0, clientX:640, clientY:360,
        bubbles:true, cancelable:true}))
    }
  }
  window.measureCapacity = async ({epoch, duration, schedule}) => {
    const canvas = document.querySelector('#screen canvas')
    canvas.focus({preventScroll:true})
    start = epoch - performance.timeOrigin
    end = start + duration
    key('KeyR', true)
    key('KeyR', false)
    if (start - now() < 500) log.errors++
    async function play() {
      if (flight) {
        const order = ['ArrowLeft','ArrowUp','ArrowRight','ArrowDown']
        for (let i = 0; i < duration / 250; i++) {
          await until(start + 250 * i)
          key(order[(i >> 1) % 4], i % 2 === 0)
        }
      } else {
        const mouse = (type, movementX = 0, movementY = 0) =>
          canvas.dispatchEvent(new MouseEvent(type, {button:0, clientX:640, clientY:360,
            movementX, movementY, bubbles:true, cancelable:true}))
        for (let i = 0; i < duration / 20; i++) {
          await until(start + 20 * i)
          if (i % 50 === 0) {
            mouse('mousedown')
            mouse('mouseup')
          }
          mouse('mousemove', i % 100 < 50 ? 6 : -6, i % 60 < 30 ? 4 : -4)
        }
      }
    }
    const playing = play()
    for (const [i, delay] of schedule.entries()) {
      await until(start + delay)
      edge = now()
      key('Space', i % 2 === 0)
    }
    await playing
    await until(end + 100)
    if (log.motion !== duration / (flight ? 250 : 20) || log.buttons !== (flight ? 0 : 40)) log.errors++
    if (!log.before) log.before = [null, null]
    return log
  }
}
