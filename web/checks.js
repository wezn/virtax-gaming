import { blank, cmd, dialogHTML, escapeHTML as e, i } from './views.js'

const short = (id) => `<span class="mono">${e(id.slice(0, 12))}</span>`
const label = (n) => (n === 1 ? '1 test' : n + ' tests')
const attr = (id) => `data-id="${e(id)}"`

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

export function checkDialog(record, state) {
  if (!record?.builds?.length || state.room || state.busy)
    throw Error('Choose a compatible build between rooms.')
  const [candidate] = record.builds
  const option = (key) => {
    const tag =
      key === record.build
        ? ' · Recorded'
        : key === state.selected
          ? ' · Open'
          : state.games?.some((game) => game.build === key && game.staged)
            ? ' · Staged'
            : ''
    return `<option value="${e(key)}">${e(key.slice(0, 12) + tag)}</option>`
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
        ${record.batches ? `<p class="small">${record.batches.length} batches · ${record.reports} reports</p>` : ''}
        <dl><div><dt>Recorded build</dt><dd>${short(record.build)}</dd></div>
          ${record.builds.length === 1 ? `<div><dt>Test build</dt><dd>${short(candidate)}</dd></div>` : ''}</dl>
        ${record.builds.length > 1 ? `<label for="testBuild">Test build</label><select id="testBuild">${record.builds.map(option).join('')}</select>` : ''}
        <p>Each test starts a fresh game. OBS stays on your current source. You can share again when the tests finish.</p>
        ${
          record.supports_pixels
            ? `<label class="strictCheck"><input type="checkbox" id="strictPixels"> Require identical start and return pixels</label>
          <p class="hint">Leave this off when comparing different renderers or changes to the artwork.</p>`
            : '<p class="hint">Replay the original dash, then check the patched gate across all 19 power settings.</p>'
        }
      </div>`,
      cmd('result-open', 'Back', 'back', 'plain', false, attr(record.id)) +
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
    cmd('result-last', 'Back to tests', 'back', 'plain', false, attr(run.id)),
  )
}

export function checkReport(run) {
  const stopped = run.status === 'stopped'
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
        <strong class="line push ${ok ? 'positive' : 'attention'}">${i(ok ? 'check' : 'info', 15)}${e({ passed: 'Passed', failed: 'Failed', error: 'Error' }[item.status])}</strong>
      </div>
      ${item.message ? `<p class="attention">${e(item.message)}</p>` : ''}
      ${trial ? `<p>Original dash ${e(test.original.outcome)} · Patch blocked ${trial.blocked} of ${trial.tested}</p>` : ''}
      ${test?.observed ? `<p>${test.tested === 1 ? '1 move' : test.tested + ' moves'} · Score ${test.observed.score} · ${e(test.observed.outcome)}</p>` : ''}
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
      ${cmd('result-feedback', 'Player reports', 'flag', 'plain', false, attr(run.id) + ` data-number="${index + 1}" aria-label="Player reports for test ${index + 1}"`)}
    </article>`
  }
  return dialogHTML(
    stopped ? 'Tests stopped' : `${run.passed} of ${run.total} passed`,
    `<div class="resultDetail">
      <strong>${e(run.title)}</strong>
      <p class="small">Build ${short(run.build)} · ${(run.elapsed_ms / 1000).toFixed(1)}s</p>
      ${run.build !== run.recorded ? `<p class="small">Recorded on ${short(run.recorded)}</p>` : ''}
      ${run.batches > 1 ? cmd('result-open', 'View ' + run.batches + ' batches', 'layers', 'sub wide', false, attr(run.result_id)) : ''}
      ${stopped ? `<p class="attention">${e(run.reason)} · ${run.cases.length} of ${run.total} completed</p>` : ''}
      <div class="resultItems">${run.cases.map(row).join('')}</div>
      <p class="hint">${run.strict_pixels ? 'Identical pixels were required.' : 'Image changes are informational.'} This report lasts until the next test run, game change or restart.</p>
    </div>`,
    cmd('result-back', 'Results', 'back', 'plain') +
      (stopped ? '' : cmd('result-junit', 'Download JUnit', 'download', 'primary', false, attr(run.id))),
  )
}
