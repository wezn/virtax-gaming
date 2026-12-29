import { blank, cmd, dialogHTML, escapeHTML as e, i } from './views.js'

const short = (id) => `<span class="mono">${e(id.slice(0, 12))}</span>`
const label = (n) => (n === 1 ? '1 test' : n + ' tests')
const attr = (id) => `data-id="${e(id)}"`
const when = (run) =>
  e(new Date(run.started).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'medium' }))
const backToRun = (run) => attr(run.id) + (run.baseline ? ` data-reference="${e(run.baseline.id)}"` : '')
const statusText = { passed: 'Passed', failed: 'Failed', error: 'Error' }

export function checkOption(record, state) {
  if (!record.runnable || state.archived) return ''
  if (state.room) return '<p class="hint">End the room to run these tests in the studio.</p>'
  if (!record.builds?.length)
    return '<p class="hint">No compatible build is available. Use <code>./ptm stage-game DIRECTORY</code> on the host with a replayable build that has the same title and controls.</p>'
  const [first] = record.builds
  return `<div class="currentResults">
    <strong>Run in the studio</strong>
    <div class="small">${record.builds.length > 1 ? record.builds.length + ' compatible builds' : (first === record.build ? 'Recorded build' : 'Compatible build') + ' · ' + short(first)}</div>
    ${cmd('result-check', 'Run tests…', 'play', 'sub wide', state.busy, attr(record.id))}
  </div>`
}

export function checkDialog(record, state, saved = null) {
  if (!record?.builds?.length || state.room || state.busy)
    throw Error('Choose a compatible build between rooms.')
  const candidate = record.builds.includes(saved?.build) ? saved.build : record.builds[0]
  const option = (key) => {
    const tag =
      key === record.build
        ? ' · Recorded'
        : key === state.selected
          ? ' · Open'
          : state.games?.some((game) => game.build === key && game.staged)
            ? ' · Staged'
            : ''
    return `<option value="${e(key)}" ${key === candidate ? 'selected' : ''}>${e(key.slice(0, 12) + tag)}</option>`
  }
  return {
    data: {
      op: 'run-tests',
      id: record.id,
      build: state.selected,
      candidate,
      version: state.source_version,
    },
    html: dialogHTML(
      'Run ' + label(record.tests) + '?',
      `<div class="checkConfirm resultDetail">
        <strong>${e(record.title)}</strong>
        ${saved && saved.build !== candidate ? `<p class="attention">The previous test build ${short(saved.build)} is unavailable. Check the replacement build below.</p>` : ''}
        ${record.batches ? `<p class="small">${record.batches.length} batches · ${record.reports} reports</p>` : ''}
        <dl><div><dt>Recorded build</dt><dd>${short(record.build)}</dd></div>
          ${record.builds.length === 1 ? `<div><dt>Test build</dt><dd>${short(candidate)}</dd></div>` : ''}</dl>
        ${record.builds.length > 1 ? `<label for="testBuild">Test build</label><select id="testBuild">${record.builds.map(option).join('')}</select>` : ''}
        <p>Each test starts a fresh game. OBS stays on your current source. You can share again when the tests finish.</p>
        ${
          record.supports_pixels
            ? `<label class="strictCheck"><input type="checkbox" id="strictPixels" ${saved?.strict_pixels ? 'checked' : ''}> Require identical start and return pixels</label>
          <p class="hint">Leave this off when comparing different renderers or changes to the artwork.</p>`
            : '<p class="hint">Replay the original dash, then check the patched gate across all 19 power settings.</p>'
        }
      </div>`,
      (saved
        ? cmd('result-history-open', 'Back', 'back', 'plain', false, backToRun(saved))
        : cmd('result-open', 'Back', 'back', 'plain', false, attr(record.id))) +
        cmd('result-run', 'Run tests', 'play', 'primary'),
    ),
  }
}

export function checkProgress(run) {
  if (!run || !['running', 'stopping'].includes(run.status))
    return blank('Preparing tests', 'Verifying the saved cases and the selected build.', true)
  const n = Math.min(run.total, run.cases.length + 1)
  const stopping = run.status === 'stopping'
  return blank(
    stopping ? 'Finishing the current test' : `Running test ${n} of ${run.total}`,
    `${run.title} · Build ${run.build.slice(0, 12)}. Your source stays on OBS.`,
    true,
    n < run.total && !stopping
      ? cmd('result-stop', 'Stop after this test', 'pause', 'sub', false, attr(run.id))
      : '',
  )
}

