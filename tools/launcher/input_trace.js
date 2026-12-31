// Offline fixture. Only this page's synthetic events enter the packet log.
async () => {
  const canvas = document.querySelector('canvas')
  const pad = {connected:true, index:0, mapping:'standard', axes:[0,0,0,0],
    buttons:Array.from({length:17}, () => ({pressed:false}))}
  const spare = {...structuredClone(pad), index:1}
  Object.defineProperty(navigator, 'getGamepads', {value:() => [pad,spare]})
  let now = 0, locked = false, packets, expected, decoder
  Object.defineProperty(document, 'pointerLockElement', {get:() => locked ? canvas : null})
  canvas.setPointerCapture = () => {}
  canvas.getBoundingClientRect = () => ({left:0, top:0, width:960, height:540})
  const frames = new Map()
  performance.now = () => now
  let id = 1000000
  window.requestAnimationFrame = f => { frames.set(++id, f); return id }
  window.cancelAnimationFrame = n => frames.delete(n)
  function tick(t) {
    now = t
    const scheduled = [...frames.values()]
    frames.clear()
    scheduled.forEach(f => f(t))
  }
  window.AudioContext = undefined
  window.VideoDecoder = class {
    static async isConfigSupported() { return {supported:true} }
    constructor(callbacks) { decoder = callbacks }
    configure() {}
    close() {}
  }
  window.WebSocket = class {
    static OPEN = 1
    readyState = 1
    close() {}
    send(text) {
      const event = JSON.parse(text)
      if (['move','key','button','release'].includes(event[0])) packets.push([now,...event])
    }
  }
  // Drive pad polls on explicit ticks. Keep the toolbar Escape timeout
  // separate so it can be fired after a reconnect.
  const timers = new Map(), schedule = window.setTimeout, cancel = window.clearTimeout
  window.setTimeout = (f, ms, ...args) => {
    if (ms === 4) return window.requestAnimationFrame(f)
    if (ms !== 50) return schedule(f, ms, ...args)
    timers.set(--timer, f)
    return timer
  }
  let timer = 0
  window.clearTimeout = n => timers.delete(n) || frames.delete(n) || cancel(n)
  const player = await import('/player.js')
  async function start(app) {
    locked = false
    player.pauseForSwitch()
    const height = app === 'range' ? 1080 : 720
    const game = {app, height, virtual:true, fps:120, quality:'balanced', rates:{120:{balanced:30}}}
    await player.prepare(app, game, app)
    player.watch(game, '', '', () => {})
    const frame = new VideoFrame(new Uint8Array(1024), {format:'RGBA', codedWidth:16, codedHeight:16, timestamp:1})
    decoder.output(frame)
    tick(0)
    packets = []
    expected = []
  }
  const traces = []
  const expect = (...event) => expected.push([now,...event])
  function save(name, hz = null) {
    traces.push({name, hz, packets, expected})
    packets = []
    expected = []
  }
  function key(code, down, repeat = false) {
    document.dispatchEvent(new KeyboardEvent(down ? 'keydown' : 'keyup', {code, repeat}))
  }
  function click() {
    for (const down of [true,false]) {
      canvas.dispatchEvent(new MouseEvent(down ? 'mousedown' : 'mouseup', {bubbles:true}))
      expect('button', 0, down)
    }
  }
  function mouse(type, x, y, samples = []) {
    const e = new PointerEvent(type, {pointerType:'mouse', bubbles:true})
    // Synthetic event constructors round the movement fields to integers.
    Object.defineProperties(e, {movementX:{value:x}, movementY:{value:y},
      getCoalescedEvents:{value:() => samples}})
    canvas.dispatchEvent(e)
  }
  for (const hz of [125,500,1000]) {
    for (const path of ['locked raw','locked fallback','free raw']) {
      await start('range')
      locked = path.startsWith('locked')
      if (locked) document.dispatchEvent(new Event('pointerlockchange'))
      else click()
      packets = []
      expected = []
      let x = 0, y = 0
      function move(a, b) {
        now += 1000 / hz
        const dx = Math.round(x+a) - Math.round(x), dy = Math.round(y+b) - Math.round(y)
        x += a
        y += b
        if (dx || dy) expect('move', dx, dy)
        if (path !== 'locked fallback') mouse('pointerrawupdate', a, b)
        mouse('mousemove', a, b)
      }
      for (let i=0; i<hz; i++) move(1, 0)
      for (let i=0; i<64; i++) move(.125, -.25)
      for (let i=0; i<64; i++) move(i%2 ? -8 : 8, i%2 ? 3 : -3)
      move(120,-60)
      click()
      move(-120,60)
      save(path, hz)
    }
  }
  await start('range')
  click()
  now++
  const samples = Array.from({length:4}, () => ({movementX:80, movementY:-10}))
  mouse('pointerrawupdate', 320, -40, samples)
  mouse('mousemove', 320, -40)
  expect('move', 320, -40)
  click()
  mouse('pointerrawupdate', 500, 0)
  mouse('mousemove', 500, 0)
  save('coalesced flick')

  // The fullscreen notification can arrive after the toolbar shortcut.
  const panel = document.querySelector('#player'), leave = document.querySelector('#leave')
  document.dispatchEvent(new Event('pointerlockchange'))
  Object.defineProperty(document, 'fullscreenElement', {configurable:true, value:panel})
  panel.classList.add('reveal')
  leave.focus()
  document.dispatchEvent(new Event('fullscreenchange'))
  if (document.activeElement !== leave || !panel.classList.contains('reveal')) {
    throw Error('Lost toolbar focus on late fullscreenchange')
  }
  canvas.focus()
  document.dispatchEvent(new Event('fullscreenchange'))
  if (panel.classList.contains('reveal')) throw Error('Unexpected toolbar during fullscreen play')
  delete document.fullscreenElement

  await start('range')
  locked = true
  document.dispatchEvent(new Event('pointerlockchange'))
  const group = Array.from({length:20}, () => ({movementX:220, movementY:-10}))
  mouse('pointerrawupdate', 4400, -200, group)
  for (const sample of group) expect('move', sample.movementX, sample.movementY)
  // A writer under pressure still has to preserve the last shot and up.
  for (let i=0; i<5000; i++) {
    mouse('pointerrawupdate', -1, 0)
    expect('move', -1, 0)
  }
  click()
  save('burst at relay limit')

  await start('range')
  for (let i=0; i<32; i++) {
    key('Space', true)
    key('Space', true, true)
    expect('key','Space',true)
    now++
    key('Space', false)
    expect('key','Space',false)
    now++
  }
  key('Space', true)
  expect('key','Space',true)
  window.dispatchEvent(new Event('blur'))
  expect('key','Space',false)
  key('Space', false)
  save('keys and blur')

  function touch(type, x) {
    canvas.dispatchEvent(new PointerEvent(type, {pointerType:'touch', pointerId:5,
      clientX:x, clientY:30, bubbles:true, cancelable:true}))
    now++
  }
  function claimed(target) {
    return !target.dispatchEvent(new Event('touchstart', {bubbles:true, cancelable:true}))
  }
  if (!claimed(canvas) || !claimed(document.querySelector('#trigger'))) throw Error('Unclaimed touch')
  touch('pointerdown', 30)
  touch('pointermove', 31)
  expect('move', 10, 0)
  touch('pointermove', 35)
  expect('move', -3, 0)
  touch('pointermove', 33.5)
  expect('move', 5, 0)
  touch('pointerup', 36)
  save('touch drag')

  touch('pointerdown', 20)
  expect('move', 16, 0)
  touch('pointerup', 28)
  touch('pointerdown', 20)
  expect('button', 0, true)
  expect('button', 0, false)
  touch('pointerup', 21)
  touch('pointerdown', 30)
  touch('pointercancel', 50)
  touch('pointerup', 50)
  save('lift, tap and cancel')

  await start('range')
  pad.axes[2] = .17
  tick(16)
  pad.axes[2] = pad.axes[3] = 1
  tick(32)
  expect('move', 15, 15)
  pad.axes[2] = pad.axes[3] = -1
  tick(48)
  expect('move', -15, -15)
  pad.axes[2] = pad.axes[3] = 0
  pad.buttons[7] = {value:.49, pressed:false}
  tick(64)
  pad.buttons[7] = {value:.51, pressed:true}
  tick(80)
  expect('button', 0, true)
  pad.buttons[7].pressed = false
  tick(96)
  expect('button', 0, false)
  save('stick, dead zone and trigger')

  // Four short polls give the same 16 ms of diagonal travel.
  await start('range')
  tick(16)
  pad.axes[2] = pad.axes[3] = 1
  for (const [i, d] of [3,4,4,4].entries()) {
    tick(20 + i * 4)
    expect('move', d, d)
  }
  pad.axes[2] = pad.axes[3] = 0
  tick(36)
  save('fast diagonal polls')

  await start('range')
  click()
  for (let i=0; i<8; i++) {
    now++
    mouse('pointerrawupdate', 4, -1)
    expect('move', 4, -1)
  }
  now = 16
  mouse('mousemove', 32, -8)
  click()
  save('deferred mousemove', 1000)

  await start('slipstream')
  if (claimed(canvas) || !claimed(document.querySelector('#stick'))) throw Error('Touch leaked across games')
  tick(16)
  pad.axes = [.8,-.8,0,0]
  tick(32)
  expect('key','ArrowRight',true)
  expect('key','ArrowUp',true)
  pad.axes = [-.9,.8,0,0]
  tick(48)
  expect('key','ArrowLeft',true)
  expect('key','ArrowRight',false)
  expect('key','ArrowUp',false)
  expect('key','ArrowDown',true)
  pad.buttons[7].pressed = true
  tick(64)
  expect('key','Space',true)
  key('Space', true)
  spare.buttons[7].pressed = true
  pad.connected = false
  tick(80)
  expect('key','ArrowLeft',false)
  expect('key','ArrowDown',false)
  key('Space', false)
  expect('key','Space',false)
  // A held trigger on a replacement cannot leak through on handoff.
  tick(96)
  tick(112)
  spare.buttons[7].pressed = false
  tick(128)
  spare.buttons[7].pressed = true
  tick(144)
  expect('key','Space',true)
  spare.buttons[7].pressed = false
  tick(160)
  expect('key','Space',false)
  save('flight disconnect')

  await start('range')
  document.querySelector('#esc').click()
  await start('range')
  key('Escape', true)
  expect('key','Escape',true)
  for (const fn of timers.values()) fn()
  now = 70
  key('Escape', false)
  expect('key','Escape',false)
  save('reconnect')
  player.pauseForSwitch()
  if (claimed(canvas) || claimed(document.querySelector('#trigger')) || frames.size) {
    throw Error('Active controls after disconnect')
  }
  return traces
}
