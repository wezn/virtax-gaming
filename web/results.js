import { cmd, dialogHTML, escapeHTML as e, i } from './views.js'
import {
  checkDialog,
  checkFeedback,
  checkOption,
  checkReport,
  confirmDeleteReport,
  testHistory,
} from './checks.js'
import { batchPicker, sameBuild, suiteDetail } from './batches.js'
import { playerFeedback } from './feedback.js'

const n = (count, noun) => count + ' ' + noun + (count === 1 ? '' : 's')
const attrs = (r) => `data-id="${e(r.id)}"`
const date = (r) =>
  e(new Date(r.saved).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }))
const status = {
  untested: 'Not tested',
  fixed: 'Patch passed',
  failed: 'Patch failed',
  diverged: 'Replay diverged',
  reproduced: 'Reproduced',
}
const counts = (joined, runs, reports, tests, runnable) =>
  `<dl class="metricsRow">${[
    ['Joined', joined],
    ['Runs', runs],
    ['Reports', reports],
    ...(tests ? [[runnable ? 'Tests' : 'Traces', tests]] : []),
  ]
    .map(([label, value]) => `<div><dt>${label}</dt><dd>${e(value)}</dd></div>`)
    .join('')}</dl>`

export function liveResults(state) {
  const room = state.room
  if (!room?.active) return ''
  const count = room.reports.length
  const rows = room.reports.map((r) => r.id).join(',')
  const batch = `data-room="${e(room.access.id)}" data-reports="${e(rows)}"`
  const mode = room.collection
  const setting = `data-room="${e(room.access.id)}" data-revision="${mode.revision}"`
  return `<section class="currentResults"><strong>Current playtest</strong>
    ${counts(room.joined, room.runs, count)}
    <p class="hint">${
      count
        ? 'Save the current reports, challenge and private notes.' +
          (state.hardware
            ? ' To play a return later, also choose Keep run in its review.'
            : ' This software preview saves test data only.')
        : 'When a player sends a run, you can keep the report and inputs here.'
    }</p>
    ${count ? cmd('save-results', room.pending ? 'Receiving a run…' : 'Save ' + n(count, 'report'), 'layers', 'primary wide', room.pending || state.busy, batch) : ''}
    ${count && !state.focus ? cmd('result-collect', 'Save and clear returns…', 'flag', 'plain wide', room.pending || state.busy, batch) : ''}
    <section class="collectionSetting">
      <strong class="line">${i('layers', 16)} Automatic batches ${mode.enabled ? '<span class="positive push">On</span>' : ''}</strong>
      <p class="hint">${mode.enabled ? 'Every six returns and the final batch are saved privately. Playable copies are cleared after saving.' : 'Save and clear a full inbox while you stream, then save the remaining reports when the room ends.'}</p>
      ${mode.batches ? `<p class="small">${n(mode.collected, 'report')} saved across ${mode.batches === 1 ? '1 batch' : mode.batches + ' batches'} since opening.</p>` : ''}
      ${mode.failed ? '<p role="status" class="attention">Save failed. Free space or remove old results, then retry.</p>' : ''}
      ${cmd(mode.enabled ? 'result-auto-off' : 'result-auto', mode.enabled ? 'Switch to manual' : 'Set up automatic batches…', '', 'sub wide', state.busy, setting)}
    </section>
    </section>`
}

export function confirmEnd(room) {
  const count = room.reports.length
  const saved = room.collection.enabled
  const details = `data-room="${e(room.access.id)}" data-revision="${room.collection.revision}" data-reports="${e(room.reports.map((r) => r.id).join(','))}"`
  return dialogHTML(
    'End this room?',
    `<p>This closes the play link and releases the player copies. Only runs saved with <strong>Keep run</strong> remain playable.</p>
    ${room.pending ? '<p class="capacity">A report is arriving. Review the inbox again before ending.</p>' : ''}
    ${
      count
        ? `<div class="endReports">
      <strong>${n(count, 'report')} in this batch</strong>
      <p class="hint">${saved ? 'Automatic batches are on. The last batch will be saved before the room closes.' : 'Save notes and inputs to Results before closing. Existing saves and downloads stay available.'}</p>
      ${!saved ? cmd('save-end', 'Save and end', 'layers', 'primary wide', room.pending, details) : ''}
      ${cmd('results', 'Review results', 'flag', 'plain wide')}
    </div>`
        : ''
    }`,
    cmd('close', 'Keep playing', '', 'plain') +
      cmd(
        'end',
        saved && count ? 'Save and end' : count ? 'End without saving' : 'End room',
        saved && count ? 'layers' : '',
        saved && count ? 'primary' : 'danger',
        room.pending,
        details,
      ),
  )
}

