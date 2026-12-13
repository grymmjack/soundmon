---
name: season-pack
description: Make a holiday music pack for DRAW (Christmas, Easter, Valentines, July 4th, Halloween, any year) — public-domain tunes arranged anew in eight styles, chip/FM originals, original songs with lyrics, instrumental beds; a rater artifact to pick them; the picks copied into DRAW's ASSETS/MUSIC/SEASONS/<HOLIDAY>/<YEAR>/. Use when the user asks for seasonal / holiday music, a new year's pack, or "do the Christmas music again for 2027".
---

# Season pack (soundmon → DRAW)

DRAW plays `ASSETS/MUSIC/SEASONS/<HOLIDAY>/<YEAR>/` as a playlist (DRAW's
`CORE/SEASONS-MUSIC.BM`: AUDIO › SEASONS, the menu bar's emoji). Holiday folder
names DRAW knows: `CHRISTMAS EASTER VALENTINES JULY4TH HALLOWEEN` (any other
folder plays too, from the menu, but is never "in season"). DRAW plays
`.mid .mod .xm .s3m .it .rad .ogg .mp3 .wav .flac`.

Everything is driven by **`seasons/<holiday>.json`** (the recipe) and
**`tools/season.py`**. Christmas 2026 is the finished example (README *Holiday music packs*). Read
`seasons/christmas.json` first — it is the worked
example, and its `_about` / `_tunes` / `_songs` notes explain every field.

## 1. The recipe

New holiday: copy `seasons/christmas.json` to `seasons/<holiday>.json`; set
`holiday` (DRAW's folder name, upper case), `label`, `emoji`, optionally
`theme` (rater palette: `{"bg": "...", "lead": "...", "accent": "...", "gold": "..."}`
as CSS values) and `warn`. Same holiday, new year: keep the recipe; the year
on the command line changes every take.

- **tunes** — public domain ONLY, and every entry carries `pd` (who wrote it,
  when). No `pd`, no arrangement. Melody from a source MIDI (`file`, `parts`,
  `lo`/`hi`, `bars`, `pickup`, …) or typed in (`notes`, optionally `chords`).
- **inspire_only** — in-copyright sources (and other people's modules): listed
  so the folder is accounted for, never read for notes. Their feel goes into the
  originals / songs / beds prompts instead. **Never arrange a tune still in
  copyright** — e.g. *Sleigh Ride*, *White Christmas*, *Santa Claus Is Comin' to
  Town*, *Silver Bells*, *Little Drummer Boy*, *The Christmas Song*, *Rudolph*,
  *Frosty*; for Halloween *Monster Mash*, *Ghostbusters*; anything 1930 or later
  needs checking. When unsure, it goes in `inspire_only`.
- **skipped** — public domain but not read cleanly yet (say why).
- **originals** — soundmon's composer: `mood` (`festive`/`wintry` were added
  for Christmas; add the holiday's own moods to `chip.MOODS`, `chip.MOOD_WORDS`,
  `theory.MOOD_METERS`, `theory.MOOD_KITS`, `midi.MOOD_GM`, `opl.MOOD_VOICES`,
  then run `tools/selfcheck.py`), `engines` `chip` (→ OGG + MOD) / `opl` (→ OGG + RAD).
- **songs** — ACE-Step: `style` (genre, instruments, voice), original `lyrics`
  with `[verse]`/`[chorus]`/`[bridge]`, `bpm`, `key`, `seconds`. Write new
  lyrics; never quote an existing song.
- **beds** — Stable Audio 3 instrumental prompts.

## 2. Reading a tune out of a MIDI (the slow part — do it properly)

```bash
tools/season.py <holiday> --year Y --sources DIR show          # the whole folder: read / skipped / feel / ?? (unaccounted)
tools/season.py <holiday> --year Y --sources DIR show <tune>   # that tune bar by bar: chords | melody notes
python3 arrange.py DIR/file.mid                                 # its parts: t<track>c<channel>, note counts, ranges
```

Name the melody part (`parts: ["t3"]`, `["c5"]`, `["t0c5"]`), window it (`lo`,
`hi` cut a descant or chord tones off), cut ONE pass of the tune (`bars:
[first, end]`, or `[[a,b],[c,d]]` to join a verse and a chorus) with its
`pickup` (quarters). **Check the printed notes against the tune you know** —
first phrase at least. Known traps, all met on the Christmas set:

- **Bar lines one beat off** (`shift: 1`): every bar starts on the second syllable.
- **Live-played against a click in the wrong metre** (`meter: "3/4"`,
  `stretch: 4/3`, `quantize: 0.5`): note onsets at x.07/x.83 of a beat, a 3/4
  tune in a 4/4 file. `quantize` snaps the extracted melody only — that is a
  new arrangement on a grid, which is fine; `--from-midi` playback still never
  quantizes (memory: never-quantize-midi-input).
- **Wrong key** (`key: "F minor"`): a minor tune that leans on its dominant.
- **Muddy or droning accompaniment** (`harmony: "melody"`): chords from the tune.
- **Verse that ends on the dominant** (`end_home: false`).
- **Tempo** (`tempo: [slow, quick]`, the felt beat per minute: a quarter in x/4,
  a dotted quarter in 6/8 and 3/8). Give EVERY tune one: the tune owns its
  tempo and each style only leans inside it (cathedral slowest, sleigh ride
  quickest). Without it a lullaby inherits a style's speed - Silent Night ran
  at 117 dotted quarters a minute as a sleigh ride. Christmas 2026's ranges are
  a good reference for hymns (≈66–96), carols in 3 (≈88–128) and dances
  (≈100–168).
- **Melody split over channels / under ornaments**: type it in (`notes`) with
  its `chords`; `parse_notes` checks every bar adds up.

## 3. Make it all

```bash
D=~/soundmon-gallery/seasons/<HOLIDAY>/<Y>
# GPU first (long): songs ~25 s each, beds ~20 s each on rtx. rtx must run --force-fp32 for beds.
setsid tools/season.py <holiday> --year Y --server rtx songs beds > $D/gpu-run.log 2>&1 &
tools/season.py <holiday> --year Y --sources DIR -j 8 derive compose
tools/season.py <holiday> --year Y -j 8 previews      # every candidate -> previews/<id>.mp3, levelled
tools/season.py <holiday> --year Y rater               # $D/rater/: index.html + p/*.mp3
```

Every step skips what exists; delete a file to remake it.

**Measure before publishing** (you cannot hear it — AGENTS.md): length (nothing
cut at 60 s: `--from-midi` reads only `--seconds` of a file, season.py passes
600), peak, spectral flatness (music < 0.3, static ≈ 0.4+), and the
`⚠ … WITHOUT --force-fp32` line in `beds.log`. A box without fp32 renders SA3
beds as static; if it says so, pass `--warn "…"` to `rater` or remake the beds.

## 4. The rater

Publish `$D/rater/` with `publish_files`: index.html + every `p/*.mp3`. One
call takes at most 64 MiB, so split the mp3s into ~58 MB batches (the first call
creates the artifact, the rest patch it, each with the last `version` as
`base_version`). Then `declare_capabilities` with
`{"db": {"rules": [{"path": "", "read": "view", "write": "owner"}]}}`.
Christmas 2026 was 154 previews, 207 MB, 4 calls. Ratings are documents
`ratings/<candidate id>` = `{rating: 1..5}`; read them with `db_list` on the
artifact's slug (collection `ratings`).

## 5. Into DRAW

Read the ratings (`db_list`, collection `ratings`) or take the JSON the user
pastes from the rater, write it to a file `{id: rating}` and:

```bash
tools/season.py <holiday> --year Y promote picks.json --to ~/git/DRAW/ASSETS/MUSIC/SEASONS   # 4+ stars by default (--min-rating)
```

The picks are kept as `seasons/picks/<holiday>-<Y>.json` (the pack's record —
commit it with the recipe), and a README listing every file is written into the
pack folder. `promote` with no file reads that record again, so
`tools/season.py <holiday> --year Y --server rtx all promote` remakes a whole
pack. Files land in `SEASONS/<HOLIDAY>/<Y>/` named by title (`Silent Night - Cathedral.mid`,
`Jingle Gallop (NES 2A03).ogg`). Don't commit
DRAW — tell the user what landed; DRAW's working tree is theirs.
