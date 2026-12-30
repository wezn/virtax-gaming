import { cmd, dialogHTML, escapeHTML as e, i } from './views.js'

const pageSize = 12
const normalize = (s) => s.normalize('NFKC').toLowerCase()
const count = (n, word) => n + ' ' + word + (n === 1 ? '' : 's')
const date = (ms) => e(new Date(ms).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }))
const route = (g) =>
  g.power == null
    ? count(g.moves.length, 'move') + (g.score == null ? '' : ' · Score ' + g.score)
    : g.power + '% dash · ' + (g.outcome === 'escaped' ? 'Bypass' : 'Blocked')
const tag = (g) => `${e(g.title)} · Tick ${g.tick} · ${e(g.build.slice(0, 10))}`

// Keep the search, filters and notes inside this private dialog. Typing does
// not issue requests, update the URL or write to tab storage.
export function playerFeedback(dialog, modal, data, verdicts) {
  const groups = data.groups.map((g) => {
    const common = [g.title, g.build, g.outcome, route(g), ...g.moves].join(' ')
    const reports = g.reports.map((r) => ({
      ...r,
      text: normalize([common, r.batch, r.author, r.note, r.prompt, r.engine].join(' ')),
    }))
    return { ...g, reports }
  })
  modal(
    dialogHTML(
      'Player feedback',
      `<div class="resultDetail feedbackPanel">
        <section id="feedbackList">
          <p class="hint">Saved reports with identical inputs and frames are grouped together. Search stays in this tab.</p>
          ${data.unreadable.length ? `<p role="alert" class="capacity">Could not read ${count(data.unreadable.length, 'playtest')}. Check Results.</p>` : ''}
          <input type="search" id="feedbackSearch" aria-label="Search feedback" placeholder="Find a note, player, move or build" autocomplete="off" spellcheck="false" maxlength="240">
          <div class="feedbackFilters">
           <label>Show<select id="feedbackFilter"><option value="">All reports</option>
             <option value="notes">With notes</option>
             ${Object.entries(verdicts)
               .map(([key, text]) => `<option value="${key}">${e(text)}</option>`)
               .join('')}
           </select></label>
           <label>Sort by<select id="feedbackSort"><option value="popular">Most reports</option><option value="recent">Newest first</option></select></label>
          </div>
          <p role="status" class="small" id="feedbackCount" tabindex="-1"></p>
          <div id="feedbackMatches"></div>
        </section>
        <section id="feedbackCase" hidden></section>
      </div>`,
      cmd('result-back', 'Back to results', 'back', 'plain'),
    ),
  )
  const panel = dialog.querySelector('.feedbackPanel')
  const list = panel.querySelector('#feedbackList')
  const detail = panel.querySelector('#feedbackCase')
  const search = panel.querySelector('#feedbackSearch')
  const filter = panel.querySelector('#feedbackFilter')
  const sort = panel.querySelector('#feedbackSort')
  const summary = panel.querySelector('#feedbackCount')
  const matches = panel.querySelector('#feedbackMatches')
  let selected,
    previous,
    found = [],
    offset = 0,
    shown = 0

  function groupRow(g, index) {
    const latest = g.reports[0]
    const sample = g.reports.find((r) => r.note) || latest
    return `<button type="button" class="savedRow feedbackMatch" data-case="${index}">
     <div><strong>${e(route(g))}</strong>
     <p>${tag(g)}</p>
     <p class="feedbackSample"><bdi>${e(sample.author)}</bdi> · <bdi>${e(sample.note || sample.prompt)}</bdi></p>
     <p>${date(latest.when)}</p></div>
     <span class="tag">${count(g.reports.length, 'report')}</span>${i('arrow', 16)}</button>`
  }

  function page() {
    const total = found.reduce((n, group) => n + group.reports.length, 0)
    const end = Math.min(offset + pageSize, found.length)
    summary.textContent = found.length
      ? count(total, 'report') + ' · ' + count(found.length, 'case')
      : groups.length
        ? 'No reports match these filters.'
        : 'Save playtest results to see feedback here.'
    matches.innerHTML =
      found
        .slice(offset, end)
        .map((g, idx) => groupRow(g, offset + idx))
        .join('') +
      (found.length > pageSize
        ? `<div class="feedbackPages">
        <button type="button" class="btn sub" data-page="-1" ${offset ? '' : 'disabled'}>Previous</button>
        <span class="small">${offset + 1}–${end}</span>
        <button type="button" class="btn sub" data-page="1" ${end === found.length ? 'disabled' : ''}>Next</button></div>`
        : '')
  }

  function update() {
    const words = normalize(search.value).trim().split(/\s+/).filter(Boolean)
    found = []
    for (const g of groups) {
      const reports = g.reports.filter(
        (r) =>
          (!filter.value || (filter.value === 'notes' ? !!r.note : r.verification === filter.value)) &&
          words.every((word) => r.text.includes(word)),
      )
      if (reports.length) found.push({ ...g, reports })
    }
    found.sort(
      (a, b) =>
        (sort.value === 'popular' && b.reports.length - a.reports.length) ||
        b.reports[0].when - a.reports[0].when ||
        a.fixture.localeCompare(b.fixture),
    )
    offset = 0
    page()
  }

  function more() {
    const rows = selected.reports.slice(shown, shown + pageSize)
    detail.querySelector('.feedbackNotes').insertAdjacentHTML(
      'beforeend',
      rows
        .map(
          (r) =>
            `<article class="resultRow">
        <div class="line"><strong><bdi>${e(r.author)}</bdi></strong><span>${date(r.when)}</span></div>
        <p class="resultNote"><bdi>${e(r.note || 'No note submitted')}</bdi></p>
        <p class="small"><bdi>${e(r.prompt)}</bdi></p>
        <div class="line"><span>${e(verdicts[r.verification])}</span>
        ${cmd('result-open', 'Open playtest', 'arrow', 'plain push', false, `data-id="${e(r.batch)}"`)}</div>
      </article>`,
        )
        .join(''),
    )
    shown += rows.length
    detail.querySelector('[data-more]').hidden = shown >= selected.reports.length
  }

  function open(button) {
    previous = button
    selected = found[Number(button.dataset.case)]
    shown = 0
    const source = selected.reports[0]
    list.hidden = true
    detail.hidden = false
    detail.innerHTML = `<button type="button" class="textButton" data-matches>${i('back', 16)}Back to matches</button>
      <h3 tabindex="-1">${e(route(selected))}</h3>
      <p class="small">${tag(selected)}</p>
      ${selected.moves.length ? `<p>${selected.moves.map(e).join(' → ')}</p>` : ''}
      ${cmd(
        'result-one',
        selected.runnable ? 'Download test' : 'Download trace',
        'download',
        'primary wide',
        false,
        `data-id="${e(source.batch)}" data-number="${source.test}" data-fixture="${selected.fixture}"`,
      )}
      <p class="hint">The JSON file excludes notes and player names.</p>
      <strong>${count(selected.reports.length, 'matching report')}</strong>
      <div class="feedbackNotes"></div>
      <button type="button" class="btn sub wide" data-more>More reports</button>`
    more()
    panel.closest('.dialogBody').scrollTop = 0
    detail.querySelector('h3').focus({ preventScroll: true })
  }

  panel.addEventListener('click', (event) => {
    const b = event.target.closest('button')
    if (!b) return
    if (b.hasAttribute('data-case')) open(b)
    if (b.hasAttribute('data-page')) {
      offset += Number(b.dataset.page) * pageSize
      page()
      summary.focus()
    }
    if (b.hasAttribute('data-more')) more()
    if (b.hasAttribute('data-matches')) {
      detail.replaceChildren()
      detail.hidden = true
      list.hidden = false
      previous.focus()
    }
  })
  search.addEventListener('input', update)
  filter.addEventListener('change', update)
  sort.addEventListener('change', update)
  update()
}