export function discardHeld(room) {
  return dialogHTML(
    'Discard unsaved reports?',
    `<p>This permanently deletes ${n(room.reports.length, 'unsaved report')} and the corresponding game copies. Previous saves stay on disk.</p>`,
    cmd('close', 'Cancel', '', 'plain') +
      cmd(
        'discard-held',
        'Discard reports',
        'trash',
        'danger',
        false,
        `data-room="${e(room.access.id)}" data-reports="${e(room.reports.map((r) => r.id).join(','))}"`,
      ),
  )
}

function rows(items, query) {
  if (!items.length)
    return '<p class="hint">No playtests saved yet. Save results before you close a room.</p>'
  const show = items.filter((r) =>
    [r.title, r.id, r.prompt, r.build].join(' ').toLowerCase().includes(query.trim().toLowerCase()),
  )
  if (!show.length) return '<p class="hint" role="status">No matching playtests.</p>'
  return show
    .map(
      (r) => `<button class="savedRow" type="button" data-do="result-open" ${attrs(r)}>
    <div><strong>${e(r.title)}</strong><p>${e(r.prompt)}</p>
     <p>${date(r)} · ${n(r.reports, 'report')}</p></div>
    <span class="tag">${n(r.tests, r.runnable ? 'test' : 'trace')}</span>${i('arrow', 16)}</button>`,
    )
    .join('')
}

function list(data, state, query) {
  return dialogHTML(
    'Playtest results',
    `<div class="resultList">
    <p class="attention" role="status" data-storage="results" hidden></p>
    <div id="resultLive">${liveResults(state)}</div>
    ${state.check_run && !state.busy ? cmd('result-last', 'View last test run', 'pulse', 'sub wide', false, attrs(state.check_run)) : ''}
    <div class="resultLinks">
      ${cmd('result-find', 'Find feedback', 'chat', 'sub')}
      ${cmd('result-history', 'Test history', 'clock', 'sub')}
    </div>
    <div class="line"><strong>Saved playtests</strong><span id="resultCount" class="small push">${data.sets.length} / ${data.limit}</span></div>
    ${data.unreadable.length ? `<p role="alert" class="capacity">Check files on this host · ${data.unreadable.map(e).join(', ')}</p>` : ''}
    <input id="resultSearch" type="search" aria-label="Find playtests" value="${e(query)}" placeholder="Find by game, challenge, build or ID" autocomplete="off" ${data.sets.length ? '' : 'hidden'}>
    <div id="resultRows">${rows(data.sets, query)}</div>
    </div>`,
  )
}

function detail(r, justSaved, cleared, state, catalogue) {
  if (r.batches) return suiteDetail(r, state)
  const test = r.runnable ? 'Test' : 'Trace'
  const description = r.runnable
    ? 'The ZIP contains one JSON test per distinct case. Run it with ./ptm suite. For a kit game, add --game and the build directory.'
    : 'This game needs its original start. The ZIP records the input traces and observations for inspection.'
  const row = (item) => {
    const move =
      item.power != null
        ? item.power + '% power · ' + (item.outcome === 'escaped' ? 'Bypass' : 'Blocked')
        : (item.score == null ? '' : 'Score ' + item.score + ' · ') + n(item.moves.length, 'move')
    return `<article class="resultRow">
      <div class="line"><strong>${e(item.author)}</strong><span>${e(move)}</span><span class="tag push">${test} ${item.test}</span></div>
      ${item.note ? `<p class="resultNote">${e(item.note)}</p>` : ''}
      ${item.moves.length ? `<p class="small">${item.moves.map(e).join(' → ')}</p>` : ''}
      <span class="small ${['fixed', 'reproduced'].includes(item.verification) ? 'positive' : ''}">${e(status[item.verification])}</span></article>`
  }
  return dialogHTML(
    cleared ? 'Results saved and returns cleared' : justSaved ? 'Results saved' : 'Playtest details',
    `<div class="resultDetail">
      <strong>${e(r.title)}</strong><p class="small">${date(r)} · ${e(r.engine)}</p>
      <p class="resultPrompt">${e(r.prompt)}</p>
      ${counts(r.joined, r.runs, r.reports, r.tests, r.runnable)}
      <div id="resultBuilds">${checkOption(r, state)}</div>
      ${r.runnable && sameBuild(r, catalogue).some((item) => item.id !== r.id) ? cmd('result-combine', 'Combine batches…', 'layers', 'sub wide') : ''}
      <div class="resultItems">${r.items.map(row).join('')}</div>
      <div class="line resultFile"><span class="small">Tick ${r.tick} · Build <span class="mono">${e(r.build.slice(0, 10))}</span></span>
        ${cmd('result-delete', 'Delete', 'trash', 'plain push', false, attrs(r))}</div>
      <p class="hint">${description} Player names, notes and VM data stay on this host.</p>
      <p class="small mono">ID ${e(r.id)}</p>
    </div>`,
    cmd('result-back', 'Back', 'back', 'plain') +
      cmd(
        'result-download',
        r.runnable ? 'Download tests' : 'Download traces',
        'download',
        'primary',
        false,
        attrs(r),
      ),
  )
}

