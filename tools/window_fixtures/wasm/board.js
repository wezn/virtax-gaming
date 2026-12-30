// Use a real streamed .wasm asset. A missing file or wrong MIME type must fail.
const { instance } = await WebAssembly.instantiateStreaming(fetch('./board.wasm'))
const board = instance.exports
const ctx = document.querySelector('canvas').getContext('2d')
function draw() {
  ctx.fillStyle = '#102030'
  ctx.fillRect(0, 0, 1280, 720)
  ctx.fillStyle = '#f0c040'
  ctx.fillRect(board.left(), board.top(), 48, 48)
}
document.addEventListener('keydown', (event) => {
  const key = ['ArrowLeft', 'ArrowUp', 'ArrowRight', 'ArrowDown'].indexOf(event.key)
  if (key < 0 || event.repeat) return
  event.preventDefault()
  board.move(key)
  draw()
})
draw()
