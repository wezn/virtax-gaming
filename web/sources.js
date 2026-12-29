import { cmd, dialogHTML, escapeHTML as e } from './views.js'

// Bind confirmation to the room, game and exact frame that the creator saw.
export function sourceChoice(state, button, library) {
  const { which, id } = button.dataset
  const undo = which === 'undo'
  const takeover = which === 'view'
  const item = undo
    ? state.previous
    : takeover && state.use_view
      ? { frame: state.inspection.sha, tick: state.inspection.tick }
      : library?.runs.find((run) => run.id === id)?.sources?.find((x) => x.which === which)
  if (!item || state.archived || !state.source)
    throw Error('This moment is no longer available. Check the current game.')
  const data = {
    op: undo ? 'undo-source' : takeover ? 'use-view' : 'use-save',
    id: takeover ? state.focus : id,
    which,
    source: state.source.sha,
    version: state.source_version,
    frame: item.frame,
    room: state.room?.access?.id,
  }
  const name = undo
    ? 'your previous source'
    : takeover
      ? 'this takeover'
      : which === 'run'
        ? 'the saved return'
        : 'the saved start'
  const room = state.room
    ? 'People in the current room keep playing from the original start. End that room to share the new source.'
    : 'Choose Share with chat when you are ready to open a room.'
  const action = undo ? 'Undo switch' : 'Use as source'
  return {
    data,
    html: dialogHTML(
      undo ? 'Restore the previous source?' : 'Change the source game?',
      `<p>Switch from tick ${state.source.tick} to ${name} at tick ${e(item.tick)}. <strong>The new game will be visible in OBS.</strong> Notes stay private.</p>
       <p>${room}</p>
       <p class="hint">${undo ? 'This will discard progress on your current source.' : 'You can undo this switch until you restart, switch again or stop the studio.'}</p>`,
      cmd('close', 'Cancel', '', 'plain') +
        cmd('source-confirm', action, undo ? 'reset' : 'play', 'primary'),
    ),
  }
}
