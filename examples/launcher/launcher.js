import * as player from './player.js'
import * as keyboard from './keyboard.js'
import {browse} from './controls.js'
import {cardKey, highlight, reviewKey} from './navigation.js'
import {saved, remember, temporary} from './preferences.js'

const $ = selector => document.querySelector(selector)
const $$ = selector => document.querySelectorAll(selector)
// Invited players sign in with an HttpOnly session cookie. This page keeps
// only that session's CSRF value in memory and never stores a credential.
const browser = $('meta[name=virtax-session]') ? await import('./session.js') : null
const account = browser && await browser.openSession()
const token = browser ? '' : location.hash.slice(1)
const credential = account ? account.csrf : token
const headers = token ? {Authorization: 'Bearer ' + token} : account ? {'X-Virtax-CSRF': account.csrf} : {}
const images = new Map()
const previews = new Map()
const switcher = $('#switcher')
let view = new URLSearchParams(location.search).get('view') === 'vm' ? 'vm' : 'home'
let featured = 0, data, session, busy = false, toastTimer, pollPending = false
const pendingVMs = new Set()
let vmChanges = null
let launching
const stages = {
  booting:'Starting your virtual PC',
  shaders:'Preparing graphics',
  loading:'Loading your game',
  resetting:'Preparing a fresh game'
}
const batch = 48
let version = 0, limit = batch, searchTarget, searchOrigin
let catalog, favorites
let added = new Set()
function fold(value) {
  return value.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase().trim()
}
const quality = $('#quality form')
const fields = quality.elements
const labels = {economy:'Economy', balanced:'Balanced', high:'High', ultra:'Ultra'}
let editing
function preferences(active, inherit = false) {
  const setting = key => active?.virtual && !inherit ? (saved(active.app + '-' + key) || saved(key)) : saved(key)
  const heightKey = saved('height')
  const height = active?.height || (heightKey !== '720' && Object.hasOwn(data.rates, heightKey) ? Number(heightKey) : 1080)
  const base = data.rates[height]
  const host = !account && (!active || (!active.virtual && active.fastDesktop === true))
  const extra = host ? data.fastDesktop?.[height] : null
  let fps = Number(setting('fps')) || active?.fps
  if (!base[fps]) fps = base[60] ? 60 : 30
  let quality = Object.hasOwn(labels, setting('quality')) ? setting('quality') : 'balanced'
  // A saved 120 fps VM or 60 fps desktop preference must never opt in
  // to a more demanding mode when the player changes resolution.
  const [size, hz, tier] = (saved('fastDesktop') || '').split('/')
  if (Number(size) === height && extra?.[hz]?.[tier] && Object.hasOwn(labels, tier)) {
    fps = Number(hz)
    quality = tier
  }
  const rates = extra ? {...base, ...extra} : base
  const baseFps = extra ? Math.max(...Object.keys(base)) : null
  // Desktops already running when the host was upgraded still use fixed capture.
  if (active && !active.tunable) { fps = active.fps; quality = 'balanced' }
  return {height, fps, quality, rates, baseFps, virtual:!!active?.virtual, portable:!!active?.portable}
}
function nextDesktopOnly(height, fps) {
  return session && !session.virtual && !data.rates[height][fps] &&
    (session.height !== height || session.fastDesktop !== true)
}
function showRate() {
  const fps = Number(fields.fps.value), height = Number(fields.height.value)
  const rate = editing.rates[fps][fields.quality.value]
  if (!editing.live && !editing.item) $('#applyHint').textContent = settingsHint(false, null, {height, fps})
  const tip = !data.rates[height][fps] ?
    'Host desktop only. Use fast AV1 decoding and a ' + fps + ' Hz display. Playback can step down.' +
    (editing.live ? ' Switching may briefly reconnect video.' : '') :
    fps > 60 ? 'Use a high-refresh display and a compatible decoder.' :
    height === 2160 ? '4K prioritizes sharp text over motion.' :
    fields.quality.value === 'economy' ? 'Uses less bandwidth on a busy connection.' :
    'Higher bitrates preserve detail in motion.'
  $('#rateHint').textContent = 'Allow about ' + (Math.round(rate * 1.23) + 2) + ' Mbps. ' + tip
}
function showTiers(tier) {
  const rates = editing.rates[fields.fps.value]
  fields.quality.replaceChildren(...Object.entries(rates).map(([id, rate]) =>
    new Option(labels[id] + ' · ' + rate + ' Mbps', id)))
  fields.quality.value = tier
  showRate()
}
function showFps(fps, tier) {
  const height = fields.height.value
  const base = data.rates[height]
  const extra = !account && !editing.item && !editing.live ? data.fastDesktop?.[height] : null
  editing.rates = editing.live ? player.currentVideo().rates : {...base, ...extra}
  const limit = editing.live ? player.maxFps() : 120
  const available = Object.keys(editing.rates).map(Number).filter(n => n <= limit)
  fields.fps.replaceChildren(...available.map(n => new Option(n + (base[n] ? ' fps' : ' fps · AV1'), n)))
  fields.fps.value = available.includes(fps) ? fps : base[60] ? 60 : 30
  showTiers(tier)
}
function showMouseHint() {
  $('#mouseHint').textContent = {
    auto:'Point in menus and aim when the game hides the cursor. Lock mouse follows the game between the two.',
    menu:'Point directly at items in games that draw their own cursor.',
    aim:'Click the game to aim without locking. Use Menu cursor to navigate launchers.'
  }[fields.mouse.value]
}
function settingsHint(live, item, current) {
  if (item) return 'This VM has a fixed resolution. Changes apply the next time you play it in this browser.'
  if (!live) {
    if (account) return 'Each game uses a fixed resolution. Change frame rate and quality here or on its card in VM games.'
    if (nextDesktopOnly(current.height, current.fps)) {
      return 'This AV1 rate applies to the next host desktop. Resume keeps the current desktop at its supported rates.'
    }
    const host = session && !session.virtual && session.tunable ?
      'Frame rate and quality apply on Resume. Resolution changes with the next desktop.' :
      'Resolution applies to new host desktops.'
    return data.standby ? host + ' VM games use their own resolution. Adjust each game on its card in VM games.' : host
  }
  if (player.usingCPU()) return 'Using CPU video at 30 fps. Apply these settings to retry the GPU.'
  if (current.scaled) return 'Streaming at ' + current.scaled + 'p to fit your connection. Apply to retry full resolution.'
  if (session.virtual) return 'Saved for this game in this browser. Your VM stays connected while video updates.'
  return session.liveTune ? 'Frame rate and quality change while you play. Set resolution before starting the next desktop.' :
    'Video changes briefly reconnect the stream. Set resolution before starting a new desktop.'
}
function showInheritance() {
  fields.fps.disabled = fields.quality.disabled = fields.inherit.checked
}
fields.inherit.onchange = () => {
  const {fps, quality} = vmOptions(editing.item, fields.inherit.checked)
  showFps(fps, quality)
  showInheritance()
}
function openSettings(live, item = null) {
  if (!data?.rates || (live && !session?.tunable)) return
  editing = {live, item, sid:live ? session.sid : null}
  const current = live ? player.currentVideo() : item ? vmOptions(item) : preferences()
  const scope = item ? item.name + ' · VM' : live && session.virtual ? session.name + ' · VM' :
    live ? 'Host desktop · This browser' : 'Browser defaults'
  $('#settingsScope').replaceChildren(icon(item || (live && session.virtual) ? 'game' : 'settings'), element('span', '', scope))
  fields.height.disabled = live || !!item || !!account
  fields.height.value = current.height
  $('#layoutSetting').hidden = live || !!item || !!account
  $('#mouseSetting').hidden = !live || (!!session?.virtual && !session.portable)
  fields.mouse.value = player.currentMouse()
  showMouseHint()
  $('#inheritSetting').hidden = !item
  fields.inherit.checked = !!item && !saved(item.id + '-fps') && !saved(item.id + '-quality')
  showInheritance()
  $('#storageHint').hidden = !temporary()
  if (live || item) $('#applyHint').textContent = settingsHint(live, item, current)
  $('#quality .accent').textContent = live ? 'Apply to stream' : item ? 'Save for this game' : 'Save settings'
  showFps(current.fps, current.quality)
  if (!live) $('#quality').addEventListener('close', rememberFocus('dialog'), {once:true})
  $('#quality').showModal()
  $('#quality').scrollTop = 0
}
fields.height.onchange = () => {
  const fps = Number(fields.fps.value)
  showFps(data.rates[fields.height.value][fps] ? fps : null, fields.quality.value)
}
fields.fps.onchange = () => showTiers(fields.quality.value)
fields.quality.onchange = showRate
fields.mouse.onchange = showMouseHint
$('#quality').addEventListener('close', () => {
  keyboard.restore()
  if (!$('#player').hidden) $('canvas').focus({preventScroll:true})
})

