import { cmd, dialogHTML, escapeHTML as e, i } from './views.js'

function identity(game) {
  return `<strong>${e(game.title)}</strong>
    <span class="small">Build <span class="mono">${e(game.build.slice(0, 12))}</span>${game.default ? ' · Default' : game.staged ? ' · Staged' : ''}</span>`
}

export function chooseGame(state) {
  const cards = state.games.map((game) => {
    const active = game.build === state.selected
    return `<button class="gameChoice" type="button" data-do="game-details" data-build="${e(game.build)}" ${active ? 'disabled' : ''}>
        <span>${identity(game)}</span>
        ${active ? `<span class="line positive">${i('check', 16)}Open</span>` : i('arrow', 19)}
      </button>`
  })
  return dialogHTML(
    'Choose a game',
    `<div class="gameChoices">${cards.join('')}</div>
    <p class="hint">Stage a trusted build on the host with <code>./ptm stage-game DIRECTORY</code>. Switching games keeps the lobby and OBS links.</p>`,
  )
}

export function gameDetails(state, build) {
  const next = state.games?.find((item) => item.build === build)
  if (!next || state.room || build === state.selected)
    throw Error('Choose an available game between rooms.')
  return {
    data: {
      op: 'switch-game',
      build,
      source: state.source.sha,
      version: state.source_version,
      tick: state.source.tick,
    },
    html: dialogHTML(
      'Start a new game?',
      `<div class="gameSummary">${identity(next)}
        <p>${next.controls.map(e).join(' · ')}</p>
        <p class="hint">${next.replay ? 'Supports replay tests' : 'Input traces only'}</p></div>
       <p>Starting this game discards the current position in ${e(state.game?.title || 'Neon Quay')}${state.previous ? ' and its undo point' : ''}. Your saved runs and results stay on disk.</p>
       <p><strong>OBS will show the new game as soon as it is ready.</strong></p>`,
      cmd('games', 'Back', 'back', 'plain') + cmd('game-confirm', 'Start game', 'play', 'primary'),
    ),
  }
}
