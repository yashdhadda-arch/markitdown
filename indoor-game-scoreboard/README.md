# Indoor Game Scoreboard

A tiny round-by-round points tracker for an indoor game with 15 players.

Single file, no build step, no dependencies, no server — open
[`index.html`](index.html) in any browser (double-click it, or serve the folder
with `python3 -m http.server`).

## What it does

- **15 players by default**, names editable in place (click a name on the
  leaderboard and type). `+ Player` / `− Player` adjusts the roster between 2
  and 30.
- **Round entry** — one box per player with `−` / `+` steppers for quick ±1
  scoring. Type a number, press `Enter` to jump to the next player; `Enter` on
  the last player saves the round. Negative scores are allowed; blanks count
  as 0.
- **Live leaderboard** — running totals, standard competition ranking (ties
  share a place: 1, 1, 3), medal colours for the top three, and each player's
  last-round change.
- **Round history** — full grid of every round with column totals. Click any
  cell to correct a score; delete a whole round with its `Delete` button.
  `Undo last round` pulls the most recent round back into the entry form.
- **Export CSV** downloads the whole grid, and **Reset** clears everything.

Scores are saved to the browser's `localStorage` after every keystroke, so
closing the tab or reloading mid-game loses nothing. The data is per-browser
and per-device — there's no sync between phones.