export function checkFeedback(run, detail) {
  const route = detail.power == null ? detail.moves.join(' → ') : 'Dash at ' + detail.power + '% power'
  const row = (item) => {
    const when = new Date(item.when).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
    return `<article class="resultRow">
      <div class="line"><strong>${e(item.author)}</strong><span class="small">${e(when)}</span></div>
      <p class="small">${e(item.prompt)}</p>
      ${item.note ? `<p class="resultNote">${e(item.note)}</p>` : '<p class="small">No note sent</p>'}
    </article>`
  }
  return dialogHTML(
    'Player reports for test ' + detail.test,
    `<div class="resultDetail">
      <strong>${e(route)}</strong>
      <p class="hint">These reports stay private. Test downloads and JUnit exclude player names and notes.</p>
      <div class="resultItems">${detail.reports.map(row).join('')}</div>
    </div>`,
    cmd(
      run.retained ? 'result-history-open' : 'result-last',
      'Back to tests',
      'back',
      'plain',
      false,
      backToRun(run),
    ),
  )
}

export function testHistory(data) {
  const row = (r) => `<button type="button" class="savedRow" data-do="result-history-open" ${attr(r.id)}>
     <div><strong>${e(r.title)}</strong><p>${when(r)}</p>
     <p>${short(r.build)} · ${e(r.engine)}${r.strict_pixels ? ' · Exact pixels' : ''}</p></div>
     <span class="tag ${r.status === 'passed' ? 'positive' : 'bad'}">${r.errors ? r.errors + (r.errors === 1 ? ' error' : ' errors') : r.passed + '/' + r.total + ' passed'}</span>${i('arrow', 16)}
  </button>`
  return dialogHTML(
    'Test history',
    `<div class="resultList">
       <div class="line"><strong>Saved reports</strong><span class="small push">${data.runs.length} / ${data.limit}</span></div>
       <p class="attention" role="status" data-storage="history" hidden></p>
       ${data.unreadable.length ? `<p class="capacity" role="alert">Unreadable reports on this host · ${data.unreadable.map(e).join(', ')}</p>` : ''}
       ${data.runs.length ? data.runs.map(row).join('') : '<p class="hint">Run tests in a saved playtest and choose Save report. You can compare results across builds here.</p>'}
    </div>`,
    cmd('result-back', 'Results', 'back', 'plain'),
  )
}

function comparison(run) {
  if (!run.comparisons.length)
    return '<p class="hint">Save another report with the same recorded tests, renderer and image requirements to compare builds.</p>'
  const ref = run.baseline
  const days = new Map()
  for (const r of run.comparisons) {
    const date = new Date(r.started)
    const day = date.toLocaleDateString(undefined, { dateStyle: 'medium' })
    const time = date.toLocaleTimeString(undefined, { hourCycle: 'h23' })
    if (!days.has(day)) days.set(day, [])
    days
      .get(day)
      .push(
        `<option value="${e(r.id)}" ${r.id === ref?.id ? 'selected' : ''}>${e(r.build.slice(0, 8))} · ${r.passed}/${r.total} · ${e(time)}</option>`,
      )
  }
  const options = Array.from(
    days,
    ([day, rows]) => `<optgroup label="${e(day)}">${rows.join('')}</optgroup>`,
  ).join('')
  let change = ''
  if (ref) {
    let worse = 0,
      better = 0,
      errors = 0
    run.cases.forEach(({ status }, index) => {
      const before = run.before[index]
      if (before === 'error' || status === 'error') errors++
      else if (before !== status) status === 'passed' ? better++ : worse++
    })
    change = `<div role="status" class="checkDelta">
      <strong>Compared with ${short(ref.build)}</strong>
      <p class="small">${when(ref)}</p>
      <p>${worse} newly failing · ${better} fixed · ${run.total - better - worse - errors} unchanged</p>
      ${errors ? `<p class="attention">${label(errors)} excluded due to replay errors</p>` : ''}
      ${cmd('result-history-open', 'Clear comparison', 'cross', 'plain', false, attr(run.id))}
    </div>`
  }
  return `<div class="historyCompare">
    <label for="checkBaseline">Compare with a saved report</label>
    <div class="line"><select id="checkBaseline">${options}</select>
    ${cmd('result-history-compare', 'Compare', 'compare', 'sub', false, attr(run.id))}</div>${change}
  </div>`
}

export function confirmDeleteReport(run) {
  return dialogHTML(
    'Delete saved report?',
    `<p>Remove the report for ${e(run.title)} on build ${short(run.build)} from ${when(run)}? Saved playtests, game copies and downloaded files stay available.</p>`,
    cmd('result-history-open', 'Cancel', '', 'plain', false, backToRun(run)) +
      cmd('result-history-forget', 'Delete report', 'trash', 'danger', false, attr(run.id)),
  )
}

