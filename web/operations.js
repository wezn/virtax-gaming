import { cmd, dialogHTML, escapeHTML as e, i } from './views.js'

const gib = (bytes) => (bytes / 2 ** 30).toFixed(1) + ' GiB'
const advice = {
  results: 'Check disk space and back up old batches before removing them from Results.',
  history: 'Check disk space or remove an older report in Test history. Download JUnit to keep a copy.',
  library: 'Check the disk reserve and available space in Saved runs.',
}

export function storageNotices(dialog, warnings) {
  for (const node of dialog.querySelectorAll('[data-storage]')) {
    const key = node.dataset.storage
    const message = warnings?.[key]
    const text = message ? message + '. ' + advice[key] : ''
    if (node.textContent !== text) node.textContent = text
    node.hidden = !message
  }
}

export function streamStatus(count) {
  return count
    ? count + (count === 1 ? ' stream view connected' : ' stream views connected')
    : 'No stream view connected'
}

export function streamSetup(s) {
  const remote = s.viewer_url.startsWith('https://')
  const site = remote ? e(new URL(s.viewer_url).host) : 'This computer only'
  const address = remote
    ? viewerCheck(s.viewer_url)
    : `<p>Try a turn here first. Inviting chat needs a separate HTTPS viewer site.</p>
       <details><summary>How to invite remote viewers</summary>
       <p>Use your own domain in place of play.example.com. On your next launch, add these options to your studio command.</p>
       <code>--viewer-port 7852 --viewer-url https://play.example.com</code>
       <p>Route HTTPS to the viewer port only. Keep the studio port private. See the Caddy example in docs/setup.md.</p></details>`
  return dialogHTML(
    'Stream setup',
    `<div class="setupSteps">
      <section><h3>${i('link')}Viewer site</h3><strong>${site}</strong>${address}</section>
      <section><h3>${i('screen')}OBS browser source</h3>
        <strong id="streamStatus" role="status" class="${s.stream_views ? 'positive' : ''}">${streamStatus(s.stream_views)}</strong>
        <p>Use the private stream view at 1920 × 1080. Check the picture in OBS. Browser previews count as connections.</p>
        ${cmd('wall', 'Set up OBS', 'screen', 'sub')}</section>
      <section><h3>${i('group')}Lobby</h3>
        <p>${
          s.lobby
            ? remote
              ? 'Pin your lobby link once. Choose Share to lobby for each new round.'
              : 'Your local lobby is ready to test between rounds.'
            : 'Optional for a single round. Give viewers one place to wait between games.'
        }</p>
        ${s.lobby ? cmd('lobby', 'Manage lobby', 'group', 'sub') : cmd('lobby-open', 'Create lobby link', 'link', 'sub')}</section>
    </div>`,
    cmd('close', 'Back to studio', 'back', 'primary'),
  )
}

const eventNames = {
  ready: 'Studio ready',
  share: 'Room opened',
  end: 'Room ended',
  keep: 'Run saved',
  dismiss: 'Run removed',
  report: 'Run received',
  'returned seat released': 'Seat released after submission',
  'studio links changed': 'Studio and play links replaced',
  'stream link changed': 'OBS link replaced',
  card: 'QR display changed',
  access: 'Room access changed',
  extend: 'Play time extended',
  'use-view': 'Takeover copied to source',
  'use-save': 'Saved game copied to source',
  'undo-source': 'Previous source restored',
  'switch-game': 'New game opened',
  'apply-build': 'Trusted build list updated',
  'run-tests': 'Test run finished',
  'stop-tests': 'Stopping after this test',
  'save-results': 'Playtest results saved',
  'collect-results': 'Results saved and returns cleared',
  'auto-results': 'Automatic batches updated',
  'auto collection': 'Full batch saved',
  'result save failed': 'Check results storage',
  'final results saved': 'Final batch saved',
  'forget-results': 'Saved results deleted',
  'open-save': 'Private review opened',
  'close-save': 'Private review closed',
  'forget-save': 'Saved pair deleted',
  test: 'Replay finished',
  control: 'Control run finished',
  recover: 'Seat recovery requested',
  'game unavailable': 'Game unavailable',
  'seat offline': 'Seat offline',
  'seat restored': 'Seat restored',
}

export function viewerCheck(origin, compact = false) {
  if (!origin) return ''
  const remote = origin.startsWith('https://')
  if (compact && !remote) return ''
  return `<div class="viewerCheck">
    ${cmd('check-viewer', 'Check viewer site', 'external', 'textButton')}
    <p class="hint" role="status">${compact ? '' : remote ? 'Test HTTPS and live play from this host without taking a seat.' : 'Local rehearsal only. Remote play requires an HTTPS viewer address.'}</p>
    ${compact ? '' : `<a class="deviceLink" href="${e(origin)}/check" target="_blank" rel="noopener noreferrer">Open viewer connection test ${i('external', 14)}</a>`}
  </div>`
}

