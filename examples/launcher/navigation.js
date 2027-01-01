// Library and dialog focus only. The player owns input while a game has focus.
const $ = selector => document.querySelector(selector)
const visible = selector => Array.from(document.querySelectorAll(selector))
  .filter(node => !node.disabled && node.getClientRects().length && !node.closest('[inert]'))

export function highlight(item) {
  if (!item) return
  if (!item.classList.contains('pad-focus')) {
    item.classList.add('pad-focus')
    item.addEventListener('blur', () => item.classList.remove('pad-focus'), {once:true})
  }
  item.focus({preventScroll:true})
  item.scrollIntoView({block:'nearest', inline:'nearest'})
}

// Use rendered positions so D-pad down stays in the same column after a
// resize, zoom, wrapping a title, or switching between the two library grids.
function adjacent(items, current, x, y) {
  const bounds = current.getBoundingClientRect()
  const center = rect => rect.left + rect.width / 2
  const middle = rect => rect.top + rect.height / 2
  let nearest, best = Infinity
  for (const item of items) {
    const rect = item.getBoundingClientRect()
    const dx = center(rect) - center(bounds), dy = middle(rect) - middle(bounds)
    const row = Math.abs(rect.top - bounds.top) < 6 || Math.abs(dy) < 12
    if (x ? !row || x * dx <= 0 : row || y * dy <= 0) continue
    const score = x ? Math.abs(dx) : Math.abs(dy) + Math.abs(dx) * .8
    if (score < best) { best = score; nearest = item }
  }
  return nearest
}

export function cardKey(event) {
  const current = event.target
  if (!current.matches?.('#games .card') || event.altKey || event.ctrlKey || event.metaKey) return
  const x = (event.key === 'ArrowRight') - (event.key === 'ArrowLeft')
  const y = (event.key === 'ArrowDown') - (event.key === 'ArrowUp')
  if (!x && !y && !['Home','End'].includes(event.key)) return
  const items = visible('#games .card')
  const next = event.key === 'Home' ? items[0] : event.key === 'End' ? items.at(-1) :
    adjacent(items, current, x, y) || (y < 0 ? $('#query') : y > 0 && !$('#more').hidden ? $('#more') : null)
  if (next) {
    event.preventDefault()
    next.focus()
  }
}

function targets(dialog) {
  if (dialog) {
    // Cancel is the default on every confirmation. Positive actions
    // need a separate directional press. End remains out of reach.
    if (dialog.id === 'confirm') return visible('#confirm .close, #confirmAction.accent')
    if (dialog.id === 'switcher') return visible('#gameChoices button[data-pad=play], #switcher .close')
    if (dialog.id === 'shortcut') return visible('#shortcut .close')
    return visible('dialog[open] button, dialog[open] select, dialog[open] input[type=checkbox]')
  }
  return visible('nav button, #settings, #notice button, #welcome button, #recoverAction, #dismissRecovery, ' +
    '#resume, #otherPaused button, #flightProgress button, #play, .platform, #setupHelp, #find, #all, #games .card, #more, #empty button')
}

function first(items) {
  const home = $('nav [data-tab=home][aria-current]')
  return items.find(item => item.matches('#notice button, #recoverAction, #setupHost')) ||
    (home && items.find(item => item.id === 'resume')) ||
    items.find(item => item.matches('.card[data-pad=play], #play[data-pad=play]')) ||
    items.find(item => item.matches('.card, .platform, #empty button')) || items[0]
}

function adjust(select, delta) {
  const options = Array.from(select.options).filter(option => !option.disabled && !option.hidden)
  const index = options.findIndex(option => option.selected)
  select.value = options[(index + delta + options.length) % options.length].value
  select.dispatchEvent(new Event('change', {bubbles:true}))
}

// The review list scrolls independently. Offscreen rows can share screen
// coordinates with the footer, so follow list order inside this dialog.
function reviewStep(current, x, y) {
  const close = $('#discovery .close')
  const scan = $('#scan:enabled')
  const add = $('#discovery .accent:enabled')
  const boxes = [...document.querySelectorAll('#found label:not([hidden]) input:enabled')]
  if (current === close) return y > 0 ? boxes[0] || scan : null
  if (current === scan || current === add) {
    if (y < 0) return boxes.find(box => box.checked) || boxes.at(-1) || close
    return x > 0 ? add : x < 0 ? scan : null
  }
  if (x) return x > 0 ? add : scan
  return boxes[boxes.indexOf(current) + y] || (y < 0 ? close : add || scan)
}

export function reviewKey(event) {
  if (event.isComposing) return
  const filter = $('#discovery input[type=search]')
  if (event.target === filter && event.key === 'Enter') {
    event.preventDefault()
    return $('#found label:not([hidden]) input:enabled')?.focus()
  }
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  if (event.repeat && event.key === 'Enter') return event.preventDefault()
  if (event.target === filter && event.key !== 'ArrowDown') return
  const x = (event.key === 'ArrowRight') - (event.key === 'ArrowLeft')
  const y = (event.key === 'ArrowDown') - (event.key === 'ArrowUp')
  if (!x && !y) return
  event.preventDefault()
  const target = event.target === filter ? $('#found label:not([hidden]) input:enabled') :
    reviewStep(event.target, x, y)
  if (y < 0 && target?.matches('.close') && !filter.hidden) return filter.focus()
  target?.focus()
}

export function navigate({x, y, accept, cancel, tab, favorite, settings}, dialog) {
  if (!dialog && !$('#player').hidden) {
    if (cancel) $('#leave').click()
    return
  }
  if (!dialog && !$('#notice').hidden) {
    const retry = $('#notice button')
    if (accept && retry && document.activeElement === retry) retry.click()
    else highlight(retry)
    return
  }
  if (cancel) {
    if (dialog) return dialog.close()
    if ($('#query').value) {
      $('#query').value = ''
      $('#query').dispatchEvent(new Event('input'))
    } else $('nav [data-tab=home]').click()
    return highlight(first(targets()))
  }
  if (!dialog && tab) {
    const tabs = visible('nav button')
    const index = tabs.findIndex(button => button.hasAttribute('aria-current'))
    const next = tabs[(Math.max(0,index) + tab + tabs.length) % tabs.length]
    next.click()
    return highlight(first(targets()) || next)
  }
  const current = document.activeElement
  const items = targets(dialog)
  if (!dialog && (settings || favorite)) {
    const game = current.closest('.game')
    if (settings) (game?.querySelector('.game-settings') || $('#settings')).click()
    else if (game) game.querySelector('.favorite').click()
    else if (current.id === 'play') $('#save').click()
    return
  }
  if (!items.includes(current)) return highlight(first(items))
  if (accept) {
    if (current.dataset.pad === 'pointer') return $('#padRequired').showModal()
    if (current.tagName === 'SELECT') return adjust(current, 1)
    current.click()
    if (current.closest('nav')) highlight(first(targets()))
    return
  }
  if (x && current.tagName === 'SELECT') return adjust(current, x)
  if (dialog?.id === 'discovery' && (x || y)) return highlight(reviewStep(current, x, y))
  highlight(adjacent(items, current, x, y))
}
