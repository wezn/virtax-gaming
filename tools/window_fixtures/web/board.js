const colors = await (await fetch('./colors.json')).json()
const context = document.querySelector('canvas').getContext('2d')
let x = 616,
  y = 336
function draw() {
  context.fillStyle = colors.field
  context.fillRect(0, 0, 1280, 720)
  context.fillStyle = colors.square
  context.fillRect(x, y, 48, 48)
}
document.addEventListener('keydown', (event) => {
  if (event.repeat) return
  if (event.key === 'ArrowLeft') x -= 64
  if (event.key === 'ArrowRight') x += 64
  if (event.key === 'ArrowUp') y -= 64
  if (event.key === 'ArrowDown') y += 64
  event.preventDefault()
  requestAnimationFrame(draw)
})
context.canvas.addEventListener('click', (event) => {
  x = event.offsetX - 24
  y = event.offsetY - 24
  requestAnimationFrame(draw)
})
draw()