function element(tag, className, text) {
  const el = document.createElement(tag)
  if (className) el.className = className
  if (text) el.textContent = text
  return el
}
function icon(id) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  const use = document.createElementNS(svg.namespaceURI, 'use')
  use.setAttribute('href', '#i-' + id)
  svg.setAttribute('aria-hidden', 'true')
  svg.append(use)
  return svg
}
async function fetchArt(file, controller) {
  const timer = setTimeout(() => controller.abort(), 12000)
  try {
    const response = await fetch('/art/' + encodeURIComponent(file), {headers, signal:controller.signal})
    return response.ok ? URL.createObjectURL(await response.blob()) : null
  } catch {
    return null
  } finally { clearTimeout(timer) }
}
function refreshArt(apps) {
  if (!images.size) return
  const used = new Set(apps.flatMap(item => [item.hero, item.icon, item.cover]))
  for (const [file, entry] of images) {
    if (!entry.failed && used.has(file)) continue
    images.delete(file)
    entry.controller.abort()
    entry.ready.then(url => { if (url) URL.revokeObjectURL(url) })
    // These two covers survive a normal grid render.
    delete $('#hero').dataset.art
    delete $('#now').dataset.session
  }
}
function art(file, backup) {
  const img = element('img')
  img.alt = ''
  img.draggable = false
  let entry, timer, placeholder
  const replace = () => {
    if (backup && img.isConnected) {
      placeholder = backup()
      img.replaceWith(placeholder)
    } else img.remove()
  }
  img.onerror = () => {
    clearTimeout(timer)
    if (entry) entry.failed = true
    replace()
  }
  if (file.startsWith('/') || file.startsWith('blob:')) img.src = file
  else {
    entry = images.get(file)
    if (!entry) {
      const controller = new AbortController()
      entry = {controller, ready:fetchArt(file, controller)}
      images.set(file, entry)
    }
    // Keep the game recognizable during slow downloads. A late image
    // can replace its own placeholder, never a different game's cover.
    if (backup) timer = setTimeout(replace, 350)
    img.onload = () => {
      clearTimeout(timer)
      placeholder?.replaceWith(img)
    }
    entry.ready.then(src => { if (src) img.src = src; else img.onerror() })
  }
  return img
}
function toast(message) {
  clearTimeout(toastTimer)
  if (!$('#player').hidden) return player.tip(message)
  $('#toast').hidden = !message
  $('#toast').textContent = message
  toastTimer = setTimeout(() => $('#toast').hidden = true, 4700)
}
// Keep recovery visible until the player has seen it or chooses a route forward.
// Background status changes must not steal focus from search or another dialog.
const recovery = $('#recovery')
function recover(title, detail, {label = 'Refresh library', run = refresh, id, focus = false} = {}) {
  if (!$('#player').hidden || !$('#notice').hidden) return
  $('#recovery strong').textContent = title
  $('#recovery p').textContent = detail
  const action = $('#recoverAction')
  action.textContent = label
  action.dataset.pad = label === 'Start VM' ? padMode(id, true) : 'refresh'
  action.onclick = () => {
    recovery.hidden = true
    run()
  }
  $('#dismissRecovery').onclick = () => {
    recovery.hidden = true
    returnFocus(id || session?.app || '')
  }
  recovery.classList.remove('offline')
  recovery.hidden = false
  if (focus && !$('dialog[open]')) action.focus()
}
function expired(id, focus) {
  const item = app(id)
  if (!item) return
  if (machine(item)?.phase === 'releasing') {
    return recover(item.name + ' reservation ended', 'The unused VM is closing. Refresh to check when you can start a new one.', {id, focus})
  }
  const detail = 'The unused VM closed. Start a fresh VM when you’re ready.'
  recover(item.name + ' reservation ended', detail, {
    label:'Start VM', id, focus, run:() => {
      const current = app(id)
      if (!current || machine(current)?.phase !== 'off') return refresh()
      // A dual entry can also open a host desktop. Retry only in the VM catalog.
      $('#vmTab').click()
      launch(current)
    }
  })
}
function online(connected) {
  $('#online').classList.toggle('live', connected)
  $('#online span').textContent = connected ? data.computer + ' online' : 'Offline'
}
async function api(path, body, signal) {
  const init = body === undefined ? {headers} : {
    method:'POST', headers:{...headers, 'Content-Type':'application/json'}, body:JSON.stringify(body)
  }
  // Bound each reply, including long polls and their response bodies.
  // Give the desktop time to start or stop. A lost reply does not mean
  // the host rejected the action. Read the state without replaying it.
  const change = body !== undefined && path !== 'discover'
  const controller = new AbortController()
  const cancel = () => controller.abort()
  signal?.throwIfAborted()
  signal?.addEventListener('abort', cancel, {once:true})
  const timer = setTimeout(cancel, change ? 30000 : 12000)
  let response, result
  try {
    response = await fetch('/api/' + path, {...init, signal:controller.signal})
    if (response.status !== 401 && response.status !== 403) result = await response.json()
  } catch (error) {
    signal?.throwIfAborted()
    if (change) {
      const failure = new Error('The host didn’t confirm the request. It may still finish. Check the library before trying again.')
      failure.unconfirmed = path
      throw failure
    }
    if (controller.signal.aborted) throw new Error('The game host took too long to respond. Check your connection and try again.')
    if (error.name === 'AbortError') throw error
    if (error instanceof SyntaxError) throw new Error('Unexpected reply from the host. Check the launcher and your private link.')
    throw new Error('Can’t reach the game host. Check your connection and that the launcher is running.')
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', cancel)
  }
  if (account && response.status === 401) browser.signedOut()
  if (response.status === 401 || response.status === 403) {
    const error = new Error(account ? 'You were signed out on this device. Sign in again to continue.' :
      'Access expired. Open your full private link, including the part after #, or sign in with the approved account.')
    error.access = true
    throw error
  }
  if (!response.ok) throw new Error(result?.error || 'Could not reach the game host.')
  return result
}
// Only the host keyboard needs this catalog. Let the library and VMs
// open independently, even when the host cannot supply any layouts.
if (!account) {
  const layouts = new AbortController()
  const layoutTimeout = setTimeout(() => layouts.abort(), 4000)
  keyboard.load(api('keyboards', undefined, layouts.signal).finally(() => clearTimeout(layoutTimeout)))
}
function confirmAction(title, detail, label, {keep = false, positive = false, check = null} = {}) {
  const dialog = $('#confirm')
  const restore = $('#player').hidden && rememberFocus('dialog')
  $('#keepNext').hidden = !keep
  $('#keepNext input').checked = !!keep
  $('#confirmTitle').textContent = title
  $('#confirm p').textContent = detail
  const action = $('#confirmAction')
  action.disabled = !!check
  action.textContent = check ? 'Checking session…' : label
  action.className = positive ? 'accent' : 'danger'
  dialog.returnValue = ''
  return new Promise(resolve => {
    const accept = () => dialog.close('yes')
    action.onclick = accept
    dialog.onclose = () => {
      if (restore) restore()
      resolve(dialog.returnValue === 'yes')
    }
    dialog.showModal()
    check?.then(current => {
      // The player can cancel or open a different dialog during the read.
      if (!dialog.open || action.onclick !== accept) return
      if (!current) {
        dialog.close()
        return toast('Couldn’t check the session. Check your connection before ending it.')
      }
      action.textContent = label
      action.disabled = false
    })
  })
}
function stopSettings(game, fromLibrary) {
  const request = {sid:game.sid, lastViewer:game.lastViewer ?? null}
  if (fromLibrary) request.ifIdle = true
  if (!$('#keepNext').hidden && !$('#keepNext input').checked) request.release = true
  return request
}
function update(next) {
  const opening = !data
  data = next
  catalog = new Map(data.apps.map(item => [item.id, item]))
  favorites = new Set(data.favorites)
  version++
  online(true)
  $('#notice').hidden = true
  $('header').inert = false
  $('#vmTab').hidden = !data.standby
  if (!data.standby && view === 'vm') view = 'home'
  setSession(next.session)
  render()
  if (opening && session?.virtual && machine({id:session.app})?.phase === 'paused') {
    returnFocus(session.app, true)
  }
}
function otherScreen() {
  if (!session || !$('#player').hidden) return false
  return session.virtual ? !!data.standby?.[session.app]?.viewer : !!data.desktopInUse
}
function padMode(id, virtual) {
  return virtual && ['range','slipstream'].includes(id) ? 'play' : 'pointer'
}
function sessionBanner(active) {
  const panel = $('#now')
  $('#now .sessionActions').inert = false
  panel.hidden = !active
  if (!active) {
    $('#sessionArt').replaceChildren()
    delete panel.dataset.session
    return
  }
  const item = app(active.app) || {id:active.app, name:active.name}
  if (panel.dataset.session !== active.sid) {
    panel.dataset.session = active.sid
    const cover = coverArt(item)
    $('#sessionArt').replaceChildren(cover ? art(cover, () => fallback(item)) : fallback(item))
  }
  const away = otherScreen()
  const paused = active.virtual && machine(item)?.phase === 'paused'
  const action = away ? (active.virtual ? 'Move here' : 'Refresh') : 'Resume'
  $('#sessionTitle').textContent = active.name
  $('#resume span').textContent = action
  $('#resume').dataset.pad = action === 'Refresh' ? 'refresh' : padMode(item.id, active.virtual)
  $('#resume').setAttribute('aria-label', action + (action === 'Refresh' ? ' session status' : ' ' + active.name))
  $('#resume svg').toggleAttribute('hidden', away && !active.virtual)
  $('#now .end').hidden = away
  $('#now .end').setAttribute('aria-label', 'End ' + active.name + ' session')
  $('#sessionState').textContent = away ? 'Playing on another screen' : paused ? 'Paused in your VM' :
    active.virtual ? 'Playing in your VM' : 'Running on the host desktop'
  $('#sessionHint').textContent = away ? (active.virtual ?
    'Move the same game here without losing your place. You’ll confirm before the other screen disconnects.' :
    'Choose Library on the other screen, then refresh here to resume the desktop.') :
    machine(item)?.progress?.canSave && active.virtual ? 'Resume keeps this VM. Save flight keeps a copy after the session ends.' :
    machine(item)?.progress && active.virtual ? 'This VM holds your place. Resume and fly before saving. Ending discards unsaved progress.' :
    active.virtual ? 'Your place is held in this VM. Ending it or restarting the host loses your progress.' :
    'Your games keep running. Save in each game before closing this desktop.'
}
// A change on another screen can hide End or reuse its button for a
// different game. Follow the original session even across search or a dialog.
function rememberFocus(source) {
  const focused = document.activeElement
  const banner = focused.closest('#now .sessionActions')
  const sid = banner ? session?.sid : focused.closest('button[data-session]')?.dataset.session
  const hero = focused.closest('#hero')?.dataset.game
  if (source === 'session' && !sid && !hero) return
  const entry = source === 'session' ? null : focusedEntry()
  const pad = focused.classList.contains('pad-focus')
  return () => {
    if (!$('#player').hidden || !$('#notice').hidden || $('dialog[open]')) return
    // Chromium can still report Cancel as focused during the close event.
    const active = document.activeElement
    if (source === 'dialog' && active !== focused && active !== document.body &&
        !active.closest('dialog:not([open])')) return
    let target = entry ? $(entry.selector) : focused
    const unchanged = !sid || sid === (banner ? session?.sid : target?.dataset.session)
    if (!unchanged || (hero && session) || !target?.isConnected || target === document.body ||
        target.disabled || target.closest('[hidden], [inert]')) {
      const current = session && (sid ? sid === session.sid : (hero || entry?.id) === session.app)
      target = current ? $('#resume') : sid && [...$$('#otherPaused button')].find(b => b.dataset.session === sid)
      if (!target && sid) toast('That session ended. Choose a game to play.')
      target ||= $('nav [aria-current]') || $('#query')
    }
    if (active === target && (source === 'session' || !pad)) return
    if (pad) highlight(target)
    else target.focus()
  }
}
function setSession(active) {
  const restore = rememberFocus('session')
  session = active
  const live = new Set(Object.values(data.standby || {}).map(vm => vm.session?.sid))
  for (const [sid, url] of previews) {
    if (live.has(sid)) continue
    URL.revokeObjectURL(url)
    previews.delete(sid)
  }
  $('#switchGame').hidden = !switchTargets().length
  sessionBanner(active)
  showPaused()
  showFlightSave()
  if (!$('#player').hidden && !busy) player.sync(active)
  if (data) updatePlay()
  restore?.()
  prepareConnection()
}
function showFlightSave() {
  const vm = data.standby?.slipstream, slot = vm?.progress
  const panel = $('#flightProgress')
  panel.hidden = !slot || !!vm.viewer || (!slot.canSave && slot.status === 'empty')
  if (panel.hidden) return
  const save = $('#saveFlight'), release = $('#releaseFlight'), loadSaved = $('#loadFlight')
  save.hidden = !slot.canSave
  release.hidden = !slot.canSaveAndRelease
  loadSaved.hidden = !slot.canLoad
  const score = slot.revision ? slot.hits + (slot.hits === 1 ? ' hit' : ' hits') + ' · ' + slot.gates + ' of 24 gates' : ''
  const detail = {
    empty:'Save this paused flight to your account.',
    saved:'Saved flight · ' + score,
    incompatible:'A flight from another build needs its original game version. Saving here keeps that copy.',
    backup:'One copy is damaged. Available save · ' + score,
    damaged:'The saved flight is damaged. Keep your current VM paused and contact the host.',
    unavailable:'Save storage unavailable. Keep your current VM paused.'
  }[slot.status]
  if ($('#flightSlot').textContent !== detail) $('#flightSlot').textContent = detail
  async function savePaused(freeVM) {
    if (busy) return
    const overwrite = slot.revision ? 'Your paused flight will replace the save with ' + score + '. ' : ''
    if (freeVM) {
      const detail = overwrite + 'Once your save is verified, this VM will close and free its slot. ' +
        (vm.keep ? 'Keep ready will turn off. ' : '') + 'Load your flight later when a VM is available.'
      if (!await confirmAction('Save and release Slipstream?', detail, 'Save and release', {positive:true})) return
    } else if (overwrite && !await confirmAction('Update your saved flight?',
      overwrite.trim(), 'Save flight', {positive:true})) return
    if (busy) return
    busy = true
    version++
    // Disabling the focused button moves keyboard and pad focus to the body.
    const restore = !freeVM && document.activeElement === save && rememberFocus('dialog')
    save.disabled = release.disabled = true
    try {
      const request = {sid:vm.session.sid, park:slot.park, revision:slot.revision}
      if (freeVM) request.release = true
      update(await api('save', request))
      toast(freeVM ? 'Flight saved. Releasing the VM…' : 'Flight saved. You can load it after this session ends.')
    } catch (error) {
      await load()
      recover(freeVM ? 'Check your flight and VM' : 'Couldn’t confirm the save',
        error.message, {focus:true, id:'slipstream'})
    } finally {
      busy = false
      save.disabled = release.disabled = false
      if (freeVM) returnFocus('slipstream')
      else if (restore && data.standby?.slipstream?.session?.sid === vm.session.sid) restore()
    }
  }
  save.onclick = () => savePaused(false)
  release.onclick = () => savePaused(true)
  loadSaved.onclick = () => launch(app('slipstream'), null, false, slot.revision)
}
function showPaused() {
  const others = Object.values(data?.standby || {}).filter(vm =>
    vm.phase === 'paused' && vm.session && vm.session.sid !== session?.sid)
  const row = $('#otherPaused')
  const ids = others.map(vm => vm.session.sid).join()
  if (row.dataset.sessions === ids) return
  row.dataset.sessions = ids
  row.hidden = !others.length
  row.replaceChildren(element('span', '', 'Also paused'))
  for (const {session:game} of others) {
    const resume = element('button', 'subtle')
    resume.dataset.session = game.sid
    resume.dataset.pad = padMode(game.app, true)
    resume.append(icon('play'), element('span', '', game.name))
    resume.setAttribute('aria-label', 'Resume ' + game.name)
    resume.onclick = () => launch(app(game.app) || {id:game.app, name:game.name}, game)
    row.append(resume)
  }
}
function prepareConnection() {
  const available = session ? session.virtual && machine({id:session.app})?.phase === 'paused' :
    Object.values(data?.standby || {}).some(reservation)
  player.preconnect(credential, $('#notice').hidden && data?.fastPlay && (switcher.open || (available && ($('#player').hidden || launching?.waitingForVM))))
}
function rememberFrame() {
  if (!session?.virtual) return
  const {app:id, sid} = session
  player.preview(sid, blob => {
    if (!blob || data.standby?.[id]?.session?.sid !== sid) return
    if (previews.has(sid)) URL.revokeObjectURL(previews.get(sid))
    previews.set(sid, URL.createObjectURL(blob))
    if ($('#player').hidden && view === 'vm') updatePlay()
  })
}
function switchTargets() {
  if (!session?.virtual || !data?.fastPlay) return []
  return data.apps.filter(item => {
    const vm = machine(item)
    return item.id !== session.app && !vm?.viewer && (vm?.phase === 'ready' || (vm?.phase === 'paused' && vm.session))
  })
}
$('#switchGame').onclick = () => {
  const targets = switchTargets()
  if (busy || !targets.length) return
  $('#pauseHint').textContent = session.name + ' will pause in its VM. Switch back to pick up where you left off.'
  $('#gameChoices').replaceChildren(...targets.map(item => {
    const vm = machine(item)
    const choice = element('button')
    const cover = previews.get(vm.session?.sid) || coverArt(item)
    const label = vm.session ? 'Resume' : 'Ready to play'
    const text = element('span', 'choice')
    text.append(element('strong', '', item.name), element('small', '', label + ' · ' + vm.height + 'p'))
    choice.dataset.id = item.id
    choice.dataset.pad = padMode(item.id, true)
    choice.append(cover ? art(cover, () => fallback(item)) : fallback(item), text, icon('play'))
    choice.onclick = () => {
      switcher.close()
      const current = machine(item)
      if (vm.ticket !== current?.ticket || vm.session?.sid !== current?.session?.sid ||
          !switchTargets().includes(item)) return toast('That VM is no longer available.')
      launch(item, vm.session, true)
    }
    return choice
  }))
  switcher.showModal()
  prepareConnection()
}
switcher.onclose = () => {
  $('#gameChoices').replaceChildren()
  if (busy || $('#player').hidden) return
  prepareConnection()
  $('canvas').focus({preventScroll:true})
}
function app(id) { return catalog.get(id) }
function same(item) { return item.id === session?.app }
function resumable(item) {
  if (machine(item)?.session) return machine(item).session
  return same(item) && (view !== 'vm' || session.virtual) ? session : null
}
function resume() {
  if (otherScreen() && !session.virtual) return refresh()
  if (session) launch(app(session.app) || {id:session.app, name:session.name}, session)
}
function machine(item) {
  return data?.standby && Object.hasOwn(data.standby, item.id) ? data.standby[item.id] : null
}
function usesVM(item) {
  const vm = machine(item)
  return !!(item.vmOnly || vm?.session || (vm && (view === 'vm' || reservation(vm))))
}
const fixes = {
  browser:'Open the private link over HTTPS or localhost in a browser with WebCodecs and AV1 or H.264 decoding.',
  install:'The program is missing or cannot run. Install it on the host, or correct its executable path and permissions.',
  files:'Check the Windows executable and included files on the host. Use regular files with no links.',
  restart:'The launcher hasn’t loaded this VM yet. Restart the launcher when idle to apply the catalog change.',
  'systemd-run':'Install systemd on the host and start the launcher in a systemd user session.',
  ffmpeg:'Install FFmpeg with NVIDIA AV1 and H.264 encoding on the host.',
  display:'Install Xvfb, xauth, x11-utils, x11-xserver-utils, util-linux and dbus-run-session on the host.',
  pulse:'Install PulseAudio and its command-line tools on the host.',
  window:'Install Openbox on the host to manage the private game desktop.',
  devices:'Enable KVM, TUN and vhost-net on the GPU host.',
  worker:'Set VIRTAX_SRC to the matching Virtax GPU checkout on the host.',
  mesa:'Run ./ptm setup on the host to prepare the offline Mesa packages.',
  flight:'Build Slipstream with make -C examples/slipstream gamecast on the host.',
  windows:'Build the Windows runtime on the host with tools/windows/venus-build.sh.',
  failed:'The VM could not start. Check the host setup, dismiss the error and select the game to try again.'
}
function problem(item, virtual = usesVM(item)) {
  if (!window.VideoDecoder) return 'browser'
  if (virtual) {
    const vm = machine(item)
    if (!vm) return 'restart'
    if (vm.session || reservation(vm)) return null
    if (item.needsFiles) return 'files'
    const reason = data.setup?.[item.portable ? 'portable' : item.id]
    return reason || (vm.phase === 'failed' ? 'failed' : null)
  }
  if (same(item) && !session.virtual) return null
  return item.needsInstall ? 'install' : data.setup?.desktop
}
function showSample(key) {
  for (const button of $$('#setupExamples button')) {
    button.setAttribute('aria-pressed', String(button.dataset.example === key))
  }
  for (const code of $$('#setupSample pre')) code.hidden = code.id !== key + 'Example'
  $('#copyStatus').textContent = 'New library example'
  const discover = key === 'steam' || key === 'prism'
  $('#sampleHint').textContent = discover ?
    'Use the full paths to your trusted launcher and the folder you want to review.' :
    key === 'vm' ? 'Add the VM options below.' :
    'Use the full path to a trusted program. This example needs GNOME Sudoku.'
  $('#afterSetup').textContent = discover ?
    'Keep the folder under discovery. After refreshing, choose Find games to review shortcuts before adding them.' :
    key === 'vm' ? 'Restart the launcher when idle, then open VM games. Ending a temporary VM discards its progress.' : ''
}
for (const button of $$('#setupExamples button')) button.onclick = () => showSample(button.dataset.example)
$('#copyExample').onclick = async () => {
  // Copy only the displayed, static example. Never read the clipboard or
  // the user's configuration, and never run or save the sample.
  const code = $('#setupSample pre:not([hidden])')
  const current = () => $('#setup').open && !code.hidden
  try {
    await navigator.clipboard.writeText(code.textContent)
    if (current()) $('#copyStatus').textContent = 'Example copied'
  } catch {
    if (!current()) return
    window.getSelection()?.selectAllChildren(code)
    $('#copyStatus').textContent = 'Use Copy on the selected text'
  }
}
function setup(virtual, item, reason) {
  const dialog = $('#setup')
  if (account) {
    $('#setupTitle').textContent = item?.name || 'Game unavailable'
    $('#setupDetail').textContent = reason === 'browser' ? fixes.browser :
      reason === 'failed' ? 'This game could not start. Dismiss the error and try again. If it happens again, ask your host for help.' :
      'Your host needs to finish setting up this game. Ask them to check it, then refresh your library.'
  } else {
    $('#setupTitle').textContent = item ? 'Set up ' + item.name : virtual ? 'Set up VM games' : 'Set up host games'
    $('#setupDetail').textContent = fixes[reason] || (virtual ?
      'A separate virtual machine runs each game. You can pause one game while playing another.' :
      'Host games share one private desktop. Save your progress in the game before you end it.')
  }
  $('#hostSteps').hidden = !!account || virtual || !!reason
  $('#vmSteps').hidden = !!account || !virtual || reason === 'browser' || reason === 'restart'
  $('#setupSample').hidden = !!account || !!reason
  if (!account && !reason) showSample(virtual ? 'vm' : 'local')
  $('#setupOther').hidden = !!account || !!reason
  $('#setupOther').textContent = virtual ? 'Set up host games' : 'Set up VM games'
  $('#setupOther').onclick = () => setup(!virtual)
  const dismiss = reason === 'failed'
  $('#setupCheck').disabled = false
  $('#setupCheck').textContent = dismiss ? 'Dismiss VM error' : 'Refresh library'
  $('#setupCheck').onclick = async () => {
    dialog.close()
    if (dismiss && machine(item)?.phase === 'failed') {
      await toggleVM($('#setupCheck'), item)
      return returnFocus(item.id)
    }
    const source = $('#setupExamples [aria-pressed=true]')?.dataset.example
    if (!account && !reason && !virtual && source && source !== 'local') {
      const opener = document.activeElement
      await load()
      if (!$('#notice').hidden || !$('#player').hidden || $('dialog[open]') ||
          (document.activeElement !== opener && document.activeElement !== document.body)) return
      const configured = data.discoverySources?.includes(source) ?? (data.discovery && app(source))
      if (!configured) {
        setup(false)
        showSample(source)
        const field = source === 'steam' ? 'steamapps' : 'instances'
        $('#setupDetail').textContent = app(source) ?
          'Set discovery.' + field + ' to the full path of your approved folder, then refresh again.' :
          'Add a launcher with the ID “' + source + '” to apps on the host, then refresh again.'
        $('#setupExamples [aria-pressed=true]').focus()
        return
      }
      selectTab($('nav [data-tab=library]'))
      $('#find').focus()
      return
    }
    refresh(item?.id)
  }
  if (!dialog.open) dialog.showModal()
  else {
    dialog.scrollTop = 0
    $('#setup .close').focus()
  }
}
async function refresh(id) {
  await load()
  if (!$('#notice').hidden) return $('#notice button')?.focus()
  if (id && app(id)) {
    const current = app(id)
    if (problem(current)) return setup(usesVM(current), current, problem(current))
    toast('Setup checked. Select ' + current.name + ' to play.')
  } else toast(data.apps.length ? 'Library updated' : account ?
    'No games are shared with you right now.' : 'No games configured yet. Check library.json on the host.')
  if (document.activeElement === document.body) returnFocus(id || data.apps[0]?.id)
}
$('#setupHost').onclick = $('#setupHelp').onclick = () => setup(false)
$('#setupVM').onclick = () => setup(true)
$('#refresh').onclick = () => refresh()

