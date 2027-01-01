// Extra pass after steady-state timing. Read the first score cell and
// locate the hit sample on the Web Audio schedule. Never retain pixels or PCM.
window.measureHits = async count => {
  const wait = ms => new Promise(done => setTimeout(done, ms))
  const canvas = document.querySelector('#screen canvas')
  const clicks = []
  let hit, reset
  window.hitProbe = {
    picture(ctx, drawn) {
      if (reset && (!hit || hit.draw != null)) return
      const scored = ctx.getImageData(690, 75, 1, 1).data[1] > 160
      if (!scored) reset = true
      else if (hit && hit.draw == null) hit.draw = drawn
    },
    audio(source, scheduled) {
      if (!hit || hit.sound != null) return
      const buffer = source.buffer
      if (buffer.sampleRate !== 48000 || buffer.length !== 480) throw Error('Expected 10 ms of PCM')
      const first = buffer.getChannelData(0).findIndex(value => Math.abs(value) > 64 / 32768)
      if (first !== -1) hit.sound = scheduled + first / (48 * source.playbackRate.value)
    }
  }
  async function expect(condition) {
    const deadline = performance.now() + 2000
    while (!condition()) {
      if (performance.now() > deadline) throw Error('Missing Range score transition')
      await wait(5)
    }
  }
  try {
    for (let i = 0; i < count; i++) {
      reset = false
      for (const type of ['keydown', 'keyup']) {
        document.dispatchEvent(new KeyboardEvent(type, {code: 'KeyR', key: 'r', bubbles: true, cancelable: true}))
      }
      await expect(() => reset)
      await wait(145 + (17 * i) % 43)
      const rect = canvas.getBoundingClientRect()
      const mouse = {button: 0, bubbles: true, cancelable: true, clientX: rect.left + rect.width / 2,
        clientY: rect.top + rect.height / 2}
      hit = {at: performance.now(), draw: null, sound: null}
      canvas.dispatchEvent(new MouseEvent('mousedown', mouse))
      await wait(35)
      document.dispatchEvent(new MouseEvent('mouseup', mouse))
      await expect(() => hit.draw != null)
      await wait(250)
      clicks.push(hit)
      hit = null
    }
    return clicks
  } finally {
    delete window.hitProbe
  }
}