export function checkReport(run, canRun = false) {
  const stopped = run.status === 'stopped'
  const linked = !run.retained || run.linked
  // Keep ZIP and feedback numbering stable when bringing failures to the top.
  const priority = (index) => {
    const status = run.cases[index].status
    if (status !== 'passed') return run.before?.[index] === 'passed' ? 0 : 1
    return run.before && run.before[index] !== 'passed' ? 2 : 3
  }
  const ordered = [...run.cases.keys()].sort((a, b) => priority(a) - priority(b))
  const row = (item, index) => {
    const test = item.result
    const ok = item.status === 'passed'
    const same = test?.frame_equal ?? test?.original?.frame_equal
    const pixels = test?.initial_frame_equal && same
    const trial = test?.patched
    return `<article class="resultRow">
      <div class="line">
        <strong>Test ${index + 1}</strong>
        <span class="small">${(item.elapsed_ms / 1000).toFixed(1)}s</span>
        <strong class="line push ${ok ? 'positive' : 'attention'}">${i(ok ? 'check' : 'info', 15)}${e(statusText[item.status])}</strong>
      </div>
      ${run.before ? `<p class="small">Reference · ${e(statusText[run.before[index]])} → ${e(statusText[item.status])}</p>` : ''}
      ${item.message ? `<p class="attention">${e(item.message)}</p>` : ''}
      ${trial ? `<p>Original dash ${e(test.original.outcome)} · Patch blocked ${e(trial.blocked)} of ${e(trial.tested)}</p>` : ''}
      ${test?.observed ? `<p>${test.tested === 1 ? '1 move' : e(test.tested) + ' moves'} · Score ${e(test.observed.score)} · ${e(test.observed.outcome)}</p>` : ''}
      ${
        test?.mismatches
          ?.filter((k) => k in test.expected)
          .map(
            (k) =>
              `<p class="small">Expected ${e(k)} ${e(test.expected[k])}, got ${e(test.observed[k])}</p>`,
          )
          .join('') || ''
      }
      ${test ? `<p class="small">${pixels ? 'Both images matched' : !test.initial_frame_equal && !same ? 'Both images changed' : same ? 'Starting image changed' : 'Return image changed'}</p>` : ''}
      ${linked ? cmd(run.retained ? 'result-history-feedback' : 'result-feedback', 'Player reports', 'flag', 'plain', false, attr(run.id) + ` data-number="${index + 1}" aria-label="Player reports for test ${index + 1}"`) : ''}
    </article>`
  }
  return dialogHTML(
    stopped ? 'Tests stopped' : `${run.passed} of ${run.total} passed`,
    `<div class="resultDetail">
      <strong>${e(run.title)}</strong>
      <p class="small">Build ${short(run.build)} · ${(run.elapsed_ms / 1000).toFixed(1)}s</p>
      ${run.build !== run.recorded ? `<p class="small">Recorded on ${short(run.recorded)}</p>` : ''}
      ${run.retained ? `<p class="small">Saved · ${when(run)} · ${e(run.engine)}</p>` : ''}
      <p class="hint">${run.strict_pixels ? 'Identical pixels were required.' : 'Image changes are informational.'}</p>
      ${!linked ? '<p class="capacity">The original playtest data is unavailable. You can still compare reports and download JUnit.</p>' : ''}
      ${run.retained && linked && canRun ? cmd('result-history-rerun', 'Rerun tests…', 'play', 'sub wide', false, attr(run.id)) : ''}
      ${linked && run.batches > 1 ? cmd('result-open', 'View ' + run.batches + ' batches', 'layers', 'sub wide', false, attr(run.result_id)) : ''}
      ${
        run.retained
          ? comparison(run)
          : stopped
            ? ''
            : `<div class="saveReport">${cmd('result-history-save', 'Save report', 'layers', 'sub wide', false, attr(run.id))}
        <p class="attention" role="status" data-storage="history" hidden></p>
        <p class="hint">Keep these outcomes on this host. Unsaved reports expire on the next run, game change or restart.</p></div>`
      }
      ${stopped ? `<p class="attention">${e(run.reason)} · ${run.cases.length} of ${run.total} completed</p>` : ''}
      <div class="resultItems">${ordered.map((index) => row(run.cases[index], index)).join('')}</div>
      ${run.retained ? cmd('result-history-delete', 'Delete saved report…', 'trash', 'plain', false, attr(run.id)) : ''}
    </div>`,
    (run.retained
      ? cmd('result-history', 'History', 'back', 'plain')
      : cmd('result-back', 'Results', 'back', 'plain')) +
      (stopped
        ? ''
        : cmd(
            'result-junit',
            'Download JUnit',
            'download',
            'primary',
            false,
            attr(run.id) + (run.retained ? ' data-saved="1"' : ''),
          )),
  )
}
