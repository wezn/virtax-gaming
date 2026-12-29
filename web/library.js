import { cmd, dialogHTML, i, escapeHTML as e } from './views.js'

const statuses = { open: 'Open', investigating: 'Investigating', fixed: 'Fixed', closed: 'Closed' }
const gib = (bytes) => (bytes / 2 ** 30).toFixed(1) + ' GiB'
const name = (r) => e(r.label || r.game + ' · ' + r.author)
const date = (r) =>
  e(new Date(r.saved).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }))
const attrs = (r) => `data-id="${e(r.id)}"`

export function libraryRows(runs, query = '') {
  if (!runs.length)
    return `<div class="shelf"><span class="shelfArt">${i('layers', 25)}</span>
     <p>Open a returned run and select Keep run to save it here.</p></div>`
  const matches = runs.filter((r) =>
    [r.id, r.label, r.game, r.author, r.status, r.note]
      .join(' ')
      .toLowerCase()
      .includes(query.toLowerCase().trim()),
  )
  if (!matches.length) return '<p class="hint" role="status">No saved runs match this search.</p>'
  return matches
    .map(
      (r) => `<button type="button" data-do="saved-detail" ${attrs(r)} class="savedRow">
      <div><strong>${name(r)}</strong><p>${date(r)} · ${gib(r.bytes)}</p></div>
      <span class="tag ${r.status === 'fixed' ? 'on' : ''}">${statuses[r.status]}</span>${i('arrow', 16)}</button>`,
    )
    .join('')
}

export function libraryList({ storage, runs, unreadable }, query) {
  return dialogHTML(
    'Saved runs',
    `<section class="storage"><div class="line">${i('layers')}<strong>${runs.length} saved</strong>
      <span class="push">${gib(storage.used)} of ${gib(storage.limit)}</span></div>
      <progress value="${storage.used}" max="${storage.limit}" aria-label="Library usage"></progress>
      <p class="hint">${gib(storage.available)} available for saves. Keeping ${gib(storage.reserve)} free on this host.</p>
     </section>
     ${unreadable.length ? `<p role="alert" class="capacity">Unreadable saves · ${unreadable.map(e).join(', ')}. Inspect the library on the host.</p>` : ''}
     ${runs.length ? `<input id="savedSearch" aria-label="Find saved runs" type="search" value="${e(query)}" placeholder="Find by game, note, status or ID" autocomplete="off">` : ''}
     <div id="savedRows">${libraryRows(runs, query)}</div>`,
  )
}

export function savedDetail(r, blocked, message = '') {
  return dialogHTML(
    'Saved run',
    `<div class="savedDetail">
     <div class="line"><strong>${e(r.game)} · ${e(r.author)}</strong><span class="push mono">${e(r.id)}</span></div>
     <p class="hint">${date(r)} · ${gib(r.bytes)} · ${e(r.outcome)}</p>
     ${r.note ? `<p class="quote">“${e(r.note)}”</p>` : ''}
     <label for="runLabel">Label</label>
     <input id="runLabel" maxlength="64" autocomplete="off" placeholder="e.g. Gate collision at 85%" value="${e(r.label)}">
     <label for="runStatus">Status</label>
     <div class="line"><select id="runStatus">${Object.entries(statuses)
       .map(
         ([key, value]) => `<option value="${key}" ${r.status === key ? 'selected' : ''}>${value}</option>`,
       )
       .join('')}</select>
      ${cmd('classify', 'Save details', 'check', 'sub', false, attrs(r))}</div>
     <div class="line fileActions">
       ${r.checksums ? cmd('verify-save', 'Verify files', 'layers', 'plain', false, attrs(r)) : '<span class="hint">Legacy save</span>'}
       ${cmd('forget-confirm', 'Delete', 'trash', 'plain push', false, attrs(r))}
     </div>
     ${
       !blocked && r.sources?.length
         ? `<div class="savedSources">
       <strong>Start another playtest</strong><div class="line">${r.sources
         .map((item) =>
           cmd(
             'source-choice',
             (item.which === 'start' ? 'Start' : 'Return') + ' · Tick ' + e(item.tick),
             'play',
             'sub',
             false,
             attrs(r) + ' data-which="' + e(item.which) + '"',
           ),
         )
         .join('')}</div>
     </div>`
         : ''
     }
     ${message ? `<p class="positive" role="status">${e(message)}</p>` : ''}
     <p class="hint">${blocked ? 'End your current room before opening a saved game.' : 'Open review keeps the game private and leaves your stream on the current source.'}</p>
    </div>`,
    cmd('saved-list', 'Back', 'back', 'plain') +
      cmd('open-save', 'Open review', 'play', 'primary', blocked, attrs(r)),
  )
}

export function forgetConfirm(r) {
  return dialogHTML(
    'Delete the saved run?',
    `<p>This permanently removes both snapshots, the label and the saved note for <strong>${name(r)}</strong> from this host. Any live return stays in the room.</p>`,
    cmd('saved-detail', 'Cancel', '', 'plain', false, attrs(r)) +
      cmd('forget-save', 'Delete ' + gib(r.bytes), 'trash', 'danger', false, attrs(r)),
  )
}