function reservation(vm) {
  return vm && (vm.phase === 'ready' || stages[vm.phase]) ? vm.ticket : ''
}
function vmOptions(item, inherit = false) {
  return preferences({app:item.id, height:machine(item).height, virtual:true, portable:item.portable, tunable:true}, inherit)
}
function prepareVM(item, settings, codec, keep) {
  return api('standby', {id:item.id, enabled:true, keep, codec, fps:settings.fps, quality:settings.quality})
}
async function waitForVM(item, vm, signal) {
  const ticket = vm.ticket
  signal.throwIfAborted()
  const image = coverArt(item)
  player.showBoot(image ? art(image) : null)
  let phase
  while (vm?.ticket === ticket && stages[vm.phase]) {
    if (phase !== vm.phase) {
      phase = vm.phase
      player.preparingVM(stages[phase] + '…', phase)
      if (document.activeElement === document.body || document.activeElement === $('#leave')) $('#loadInLibrary').focus()
    }
    const watch = new URLSearchParams({watch:item.id, phase})
    vm = (await api('status?' + watch, undefined, signal)).standby?.[item.id]
  }
  signal.throwIfAborted()
  if (vm?.ticket !== ticket || vm.phase !== 'ready') {
    throw new Error('The VM is unavailable. Check ' + item.name + ' in VM games.')
  }
  player.preparingVM('Connecting to your game…', 'connecting')
}
async function launch(item, selected = null, switching = false, loadFlight = null) {
  // Play can follow Keep ready before the server returns its ticket.
  // Wait for the reservation, never issue a competing one-off request.
  if (vmChanges && (view === 'vm' || item.vmOnly || pendingVMs.has(item.id))) {
    const reserved = pendingVMs.has(item.id)
    while (vmChanges) await vmChanges
    if (reserved && !reservation(machine(item)) && !resumable(item)) return
  }
  if (busy) {
    if (launching) toast('Waiting for ' + launching.item.name + '. Check again when it finishes opening.')
    return
  }
  let vm = machine(item)
  const resumeGame = selected || resumable(item)
  if (loadFlight !== null && (resumeGame || !vm?.progress?.canLoad || vm.progress.revision !== loadFlight)) {
    return recover('The saved flight changed', 'Refresh the library before loading it.', {focus:true, id:item.id})
  }
  const virtual = resumeGame ? resumeGame.virtual : usesVM(item)
  const issue = resumeGame && window.VideoDecoder ? null : problem(item, virtual)
  if (issue) return setup(virtual, item, issue)
  const moveFrom = resumeGame?.virtual && !switching && vm?.viewer
  if (otherScreen() && !moveFrom) {
    if (resumeGame && !resumeGame.virtual) return refresh()
    return recover(session.name + ' is open on another screen',
      'Choose Library on that screen before starting a different game.', {focus:true, id:item.id})
  }
  if (moveFrom) {
    const detail = 'Your game and progress stay in the same VM. The other screen will return to the library.'
    if (!await confirmAction('Move ' + item.name + ' here?', detail, 'Move here', {positive:true})) return
    if (machine(item)?.viewer !== moveFrom || machine(item)?.session?.sid !== resumeGame.sid) {
      return recover('The other screen changed', 'Check which game is open before moving it here.', {focus:true, id:item.id})
    }
  }
  if (!resumeGame && virtual && (!vm || (!reservation(vm) && vm.phase !== 'off'))) {
    return toast(vm?.phase === 'failed' ? 'Dismiss the VM error before trying again.' : 'The VM is closing. Try again in a moment.')
  }
  let replace = null
  // A paused VM holds its own score and can coexist with another title.
  // Only a real host desktop needs to close before the switch.
  if (session && !session.virtual && session.sid !== resumeGame?.sid) {
    replace = session
    const detail = 'This closes ' + session.name + ' and every app on its host desktop. Unsaved progress will be lost. Save in each game first.'
    const destination = item.name + (virtual ? ' in a VM' : '')
    if (!await confirmAction('Switch to ' + destination + '?', detail, 'End and switch')) return
    if (replace.sid !== session?.sid || replace.lastViewer !== session.lastViewer || otherScreen()) {
      return recover('The session changed', 'Check what’s running before switching games.', {focus:true, id:item.id})
    }
  }
  busy = true
  version++
  toast('')
  recovery.hidden = true
  const controller = new AbortController()
  const {signal} = controller
  const keyboardLaunch = document.activeElement.matches(':focus-visible:not(.pad-focus)') && $('#padHint').hidden
  launching = {controller, item, waitingForVM:!resumeGame && virtual}
  $('#player .end').hidden = true
  let claimed
  try {
    const options = resumeGame ? preferences(resumeGame) : virtual ? vmOptions(item) : preferences()
    if (switching) {
      rememberFrame()
      player.pauseForSwitch()
    }
    const ready = player.prepare(item.name, options, item.id)
    $('#leave').focus({preventScroll:true})
    await ready
    signal.throwIfAborted()
    // Check a reserved game before ending another. A one-off startup
    // requires a free player slot and never falls back to a host desktop.
    if (!resumeGame && virtual && reservation(vm) && vm.phase !== 'ready') await waitForVM(item, vm, signal)
    signal.throwIfAborted()
    if (replace) update(await api('stop', stopSettings(replace, true)))
    signal.throwIfAborted()
    if (!resumeGame && virtual && vm.phase === 'off') {
      update(await prepareVM(item, player.currentVideo(), player.currentCodec(), false))
      vm = machine(item)
      if (!reservation(vm)) throw new Error('Could not start ' + item.name + ' in a VM.')
      await waitForVM(item, vm, signal)
    }
    launching.waitingForVM = false
    if (virtual && data.fastPlay) {
      const request = resumeGame ? {sid:resumeGame.sid} : {id:item.id, height:options.height, ticket:vm.ticket}
      if (loadFlight !== null) request.loadFlight = loadFlight
      if (switching) request.switchFrom = session.sid
      if (moveFrom) request.moveFrom = moveFrom
      claimed = await player.claim(credential, request)
      signal.throwIfAborted()
      data.standby = claimed.state.standby
      setSession(claimed.state.session)
    } else if (!resumeGame) update(await api('start', {
      ...(loadFlight !== null ? {loadFlight} : {}), id:item.id, height:options.height, fps:player.startFps(), ...(virtual ? {ticket:vm.ticket} : {})
    }))
    signal.throwIfAborted()
    if (!session || !same(item)) throw new Error('The game did not stay open. Check its installation.')
    const hint = session.virtual && item.id === 'range' ? 'Click to shoot. Move the mouse to aim. Press R to reset.' : item.hint
    const message = keyboardLaunch ? [hint, 'Ctrl+Shift+L for Library.'].filter(Boolean).join(' ') : hint
    player.watch(session, credential, message, text => back(text || 'The session ended.'), claimed?.ws)
  } catch (error) {
    claimed?.ws.close()
    player.leave()
    await load()
    const current = machine(item)
    if (error.name !== 'AbortError' && $('#notice').hidden) {
      if (error.unconfirmed === 'start' && same(item) && !otherScreen()) {
        toast(item.name + ' is open. Choose Resume when you’re ready.')
        return returnFocus(item.id, true)
      }
      if (error.unconfirmed) recover('Check the game status', error.message, {focus:true, id:item.id})
      else if (moveFrom) recover('The other screen changed', 'Check which game is open before moving it here.', {focus:true, id:item.id})
      else if (!resumeGame && virtual && reservation(vm) && current?.phase === 'off') expired(item.id, true)
      else if (current?.phase === 'failed') setup(true, item, problem(item, true))
      else recover('Couldn’t open ' + item.name, error.message, {focus:true, id:item.id})
    }
    returnFocus(item.id)
  } finally {
    busy = false
    launching = null
    $('#player .end').hidden = false
    $('#pendingLaunch').hidden = true
  }
}
// Returning to a large library can outlast the fullscreen transition.
// Keep focus on the session while we wait for its actual status.
function sessionProgress(message) {
  $('#sessionState').textContent = message
  $('#sessionHint').textContent = 'You can browse while the library updates.'
  $('#now .sessionActions').inert = true
  returnFocus(session.app, true)
}
function returnFocus(id, preferResume = false) {
  if (!$('#player').hidden || $('dialog[open]')) return
  // The browser keeps the rest of the document inert until fullscreen
  // actually exits, which can be later than the library response.
  if (document.fullscreenElement === $('#player')) {
    document.addEventListener('fullscreenchange', () => returnFocus(id, preferResume), {once:true})
    return
  }
  const current = document.activeElement
  if (current !== document.body && current !== $('#now') && !current.closest('#player, #now [inert]')) return
  if (!$('#notice').hidden) return $('#notice button')?.focus()
  if (!recovery.hidden) return $('#recoverAction').focus()
  const selector = '[data-id="' + CSS.escape(id) + '"]'
  const target = $('#now .sessionActions').inert && !$('#now').hidden ? $('#now') :
    preferResume && session?.app === id ? $('#resume') :
    $('.game' + selector + ' .card, .platform' + selector)
  const button = target || (session ? $('#resume') : $('nav [aria-current]')) || $('#query')
  button.focus({preventScroll:true})
  button.scrollIntoView({block:'nearest'})
}
async function back(text) {
  if (launching) {
    // Stop waiting for playback. A host start or VM reservation already
    // accepted by the server may finish in the background.
    launching.controller.abort()
    player.leave()
    $('#pendingLaunch').textContent = 'Checking the status of ' + launching.item.name + '…'
    $('#pendingLaunch').hidden = false
    returnFocus(launching.item.id)
    return
  }
  if (busy) return
  if (!text) rememberFrame()
  if ($('#confirm').open) $('#confirm').close()
  player.leave()
  if (text) toast(text)
  const id = session?.app
  if (session) sessionProgress('Checking session…')
  await load()
  returnFocus(id, true)
}
async function end(game = session) {
  if (busy || !game) return
  const {name, sid, app} = game
  const fromLibrary = $('#player').hidden
  if (fromLibrary && session?.sid === sid && otherScreen()) return refresh()
  const detail = game.virtual && data.standby?.[app]?.progress ?
    'This deletes the VM and unsaved progress. Your last saved flight stays in your account.' :
    game.virtual ? 'This deletes the VM, including progress saved only inside it. Cancel to keep your place.' :
    'This closes every game and launcher on the host desktop. Unsaved progress will be lost. Save in each game first.'
  // The stream can reconnect between status polls. Take a fresh observation
  // while confirming in the player, before leaving the connection. Library
  // confirmations must keep the exact paused state the user saw.
  const check = fromLibrary ? null : api('status').then(state => state?.session, () => null)
  if (!await confirmAction('End ' + name + '?', detail, 'End session', {keep:game.virtual && game.keep, check})) return
  const expected = check ? await check : game
  if (busy || (!fromLibrary && $('#player').hidden)) return
  if (expected.sid !== sid || (session?.sid !== sid && data.standby?.[app]?.session?.sid !== sid)) {
    return toast('The session changed. Check the library before ending it.')
  }
  busy = true
  version++
  if (session?.sid === sid) {
    player.leave()
    sessionProgress('Ending session…')
  }
  try {
    recovery.hidden = true
    update(await api('stop', stopSettings(expected, fromLibrary)))
    toast(data.standby?.[app]?.phase === 'resetting' ? 'Session ended. Preparing a fresh VM.' : 'Session ended')
  } catch (e) {
    await load()
    if (e.unconfirmed && $('#notice').hidden && session?.sid !== sid && data.standby?.[app]?.session?.sid !== sid) {
      toast('Session ended')
    } else recover(e.unconfirmed ? 'Check the session status' : 'Couldn’t end ' + name, e.message, {focus:true, id:app})
  } finally {
    busy = false
    returnFocus(app)
  }
}
async function edit(action) {
  try { return await api('shelf', action) }
  catch (e) {
    if (e.unconfirmed && !busy && $('#player').hidden) await load()
    throw e
  }
}
function favorite(button, item) {
  const saved = favorites.has(item.id)
  button.title = saved ? 'Remove ' + item.name + ' from favorites' : 'Add ' + item.name + ' to favorites'
  button.setAttribute('aria-label', button.title)
  button.setAttribute('aria-pressed', String(saved))
  button.onclick = async () => {
    const fromCard = button.parentElement.querySelector('.card') === document.activeElement
    const focused = fromCard || button === document.activeElement
    const index = [...$$('.game .favorite')].indexOf(button)
    button.disabled = true
    const current = version
    try {
      const next = await edit({favorite:item.id, enabled:!saved})
      // An older shelf reply can include a game the host just withdrew.
      if (!account || current === version) update(next)
      else if (!busy && $('#player').hidden) await load()
    } catch (e) { toast(e.message) }
    finally {
      button.disabled = false
      // Reconciling a lost response can also replace every card.
      if (focused && document.activeElement === document.body) {
        const next = button.id === 'save' ? button : $('.game[data-id="' + item.id + '"] .favorite')
        const cards = $$('.game .card')
        const target = (!fromCard && next) || cards[Math.min(index, cards.length - 1)] || $('#empty button')
        target.focus({preventScroll:true})
      }
    }
  }
}
function toggleVM(button, item) {
  if ((busy && !vmChanges) || pendingVMs.has(item.id)) return
  const vm = machine(item)
  const focused = document.activeElement === button
  pendingVMs.add(item.id)
  busy = true
  version++
  button.disabled = true
  // Serialize only the short owner requests. Their responses each
  // describe the whole library. The VM services still boot in parallel.
  vmChanges = (vmChanges || Promise.resolve()).then(() => changeVM(item, vm)).finally(() => {
    pendingVMs.delete(item.id)
    if (!pendingVMs.size) {
      vmChanges = null
      busy = false
    }
    updatePlay()
    if (focused && !vmChanges && document.activeElement === document.body) {
      const target = button.id ? button : $('.game[data-id="' + item.id + '"] .standby')
      target?.focus({preventScroll:true})
    }
  })
  return vmChanges
}
async function changeVM(item, vm) {
  try {
    if (vm.phase === 'off') {
      const settings = vmOptions(item)
      update(await prepareVM(item, settings, await player.preferredCodec(settings, item.id), true))
      toast('Getting ' + item.name + ' ready in a private VM.')
    } else {
      update(await api('standby', {id:item.id, enabled:false, ticket:vm.ticket}))
      toast(vm.phase === 'failed' ? 'VM error dismissed.' : 'Releasing the VM for ' + item.name + '.')
    }
  } catch (e) { toast(e.message); await load() }
}
function standbyButton(button, item) {
  const vm = machine(item)
  button.hidden = !vm || !!vm.viewer || (vm.phase === 'off' && !!problem(item, true))
  if (button.hidden) return
  const label = button.querySelector('span')
  button.classList.toggle('stop-vm', !!vm.session)
  button.querySelector('use').setAttribute('href', vm.session ? '#i-stop' : '#i-bolt')
  if (vm.session) {
    button.dataset.session = vm.session.sid
    if (label) label.textContent = 'End session'
    button.classList.remove('preparing')
    button.removeAttribute('aria-pressed')
    button.title = 'End ' + item.name + ' and discard its VM'
    button.setAttribute('aria-label', button.title)
    button.disabled = false
    button.onclick = () => end(vm.session)
    return
  }
  delete button.dataset.session
  const active = !['off','releasing','failed'].includes(vm.phase)
  const blocked = session && !session.virtual && vm.phase === 'off'
  const text = vm.phase === 'failed' ? 'Dismiss' : vm.phase === 'releasing' ? 'Releasing…' :
    active ? 'Release VM' : 'Keep ready'
  button.classList.toggle('preparing', !!stages[vm.phase])
  button.setAttribute('aria-pressed', String(active && vm.keep))
  button.setAttribute('aria-label', vm.phase === 'failed' ? 'Dismiss VM error for ' + item.name :
    active ? 'Release VM for ' + item.name : 'Keep ' + item.name + ' ready')
  button.disabled = !!blocked || vm.phase === 'releasing' || pendingVMs.has(item.id)
  button.title = blocked ? 'End the current session first.' :
    vm.phase === 'failed' ? 'Dismiss the failed VM and try again.' :
    active ? 'Release the VM for ' + item.name + '.' :
    'Preload ' + item.name + ' in a private ' + vm.height + 'p Virtax VM. An unused VM closes after 30 minutes.'
  if (label) label.textContent = text
  button.onclick = () => toggleVM(button, item)
}
function playLabel(item) {
  if (problem(item)) return account ? 'View details' : 'Check setup'
  if (machine(item)?.viewer) return 'Move here'
  if (same(item) && otherScreen() && !session.virtual && !usesVM(item)) return 'Refresh'
  if (resumable(item)) return 'Resume'
  if (usesVM(item) && stages[machine(item)?.phase]) return 'View startup'
  if (usesVM(item) && machine(item)?.phase === 'off') return 'Start VM'
  return 'Play'
}
function source(item) {
  const vm = machine(item)
  if (problem(item)) return account ? 'Unavailable' : (usesVM(item) ? 'VM' : 'Host') + ' · Needs setup'
  const prior = resumable(item)
  if (prior?.virtual) return vm?.viewer ? 'Playing on another screen' :
    vm?.phase === 'paused' ? 'Paused in VM' : 'Playing in VM'
  if (prior) return otherScreen() ? 'Playing on another screen' : 'Running on host'
  if (!usesVM(item)) return item.via && item.via !== 'Local' ? 'Host · ' + item.via : 'Host desktop'
  if (stages[vm.phase]) return stages[vm.phase] + '…'
  if (vm.phase === 'ready') {
    if (!vm.expires) return 'VM · Ready to play'
    const until = new Date(vm.expires * 1000).toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'})
    return 'VM · Ready until ' + until
  }
  if (vm.phase === 'releasing') return 'Releasing VM…'
  return 'VM · ' + vm.height + 'p · Starts on demand'
}
function coverArt(item) {
  if (item.id === 'range') return '/range.svg'
  if (item.id === 'slipstream' && item.vmOnly) return '/slipstream.png'
  return item.cover
}
function landscape(id) {
  // Stable across reloads and renames, with no remote artwork requests.
  let seed = 0
  for (const char of id) seed = (seed * 31 + char.charCodeAt(0)) >>> 0
  const holder = element('span', 'fallback scene palette-' + (seed % 6))
  const graphic = icon(['road','alpine','orbit','gate'][(seed ^ (seed >>> 4)) & 3])
  graphic.setAttribute('viewBox', '0 0 320 180')
  graphic.setAttribute('preserveAspectRatio', 'xMidYMid slice')
  holder.append(graphic)
  return holder
}
function fallback(item) {
  if (!item.icon && item.id !== 'solitaire') return landscape(item.id)
  const holder = element('span', 'fallback')
  if (item.icon) holder.append(art(item.icon, () => landscape(item.id)))
  else {
    const cards = element('span', 'cards', '🂡')
    cards.append(element('em', '', '🂱'))
    holder.append(cards)
  }
  return holder
}
function platform(item) {
  const button = element('button', 'platform')
  button.dataset.pad = 'pointer'
  button.dataset.id = item.id
  const issue = problem(item)
  button.classList.toggle('needs-setup', !!issue)
  button.setAttribute('aria-label', (issue ? 'Check setup for ' : same(item) ? 'Resume ' : 'Open ') + item.name)
  const label = element('span', 'platform-label')
  label.append(element('strong', '', item.name))
  label.append(element('small', '', source(item)))
  button.title = item.name + ' · ' + item.via
  button.append(item.icon ? art(item.icon, () => icon('game')) : icon('game'), label, icon('open'))
  button.onclick = () => launch(item)
  return button
}
function card(item) {
  const holder = element('div', 'game')
  holder.dataset.id = item.id
  const button = element('button', 'card')
  button.dataset.pad = padMode(item.id, usesVM(item))
  button.title = item.name
  button.onclick = () => launch(item)
  const picture = element('span', 'artwork')
  const cover = (view === 'vm' && previews.get(machine(item)?.session?.sid)) || coverArt(item)
  picture.append(cover ? art(cover, () => fallback(item)) : fallback(item))
  const caption = element('span', 'caption')
  holder.classList.toggle('needs-setup', !!problem(item))
  const detail = element('small', '', source(item))
  if (added.has(item.id) && view === 'library' && !fold($('#query').value)) {
    detail.prepend(element('span', 'added', 'Just added · '))
  }
  caption.append(element('strong', '', item.name), detail)
  button.setAttribute('aria-label', playLabel(item) + ' ' + item.name + ' · ' + detail.textContent)
  button.append(picture, caption)
  const save = element('button', 'icon favorite')
  save.append(icon('heart'))
  favorite(save, item)
  holder.append(button, save)
  if (machine(item)) {
    const keep = element('button', 'standby')
    keep.append(icon('bolt'))
    if (view === 'vm') {
      const settings = element('button', 'icon game-settings')
      settings.title = 'Stream settings for ' + item.name
      settings.setAttribute('aria-label', settings.title)
      settings.setAttribute('aria-haspopup', 'dialog')
      settings.setAttribute('aria-controls', 'quality')
      settings.append(icon('settings'))
      settings.onclick = () => openSettings(false, item)
      holder.append(settings)
      keep.append(element('span'))
      const label = element('span', 'vm-play')
      label.append(icon('play'), element('span', '', resumable(item) ? 'Resume' : 'Play'))
      picture.append(label)
      caption.append(element('span', 'machine-info', item.id === 'slipstream' ?
        'Linux · OpenGL' : 'Windows game · Wine / DXVK'))
    }
    standbyButton(keep, item)
    holder.append(keep)
  }
  if (item.shortcut) {
    const remove = element('button', 'icon remove')
    remove.title = 'Remove shortcut'
    remove.setAttribute('aria-label', 'Remove shortcut for ' + item.name)
    remove.append(icon('trash'))
    remove.onclick = async () => {
      if (await confirmAction('Remove ' + item.name + '?', 'Only the shortcut is removed. Your installed files stay on the host.', 'Remove shortcut')) {
        try { update(await edit({remove:item.id})) } catch (e) { toast(e.message) }
      }
    }
    holder.append(remove)
  }
  return holder
}
function updatePlay() {
  const item = app($('#hero').dataset.game)
  if (item) {
    $('#play').dataset.pad = padMode(item.id, usesVM(item))
    $('#play span').textContent = playLabel(item)
    $('#play').setAttribute('aria-label', playLabel(item) + ' ' + item.name)
    const label = $('#via span')
    if (label && label.textContent !== source(item)) label.textContent = source(item)
    standbyButton($('#keep'), item)
  }
  $('#vmTab').classList.toggle('has-ready', Object.values(data.standby || {}).some(vm => vm.phase === 'ready' || vm.phase === 'paused'))
  for (const keep of $$('.game .standby')) {
    const game = app(keep.parentElement.dataset.id)
    if (!game) continue
    standbyButton(keep, game)
    const caption = keep.parentElement.querySelector('small')
    const prior = resumable(game)
    const preview = view === 'vm' && previews.get(prior?.sid)
    if (view === 'vm' && !game.portable) {
      const picture = keep.parentElement.querySelector('.artwork img')
      if (picture && preview && picture.src !== preview) picture.src = preview
      if (picture && !preview && picture.src.startsWith('blob:')) picture.src = coverArt(game)
    }
    const holder = keep.parentElement
    const status = source(game), label = playLabel(game)
    holder.classList.toggle('needs-setup', !!problem(game))
    caption.textContent = status
    holder.querySelector('.card').dataset.pad = padMode(game.id, usesVM(game))
    holder.querySelector('.card').setAttribute('aria-label', label + ' ' + game.name + ' · ' + status)
    const action = holder.querySelector('.vm-play span')
    if (action) action.textContent = label
  }
}
function slide(index) {
  const picks = data.apps.filter(item => item.hero || item.id === 'range' || (item.vmOnly && coverArt(item)))
  if (!picks.length) { $('#hero').hidden = true; return }
  featured = (index + picks.length) % picks.length
  const item = picks[featured]
  const hero = $('#hero')
  const picture = item.hero || coverArt(item)
  if (hero.dataset.game !== item.id || hero.dataset.art !== picture) {
    hero.dataset.game = item.id
    hero.dataset.art = picture
    hero.classList.toggle('custom-art', !picture.startsWith('/'))
    $('#backdrop').replaceChildren(art(picture, () => landscape(item.id)))
    $('#via').replaceChildren(item.icon ? art(item.icon) : art('/virtax.svg'), element('span', '', source(item)))
  }
  hero.classList.toggle('long-title', item.name.length > 24)
  $('h1').textContent = $('h1').title = item.name
  $('#play').onclick = () => launch(item)
  favorite($('#save'), item)
  updatePlay()
  $('.slider').hidden = picks.length < 2
  if (picks.length > 6) {
    $('#dots').textContent = (featured + 1) + ' / ' + picks.length
    return
  }
  $('#dots').replaceChildren(...picks.map((pick, i) => {
    const button = element('button')
    button.setAttribute('aria-label', 'Show ' + pick.name)
    if (i === featured) button.setAttribute('aria-current', 'true')
    button.onclick = () => {
      slide(i)
      $('#dots [aria-current]')?.focus({preventScroll:true})
    }
    return button
  }))
}
// A search or shelf edit replaces the card nodes. Save a selector for the
// same control and a neighboring position if its game is removed.
function focusedEntry() {
  const current = document.activeElement
  const entry = current.closest('#games .game, #launchers .platform')
  if (!entry) return null
  const id = entry.dataset.id
  const match = '[data-id="' + CSS.escape(id) + '"]'
  if (entry.matches('.platform')) return {id, selector:'#launchers .platform' + match}
  const control = ['favorite','remove','standby','game-settings'].find(name => current.classList.contains(name))
  const selector = '#games .game' + match + ' .' + (control || 'card')
  return {id, selector, index:[...$$('#games .game')].indexOf(entry)}
}
function render() {
  if (!data) return
  const query = fold($('#query').value)
  const home = view === 'home' && !query, saved = view === 'favorites' && !query
  const focused = focusedEntry()
  for (const link of $$('nav button')) {
    if (link.dataset.tab === view && (!query || view === 'vm')) link.setAttribute('aria-current', 'page')
    else link.removeAttribute('aria-current')
  }
  const welcome = !data.apps.length && !query && !saved && !session
  $('#welcome').hidden = !welcome
  $('#hero').hidden = !home || !!session
  if (home && !session) slide(featured)
  $('#viewTitle').hidden = !$('#hero').hidden
  const vms = view === 'vm'
  $('#vmHelp').hidden = !vms
  browse(true)
  $('#games').classList.toggle('vm-games', vms)
  const pool = vms ? data.apps.filter(item => machine(item)) : data.apps
  const words = query.split(/\s+/)
  const visible = pool.filter(item => {
    if (home && (same(item) || machine(item)?.session)) return false
    if (!query) return !saved || favorites.has(item.id)
    const text = fold(item.name + ' ' + item.via)
    return words.every(word => text.includes(word))
  })
  // A unique full title can also be a prefix of another game. Never guess between duplicates.
  const exact = query ? visible.filter(item => fold(item.name) === query) : []
  searchTarget = !query ? null : exact.length === 1 ? exact[0] : visible.length === 1 ? visible[0] : null
  if (searchTarget && visible[0] !== searchTarget) {
    visible.splice(visible.indexOf(searchTarget), 1)
    visible.unshift(searchTarget)
  }
  $('#results').hidden = !query
  $('#results').textContent = !query ? '' : visible.length + (visible.length === 1 ? ' result' : ' results') +
    (searchTarget ? ' · Enter to open ' + searchTarget.name : visible.length ? ' · ↓ to choose' : '')
  const launchers = visible.filter(item => item.kind === 'launcher')
  const games = visible.filter(item => item.kind === 'game')
  if (home) games.sort((a,b) => (data.recent.includes(a.id) ? data.recent.indexOf(a.id) : 99) -
    (data.recent.includes(b.id) ? data.recent.indexOf(b.id) : 99))
  $('#platforms').hidden = !launchers.length
  $('#launchers').replaceChildren(...launchers.map(platform))
  $('#collection').hidden = welcome || (!games.length && (home || saved || !!query))
  $('#heading').textContent = vms ? 'VM games' : saved ? 'Favorites' : query ? 'Games' : home ? 'My games' : 'All games'
  $('#all').hidden = !home || games.length <= 4
  const manage = !account && view === 'library' && !query
  // Show the last approved batch on the first page for this visit only.
  // The host's catalog order, favorites and play history stay untouched.
  if (manage && added.size) games.sort((a,b) => Number(added.has(b.id)) - Number(added.has(a.id)))
  $('.manage').hidden = !manage
  $('#add').hidden = !manage || !app('steam')
  $('#find').hidden = !manage || !data.discovery
  $('#games').replaceChildren(...games.slice(0, home ? 4 : limit).map(card))
  const more = $('#more')
  function showCount() {
    more.hidden = home || games.length <= limit
    more.textContent = 'Show more games (' + Math.min(games.length, limit) + ' of ' + games.length + ')'
  }
  showCount()
  more.onclick = () => {
    const additions = games.slice(limit, limit + batch).map(card)
    $('#games').append(...additions)
    limit += batch
    showCount()
    updatePlay()
    additions[0]?.querySelector('.card').focus()
  }
  updatePlay()
  if (focused) {
    const next = $(focused.selector)
    if (next && !next.disabled && next.getClientRects().length) next.focus({preventScroll:true})
    else if (focused.id === session?.app) $('#resume').focus()
    else if (!catalog.has(focused.id)) {
      const cards = $$('#games .card')
      const replacement = cards[Math.min(focused.index ?? 0, cards.length - 1)]
      if (replacement) replacement.focus()
      else {
        $('#query').focus()
        $('#query').select()
      }
    }
  }
  $('#empty').hidden = welcome || (home && !!session) || !!visible.length
  $('#empty h2').textContent = saved ? 'No favorites yet' : vms ? 'No matching VM games' : 'No matches'
  $('#empty p').textContent = saved ? 'Tap the heart on a game to save it here.' :
    vms ? 'Try a different name, or search the full library.' : account ? 'Try a different game.' : 'Try a different game or launcher.'
}
function unavailable(error) {
  online(false)
  player.preconnect(credential, false)
  for (const dialog of $$('dialog[open]')) dialog.close()
  $('header').inert = true
  browse(true)
  recovery.hidden = true
  const notice = $('#notice')
  $('#viewTitle').hidden = false
  notice.hidden = false
  const retry = element('button','subtle','Try again')
  const detail = element('p', '', error.message)
  detail.id = 'noticeDetail'
  retry.setAttribute('aria-describedby', 'noticeDetail')
  retry.onclick = () => {
    if (retry.hasAttribute('aria-disabled')) return
    retry.setAttribute('aria-disabled', 'true')
    retry.textContent = 'Connecting…'
    load()
  }
  notice.replaceChildren(detail, retry)
  retry.focus()
}
// Opening a corrected loopback bookmark in the same tab can be a fragment-only
// navigation. Reopen the library with the new credential only while blocked.
window.addEventListener('hashchange', () => {
  if ($('#notice button') && !$('#notice').hidden && $('#player').hidden && location.hash.slice(1) !== token) location.reload()
})
async function load() {
  const retry = document.activeElement.closest('#notice')
  const current = ++version
  try {
    const result = await api('library')
    if (version !== current) return
    refreshArt(result.apps)
    update(result)
    if (retry) (session ? $('#resume') : $('nav [aria-current]') || $('#query')).focus()
  } catch (e) {
    if (version === current) unavailable(e)
  }
}
async function poll() {
  if (busy || !data || pollPending || document.hidden || !$('#notice').hidden) return
  pollPending = true
  const current = version
  try {
    const result = await api('status')
    if (current !== version || busy) return
    online(true)
    if (recovery.classList.contains('offline')) {
      const focused = recovery.contains(document.activeElement)
      recovery.hidden = true
      recovery.classList.remove('offline')
      if (focused) (session ? $('#resume') : $('nav [aria-current]'))?.focus()
    }
    const prior = data.standby
    if (account) {
      // A change to the player's VM list can also replace cards, artwork,
      // rates, favorites and save controls. Fetch them as one library.
      const before = Object.keys(prior || {})
      const after = result.standby || {}
      if (before.length !== Object.keys(after).length || before.some(key => !Object.hasOwn(after, key))) {
        recovery.hidden = true
        for (const dialog of $$('#confirm[open], #quality[open], #setup[open]')) dialog.close()
        if ($('#player').hidden) await load()
        else await back('Your host changed the games shared with you.')
        return
      }
    }
    data.standby = result.standby
    data.desktopInUse = result.desktopInUse
    let changed = false
    for (const [key, vm] of Object.entries(result.standby || {})) {
      const before = prior?.[key]
      if (before?.phase === vm.phase && before?.ticket === vm.ticket) continue
      changed = true
      if (!$('#player').hidden) continue
      const name = app(key)?.name || 'Game'
      if (vm.phase === 'ready') toast(name + ' is ready to play.')
      if (vm.phase === 'failed') toast('Could not prepare ' + name + '. Dismiss the error in VM games and try again.')
      if (before?.phase === 'ready' && ['releasing','off'].includes(vm.phase)) expired(key, false)
    }
    if (session?.sid !== result.session?.sid) {
      if (!$('#player').hidden) back('The session ended.')
      else await load()
    } else if (session || changed) setSession(result.session)
    // A path change may close only the idle socket. A successful status
    // poll can reopen it without claiming a VM or starting any video.
    else {
      showFlightSave()
      prepareConnection()
    }
  } catch (e) {
    if (current !== version || busy) return
    online(false)
    if ($('#player').hidden) {
      if (e.access) unavailable(e)
      else if (!recovery.classList.contains('offline')) {
        recover('Connection lost', e.message)
        recovery.classList.add('offline')
      }
    }
  } finally { pollPending = false }
}

