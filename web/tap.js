// The adapter fits a game window inside the 1280 × 720 monitor. The browser
// then fits that monitor inside the player, which can be any shape in fullscreen.
const width = 1280
const height = 720
let screen, target, size, point
const observer = new ResizeObserver(place)

function place() {
  if (!target?.isConnected) return
  const [w, h] = size
  const box = screen.getBoundingClientRect()
  const scale = Math.min(box.width / width, box.height / height)
  // Match the integer truncation in sdk/window.c, including odd margins.
  const wide = width * h > height * w
  const pw = wide ? Math.floor((height * w) / h) : width
  const ph = wide ? height : Math.floor((width * h) / w)
  target.style.left = box.width / 2 - Math.ceil(pw / 2) * scale + 'px'
  target.style.top = box.height / 2 - Math.ceil(ph / 2) * scale + 'px'
  target.style.width = pw * scale + 'px'
  target.style.height = ph * scale + 'px'
}

function aim() {
  const cursor = target.firstElementChild
  cursor.style.left = ((point[0] + 0.5) * 100) / size[0] + '%'
  cursor.style.top = ((point[1] + 0.5) * 100) / size[1] + '%'
  target.setAttribute(
    'aria-label',
    'Tap game at ' + point.join(', ') + '. Use arrows to aim, Enter to tap.',
  )
}

export function bindTap(main) {
  observer.disconnect()
  const next = main.querySelector('[data-tap]')
  if (!next || next.dataset.tap !== target?.dataset.tap) point = null
  target = next
  if (!target) return
  screen = target.parentElement
  size = target.dataset.tap.split(',').map(Number)
  point ??= size.map((n) => Math.floor(n / 2))
  aim()
  place()
  observer.observe(screen)
}

export function tapPosition(event) {
  if (!target || target.disabled || !screen.querySelector('canvas[data-painted]')) return
  if (!event.detail) return [...point]
  const box = target.getBoundingClientRect()
  const x = Math.floor(((event.clientX - box.left) * size[0]) / box.width)
  const y = Math.floor(((event.clientY - box.top) * size[1]) / box.height)
  if (!(x >= 0 && x < size[0] && y >= 0 && y < size[1])) return
  point = [x, y]
  aim()
  return point
}

export function aimKey(event) {
  if (event.target !== target || target.disabled) return false
  const axis = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].indexOf(event.key)
  if (axis < 0) return false
  event.preventDefault()
  const index = axis < 2 ? 0 : 1
  const step = event.shiftKey ? 1 : Math.max(1, Math.round(size[index] / 32))
  const delta = axis % 2 ? step : -step
  point[index] = Math.min(size[index] - 1, Math.max(0, point[index] + delta))
  aim()
  return true
}