export function resultsController({ getState, api, modal, dialog, render }) {
  let catalogue,
    current,
    historical,
    launch,
    refreshId = 0,
    query = '',
    working = false
  dialog.addEventListener('close', () => {
    if (!dialog.open) dialog.querySelector('.feedbackPanel')?.remove()
  })
  async function show() {
    catalogue = await api('/api/results')
    modal(list(catalogue, getState(), query))
  }
  async function buildsChanged() {
    const target = dialog.querySelector('#resultBuilds, [data-do="result-run"]')
    if (!target || !current || !dialog.open) return
    const id = ++refreshId
    const record = await api('/api/results/' + current.id)
    if (!dialog.open || !target.isConnected || id !== refreshId) return
    current = record
    if (target.id === 'resultBuilds') {
      target.innerHTML = checkOption(record, getState())
    } else {
      // A confirmation may refer to a removed build. Require a fresh choice.
      launch = null
      modal(detail(record, false, false, getState(), catalogue))
    }
  }
  async function refresh() {
    const target = dialog.querySelector('#resultRows')
    if (!target || !dialog.open) return
    const id = ++refreshId
    const data = await api('/api/results')
    // A slow catalogue read must not reopen the list over a detail
    // view, erase the active search or undo a more recent refresh.
    if (!dialog.open || !target.isConnected || id !== refreshId) return
    catalogue = data
    dialog.querySelector('#resultCount').textContent = data.sets.length + ' / ' + data.limit
    dialog.querySelector('#resultSearch').hidden = !data.sets.length
    target.innerHTML = rows(data.sets, query)
  }
  async function historyAction(op, button) {
    const { id, number, reference } = button.dataset
    const visible = () => dialog.open && button.isConnected
    if (op === 'result-history' || op === 'result-history-forget') {
      if (op === 'result-history-forget') await api('/api/action', { op: 'forget-check', id, confirm: id })
      const data = await api('/api/history')
      if (visible()) modal(testHistory(data))
      return
    }
    if (['result-history-open', 'result-history-save', 'result-history-compare'].includes(op)) {
      if (op === 'result-history-save') await api('/api/action', { op: 'save-check', id })
      const baseline =
        op === 'result-history-compare' ? dialog.querySelector('#checkBaseline')?.value : reference
      const run = await api(
        '/api/history/' + id + (baseline ? '?compare=' + encodeURIComponent(baseline) : ''),
      )
      if (visible()) {
        historical = run
        const state = getState()
        modal(checkReport(run, !state.room && !state.busy && !state.archived))
      }
      return
    }
    if (historical?.id !== id) throw Error('Open this saved report again.')
    if (op === 'result-history-delete') return modal(confirmDeleteReport(historical))
    if (op === 'result-history-feedback') {
      const record = await api(`/api/results/${historical.result_id}/reports/${number}`)
      if (visible()) modal(checkFeedback(historical, record))
      return
    }
    if (op === 'result-history-rerun') {
      const record = await api('/api/results/' + historical.result_id)
      if (!visible()) return
      if (!record.builds?.length) {
        current = record
        return modal(detail(record, false, false, getState(), catalogue))
      }
      const next = checkDialog(record, getState(), historical)
      current = record
      launch = next.data
      return modal(next.html)
    }
  }
  async function act(op, button) {
    if (op === 'result-stop') return api('/api/action', { op: 'stop-tests', id: button.dataset.id })
    if (working) return
    const id = button.dataset.id
    working = true
    try {
      if (op.startsWith('result-history')) return await historyAction(op, button)
      if (op === 'result-find') {
        const data = await api('/api/feedback')
        if (button.isConnected && dialog.open) playerFeedback(dialog, modal, data, status)
        return
      }
      if (op === 'result-auto') {
        const { room, revision } = button.dataset
        return modal(
          dialogHTML(
            'Save batches automatically?',
            `<p>For this room only, save notes, inputs and results on this host whenever six returns arrive. The final batch is saved when you end the room or time runs out.</p>
           <p class="attention" role="status" data-storage="results" hidden></p>
           <p class="capacity"><strong>Each verified batch releases its playable copies.</strong> ${getState().hardware ? 'Choose Keep run before a batch fills to preserve a game.' : 'Software preview saves test data only.'}</p>
           <p class="hint">An open review delays a full batch until you go back to the studio. The room timer still applies. You can switch to manual collection at any time.</p>`,
            cmd('result-back', 'Cancel', '', 'plain') +
              cmd(
                'result-auto-on',
                'Turn on',
                'layers',
                'primary',
                false,
                `data-room="${e(room)}" data-revision="${e(revision)}"`,
              ),
          ),
        )
      }
      if (op === 'result-auto-on' || op === 'result-auto-off') {
        const { room, revision } = button.dataset
        await api('/api/action', {
          op: 'auto-results',
          room,
          revision: Number(revision),
          enabled: op === 'result-auto-on',
        })
        render(await api('/api/state'))
        if (dialog.open) await show()
        return
      }
      if (op === 'result-combine') {
        if (!current?.runnable) throw Error('Open a saved playtest first.')
        catalogue = await api('/api/results')
        const options = sameBuild(current, catalogue)
        if (options.length < 2) throw Error('Save two test batches from the same build first.')
        if (dialog.open) batchPicker(dialog, modal, current, options)
        return
      }
      if (op === 'result-check') {
        if (current?.id !== id) throw Error('Open the playtest again.')
        const next = checkDialog(current, getState())
        launch = next.data
        return modal(next.html)
      }
      if (op === 'result-last' || op === 'result-feedback') {
        const run = getState().check_run
        if (run?.id !== id || getState().busy) throw Error('This report is no longer available.')
        if (op === 'result-last') return modal(checkReport(run))
        const detail = await api(`/api/results/${run.result_id}/reports/${button.dataset.number}`)
        if (dialog.open && button.isConnected && getState().check_run?.id === id)
          modal(checkFeedback(run, detail))
        return
      }
      if (op === 'result-run') {
        if (!launch) return
        const body = { ...launch, strict_pixels: !!dialog.querySelector('#strictPixels')?.checked }
        const choice = dialog.querySelector('#testBuild')
        if (choice) body.candidate = choice.value
        launch = null
        dialog.close()
        const result = await api('/api/action', body)
        render(await api('/api/state'))
        const run = getState().check_run
        if (!dialog.open && run?.id === result.id) modal(checkReport(run))
        return
      }
      if (op === 'results' || op === 'result-back') {
        if (op === 'results') query = ''
        return await show()
      }
      if (op === 'result-collect') {
        const { room, reports } = button.dataset
        const count = reports.split(',').length
        return modal(
          dialogHTML(
            'Save and clear returns?',
            `<p>Save ${n(count, 'report')} with notes and inputs on this host, then clear these returns so other players can send theirs. The room stays open.</p>
           <p class="capacity"><strong>Unsaved playable copies will be lost.</strong> ${getState().hardware ? 'To play one later, go back and choose Keep run in its review first.' : 'You cannot reopen a software preview from saved results.'}</p>`,
            cmd('result-back', 'Back', 'back', 'plain') +
              cmd(
                'collect-results',
                'Save and clear',
                'layers',
                'primary',
                false,
                `data-room="${e(room)}" data-reports="${e(reports)}"`,
              ),
          ),
        )
      }
      if (op === 'result-delete') {
        return modal(
          dialogHTML(
            'Delete these results?',
            '<p>This removes the saved notes and test data for this playtest. Saved test reports keep their outcomes but lose access to these notes and reruns. Live games, VM archives and downloaded files stay available.</p>',
            cmd('result-open', 'Cancel', '', 'plain', false, attrs({ id })) +
              cmd('forget-results', 'Delete results', 'trash', 'danger', false, attrs({ id })),
          ),
        )
      }
      if (op === 'forget-results') {
        await api('/api/action', { op, id, confirm: id })
        return await show()
      }
      if (op === 'result-download' || op === 'result-junit' || op === 'result-one') {
        const junit = op === 'result-junit'
        const single = op === 'result-one'
        const source = button.dataset.saved ? '/api/history/' : '/api/checks/'
        const path = single ? '/tests/' + button.dataset.number : '/download'
        const blob = await api(junit ? source + id + '/junit' : '/api/results/' + id + path)
        const anchor = document.createElement('a')
        anchor.href = URL.createObjectURL(blob)
        anchor.download = junit
          ? 'playtest-check-' + id + '.xml'
          : single
            ? 'case-' + button.dataset.fixture.slice(0, 12) + '.json'
            : 'playtest-' + (current?.suite_id || id) + '.zip'
        anchor.click()
        setTimeout(() => URL.revokeObjectURL(anchor.href), 2000)
        return
      }
      const cleared = op === 'collect-results'
      const saved = op === 'save-results' || cleared
      const key = saved
        ? (
            await api('/api/action', {
              op,
              room: button.dataset.room,
              reports: button.dataset.reports.split(','),
            })
          ).id
        : id
      const record = await api('/api/results/' + key)
      if (dialog.open) {
        current = record
        modal(detail(record, saved, cleared, getState(), catalogue))
      }
    } finally {
      working = false
    }
  }
  function search(input) {
    query = input.value
    dialog.querySelector('#resultRows').innerHTML = rows(catalogue.sets, query)
  }
  return { act, search, refresh, buildsChanged }
}
