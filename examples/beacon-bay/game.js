const canvas = document.querySelector('canvas')
const chart = seaChart(canvas)
let state = bay()
let animation = 0
chart.still(state)

function input(action) {
  if (animation || action === null) return
  const next = play(state, action)
  if (next === state) return
  if (action === 'next' || action === 'reset') {
    state = next
    chart.still(state)
    return
  }
  const undo = action === 'undo'
  const draw = chart.spin(state, undo ? state.moves.at(-1) : action)
  const start = performance.now()
  const pose = () => {
    const t = Math.min(1, (performance.now() - start) / 194)
    if (t < 1) {
      const eased = t * t * (3 - 2 * t)
      draw(((undo ? -1 : 1) * eased * Math.PI) / 2)
      animation = requestAnimationFrame(pose)
    } else {
      animation = 0
      state = next
      chart.still(state)
    }
  }
  animation = requestAnimationFrame(pose)
}

canvas.addEventListener('click', (event) => {
  const box = canvas.getBoundingClientRect()
  const x = ((event.clientX - box.left) * canvas.width) / box.width
  const y = ((event.clientY - box.top) * canvas.height) / box.height
  input(pick(x, y, state.won))
})
document.addEventListener('keydown', (event) => {
  if (event.repeat || event.ctrlKey || event.metaKey || event.altKey) return
  if (event.key.toLowerCase() === 'u') input('undo')
  if (event.key.toLowerCase() === 'r') input('reset')
})
