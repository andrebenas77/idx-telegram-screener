# history.csv: gaps and backfills

`data/history.csv` gets one block of rows per weekday run, labelled with the run date (the 07:00
WIB run on day D counts the ~30 h of chatter before it). The board counts ages in **sessions**,
meaning distinct dates in this file, not calendar days. So a missing date is not a session with zero
posts: it simply isn't there, and the sessions either side of it count as consecutive.

## December 2026: andrev2 outage

The VPS (andrev2) ran its last job on 14 Dec 2026 at 07:07 WIB, then went down in Biznet's
ransomware incident. Laptop rebuilds kept the boards going, but they restored `history.csv`
afterwards, so the file stopped at 2026-12-14. Rows were backfilled on 21 Dec 2026 with
`scripts/backfill_history.py`, from the rebuilds' own mentions files:

| label | rows | posts | source file in `build/` | chatter window (WIB) | prices |
|---|---|---|---|---|---|
| 2026-12-15 | none | none | **no data exists** (gap, left empty) | n/a | n/a |
| 2026-12-16 | 45 | 97 | `mentions-2026-12-16.json` | 15 Dec 12:20 to 16 Dec 18:20 | 16 Dec close |
| 2026-12-17 | 55 | 128 | `mentions-2026-12-17.json` | 16 Dec 03:38 to 17 Dec 09:38 | 16 Dec close |
| 2026-12-18 | 45 | 97 | `mentions-2026-12-19.json` | 18 Dec 01:42 to 19 Dec 07:42 | 18 Dec close |

The windows do not tile the way the 07:00 runs would have, so read the outage week loosely:

- **15 Dec is a gap.** Nothing was captured, so themes running through it are one session younger
  than they really are, and its chatter (14 Dec 07:00 to 15 Dec 12:20) is lost.
- **16 and 17 Dec overlap** by about 15 h (16 Dec 03:38 to 18:20), so that stretch counts twice.
- **17 Dec 09:38 to 18 Dec 01:42 is not counted anywhere.** That includes 17 Dec's session hours.
- **The 19 Dec rebuild is filed as 2026-12-18.** It ran on a Saturday, the box never runs on a
  weekend, and its window and close are Friday 18 Dec's.

Re-counting those windows exactly needs a Telethon re-read with `fetch_mentions.py --since` and
`--date`. That was not done.

## Later laptop rebuilds

Until andre-bot-2 runs the 07:00 job, the weekday laptop fallback keeps writing
`build/mentions-<date>.json` and restoring `history.csv`. Before the box takes over, backfill those
too (2026-12-21 already exists), dry run first:

```
py -3.12 scripts/backfill_history.py --dry-run build/mentions-2026-12-21.json
py -3.12 scripts/backfill_history.py build/mentions-2026-12-21.json
```

The script refuses weekend labels, refuses to overwrite a date that already has different rows
(unless `--replace`), and skips rows that are already there.