function selectTab(button) {
  recovery.hidden = true
  added.clear()
  view = button.dataset.tab
  searchOrigin = null
  limit = batch
  // A bookmark can open the private VM catalog without launching a game.
  const url = new URL(location.href)
  if (view === 'vm') url.searchParams.set('view', 'vm')
  else url.searchParams.delete('view')
  history.replaceState(null, '', url)
  $('#query').value = ''
  render()
  window.scrollTo(0, 0)
  if (button.closest('main')) $('nav [aria-current]')?.focus({preventScroll:true})
}
for (const button of $$('[data-tab]')) button.onclick = () => {
  selectTab(button)
  if (view === 'library') load()
}
$('#query').oninput = () => { limit = batch; render() }
window.addEventListener('keydown', e => {
  if (!$('#player').hidden || !$('#notice').hidden || $('dialog[open]') || e.isComposing) return
  // A shortcut or session update can move focus while Enter is still down.
  if (e.repeat && e.key === 'Enter' && e.target.matches('.card, #resume, #otherPaused button')) return e.preventDefault()
  cardKey(e)
  if ((e.key === '/' && e.target !== $('#query')) || ((e.metaKey || e.ctrlKey) && e.key === 'k')) {
    e.preventDefault()
    if (e.target !== $('#query') && !$('#query').value) {
      searchOrigin = {restore:rememberFocus('search'), limit}
    }
    $('#query').focus()
    $('#query').select()
  } else if (e.key === 'Escape' && ($('#query').value || e.target === $('#query'))) {
    e.preventDefault()
    $('#query').value = ''
    limit = searchOrigin?.limit || batch
    render()
    const restore = searchOrigin?.restore
    searchOrigin = null
    if (restore) restore()
    else $('nav [aria-current]')?.focus()
  } else if (e.target === $('#query') && ['Enter','ArrowDown'].includes(e.key)) {
    e.preventDefault()
    if (e.key === 'Enter' && e.repeat) return
    if (e.key === 'Enter' && searchTarget) return launch(searchTarget)
    $('#launchers button, #games .card')?.focus()
  }
})
$('#prev').onclick = () => slide(featured - 1)
$('#next').onclick = () => slide(featured + 1)
$('#resume').onclick = resume
$('#leave').onclick = () => back()
$('#loadInLibrary').onclick = () => back()
$('#showBar').addEventListener('click', () => $('#leave').focus({preventScroll:true}))
// A menu shortcut lets keyboard users reach Library without taking Tab,
// Escape or any unmodified game key away from the player.
window.addEventListener('keydown', event => {
  const panel = $('#player')
  if (event.code !== 'KeyL' || !event.ctrlKey || !event.shiftKey || event.altKey || event.metaKey ||
      event.isComposing || panel.hidden || $('dialog[open]') || document.pointerLockElement) return
  event.preventDefault()
  event.stopPropagation()
  if (event.repeat) return
  const toolbar = !!document.activeElement.closest('.bar')
  panel.classList.toggle('reveal', !toolbar)
  $(toolbar ? 'canvas' : '#leave').focus({preventScroll:true})
}, true)
for (const button of $$('.end')) button.onclick = () => end()
$('#action').onclick = async () => {
  if (!session || busy) return
  $('#action').disabled = true
  try { update(await api('action', {sid:session.sid})); player.tip('Waiting for Battle.net. Sign in if prompted.') }
  catch (e) { toast(e.message) }
  finally { $('#action').disabled = false; $('canvas').focus() }
}
for (const close of $$('.close')) close.onclick = () => close.closest('dialog').close()
$('#settings').onclick = () => openSettings(false)
$('#tune').onclick = () => openSettings(true)
quality.onsubmit = () => {
  const {live, item, sid} = editing
  if (live && sid !== session?.sid) return toast('The session changed. Open stream settings again.')
  const fps = Number(fields.fps.value), tier = fields.quality.value
  if (live && (!session?.virtual || session.portable) && fields.mouse.value !== player.currentMouse()) {
    player.setMouse(fields.mouse.value)
    // A mouse change alone must not save temporary video limits or retry the GPU.
    const current = player.currentVideo()
    if (current.fps === fps && current.quality === tier) return
  }
  const game = item?.id || (live && session?.virtual ? session.app : null)
  const prefix = game ? game + '-' : ''
  if (!fields.height.disabled) remember('height', fields.height.value)
  const height = Number(fields.height.value)
  const fast = !game && !data.rates[height][fps]
  if (!game && !account) remember('fastDesktop', fast ? [height, fps, tier].join('/') : null)
  if (!fast) {
    for (const key of ['fps', 'quality']) remember(prefix + key, fields.inherit.checked ? null : fields[key].value)
  }
  if (live) player.tune(fps, tier)
  else if (!item && !account) keyboard.save()
  if (temporary()) return toast('Changes apply in this tab until you reload.')
  if (!live) toast(item ? 'Settings saved for ' + item.name :
    nextDesktopOnly(height, fps) ? 'Saved for the next host desktop' :
    session?.tunable && !session.virtual ? 'Saved for Resume' : 'Stream settings saved')
}
const discovery = $('#discovery')
function showAdded(next, ids, dialog) {
  // A slow save may outlive the dialog or a second visit to the form.
  if (!dialog?.open) {
    if (!busy && $('#player').hidden) load()
    return
  }
  added = new Set(ids)
  limit = batch
  update(next)
  const pad = document.activeElement.classList.contains('pad-focus')
  dialog.close()
  const first = $('#games .game')
  if (first && added.has(first.dataset.id)) focusReview(first.querySelector('.card'), pad)
  toast(ids.length === 1 ? 'Game added to your library' : ids.length + ' games added to your library')
}
const filter = $('#discovery input[type=search]')
const importButton = $('#discovery .accent')
const scanButton = $('#scan')
const foundStatus = $('#foundStatus')
let scan
function focusReview(target, pad = document.activeElement.classList.contains('pad-focus')) {
  if (pad) highlight(target)
  else target.focus()
}
function selectedGames() {
  return [...$$('#found input:checked')]
}
function selectionChanged() {
  const count = selectedGames().length
  importButton.textContent = count ? 'Add selected (' + count + ')' : 'Add selected'
  importButton.disabled = !count
  for (const box of $$('#found input')) box.disabled = !box.checked && count >= 10
}
function filterFound() {
  const query = fold(filter.value)
  const focused = document.activeElement
  const pad = focused.classList.contains('pad-focus')
  let shown = 0
  for (const row of $$('#found label')) {
    row.hidden = !row.querySelector('input').checked && !fold(row.textContent).includes(query)
    if (!row.hidden) shown++
  }
  const hint = !importButton.disabled && (pad || focused.matches('#found input:focus-visible')) ?
    ' · → to Add selected' : ''
  foundStatus.textContent = shown ? shown + (shown === 1 ? ' new game' : ' new games') + hint :
    query ? 'No matching games. Try a different name.' : 'No new games in the approved folders.'
  // Selected rows stay visible through filtering. Unchecking the last
  // non-match can hide the very checkbox that held focus.
  if (focused.closest('#found label[hidden]')) {
    const next = $('#found label:not([hidden]) input:enabled')
    focusReview(next || (pad ? scanButton : filter), pad)
  }
}
async function findGames() {
  const controller = scan = new AbortController()
  filter.hidden = true
  filter.value = ''
  $('#found').replaceChildren()
  $('#discovery .error').textContent = ''
  foundStatus.textContent = 'Checking approved folders…'
  if (document.activeElement === scanButton) focusReview(foundStatus)
  scanButton.disabled = true
  selectionChanged()
  try {
    const {games, missing} = await api('discover', {}, controller.signal)
    if (controller !== scan) return
    $('#found').replaceChildren(...games.map(game => {
      const row = element('label')
      const box = element('input')
      box.type = 'checkbox'
      box.value = game.id
      box.onchange = () => {
        selectionChanged()
        filterFound()
      }
      const title = element('span', '', game.name)
      const via = element('small', '', game.id.startsWith('mc-') ? 'Prism' : 'Steam')
      row.append(box, title, via)
      return row
    }))
    filter.hidden = games.length <= 6
    filterFound()
    if (missing.length) {
      const launchers = missing.map(id => id === 'steam' ? 'Steam' : 'Prism').join(' and ')
      $('#discovery .error').textContent = 'Check the ' + launchers + ' launcher and folder settings on the host.'
    }
  } catch (error) {
    if (controller !== scan) return
    foundStatus.textContent = error.message
    scanButton.disabled = false
    return focusReview(scanButton)
  }
  scanButton.disabled = false
  if (document.activeElement === foundStatus) focusReview($('#found input') || scanButton)
}
$('#find').onclick = () => {
  discovery.showModal()
  findGames()
}
scanButton.onclick = findGames
discovery.onkeydown = reviewKey
filter.oninput = filterFound
discovery.onclose = () => {
  scan?.abort()
  scan = null
  $('#found').replaceChildren()
}
$('#discovery form').onsubmit = async e => {
  e.preventDefault()
  const chosen = selectedGames()
  if (!chosen.length || importButton.disabled) return
  const entries = Object.fromEntries(chosen.map(box => [box.value, box.nextElementSibling.textContent]))
  foundStatus.textContent = 'Adding selected games…'
  if (document.activeElement === importButton || document.activeElement.closest('#found')) focusReview(foundStatus)
  importButton.disabled = scanButton.disabled = true
  for (const box of $$('#found input')) box.disabled = true
  const current = scan
  try {
    const next = await edit({import:entries})
    showAdded(next, Object.keys(entries), current === scan && discovery)
  } catch (error) {
    if (current === scan) {
      $('#discovery .error').textContent = error.message
      scanButton.disabled = false
      selectionChanged()
      filterFound()
      focusReview(scanButton)
    }
  }
}
const shortcut = $('#shortcut')
let draft = 0
shortcut.oninput = () => { draft++ }
$('#add').onclick = () => {
  draft++
  $('#shortcut .error').textContent = ''
  shortcut.showModal()
}
$('#shortcut form').onsubmit = async e => {
  e.preventDefault()
  const form = e.currentTarget
  const submit = form.querySelector('.accent')
  if (submit.disabled) return
  const current = draft
  const number = form.elements.number.value
  submit.disabled = true
  submit.textContent = 'Adding…'
  try {
    const next = await edit({shortcut:number, name:form.elements.title.value})
    if (current === draft) form.reset()
    showAdded(next, ['steam-' + number], current === draft && shortcut)
  } catch (error) {
    if (current === draft) $('#shortcut .error').textContent = error.message
  } finally {
    submit.disabled = false
    submit.textContent = 'Add to library'
  }
}
document.addEventListener('visibilitychange', () => {
  prepareConnection()
  if (!document.hidden) poll()
})
window.addEventListener('pagehide', () => player.preconnect(credential, false))
if (account) {
  $('#welcomeTitle').textContent = 'No games available yet'
  $('#welcome > p').textContent = 'Ask your host to share a game with you, then refresh your library.'
  $('#welcome .paths').hidden = true
  // Devices, sign-out and the player's name live on a separate account page.
  const link = element('a', 'icon account', account.name.slice(0, 1).toUpperCase())
  link.href = '/account'
  link.title = 'Account and devices'
  link.setAttribute('aria-label', 'Account and devices for ' + account.name)
  $('#settings').before(link)
}
function schedulePoll() {
  const preparing = Object.values(data?.standby || {}).some(vm => stages[vm.phase] || vm.phase === 'releasing')
  setTimeout(() => { poll(); schedulePoll() }, preparing ? 900 : 3200)
}
schedulePoll()
load()
