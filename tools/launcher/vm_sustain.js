// Test instrumentation only. Records every received and drawn frame during
// continuous play. No page URLs, authentication, keyboard text or images.
{
  const clock = () => performance.now()
  const wait = t => new Promise(resolve => setTimeout(resolve, t))
  const packets = new Map(), hud = new Map()
  let recording = false, edge, lamp, gates = 0
  // Columns keep a minute of 120 fps play small enough to return at once.
  const log = {at:[], arrived:[], bytes:[], game:[], inputs:[], modes:[], sockets:0, missed:0,
    sound:[], started:0}
  const WebSocketBase = window.WebSocket
  window.WebSocket = class extends WebSocketBase {
    constructor(...args) {
      super(...args)
      log.sockets++
      this.addEventListener('message', ({data}) => {
        if (!(data instanceof ArrayBuffer)) return
        const view = new DataView(data), kind = view.getUint8(0)
        if (recording && [5,7,10,11].includes(kind)) {
          const scaled = kind === 10
          log.modes.push({at:clock(), kind, height:scaled ? view.getUint16(1, true) : null,
            fps:kind === 5 ? 30 : view.getUint8(scaled ? 4 : 1)})
        }
        if (recording && kind === 9) log.opus = (log.opus || 0) + 1
        if (kind !== 1 && kind !== 8) return
        const id = view.getUint32(1, true)
        if (packets.size > 256) { packets.clear(); hud.clear() }
        packets.set(id, {at:clock(), bytes:data.byteLength - (kind === 8 ? 21 : 5)})
        if (kind === 8) hud.set(id, {ms:view.getUint32(13, true), gates:view.getUint8(17),
          boost:!!(view.getUint8(19) & 16)})
      })
    }
  }
  const draw = CanvasRenderingContext2D.prototype.drawImage
  CanvasRenderingContext2D.prototype.drawImage = function(frame, ...rest) {
    const value = draw.call(this, frame, ...rest)
    if (this.canvas !== document.querySelector('#screen canvas') || !(frame instanceof VideoFrame)) return value
    const now = clock(), packet = packets.get(frame.timestamp), state = hud.get(frame.timestamp)
    packets.delete(frame.timestamp)
    hud.delete(frame.timestamp)
    if (state) gates = state.gates
    if (recording) {
      log.at.push(now)
      log.arrived.push(packet?.at ?? now)
      log.bytes.push(packet?.bytes ?? 0)
      log.game.push(state?.ms ?? null)
      if (edge) observe(edge, now, frame, state?.boost)
    }
    return value
  }
  async function observe(request, now, frame, boost) {
    const down = boost ?? await lamp(frame)
    if (edge !== request || down !== edge.down) return
    log.inputs.push({at:edge.at, ms:now - edge.at})
    edge = null
    request.done()
  }
  // Each buffer names its own start time. A start later than the previous
  // buffer's end is audible silence.
  const start = AudioBufferSourceNode.prototype.start
  AudioBufferSourceNode.prototype.start = function(when = 0, ...rest) {
    if (recording && this.buffer) log.sound.push([when, this.buffer.duration / this.playbackRate.value,
      this.context.currentTime])
    return start.call(this, when, ...rest)
  }
  const key = (code, down) => document.dispatchEvent(new KeyboardEvent(down ? 'keydown' : 'keyup',
    {code, key:code === 'Space' ? ' ' : code.slice(3).toLowerCase(), bubbles:true, cancelable:true}))

  async function sweep(canvas, until) {
    // A steady turn with changes of direction, as when tracking targets.
    const box = canvas.getBoundingClientRect(), x = box.x + box.width / 2, y = box.y + box.height / 2
    const mouse = (type, t) => canvas.dispatchEvent(new MouseEvent(type, {button:0, bubbles:true, cancelable:true,
      clientX:x + 230 * Math.sin(t / 700), clientY:y + 120 * Math.sin(t / 1130)}))
    mouse('mousedown', 0)
    mouse('mouseup', 0)
    let shot = clock()
    while (clock() < until) {
      mouse('mousemove', clock())
      if (clock() - shot > 900) {
        shot = clock()
        mouse('mousedown', shot)
        mouse('mouseup', shot)
      }
      await wait(8)
    }
  }
  async function steer(until) {
    const order = ['KeyA', 'KeyW', 'KeyD', 'KeyS']
    let i = 0
    key('KeyR', true); key('KeyR', false)
    while (clock() < until) {
      if (gates === 24) { key('KeyR', true); key('KeyR', false); gates = 0 }
      const code = order[i++ % 4]
      key(code, true)
      await wait(260)
      key(code, false)
      await wait(90)
    }
  }
  window.sustain = async (game, seconds) => {
    lamp = (await import('/metrics.js')).lamp
    const canvas = document.querySelector('#screen canvas')
    canvas.focus({preventScroll:true})
    log.started = clock()
    const until = log.started + seconds * 1000
    const playing = game === 'slipstream' ? steer(until) : sweep(canvas, until)
    await wait(1500)
    recording = true
    log.sockets = 0
    let down = false
    for (let i = 0; clock() < until; i++) {
      await wait(140 + (i * 37) % 97)
      down = !down
      await new Promise(resolve => {
        const request = edge = {down, at:clock(), done:() => { clearTimeout(timer); resolve() }}
        const timer = setTimeout(() => { if (edge === request) edge = null; log.missed++; resolve() }, 3000)
        key('Space', down)
      })
    }
    recording = false
    if (down) key('Space', false)
    await playing
    return {...log, height:canvas.height, opus:log.opus || 0}
  }
}
