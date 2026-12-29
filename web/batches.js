import { cmd, dialogHTML, escapeHTML as e, i } from './views.js'
import { checkOption } from './checks.js'

const limit = 64
const short = (id) => `<span class="mono">${e(id.slice(0, 12))}</span>`
const description = (r) => {
  const when = new Date(r.saved).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
  return `<span><strong>${e(r.prompt)}</strong><span class="small">${e(when)} · ${r.reports === 1 ? '1 report' : r.reports + ' reports'} · ${short(r.id)}</span></span>`
}

export function sameBuild(record, catalogue) {
  return (catalogue?.sets || []).filter((r) => r.runnable && r.build === record.build)
}

export function batchPicker(dialog, modal, current, records) {
  const chosen = new Set(current.id.split(','))
  const inputs = records.map(
    (record) =>
      `<label class="batchRow"><input type="checkbox" value="${e(record.id)}" ${chosen.has(record.id) ? 'checked' : ''}>${description(record)}</label>`,
  )
  modal(
    dialogHTML(
      'Combine test batches',
      `<div class="resultDetail">
      <strong>${e(current.title)}</strong><p class="small">Recorded on build ${short(current.build)}</p>
      <p class="hint">Choose 2–64 batches from this build. The suite can contain up to 64 distinct tests. Your saved batches stay separate.</p>
      <div class="line batchActions"><strong role="status" id="batchCount"></strong>
      ${records.length <= limit ? '<button type="button" id="toggleBatches" class="btn plain push"></button>' : ''}</div>
      <div id="pickBatches">${inputs.join('')}</div>
    </div>`,
      cmd('result-open', 'Back', 'back', 'plain', false, `data-id="${e(current.id)}"`) +
        cmd('result-preview', 'Review suite', 'layers', 'primary', true),
    ),
  )
  const list = dialog.querySelector('#pickBatches')
  const toggle = dialog.querySelector('#toggleBatches')
  const submit = dialog.querySelector('[data-do="result-preview"]')
  const boxes = [...list.querySelectorAll('input')]
  function update() {
    const selected = boxes.filter((box) => box.checked)
    submit.disabled = selected.length < 2 || selected.length > limit
    submit.dataset.id = selected.map((box) => box.value).join(',')
    dialog.querySelector('#batchCount').textContent = selected.length + ' of ' + boxes.length + ' selected'
    if (toggle) toggle.textContent = selected.length === boxes.length ? 'Clear all' : 'Select all'
  }
  list.addEventListener('change', update)
  if (toggle)
    toggle.addEventListener('click', () => {
      const all = boxes.every((box) => box.checked)
      for (const box of boxes) box.checked = !all
      update()
    })
  update()
}

export function suiteDetail(record, state) {
  return dialogHTML(
    'Combined tests',
    `<div class="resultDetail">
      <strong>${e(record.title)}</strong><p class="small">Recorded on build ${short(record.build)}</p>
      <dl class="metricsRow">
        <div><dt>Batches</dt><dd>${record.batches.length}</dd></div>
        <div><dt>Reports</dt><dd>${record.reports}</dd></div>
        <div><dt>Distinct tests</dt><dd>${record.tests}</dd></div>
      </dl>
      <p class="hint">Overlapping saves count each submission once. Matching submissions share one test. Downloads exclude player names and notes.</p>
      <div id="resultBuilds">${checkOption(record, state)}</div>
      ${cmd('result-combine', 'Change selection…', 'layers', 'sub wide')}
      <div class="resultItems">${record.batches.map((r) => `<button type="button" class="batchRow" data-do="result-open" data-id="${e(r.id)}">${description(r)}${i('arrow', 16)}</button>`).join('')}</div>
    </div>`,
    cmd('result-back', 'Results', 'back', 'plain') +
      cmd('result-download', 'Download tests', 'download', 'primary', false, `data-id="${e(record.id)}"`),
  )
}
