import {saved, remember} from './preferences.js'

// DOM codes identify physical switches. The private desktop translates them
// using XKB, so text, shortcuts, dead keys and game scancodes share one map.
const $ = selector => document.querySelector(selector)
const canvas = $('canvas'), panel = $('#keyboard'), select = $('#layout')
const setting = $('#quality [name=layout]')
const letters = row => Array.from(row, key => 'Key' + key)
const rows = [
  ['Backquote', ...Array.from('1234567890', n => 'Digit' + n), 'Minus', 'Equal'],
  [...letters('QWERTYUIOP'), 'BracketLeft', 'BracketRight', 'Backslash'],
  [...letters('ASDFGHJKL'), 'Semicolon', 'Quote'],
  ['IntlBackslash', ...letters('ZXCVBNM'), 'Comma', 'Period', 'Slash']
]
const positions = new Map(rows.flatMap((row, r) => row.map((code, c) => [code, [r, c]])))
const fallback = {us:{name:'US · QWERTY', levels:[
  ['`1234567890-=', 'qwertyuiop[]\\', "asdfghjkl;'", '<zxcvbnm,./'],
  ['~!@#$%^&*()_+', 'QWERTYUIOP{}|', 'ASDFGHJKL:"', '>ZXCVBNM<>?']
]}}
let layouts = fallback, candidates = [], active = 'us', layer = 0, online = false
let send, tip, escapeTimer, altGraph = false
const held = new Set()

export function init(transmit, showTip) {
  send = transmit
  tip = showTip
}

let catalog
export function load(request) {
  configure()
  catalog = request.then(configure).catch(() => configure({}))
}

function configure(available) {
  layouts = available?.us ? available : fallback
  // A keycap can be outside the Unicode BMP. Keep one array element per switch.
  for (const layout of Object.values(layouts)) {
    layout.levels = layout.levels.map(level => level.map(row => Array.from(row)))
  }
  for (const menu of [select, setting]) {
    menu.replaceChildren(new Option('Automatic', 'auto'))
    for (const [id, layout] of Object.entries(layouts)) menu.add(new Option(layout.name, id))
    menu.disabled = layouts === fallback
  }
  restore()
  $('#layoutHint').textContent = !available ? 'Getting keyboard layouts from the host…' : setting.disabled ?
    'Using US keys. Install XKB and setxkbmap on the host for other layouts. Your saved choice is unchanged.' :
    'For the host desktop. You can also switch layouts in the player.'
}

export function restore() {
  const layout = saved('layout')
  setting.value = select.value = Object.hasOwn(layouts, layout) ? layout : 'auto'
}

export function save(explicit = false) {
  // Video edits must not overwrite a layout missing from this host.
  if (setting.disabled || (!explicit && setting.value === select.value)) return
  select.value = setting.value
  remember('layout', select.value)
}

// Match locally. Only the layout ID and normal physical key events are sent.
function identify(map) {
  const samples = [...positions].filter(([code]) => map.get(code)?.length === 1)
  if (samples.length < 8) return []
  // Browsers can report a dead key as the printed punctuation on the keycap.
  const legend = key => key === '´' ? "'" : key === '¨' ? '"' : key.toLowerCase()
  let best = .75, matches = []
  for (const [id, {levels}] of Object.entries(layouts)) {
    const score = samples.filter(([code, [r, c]]) =>
      legend(map.get(code)) === legend(levels[0][r][c])).length / samples.length
    if (score > best) { best = score; matches = [] }
    if (score === best) matches.push(id)
  }
  return matches
}

export async function detect() {
  await catalog
  candidates = []
  if (select.value !== 'auto' || !navigator.keyboard?.getLayoutMap) return
  try {
    const map = await Promise.race([
      navigator.keyboard.getLayoutMap(), new Promise(resolve => setTimeout(resolve, 350))
    ])
    if (map) candidates = identify(map)
  } catch { /* Some browsers limit keyboard map access. */ }
}

function choose(id) {
  active = id
  layer = 0
  select.options[0].text = select.value === 'auto' ? 'Auto · ' + layouts[id].name : 'Automatic'
  if (online) send('layout', id)
  if (!panel.hidden) render()
}

export function connect() {
  online = true
  choose(select.value === 'auto' ? candidates[0] || 'us' : select.value)
}

export function failed(request, id) {
  if (request !== active || !Object.hasOwn(layouts, id)) return
  active = id
  layer = 0
  select.value = id
  tip('Could not change the keyboard. Using ' + layouts[id].name + '.')
  if (!panel.hidden) render()
}

export function release() {
  clearTimeout(escapeTimer)
  escapeTimer = null
  held.clear()
  altGraph = false
}
export function disconnect() {
  online = false
  layer = 0
  release()
}

