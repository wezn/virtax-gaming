// Test instrumentation only. One clock covers dispatch, WebCodecs and draw.
// Don't store page URLs, keyboard text, authentication or any game images.
{
  const clock = () => performance.now()
  const wait = t => new Promise(resolve => setTimeout(resolve, t))
  const hud = new Map(), packets = new Map()
  let first, clicked, edge, recording, resumed, height, sockets = 0, changes = 0
  const draws = [], decode = [], sizes = [], inputs = []
  let lamp, previous, requested, switched, longest, opening, response, released
  window.modeChanges = []
  const WebSocketBase = window.WebSocket
  window.WebSocket = class extends WebSocketBase {
    constructor(...args) {
      super(...args)
      sockets++
      this.addEventListener('message', ({data}) => {
        if (!(data instanceof ArrayBuffer)) return
        const packet = new DataView(data)
        const kind = packet.getUint8(0)
        if ([7,10].includes(kind)) changes++
        if (kind === 11 && requested != null) switched = true
        if (kind !== 1 && kind !== 8) return
        const seq = packet.getUint32(1, true)
        if (packets.size > 128) { packets.clear(); hud.clear() }
        packets.set(seq, {at:clock(), bytes:data.byteLength - (kind === 8 ? 21 : 5)})
        if (kind === 8) hud.set(seq, !!(packet.getUint8(19) & 16))
      })
    }
    send(message) {
      if (typeof message === 'string' && message.startsWith('["video",')) {
        requested = clock()
        longest = 0
        switched = false
      }
      return super.send(message)
    }
  }
  document.addEventListener('click', e => {
    if (e.target.closest('.card')) clicked = clock()
    if (e.target.closest('#resume')) resumed = clock()
  }, true)

  const draw = CanvasRenderingContext2D.prototype.drawImage
  CanvasRenderingContext2D.prototype.drawImage = function(frame, ...rest) {
    const value = draw.call(this, frame, ...rest)
    if (this.canvas !== document.querySelector('#screen canvas') || !(frame instanceof VideoFrame)) return value
    height = frame.displayHeight
    const now = clock()
    if (requested != null) longest = Math.max(longest, now - previous)
    else if (window.modeChanges.length) {
      // The first keyframe can look fast while the next few frames stall.
      const last = window.modeChanges.at(-1)
      last.max_gap_ms = Math.max(last.max_gap_ms, now - previous)
    }
    if (switched && frame.timestamp === 1) {
      // Input and the old stream can keep moving after Apply. Report
      // both the full request time and the actual gap between pictures.
      window.modeChanges.push({apply_ms:now - requested, gap_ms:now - previous, max_gap_ms:longest})
      switched = false
      requested = null
    }
    previous = now
    if (resumed) {
      window.resumeTime = now - resumed
      resumed = null
    }
    first ??= now - clicked
    const packet = packets.get(frame.timestamp)
    const boost = hud.get(frame.timestamp)
    packets.delete(frame.timestamp)
    hud.delete(frame.timestamp)
    if (recording && packet) {
      draws.push(now)
      decode.push(now - packet.at)
      sizes.push(packet.bytes)
    }
    if (opening) observeStart(opening, now, frame, boost)
    else if (edge) observe(edge, now, frame, boost)
    return value
  }

  function press(down) {
    document.dispatchEvent(new KeyboardEvent(down ? 'keydown' : 'keyup',
      {code:'Space', key:' ', bubbles:true, cancelable:true}))
  }

  // A decoded picture may arrive before the guest is responding. Start
  // the real press/release cycle on the first confirmed unlit frame.
  // Space also starts Slipstream. Don't count this pair in steady play.
  window.armStartup = async () => {
    lamp = (await import('/metrics.js')).lamp
    opening = 'unlit'
  }
  async function observeStart(stage, now, frame, boost) {
    const down = boost ?? await lamp(frame)
    if (stage !== opening || down !== (stage === 'pressed')) return
    if (stage === 'unlit') {
      opening = 'pressed'
      press(true)
    } else if (stage === 'pressed') {
      response = now - clicked
      opening = 'released'
      press(false)
    } else {
      released = now - clicked
      opening = null
    }
  }

  async function observe(request, now, frame, boost) {
    // Slipstream flags the boost on its game picture. For Vector Range
    // read the same Space indicator as the player's response test.
    const observed = boost ?? await lamp(frame)
    if (edge === request && observed === edge.down) {
      inputs.push(now - edge.at)
      edge.done()
      edge = null
    }
  }

  window.measureGame = async samples => {
    const deadline = clock() + 6000
    while (opening && clock() < deadline) await wait(25)
    if (released == null) throw Error('Game did not respond to the first press and release')
    const canvas = document.querySelector('#screen canvas')
    canvas.focus({preventScroll:true})
    recording = true
    for (let i=0; i<samples; i++) {
      // Change phase relative to the game's presentation and encoder clocks.
      await wait(23 + (i * 17) % 43)
      await new Promise((resolve, reject) => {
        const down = !(i & 1)
        const timer = setTimeout(() => reject(Error('Missing Space transition ' + i)), 6000)
        edge = {down, at:clock(), done() { clearTimeout(timer); resolve() }}
        press(down)
      })
    }
    recording = false
    return {first, response, released, sockets, changes, height, draws, decode, sizes, inputs}
  }
}
