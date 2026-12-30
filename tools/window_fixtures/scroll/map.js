// A moving star chart, a fixed telescope and a direction indicator.
// An old or incorrectly shifted frame leaves a visible second reticle.
const ctx = document.querySelector('canvas').getContext('2d')
const longPan = new URL(import.meta.url).searchParams.has('long')
const map = document.createElement('canvas')
map.width = 1920
map.height = 1280
const sky = map.getContext('2d')
let seed = 695
function random() {
  seed = (Math.imul(1664525, seed) + 1013904223) | 0
  return (seed >>> 0) / 4294967296
}
const glow = sky.createRadialGradient(920, 510, 10, 920, 510, 1080)
glow.addColorStop(0, '#185480')
glow.addColorStop(0.48, '#262454')
glow.addColorStop(1, '#07122c')
sky.fillStyle = glow
sky.fillRect(0, 0, map.width, map.height)
for (let i = 0; i < 175; i++) {
  const x = random() * map.width,
    y = random() * map.height,
    r = 12 + random() * 85
  const cloud = sky.createRadialGradient(x, y, 0, x, y, r)
  cloud.addColorStop(0, i % 2 ? '#fd5ec832' : '#00e0ef35')
  cloud.addColorStop(1, '#091b5000')
  sky.fillStyle = cloud
  sky.fillRect(x - r, y - r, 2 * r, 2 * r)
}
for (let i = 0; i < 15000; i++) {
  sky.fillStyle = ['#ffeece', '#adccfc', '#ffffff', '#fba5ab'][i % 4]
  const r = i % 64 === 0 ? 2.3 : random() * 0.9 + 0.25
  sky.beginPath()
  sky.arc(random() * map.width, random() * map.height, r, 0, Math.PI * 2)
  sky.fill()
}
sky.font = '14px monospace'
for (let x = 0; x < map.width; x += 160)
  for (let y = 0; y < map.height; y += 160) {
    sky.strokeStyle = '#d4edff22'
    sky.strokeRect(x + 0.5, y + 0.5, 160, 160)
    sky.fillStyle = '#caebff77'
    sky.fillText(String.fromCharCode(65 + x / 160) + (1 + y / 160), x + 10, y + 22)
  }
let x = 320,
  y = 280,
  moving = false
function draw(left, top, dx = 0, dy = 0) {
  ctx.drawImage(map, left, top, 1280, 720, 0, 0, 1280, 720)
  ctx.save()
  ctx.translate(640, 360)
  ctx.beginPath()
  ctx.arc(0, 0, 29, 0, Math.PI * 2)
  ctx.strokeStyle = '#78f8ff'
  ctx.lineWidth = 2
  ctx.stroke()
  for (let j = 0; j < 4; j++) {
    ctx.rotate(Math.PI / 2)
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(18, -1, 20, 2)
  }
  ctx.fillStyle = '#ffbf4e'
  ctx.beginPath()
  ctx.arc(dx * 13, dy * 13, 6, 0, Math.PI * 2)
  ctx.fill()
  ctx.restore()
}
draw(x, y)
document.addEventListener('keydown', (event) => {
  const direction = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[
    event.key
  ]
  if (!direction || event.repeat || moving) return
  event.preventDefault()
  const [dx, dy] = direction
  const endX = Math.max(0, Math.min(map.width - 1280, x + dx * (longPan ? 150 : 60)))
  const endY = Math.max(0, Math.min(map.height - 720, y + dy * (longPan ? 100 : 60)))
  moving = true
  draw(x, y, dx, dy)
  const start = performance.now() + 60
  function move(t) {
    if (t < start) return requestAnimationFrame(move)
    const k = Math.min(1, (t - start) / (longPan ? 1550 : 205))
    if (k < 1) {
      draw(Math.round(x + (endX - x) * k), Math.round(y + (endY - y) * k), dx, dy)
      requestAnimationFrame(move)
    } else {
      x = endX
      y = endY
      draw(x, y)
      moving = false
    }
  }
  requestAnimationFrame(move)
})
