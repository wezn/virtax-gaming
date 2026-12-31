// Only injected into the disposable benchmark page. Keep timing and frame IDs,
// never the page URL, input text, credentials, or a copy of a game image.
{
  const now = () => performance.now()
  const packets = new Map()
  const pad = {connected:true, index:0, mapping:'standard', axes:[0,0,0,0],
    buttons:Array.from({length:17}, () => ({pressed:false}))}
  Object.defineProperty(navigator, 'getGamepads', {value:() => [pad]})
  let sample, resolve, reject, timer, lamp
  let sockets = 0, changes = 0
  const draws = [], sweep = [], positions = []
  // Visit eight distinct positions per cycle. All are clear of the
  // crosshair and the white ring around the center of the target.
  let path
  let tracking = false
  window.beginSweep = steps => { path = steps; tracking = true }
  window.endSweep = () => {
    tracking = false
    return {sweep,positions}
  }
  window.setupProbe = async () => { lamp = (await import('/metrics.js')).lamp }
  window.probeStats = () => ({sockets, changes, draws})
  window.armProbe = (source, down) => {
    sample = {source, down}
    window.result = new Promise((ok, fail) => { resolve = ok; reject = fail })
    timer = setTimeout(() => reject(Error('Missing input response for ' + source)), 3000)
    if (source === 'pad' || source === 'stick') {
      sample.event = sample.received = now()
      if (source === 'pad') pad.buttons[7].pressed = down
      else pad.axes[0] = down ? .8 : 0
    } else if (source === 'key') {
      document.dispatchEvent(new KeyboardEvent(down ? 'keydown' : 'keyup',
        {key:' ', code:'Space', bubbles:true, cancelable:true}))
    }
  }
  // The mousemove fallback can arrive a refresh after the raw update.
  for (const type of ['pointerrawupdate','mousemove','pointerdown','pointerup','keydown','keyup']) {
    document.addEventListener(type, event => {
      if (tracking && type === 'pointerrawupdate') {
        if (sample) throw Error('Overlapping raw mouse steps')
        sample = {source:'sweep', event:event.timeStamp, received:now()}
      }
      if (!sample || sample.received != null) return
      if (sample.source === 'mouse' && !['pointerrawupdate','mousemove'].includes(type)) return
      if (['touch','drag'].includes(sample.source) && type !== (sample.down ? 'pointerdown' : 'pointerup')) return
      if (sample.source === 'key' && type !== (sample.down ? 'keydown' : 'keyup')) return
      sample.event = event.timeStamp
      sample.received = now()
    }, true)
  }
  const Base = WebSocket
  window.WebSocket = class extends Base {
    constructor(...args) {
      super(...args)
      sockets++
      this.addEventListener('message', ({data}) => {
        if (!(data instanceof ArrayBuffer)) return
        const packet = new DataView(data), kind = packet.getUint8(0)
        if ([5,7,10,11].includes(kind)) changes++
        if (kind !== 1 && kind !== 8) return
        const row = {packet:now(), frame:packet.getUint32(1,true)}
        if (kind === 8) {
          row.ack = packet.getUint32(5,true)
          row.gameElapsed = packet.getUint32(13,true)
          row.boost = !!(packet.getUint8(19) & 16)
          row.right = !!(packet.getUint8(19) & 2)
        }
        packets.set(row.frame, row)
        if (packets.size > 128) packets.delete(packets.keys().next().value)
      })
    }
    send(text) {
      if (sample && typeof text === 'string' && (text.startsWith('["move",') ||
          text.startsWith('["key","Space",') || text.startsWith('["key","ArrowRight",'))) {
        if (sample.sent != null) reject(Error('Duplicate input packet'))
        sample.sent = now()
        sample.queuedBytes = this.bufferedAmount
        const event = JSON.parse(text)
        if (sample.source === 'mouse' && (event[1] !== (sample.down ? 64 : -64) || event[2])) {
          reject(Error('Unexpected displacement'))
        }
        if (event.length === 4) sample.sequence = event[3]
        if (tracking) {
          const position = path[sweep.length % path.length]
          if (event[0] !== 'move' || event[1] !== position - (sweep.at(-1)?.position || 0) || event[2]) {
            throw Error('Unexpected sweep displacement')
          }
          sweep.push({...sample,position})
          sample = null
        }
      }
      return super.send(text)
    }
  }
  const decode = VideoDecoder.prototype.decode
  VideoDecoder.prototype.decode = function(chunk) {
    const row = packets.get(chunk.timestamp)
    if (row) row.decode = now()
    return decode.call(this, chunk)
  }
  const draw = CanvasRenderingContext2D.prototype.drawImage
  CanvasRenderingContext2D.prototype.drawImage = function(frame,...args) {
    const row = frame instanceof VideoFrame && packets.get(frame.timestamp)
    if (row) row.decoded = now()
    const value = draw.call(this, frame, ...args)
    if (row) {
      row.draw = now()
      draws.push(row.draw)
      packets.delete(frame.timestamp)
      if (tracking) track(row, frame)
      else if (sample?.sent != null) observe(sample, row, frame).catch(reject)
    }
    return value
  }

  async function track(row, frame) {
    if (frame.displayWidth !== 1920 || !['I420','NV12'].includes(frame.format)) {
      throw Error('Expected a native 1080p YUV picture')
    }
    const strip = new Uint8Array(450*3)
    const [plane] = await frame.copyTo(strip, {rect:{x:448,y:540,width:450,height:2}})
    const position = path.find(p => strip[plane.offset + 512-p] > 185)
    if (position) positions.push({...row,position})
  }

  async function observe(request, row, frame) {
    if (request.source === 'mouse') {
      // The center of the Range target is white. Alternating 64 game pixels
      // moves it on and off a fixed spot well away from the crosshair.
      if (frame.displayWidth !== 1920 || !['I420','NV12'].includes(frame.format)) {
        throw Error('Expected a native 1080p YUV picture')
      }
      const pixel = new Uint8Array(6)
      const [plane] = await frame.copyTo(pixel, {rect:{x:896,y:540,width:2,height:2}})
      const luma = row.luma = pixel[plane.offset]
      if (request.down ? luma < 185 : luma > 125) return
    } else if (row.ack != null) {
      const active = ['stick','drag'].includes(request.source) ? row.right : row.boost
      if (row.ack !== request.sequence || active !== request.down) return
    } else if (await lamp(frame) !== request.down) return
    if (sample !== request) return
    clearTimeout(timer)
    sample = null
    resolve({...request,...row})
  }
}
