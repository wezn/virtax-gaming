// Test-only hooks in a fresh page running the unmodified launcher. Keep
// numbers from binary media messages only. No URLs, text or credentials.
{
  const now = () => performance.now()
  const packets = new Map()
  const stats = window.sample = {
    frames: [], audio: [], changes: 0, pictures: 0, audioPackets: 0,
    sockets: 0, queueMax: 0, height: 0, width: 0, codec: null, colors: []
  }
  const Base = WebSocket
  window.WebSocket = class extends Base {
    constructor(...args) {
      super(...args)
      stats.sockets++
      this.addEventListener('message', ({data}) => {
        if (!(data instanceof ArrayBuffer)) return
        const received = now()
        const packet = new DataView(data)
        const type = packet.getUint8(0)
        if ([5, 7, 10, 11].includes(type)) stats.changes++
        if (type === 2 || type === 9) stats.audioPackets++
        if (type !== 1 && type !== 8) return
        const id = packet.getUint32(1, true)
        stats.pictures++
        packets.set(id, {id, received, bytes: data.byteLength - (type === 8 ? 21 : 5)})
        stats.queueMax = Math.max(stats.queueMax, packets.size)
      })
    }
  }
  const configure = VideoDecoder.prototype.configure
  VideoDecoder.prototype.configure = function(config) {
    stats.codec = config.codec.startsWith('av01') ? 'av1' : 'h264'
    return configure.call(this, config)
  }
  const decode = VideoDecoder.prototype.decode
  VideoDecoder.prototype.decode = function(chunk) {
    const row = packets.get(chunk.timestamp)
    if (row) {
      row.submit = now()
      row.queued = this.decodeQueueSize
    }
    return decode.call(this, chunk)
  }
  // One pixel back from the canvas waits for its GPU work. Say that this is not
  // a reason to move the canvas to the CPU, which Chromium does after several reads.
  const context = HTMLCanvasElement.prototype.getContext
  HTMLCanvasElement.prototype.getContext = function(type, options) {
    if (window.finishDraws && type === '2d') options = {...options, willReadFrequently: false}
    return context.call(this, type, options)
  }
  const draw = CanvasRenderingContext2D.prototype.drawImage
  CanvasRenderingContext2D.prototype.drawImage = function(frame, ...args) {
    const start = now()
    const result = draw.call(this, frame, ...args)
    const end = now()
    if (!(frame instanceof VideoFrame) || this.canvas !== document.querySelector('#screen canvas')) return result
    const row = packets.get(frame.timestamp)
    if (!row) throw Error('Unmatched decoded picture')
    packets.delete(frame.timestamp)
    stats.height = frame.displayHeight
    stats.width = frame.displayWidth
    const finished = window.finishDraws ? (this.getImageData(0, 0, 1, 1), {done: now()}) : {}
    stats.frames.push({...row, decoded: start, draw: end, ...finished})
    window.hitProbe?.picture(this, end)
    if (window.checkColors && window.checkColors.includes(frame.timestamp)) {
      // Untimed pass on a test pattern or disposable built-in game.
      const pixels = this.getImageData(0, 0, stats.width, stats.height).data
      for (let y = 4; y < stats.height; y += 8) {
        for (let x = 4; x < stats.width; x += 8) {
          const i = 4 * (y * stats.width + x)
          stats.colors.push(pixels[i], pixels[i+1], pixels[i+2])
        }
      }
    }
    return result
  }
  const play = AudioBufferSourceNode.prototype.start
  AudioBufferSourceNode.prototype.start = function(at, ...rest) {
    const t = now()
    const ahead = 1000 * (at - this.context.currentTime)
    const result = play.call(this, at, ...rest)
    window.hitProbe?.audio(this, t + ahead)
    stats.audio.push({index: stats.audioPackets, start: t + ahead, queued: ahead})
    return result
  }
}
