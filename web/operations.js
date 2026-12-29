import { cmd, dialogHTML, escapeHTML as e, i } from './views.js'

const gib = (bytes) => (bytes / 2 ** 30).toFixed(1) + ' GiB'
const eventNames = {
  ready: 'Studio ready',
  share: 'Room opened',
  end: 'Room ended',
  keep: 'Run saved',
  dismiss: 'Run removed',
  report: 'Run received',
  card: 'QR display changed',
  access: 'Room access changed',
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

export function healthPanel(status) {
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
    ['Playing · Queued', status.playing + ' · ' + status.waiting],
    ['Unavailable seats', status.offline],
    ['Connected tabs', status.sockets],
  ]
  if (status.worker_memory_available_bytes != null)
    rows.push(['Available memory', gib(status.worker_memory_available_bytes)])
  if (status.worker_disk_free_bytes != null) rows.push(['Free disk', gib(status.worker_disk_free_bytes)])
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
      <dl>${rows.map(([key, value]) => `<div><dt>${key}</dt><dd>${e(value)}</dd></div>`).join('')}</dl>
      ${events ? `<h3>Recent activity</h3><ul>${events}</ul>` : ''}
    </div>`,
    cmd('health', 'Refresh', 'reset', 'sub'),
  )
}