export async function runViewerCheck(button, check) {
  const status = button.closest('.viewerCheck').querySelector('[role="status"]')
  button.disabled = true
  status.className = 'hint'
  status.textContent = 'Checking the player page, lobby and live connection…'
  try {
    const result = await check()
    const local = result.transport === 'loopback'
    const detail = !result.ready
      ? 'The viewer site responds, but the studio is unavailable. Check Studio health.'
      : local
        ? 'Local check passed. Remote play requires an HTTPS viewer address.'
        : 'HTTPS, player page, lobby and live connection passed from this host. Try a phone on mobile data before going live.'
    status.classList.add(result.ready && !local ? 'positive' : 'attention')
    status.textContent = detail + ' Checked at ' + new Date().toLocaleTimeString() + '.'
  } catch (error) {
    status.classList.add('attention')
    status.textContent = error.message
  } finally {
    button.disabled = false
  }
}

export function healthPanel(status, origin) {
  const rows = [
    ['Backend', status.engine],
    [
      'Last worker check',
      status.worker_probe_age_seconds == null
        ? 'Pending'
        : Math.floor(status.worker_probe_age_seconds) + 's ago',
    ],
    ['Running time', Math.floor(status.uptime_seconds / 60) + 'm ' + (status.uptime_seconds % 60) + 's'],
    ['Games · Checkpoints', status.guests + ' · ' + status.points],
    ['Pending cleanup', status.cleanup_pending],
    ['Seats in use · Queued', status.playing + ' · ' + status.waiting],
    ...(status.awaiting_start ? [['Waiting to start', status.awaiting_start]] : []),
    ['Received · Saving', status.returns + ' · ' + status.pending_returns],
    ...(status.auto_results || status.results_save_failed
      ? [['Automatic batches', status.results_save_failed ? 'Save failed' : 'On']]
      : []),
    ...(status.unsaved_results ? [['Reports awaiting storage', status.unsaved_results]] : []),
    ['Viewing a result', status.receipts],
    ['Unavailable seats', status.offline],
    ['Connected tabs', status.sockets],
    ['Stream views', status.stream_views],
    ['Room recovery', status.recovery_enabled ? 'On' : 'Off'],
    ...(status.lobby_open ? [['Lobby link', status.lobby_kept ? 'Kept' : 'This session']] : []),
  ]
  if (status.studio_resident_bytes != null)
    rows.push(['Studio memory', Math.round(status.studio_resident_bytes / 2 ** 20) + ' MiB'])
  if (status.worker_memory_available_bytes != null)
    rows.push(['Available memory', gib(status.worker_memory_available_bytes)])
  if (status.worker_disk_free_bytes != null)
    rows.push(['Free worker disk', gib(status.worker_disk_free_bytes)])
  if (status.new_room_seats != null) rows.push(['Estimated seat capacity', String(status.new_room_seats)])
  rows.push(['Results slots left', status.results_slots_free ?? 'Unknown'])
  rows.push(['Test reports left', status.history_slots_free ?? 'Unknown'])
  if (status.results_space_bytes != null)
    rows.push(['Results disk above reserve', gib(status.results_space_bytes)])
  if (status.library_available_bytes != null)
    rows.push(['Saved game space', gib(status.library_available_bytes)])
  const events = status.events
    .slice(0, 6)
    .map(
      (item) =>
        `<li><time>${e(new Date(item.time).toLocaleTimeString())}</time>${e(eventNames[item.event] || item.event)}</li>`,
    )
    .join('')
  return dialogHTML(
    'Studio health',
    `<div class="healthPanel">
      <strong class="line ${status.ready ? 'positive' : 'attention'}">${i(status.ready ? 'check' : 'info', 18)}${e(status.reason || 'Ready to play')}</strong>
      ${status.sizing_warning ? `<p class="attention">${e(status.sizing_warning)}. Free memory or disk before sharing.</p>` : ''}
      ${Object.entries(status.storage_warnings)
        .map(([key, warning]) => `<p class="attention">${e(warning)}. ${e(advice[key])}</p>`)
        .join('')}
      ${viewerCheck(origin)}
      <dl>${rows.map(([key, value]) => `<div><dt>${key}</dt><dd>${e(value)}</dd></div>`).join('')}</dl>
      ${events ? `<h3>Recent activity</h3><ul>${events}</ul>` : ''}
    </div>`,
    cmd('health', 'Refresh', 'reset', 'sub'),
  )
}
