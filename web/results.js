import { cmd, dialogHTML, escapeHTML as e, i } from './views.js'
import { checkDialog, checkOption, checkReport } from './checks.js'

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
    </section>`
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
    <div id="resultLive">${liveResults(state)}</div>
    ${state.check_run && !state.busy ? cmd('result-last', 'View last test run', 'pulse', 'sub wide', false, attrs(state.check_run)) : ''}
    <div class="line"><strong>Saved playtests</strong><span class="small push">${data.sets.length} / ${data.limit}</span></div>
    ${data.unreadable.length ? `<p role="alert" class="capacity">Check files on this host · ${data.unreadable.map(e).join(', ')}</p>` : ''}
    ${data.sets.length ? `<input id="resultSearch" type="search" aria-label="Find playtests" value="${e(query)}" placeholder="Find by game, challenge, build or ID" autocomplete="off">` : ''}
    <div id="resultRows">${rows(data.sets, query)}</div>
    </div>`,
  )
}

function detail(r, justSaved, cleared, state) {
  const test = r.runnable ? 'Test' : 'Trace'
  const description = r.runnable
    ? 'The ZIP contains one JSON test per distinct case. Run it with ./ptm suite. For a kit game, add --game and the build directory.'
    : 'This game needs its original start. The ZIP records the input traces and observations for inspection.'
  const row = (item) => {
    const move =
      item.power != null
        ? item.power + '% power · ' + (item.outcome === 'escaped' ? 'Bypass' : 'Blocked')
        : 'Score ' + item.score + ' · ' + n(item.moves.length, 'move')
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
      ${checkOption(r, state)}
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
    launch,
    query = '',
    working = false
  async function show() {
    catalogue = await api('/api/results')
    modal(list(catalogue, getState(), query))
  }
  async function act(op, button) {
    if (op === 'result-stop') return api('/api/action', { op: 'stop-tests', id: button.dataset.id })
    if (working) return
    const id = button.dataset.id
    working = true
    try {
      if (op === 'result-check') {
        if (current?.id !== id) throw Error('Open the playtest again.')
        const next = checkDialog(current, getState())
        launch = next.data
        return modal(next.html)
      }
      if (op === 'result-last') {
        const run = getState().check_run
        if (run?.id !== id || getState().busy) throw Error('This report is no longer available.')
        return modal(checkReport(run))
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
            '<p>This removes the saved notes and test data for this playtest. Live games, VM archives and downloaded files stay available.</p>',
            cmd('result-open', 'Cancel', '', 'plain', false, attrs({ id })) +
              cmd('forget-results', 'Delete results', 'trash', 'danger', false, attrs({ id })),
          ),
        )
      }
      if (op === 'forget-results') {
        await api('/api/action', { op, id, confirm: id })
        return await show()
      }
      if (op === 'result-download' || op === 'result-junit') {
        const junit = op === 'result-junit'
        const blob = await api(junit ? '/api/checks/' + id + '/junit' : '/api/results/' + id + '/download')
        const anchor = document.createElement('a')
        anchor.href = URL.createObjectURL(blob)
        anchor.download = junit ? 'playtest-check-' + id + '.xml' : 'playtest-' + id + '.zip'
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
        modal(detail(record, saved, cleared, getState()))
      }
    } finally {
      working = false
    }
  }
  function search(input) {
    query = input.value
    dialog.querySelector('#resultRows').innerHTML = rows(catalogue.sets, query)
  }
  return { act, search }
}
