// Each channel has a bit. Clockwise rotation wraps west back to north.
const N = 1,
  E = 2,
  S = 4,
  W = 8
const shores = [
  [6, 7, 13, 10, 14, 11, 14, 11, 7, 5, 13, 13],
  [12, 13, 10, 11, 14, 14, 11, 13, 10, 13, 14, 7],
  [11, 13, 6, 11, 11, 11, 11, 3, 12, 9, 14, 13],
]

function turn(mask) {
  return ((mask << 1) & 15) | (mask >> 3)
}

// Water separates the ends of each row. Light can travel in either direction,
// including around a loop, but only through two facing ports.
function illuminate(board) {
  const lit = new Set(board[4] & W ? [4] : [])
  function join(i, out, j, incoming) {
    if (board[i] & out && board[j] & incoming) lit.add(j)
  }
  for (const i of lit) {
    if (i >= 4) join(i, N, i - 4, S)
    if (i % 4 < 3) join(i, E, i + 1, W)
    if (i < 8) join(i, S, i + 4, N)
    if (i % 4) join(i, W, i - 1, E)
  }
  const lights = [3, 7, 11].map((i) => lit.has(i) && !!(board[i] & E))
  const count = lights.filter(Boolean).length
  return { lit, lights, count, won: count === lights.length }
}

function bay(level = 0, board = shores[level], moves = []) {
  return { level, board, moves, ...illuminate(board) }
}

function play(state, action) {
  const { board, moves, level, won } = state
  if (action === 'reset') return bay(level)
  if (action === 'next') return won ? bay((level + 1) % shores.length) : state
  if (action === 'undo') {
    if (!moves.length) return state
    const last = moves[moves.length - 1]
    return bay(level, board.with(last, turn(turn(turn(board[last])))), moves.slice(0, -1))
  }
  if (won || !Number.isInteger(action) || action < 0 || action >= board.length) return state
  return bay(level, board.with(action, turn(board[action])), [...moves, action])
}

function center(i) {
  return [335 + 200 * (i % 4), 220 + 180 * Math.floor(i / 4)]
}

function pick(x, y, won) {
  if (Math.abs(x - 130) <= 105 && Math.abs(y - 600) <= 45) return won ? 'next' : 'undo'
  const col = Math.round((x - 335) / 200)
  const row = Math.round((y - 220) / 180)
  if (won || col < 0 || row < 0 || col > 3 || row > 2) return null
  const i = row * 4 + col
  const [cx, cy] = center(i)
  return Math.hypot(x - cx, y - cy) <= 89 ? i : null
}
