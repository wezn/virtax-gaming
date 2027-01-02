// Only synthetic test pixels. Read the decoded luma and the sRGB canvas
// independently. Neither is a measurement of the physical display.
async ({config, packet}) => {
  const report = {highRange: matchMedia('(dynamic-range: high)').matches,
    p3:matchMedia('(color-gamut: p3)').matches, rec2020:matchMedia('(color-gamut: rec2020)').matches}
  if (!window.VideoDecoder || !(await VideoDecoder.isConfigSupported(config)).supported)
    return {...report, supported:false}
  let frame, error
  const decoder = new VideoDecoder({output:f => { frame = f }, error:e => { error = e }})
  try {
    decoder.configure(config)
    const data = Uint8Array.from(atob(packet), ch => ch.charCodeAt(0))
    decoder.decode(new EncodedVideoChunk({type:'key', timestamp:0, data}))
    await decoder.flush()
    if (!frame) throw error || new Error('No decoded picture')
    report.supported = true
    report.format = frame.format
    report.color = frame.colorSpace.toJSON()
    report.display = [frame.displayWidth, frame.displayHeight]
    const width = frame.displayWidth, height = frame.displayHeight
    const xs = Array.from({length:10}, (_, i) => (i + 0.5) * width / 10)
    const ys = [height / 4, 3 * height / 4, 9 * height / 10]
    if (frame.format === 'I420P10') {
      report.luma = []
      for (const y of ys) {
        const rect = {x:0, y, width, height:2}
        const bytes = new Uint8Array(frame.allocationSize({rect}))
        const planes = await frame.copyTo(bytes, {rect})
        const at = (plane, x) => new DataView(bytes.buffer, planes[plane].offset).getUint16(x * 2, true)
        if (y === ys[2]) report.yuv = xs.map(x => [at(0,x), at(1,x/2), at(2,x/2)])
        else report.luma.push(xs.map(x => at(0,x)))
      }
    }
    const canvas = document.querySelector('canvas')
    canvas.width = width
    canvas.height = height
    const ctx = canvas.getContext('2d', {alpha:false, desynchronized:true})
    ctx.drawImage(frame, 0, 0)
    const attributes = ctx.getContextAttributes()
    report.canvasSpace = attributes.colorSpace
    report.canvasType = attributes.colorType
    const srgb = ys.map(y => {
      const row = ctx.getImageData(0, y, width, 1, {colorSpace:'srgb'}).data
      return xs.map(x => Array.from(row.slice(4*x, 4*x+3)))
    })
    report.srgb = srgb.slice(0, 2).map(row => row.map(([,g]) => g))
    report.rgb = srgb[2]
    // An experimental canvas can expose float pixels on some builds.
    // Check the actual context and readback, including silent fallbacks.
    function wideCanvas(space) {
      try {
        const second = document.createElement('canvas')
        second.width = width
        second.height = height
        const wide = second.getContext('2d', {colorSpace:space, colorType:'float16', alpha:false})
        const mode = wide?.getContextAttributes()
        if (mode?.colorSpace === space && mode.colorType === 'float16') {
          wide.drawImage(frame, 0, 0)
          const rows = ys.map(y => wide.getImageData(0, y, width, 1,
            {colorSpace:space, pixelFormat:'rgba-float16'}))
          if (rows.every(row => row.colorSpace === space && row.pixelFormat === 'rgba-float16')) {
            return {supported:true,
              green:rows.map(row => xs.map(x => Number(row.data[x*4 + 1].toFixed(6))))}
          }
        }
        return {supported:false}
      } catch (err) { return {supported:false, error:err.name} }
    }
    report.pqCanvas = wideCanvas('rec2100-pq')
    report.p3Canvas = wideCanvas('display-p3')
    return report
  } finally {
    frame?.close()
    if (decoder.state !== 'closed') decoder.close()
  }
}