// Some layouts share their base keys (US/Polish, Swedish/Finnish). A symbol
// typed with AltGr can distinguish them, even without the keyboard map API.
function infer(event, code) {
  const pos = positions.get(code)
  if (!pos || event.key.length !== 1 || event.isComposing || event.getModifierState('CapsLock')) return
  const altGr = event.getModifierState('AltGraph') || altGraph
  if (!altGr && (event.ctrlKey || event.altKey)) return
  if ([...held].some(k => !['ShiftLeft', 'ShiftRight', 'AltRight'].includes(k))) return
  const [r, c] = pos, level = Number(event.shiftKey) + (altGr ? 2 : 0)
  const matches = id => layouts[id].levels[level]?.[r][c] === event.key
  if (matches(active)) return
  // The user can switch input languages without changing tabs. Chromium
  // doesn't always notify the page when its original layout map becomes stale.
  const match = candidates.find(matches) || Object.keys(layouts).find(matches)
  if (!match) return
  candidates = [match]
  choose(match)
  // The server releases all keys before changing layouts.
  for (const modifier of held) send('key', modifier, true)
}

export function physical(event, playing) {
  if (event.repeat) return
  const down = event.type === 'keydown'
  const code = event.key === 'AltGraph' ? 'AltRight' : event.code
  if (!code) return
  if (code === 'Escape' && escapeTimer) {
    // Transfer the toolbar's press to the physical key until its keyup.
    if (down) {
      clearTimeout(escapeTimer)
      escapeTimer = null
      held.add(code)
    }
    return
  }
  if (code === 'AltRight') altGraph = down && (event.key === 'AltGraph' || event.getModifierState('AltGraph'))
  if (down) {
    // Windows browsers can emit an artificial left Control before AltGr.
    if (code === 'AltRight' && altGraph && held.delete('ControlLeft')) {
      send('key', 'ControlLeft', false)
    }
    if (!playing && select.value === 'auto') infer(event, code)
    held.add(code)
  } else if (!held.delete(code)) return
  send('key', code, down)
}

function tap(code, level = 0) {
  if (!online) return
  canvas.focus()
  if (level & 1) send('key', 'ShiftLeft', true)
  if (level & 2) send('key', 'AltRight', true)
  send('key', code, true)
  send('key', code, false)
  if (level & 2) send('key', 'AltRight', false)
  if (level & 1) send('key', 'ShiftLeft', false)
}

function render() {
  const grid = $('#keyRows'), levels = layouts[active].levels
  grid.replaceChildren()
  function line() {
    const el = document.createElement('div')
    el.className = 'key-row'
    grid.append(el)
    return el
  }
  function key(row, label, code, onClick) {
    const button = document.createElement('button')
    button.textContent = label
    button.disabled = !label.trim()
    button.dataset.code = code
    button.onclick = onClick
    row.append(button)
    return button
  }
  for (const [r, codes] of rows.entries()) {
    const row = line()
    for (const [c, code] of codes.entries()) {
      key(row, levels[layer][r][c], code, () => tap(code, layer))
    }
  }
  const bottom = line()
  for (const [label, bit] of [['Shift', 1], ['AltGr', 2]]) {
    if (!levels[bit]) continue
    const toggle = key(bottom, label, label, () => {
      layer ^= bit
      render()
      canvas.focus()
    })
    toggle.setAttribute('aria-pressed', String(!!(layer & bit)))
  }
  // Keep the sign-in shortcuts, including layouts where @ needs AltGr.
  for (const char of ['@', '.']) {
    const index = levels.findIndex(value => value.some(row => row.includes(char)))
    if (index < 0) continue
    const r = levels[index].findIndex(row => row.includes(char))
    const code = rows[r][levels[index][r].indexOf(char)]
    key(bottom, char, code, () => tap(code, index))
  }
  key(bottom, 'Space', 'Space', () => tap('Space'))
  key(bottom, '⌫', 'Backspace', () => tap('Backspace')).setAttribute('aria-label', 'Backspace')
  key(bottom, 'Enter', 'Enter', () => tap('Enter'))
}

export function hide() {
  panel.hidden = true
  layer = 0
  $('#keys').setAttribute('aria-expanded', 'false')
}
$('#keys').onclick = () => {
  if (panel.hidden) {
    panel.hidden = false
    $('#keys').setAttribute('aria-expanded', 'true')
    render()
  } else hide()
  canvas.focus()
}
$('#hideKeys').onclick = () => { hide(); canvas.focus() }
// VM games skip keyboard layouts, so this cannot use tap(). Hold the key long
// enough for a game that only checks it once per frame.
export function escape() {
  canvas.focus()
  if (held.has('Escape') || escapeTimer) return
  send('key', 'Escape', true)
  escapeTimer = setTimeout(() => {
    escapeTimer = null
    send('key', 'Escape', false)
  }, 50)
}
$('#esc').onclick = escape
select.onchange = async () => {
  setting.value = select.value
  save(true)
  await detect()
  choose(select.value === 'auto' ? candidates[0] || 'us' : select.value)
  canvas.focus()
}
