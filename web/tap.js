// The adapter fits a game window inside the 1280 × 720 monitor. The browser
// then fits that monitor inside the player, which can be any shape in fullscreen.
const width = 1280
const height = 720
let screen, target, size, point, anchor, contact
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
  aim()
}

function aim() {
  const cursor = target.firstElementChild
  cursor.style.left = ((point[0] + 0.5) * 100) / size[0] + '%'
  cursor.style.top = ((point[1] + 0.5) * 100) / size[1] + '%'
  const drag = target.hasAttribute('data-drag')
  let label = 'Tap game at ' + point.join(', ') + '. Use arrows to aim, Enter to tap.'
  if (drag) label += ' Space starts a drag.'
  target.toggleAttribute('data-aiming', !!anchor)
  if (anchor) {
    label =
      'Drag from ' + anchor.join(', ') + ' to ' + point.join(', ') + '. Enter to drop, Escape to cancel.'
    const line = target.lastElementChild
    const dx = ((point[0] - anchor[0]) * target.clientWidth) / size[0]
    const dy = ((point[1] - anchor[1]) * target.clientHeight) / size[1]
    line.style.left = ((anchor[0] + 0.5) * 100) / size[0] + '%'
    line.style.top = ((anchor[1] + 0.5) * 100) / size[1] + '%'
    line.style.width = Math.hypot(dx, dy) + 'px'
    line.style.transform = 'rotate(' + Math.atan2(dy, dx) + 'rad)'
  }
  target.setAttribute('aria-label', label)
}

export function bindTap(main, send) {
  observer.disconnect()
  const next = main.querySelector('[data-tap]')
  if (!next || next.dataset.tap !== target?.dataset.tap) point = null
  // A seat change, takeover or restart cancels any gesture in progress.
  anchor = contact = null
  target = next
  if (!target) return
  screen = target.parentElement
  size = target.dataset.tap.split(',').map(Number)
  point ??= size.map((n) => Math.floor(n / 2))
  place()
  observer.observe(screen)
  if (target.hasAttribute('data-drag')) bindDrag(target, send)
}

function ready() {
  return target?.isConnected && !target.disabled && screen.querySelector('canvas[data-painted]')
}

function coordinates(event) {
  const box = target.getBoundingClientRect()
  const x = Math.floor(((event.clientX - box.left) * size[0]) / box.width)
  const y = Math.floor(((event.clientY - box.top) * size[1]) / box.height)
  if (!(x >= 0 && x < size[0] && y >= 0 && y < size[1])) return
  return [x, y]
}

function release() {
  const start = anchor
  anchor = contact = null
  aim()
  if (!start) return [...point]
  if (start[0] !== point[0] || start[1] !== point[1]) return [...start, ...point]
}

function bindDrag(button, send) {
  button.onpointerdown = (event) => {
    if (button !== target || !ready() || event.button !== 0) return
    if (!event.isPrimary) {
      release()
      return
    }
    const start = coordinates(event)
    if (!start) return
    button.setPointerCapture(event.pointerId)
    contact = { id: event.pointerId, x: event.clientX, y: event.clientY }
    anchor = start
    point = [...start]
    aim()
  }
  button.onpointermove = (event) => {
    if (button !== target || event.pointerId !== contact?.id) return
    point = coordinates(event) || anchor
    aim()
  }
  button.onlostpointercapture = button.onpointercancel = (event) => {
    if (button === target && event.pointerId === contact?.id) release()
  }
  button.onpointerup = (event) => {
    if (button !== target || event.pointerId !== contact?.id) return
    const end = coordinates(event)
    if (!end || !ready()) {
      release()
      return
    }
    // A few CSS pixels of finger movement still count as a tap.
    const tap = Math.hypot(event.clientX - contact.x, event.clientY - contact.y) < 5
    point = tap ? anchor : end
    const move = release()
    if (tap || move) send(button, move || [...point])
  }
  button.onblur = () => {
    if (button === target && anchor) release()
  }
}

export function tapPosition(event) {
  if (!ready() || contact) return
  if (!event.detail) return release()
  // Pointer-up already committed the move. Ignore the following native click.
  if (target.hasAttribute('data-drag')) return
  const pos = coordinates(event)
  if (!pos) return
  point = pos
  return release()
}

export function aimKey(event) {
  if (anchor && event.key === 'Escape') {
    event.preventDefault()
    release()
    return true
  }
  if (event.target !== target || target.disabled || contact) return false
  if (event.code === 'Space' && target.hasAttribute('data-drag')) {
    event.preventDefault()
    if (!event.repeat && ready()) {
      anchor = anchor ? null : [...point]
      aim()
    }
    return true
  }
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
