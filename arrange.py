#!/usr/bin/env python3
"""Arrange a tune anew: its melody and harmony out of a MIDI file, written back
as a fresh General MIDI arrangement in a named style.

WHY THIS EXISTS

`--from-midi` plays a file AS SEQUENCED: every note, every part, the
sequencer's own arrangement. That is right for your own MIDI and wrong for
somebody else's, because a sequence is an arrangement and an arrangement is
somebody's work, even when the tune under it is three hundred years old.

This module keeps only what belongs to the tune (the melody line, the chords
under it, the metre) and throws the rest away. Everything audible in the result
(the instruments, the accompaniment figure, the bass line, the drums, the
intro, the key change, the ending) is written here, by a style. That makes it
the tool for seasonal packs built from public-domain carols, hymns and folk
songs: the sources only have to have the right tune in them.

WHAT IT DOES NOT DO

It does not judge copyright. A tune written in 1934 is still somebody's,
whatever this module does to its arrangement. The season recipe marks each
source `pd`; only those are arranged (tools/season.py enforces it).

THE MELODY IS NAMED, NOT GUESSED

Which part carries the tune is a TABLE entry in the recipe (`parts`, `lo`,
`hi`), not inference. Sequencers bury it in a piano right hand, double it, pass
it between channels from verse to verse, or put a descant over it; every
heuristic tried picked the wrong part on at least one of twelve carols. Look at
`tools/season.py show` output, name the part, check the printed notes against
the tune you know.

Stdlib only at import time, like every engine module (the GUI imports them).
"""
import os
import struct

import midi as _midi
import theory

NOTE_NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
TPB = 480

# --- reading -------------------------------------------------------------------


def parse_parts(path):
    """A MIDI file split into parts: {(track, channel): {name, notes}}.

    midi.parse() merges tracks, which loses exactly the thing that tells a
    melody from its accompaniment, so each track is parsed as a one-track file
    of its own through the same parser (the conductor track's tempo map comes
    from the whole-file parse)."""
    with open(path, "rb") as fh:
        data = fh.read()
    _notes, drums, tpb, tempo_map, timesig = _midi.parse(path)
    hlen = struct.unpack(">I", data[4:8])[0]
    _fmt, ntrks, div = struct.unpack(">HHH", data[8:14])
    parts = {}
    pos = 8 + hlen
    for k in range(ntrks):
        if pos + 8 > len(data) or data[pos:pos + 4] != b"MTrk":
            break
        tlen = struct.unpack(">I", data[pos + 4:pos + 8])[0]
        chunk = data[pos:pos + 8 + tlen]
        pos += 8 + tlen
        name = ""
        i = chunk.find(b"\xff\x03")
        if i >= 0 and i + 3 <= len(chunk):
            n = chunk[i + 2]
            if n < 0x80:
                name = chunk[i + 3:i + 3 + n].decode("latin-1", "replace").strip()
        sub = b"MThd" + struct.pack(">IHHH", 6, 1, 1, div) + chunk
        try:
            notes, _d, _t, _m, _s = _midi._parse(sub)
        except (IndexError, struct.error):
            continue
        for x in notes:
            parts.setdefault((k, x[4]), {"name": name, "notes": []})["notes"].append(x)
    return parts, drums, tpb, tempo_map, timesig


def _match_part(key, spec):
    """'t3' = track 3, 'c5' = channel 5, 't0c5' = both."""
    t, c = key
    s = spec.lower()
    want_t = want_c = None
    if s.startswith("t"):
        num = ""
        j = 1
        while j < len(s) and s[j].isdigit():
            num += s[j]
            j += 1
        want_t = int(num)
        s = s[j:]
    if s.startswith("c"):
        want_c = int(s[1:])
    return (want_t is None or want_t == t) and (want_c is None or want_c == c)


def median_tempo(tempo_map, end_tick):
    """Duration-weighted median tempo in quarter-note bpm. A sequenced rubato
    (28 tempo events in one file) has no single 'first' tempo worth trusting."""
    spans = []
    for i, (tk, us) in enumerate(tempo_map):
        nxt = tempo_map[i + 1][0] if i + 1 < len(tempo_map) else max(end_tick, tk + 1)
        if nxt > tk:
            spans.append((60_000_000.0 / us, nxt - tk))
    if not spans:
        return 120.0
    spans.sort()
    half = sum(w for _, w in spans) / 2.0
    acc = 0
    for bpm, w in spans:
        acc += w
        if acc >= half:
            return bpm
    return spans[-1][0]


class Tune:
    """A tune reduced to what is the tune's: melody, chords, metre, key.

    Times are in QUARTER NOTES from the first bar of the passage, so tempo
    lives in one number and every arrangement can choose its own."""

    def __init__(self):
        self.melody = []        # (start_q, dur_q, pitch)
        self.chords = []        # (start_q, dur_q, root_pc, quality)
        self.beats, self.unit = 4, 4
        self.bpm = 120.0
        self.tempo = None       # (slow, fast): the felt beat's natural range, per minute
        self.bars = 0
        self.tonic, self.mode = 0, "major"
        self.title = ""

    @property
    def bar_q(self):
        return self.beats * 4.0 / self.unit

    @property
    def pulse_q(self):
        """The felt beat: a quarter in x/4, a dotted quarter in 6/8, 9/8, 12/8
        and 3/8 (one-in-a-bar)."""
        if self.unit == 8 and self.beats % 3 == 0:
            return 1.5
        if self.unit == 8:
            return 0.5
        return 4.0 / self.unit

    @property
    def compound(self):
        return self.unit == 8 and self.beats % 3 == 0

    @property
    def length_q(self):
        return self.bars * self.bar_q

    def chord_at(self, q):
        cur = self.chords[0] if self.chords else (0, 0, self.tonic, "maj")
        for c in self.chords:
            if c[0] <= q + 1e-6:
                cur = c
            else:
                break
        return cur

    def scale(self):
        return theory.SCALES["major" if self.mode == "major" else "harmonic"]


def skyline(notes, lo=0, hi=127, tol_q=0.12, tpb=480):
    """The top line: at each onset, the highest note in [lo, hi]; each note
    ends where the next begins (a melody is one voice)."""
    pts = sorted((n for n in notes if lo <= n[2] <= hi),
                 key=lambda n: (n[0], -n[2]))
    out = []
    tol = tol_q * tpb
    for n in pts:
        if out and n[0] - out[-1][0] <= tol:
            continue
        out.append(list(n))
    for a, b in zip(out, out[1:]):
        a[1] = min(a[1], b[0])
    return [tuple(x) for x in out if x[1] - x[0] > 0.05 * tpb]


# Chord templates: intervals over the root, and a small preference so a plain
# triad wins a tie (the accompaniment adds colour by style, not by analysis).
CHORDS = {
    "maj": ((0, 4, 7), 0.0), "min": ((0, 3, 7), 0.0),
    "dom7": ((0, 4, 7, 10), 0.08), "min7": ((0, 3, 7, 10), 0.10),
    "dim": ((0, 3, 6), 0.15), "sus4": ((0, 5, 7), 0.20),
}

# Krumhansl-Kessler key profiles.
_KK_MAJ = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
_KK_MIN = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)


def find_key(weights):
    """(tonic_pc, 'major'|'minor') by profile correlation."""
    def corr(a, b):
        ma, mb = sum(a) / 12.0, sum(b) / 12.0
        num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
        da = sum((x - ma) ** 2 for x in a) ** 0.5
        db = sum((y - mb) ** 2 for y in b) ** 0.5
        return num / (da * db) if da and db else 0.0
    best = (-2, 0, "major")
    for t in range(12):
        rot = [weights[(t + i) % 12] for i in range(12)]
        for prof, mode in ((_KK_MAJ, "major"), (_KK_MIN, "minor")):
            c = corr(rot, prof)
            if c > best[0]:
                best = (c, t, mode)
    return best[1], best[2]


def _chord_scores(w, bass_pc):
    out = []
    for root in range(12):
        for q, (iv, pen) in CHORDS.items():
            tones = {(root + i) % 12 for i in iv}
            inside = sum(w[p] for p in tones)
            outside = sum(w[p] for p in range(12) if p not in tones)
            s = inside - 0.6 * outside - pen * (sum(w) or 1)
            if bass_pc is not None:
                if bass_pc == root:
                    s += 0.35 * (sum(w) or 1) / 4
                elif bass_pc in tones:
                    s += 0.10 * (sum(w) or 1) / 4
            out.append((s, root, q))
    out.sort(reverse=True)
    return out


def key_chords(tonic, mode):
    """The chords an arrangement may use in this key: the diatonic triads,
    the dominant seventh, and the secondary dominants (V of ii, IV, V, vi).
    Free choice over all 72 chords followed every passing tone of a sequenced
    accompaniment (Eb7 for one chromatic neighbour note in G major); in a
    carol, the harmony is almost always in this list."""
    if mode == "major":
        sc = theory.SCALES["major"]
        quals = ["maj", "min", "min", "maj", "maj", "min"]   # I ii iii IV V vi
    else:
        sc = theory.SCALES["minor"]
        quals = ["min", None, "maj", "min", "maj", "maj", "maj"]  # i - III iv V VI VII
    out = {}
    for deg, q in enumerate(quals):
        if q is None:
            continue
        root = (tonic + sc[deg]) % 12
        out[(root, q)] = 0.0
    dom = (tonic + 7) % 12
    out[(dom, "maj")] = 0.0
    out[(dom, "dom7")] = 0.0
    # secondary dominants: a little dearer, so they win only when the notes say so
    for deg in ((1, 3, 4, 5) if mode == "major" else (3, 5)):
        target = (tonic + sc[deg]) % 12
        out.setdefault(((target + 7) % 12, "dom7"), 0.12)
        out.setdefault(((target + 7) % 12, "maj"), 0.12)
    out[(tonic, "maj" if mode == "major" else "min")] = -0.05   # home, a touch cheaper
    return out


def chord_rhythm(tune):
    """How often the harmony may change: half a bar in 4/4, 6/8, 12/8 and 6/4;
    a bar in 2/4, 3/4 and 3/8 (a hymn changes per beat, an arrangement that
    follows every one sounds like it is guessing)."""
    if tune.beats in (4, 12, 6):
        return tune.bar_q / 2
    return tune.bar_q


def harmonize(tune, notes_q, melody_weight=0.5, end_home=True):
    """Chords from every non-melody note (and the melody, lightly), at the
    chord rhythm, chosen from the key's own chords, held while the previous
    chord still fits nearly as well."""
    step = chord_rhythm(tune)
    allowed = key_chords(tune.tonic, tune.mode)
    nslots = int(round(tune.length_q / step))
    chords = []
    prev = None
    for i in range(nslots):
        a, b = i * step, (i + 1) * step
        w = [0.0] * 12
        lowest = None
        for (s, d, p, is_mel) in notes_q:
            e = s + d
            ov = min(b, e) - max(a, s)
            if ov <= 0:
                continue
            # the start of the slot speaks louder than its passing tones
            early = 1.5 if s <= a + 0.25 * step else 1.0
            w[p % 12] += ov * early * (melody_weight if is_mel else 1.0)
            if not is_mel and s <= a + 0.25 * step and (lowest is None or p < lowest):
                lowest = p
        tot = sum(w)
        if tot == 0:
            if prev:
                chords.append([a, step, prev[0], prev[1]])
            continue
        sc = [(s - allowed[(r, q)] * tot, r, q) for s, r, q in
              _chord_scores(w, None if lowest is None else lowest % 12)
              if (r, q) in allowed]
        sc.sort(reverse=True)
        best = sc[0]
        if prev:
            keep = next((s for s, r, q in sc if (r, q) == prev), None)
            if keep is not None and keep >= best[0] - 0.10 * tot:
                best = (keep, prev[0], prev[1])
        prev = (best[1], best[2])
        if chords and (chords[-1][2], chords[-1][3]) == prev:
            chords[-1][1] += step
        else:
            chords.append([a, step, prev[0], prev[1]])
    if chords and end_home:
        # a tune ends at home
        home = (tune.tonic, "maj" if tune.mode == "major" else "min")
        last = chords[-1]
        chords[-1] = [last[0], last[1], home[0], home[1]]
    return [tuple(c) for c in chords]


def harmonize_melody(tune):
    """Chords for a bare melody (no accompaniment in the source), at the chord
    rhythm, from the key's own chords (secondary dominants included, so a
    phrase that leans into the dominant's key gets one). A melody note a
    semitone from a chord tone is a clash, and costs far more than a note
    merely outside the chord: Deck the Halls' B natural under a Bb chord."""
    allowed = key_chords(tune.tonic, tune.mode)
    func = {tune.tonic: 0.3, (tune.tonic + 5) % 12: 0.2, (tune.tonic + 7) % 12: 0.25}
    step = chord_rhythm(tune)
    out = []
    n = int(round(tune.length_q / step))
    for i in range(n):
        a, b = i * step, (i + 1) * step
        w = [0.0] * 12
        for s, d, p in tune.melody:
            ov = min(b, s + d) - max(a, s)
            if ov > 0:
                w[p % 12] += ov * (1.5 if abs(s - a) < 1e-3 else 1.0)
        tot = sum(w) or 1.0
        best = None
        for (root, q), cost in allowed.items():
            tones = {(root + x) % 12 for x in CHORDS[q][0]}
            inside = sum(w[p] for p in tones)
            outside = sum(w[p] for p in range(12) if p not in tones)
            clash = sum(w[p] for p in range(12) if p not in tones and
                        ((p + 1) % 12 in tones or (p - 1) % 12 in tones) and
                        any((p - t) % 12 in (1, 11) for t in tones if (t - root) % 12 in (0, 4, 3, 7)))
            # With only a melody to go on, colour needs strong evidence: a
            # seventh or a secondary dominant is three times dearer here than in
            # source analysis (it took every passing note as one).
            extra = 3 * cost + (0.15 if len(CHORDS[q][0]) == 4 else 0.0)
            sc = inside - 0.5 * outside - 0.9 * clash + (func.get(root, 0) - extra
                                                        - CHORDS[q][1]) * tot
            if i == 0 and (root, q) == (tune.tonic, "maj" if tune.mode == "major" else "min"):
                sc += 1.0 * tot
            if i == n - 1 and (root, q) == (tune.tonic, "maj" if tune.mode == "major" else "min"):
                sc += 2.0 * tot
            if out and (out[-1][2], out[-1][3]) == (root, q):
                sc += 0.08 * tot                       # hold rather than flicker
            if best is None or sc > best[0]:
                best = (sc, root, q)
        if out and (out[-1][2], out[-1][3]) == (best[1], best[2]):
            out[-1][1] += step
        else:
            out.append([a, step, best[1], best[2]])
    return [tuple(c) for c in out]


def extract(path, parts=None, lo=48, hi=96, bars=None, pickup=0.0, transpose=0,
            harmony="source", title="", key=None, shift=0.0, meter=None,
            stretch=1.0, quantize=None, end_home=True):
    """Read one passage of a tune from a MIDI file.

    parts    which parts carry the melody: ['t3'] / ['c5'] / ['t0c5', ...];
             None = the skyline of everything (fine for a plain hymn setting)
    lo, hi   the melody's pitch window, to cut a descant off the top and
             chord tones off the bottom
    bars     [first, end) bars of ONE pass of the tune, counted from 0 in the
             source's own metre, or a list of such ranges joined in order
             (verse from one place, chorus from another); None = whole file
    pickup   quarters of anacrusis before `first` that belong to the tune
    harmony  'source' (analyse the other parts) or 'melody' (harmonize the bare
             tune: for a source that is only a melody, or a muddy one)
    shift    quarters to move the source by before counting bars
    meter    "3/4" etc. when the file's time signature is not the music's
    stretch  file quarters -> real quarters, when the file's beat is not the
             music's (a 3/4 tune played live against a 4/4 click at 120:
             each real beat is 0.75 file quarters, stretch 1/0.75)
    end_home False for a passage that ends on the dominant (a verse cut
             before its refrain): the next pass, or the ending, resolves it
    quantize snap the MELODY to this grid (quarters, 0.25 = 16ths) - only for
             a source played in live and never quantized. This is a new
             arrangement on a grid, not --from-midi playback, which never
             quantizes (that rule is about playing a file as written).
    key      "F minor" etc. when detection gets it wrong (a minor tune that
             leans on its dominant reads as the dominant's key)
    """
    pmap, _drums, tpb, tempo_map, timesig = parse_parts(path)
    t = Tune()
    t.title = title or os.path.splitext(os.path.basename(path))[0]
    t.beats, t.unit = timesig
    if meter:
        b, u = meter.split("/")
        t.beats, t.unit = int(b), int(u)
    allnotes = [n for p in pmap.values() for n in p["notes"]]
    if not allnotes:
        raise ValueError(f"{path}: no notes")
    end_tick = max(n[1] for n in allnotes)
    t.bpm = median_tempo(tempo_map, end_tick) * stretch
    bar_t = tpb * t.bar_q
    sel = [n for k, p in pmap.items() for n in p["notes"]
           if parts is None or any(_match_part(k, s) for s in parts)]
    if stretch != 1.0:
        sel = [(int(n[0] * stretch), int(n[1] * stretch)) + tuple(n[2:]) for n in sel]
        allnotes = [(int(n[0] * stretch), int(n[1] * stretch)) + tuple(n[2:]) for n in allnotes]
        end_tick = int(end_tick * stretch)
    if not sel:
        raise ValueError(f"{path}: no notes in parts {parts}")
    # `shift` moves the source against its own bar lines: a sequence whose
    # downbeats fall on beat 4 of the file's bars (a pickup entered as if it
    # were a downbeat) is shift=+1.
    sh = int(round(shift * tpb))
    if sh:
        sel = [(n[0] + sh, n[1] + sh) + tuple(n[2:]) for n in sel]
        allnotes = [(n[0] + sh, n[1] + sh) + tuple(n[2:]) for n in allnotes]
        end_tick += sh
    mel = skyline(sel, lo, hi, tpb=tpb)
    if quantize:
        g = quantize * tpb
        snapped = []
        for n in mel:
            a = int(round(n[0] / g) * g)
            e = max(a + int(g), int(round(n[1] / g) * g))
            snapped.append((a, e) + tuple(n[2:]))
        # two notes snapped onto one onset: keep the first (the higher one won the skyline)
        mel = []
        for n in snapped:
            if mel and n[0] <= mel[-1][0]:
                continue
            mel.append(n)
        for i in range(len(mel) - 1):
            if mel[i][1] > mel[i + 1][0]:
                mel[i] = (mel[i][0], mel[i + 1][0]) + tuple(mel[i][2:])
    ranges = bars or [(0, int(end_tick / bar_t) + 1)]
    if isinstance(ranges[0], int):
        ranges = [tuple(ranges)]
    pk = pickup * tpb
    t.bars = sum(e - f for f, e in ranges)
    mel_ids = {(n[0], n[2]) for n in mel}
    notes_q = []
    w = [0.0] * 12
    t.melody = []
    out_q = 0.0
    # Several ranges join into one pass (verse + chorus from different places);
    # each keeps the pickup before it and leaves the one at its end.
    for first, end in ranges:
        t0, t1 = first * bar_t, end * bar_t
        for s, e, p, *_ in mel:
            if t0 - pk - 1 <= s < t1 - pk - 1:
                t.melody.append((out_q + (s - t0) / tpb, (e - s) / tpb, p + transpose))
        for n in allnotes:
            s, e = n[0], n[1]
            if e <= t0 or s >= t1:
                continue
            sq = out_q + (max(s, t0) - t0) / tpb
            dq = (min(e, t1) - max(s, t0)) / tpb
            notes_q.append((sq, dq, n[2] + transpose, (n[0], n[2]) in mel_ids))
            w[(n[2] + transpose) % 12] += dq
        out_q += (end - first) * t.bar_q
    t.melody.sort()
    # The last note may run past the passage; a tune's final note ends with it.
    t.melody = [(s, min(d, t.length_q - s), p) for s, d, p in t.melody if s < t.length_q]
    for i in range(len(t.melody) - 1):
        s, d, p = t.melody[i]
        t.melody[i] = (s, min(d, t.melody[i + 1][0] - s), p)
    if t.melody:
        # A tune ends on its tonic far more often than not: the last note is
        # evidence the profile match alone misses (Greensleeves' long C-major
        # dominants read as C minor).
        w[t.melody[-1][2] % 12] += 0.25 * sum(w)
    t.tonic, t.mode = find_key(w)
    if key:
        r, m = key.split()
        t.tonic = theory_pc(r)
        t.mode = "minor" if m.lower().startswith("min") else "major"
    if harmony == "melody":
        t.chords = harmonize_melody(t)
    else:
        t.chords = harmonize(t, notes_q, end_home=end_home)
    return t


def parse_chords(text, tune):
    """'F | F | C7 F | ...': one token per chord, each bar split evenly among
    its tokens. Symbols: F, Fm, F7, Fm7, Fdim, Fsus4 (sharps and flats both)."""
    out = []
    bars = [b.split() for b in text.split("|")]
    for i, toks in enumerate(bars):
        if not toks:
            continue
        d = tune.bar_q / len(toks)
        for j, tok in enumerate(toks):
            m = len(tok) > 1 and tok[1] in "#b" and 2 or 1
            root, suf = theory_pc(tok[:m]), tok[m:]
            q = {"": "maj", "m": "min", "7": "dom7", "m7": "min7", "dim": "dim",
                 "sus4": "sus4", "sus": "sus4"}.get(suf)
            if q is None:
                raise ValueError(f"{tune.title}: chord {tok!r} (bar {i + 1}) is not one of "
                                 f"X Xm X7 Xm7 Xdim Xsus4")
            st = i * tune.bar_q + j * d
            if out and (out[-1][2], out[-1][3]) == (root, q):
                out[-1][1] += d
            else:
                out.append([st, d, root, q])
    if len([b for b in bars if b]) != tune.bars:
        raise ValueError(f"{tune.title}: {len([b for b in bars if b])} bars of chords "
                         f"for {tune.bars} bars of tune")
    return [tuple(c) for c in out]


def parse_notes(text, meter="4/4", pickup=0.0, key=None, title="", chords=None):
    """A tune typed in: 'C5:1.5 Bb4:.5 A4 G4 | F4 ...'.

    Each token is a note (C5, F#4, Bb3) or a rest (r), with an optional
    duration in QUARTERS after a colon; a token without one keeps the last
    duration. '|' marks a bar and is checked: a bar that does not add up is
    an error, which catches most typing mistakes. `pickup` quarters come
    before the first bar line. Harmony is `chords` (parse_chords) when given,
    else made from the melody."""
    t = Tune()
    t.title = title
    b, u = meter.split("/")
    t.beats, t.unit = int(b), int(u)
    q = -float(pickup)
    dur = 1.0
    bar_start = 0.0
    bars = 0
    for tok in text.replace("|", " | ").split():
        if tok == "|":
            if q > 0 and abs(q - bar_start - t.bar_q) > 1e-6:
                raise ValueError(f"{title}: bar {bars + 1} adds up to "
                                 f"{q - bar_start:g} quarters, not {t.bar_q:g}")
            if q > 0:
                bars += 1
                bar_start = q
            continue
        name, _, d = tok.partition(":")
        if d:
            dur = float(d)
        if name.lower() != "r":
            letter = name.rstrip("0123456789-")
            octv = int(name[len(letter):])
            t.melody.append((q, dur, 12 * (octv + 1) + theory_pc(letter)))
        q += dur
    if q - bar_start > 1e-6:
        bars += 1
    t.bars = bars
    t.melody = [(s, d, p) for s, d, p in t.melody]
    w = [0.0] * 12
    for s, d, p in t.melody:
        w[p % 12] += d
    if t.melody:
        w[t.melody[-1][2] % 12] += 0.25 * sum(w)
    t.tonic, t.mode = find_key(w)
    if key:
        r, m = key.split()
        t.tonic = theory_pc(r)
        t.mode = "minor" if m.lower().startswith("min") else "major"
    t.chords = parse_chords(chords, t) if chords else harmonize_melody(t)
    return t


def theory_pc(name):
    """Pitch class of a note name, flats and sharps both ("Db", "C#")."""
    base = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[name[0].upper()]
    for ch in name[1:]:
        base += 1 if ch == "#" else -1 if ch.lower() == "b" else 0
    return base % 12


def describe(t):
    """The tune, bar by bar: melody notes and chord names. What a human checks
    the extraction against."""
    out = [f"{t.title}: {t.beats}/{t.unit}  {t.bpm:.0f} bpm  {t.bars} bars  "
           f"key {NOTE_NAMES[t.tonic]} {t.mode}"]
    for b in range(t.bars):
        a, e = b * t.bar_q, (b + 1) * t.bar_q
        ms = " ".join(f"{NOTE_NAMES[p % 12]}{p // 12 - 1}" for s, d, p in t.melody if a <= s < e)
        cs = " ".join(f"{NOTE_NAMES[r]}{'' if q == 'maj' else q}" for s, d, r, q in t.chords
                      if a <= s < e)
        out.append(f"  {b:3d} | {cs:<16} | {ms}")
    return "\n".join(out)


# --- arranging -----------------------------------------------------------------

# General MIDI percussion (channel 10).
KICK, SNARE, STICK, CLAP, HAT, PHAT, OHAT, CRASH, RIDE, BELL, TAMB, COWBELL = (
    36, 38, 37, 39, 42, 44, 46, 49, 51, 53, 54, 56)
WOOD_HI, WOOD_LO, TRI_MUTE, TRI_OPEN, SHAKER = 76, 77, 80, 81, 70

# Styles. Every field is something you would hear change:
#   lead      (GM program, target mean pitch, velocity, legato 0..1)
#   lead2     the second time round: (program, interval, velocity) - interval 12
#             doubles an octave up, -3/-4 is a diatonic third below ('third')
#   intro     program the intro plays the last phrase on
#   acc       (figure, program, lo, hi, velocity) - see _accompany()
#   pad       (program, lo, hi, velocity) or None
#   bass      (figure, program, velocity) - see _bass()
#   drums     a kit from _drums(), from which pass ('sleigh', 1)
#   energy    where in the TUNE's tempo range this style sits: 0 its slowest,
#             1 its quickest. The tune decides the tempo, the style only leans -
#             Silent Night as a sleigh ride is a brisk Silent Night, not a gallop
#   color     add sevenths to chords (jazz) - 0..1 chance per chord
#   keychange semitones up for the last pass (0 = none), if `keyp` says so
STYLES = {
    "musicbox": dict(
        title="Music Box", lead=(10, 84, 92, 0.95), lead2=(9, 12, 46), intro=8,
        acc=("arp", 46, 55, 79, 58), pad=None, bass=("root", 32, 62),
        drums=(None, 9), energy=0.2, color=0.0, keychange=0, keyp=0,
        swing=False),
    "sleighride": dict(
        title="Sleigh Ride", lead=(0, 76, 100, 0.85), lead2=(61, 0, 84), intro=9,
        acc=("oompah", 0, 53, 72, 70), pad=None, bass=("rootfifth", 32, 92),
        drums=("sleigh", 0), energy=1.0, color=0.0, keychange=1, keyp=0.6,
        swing=False),
    "chiptune": dict(
        title="Chiptune", lead=(80, 76, 104, 0.8), lead2=(80, 12, 60), intro=81,
        acc=("arp16", 81, 60, 79, 56), pad=None, bass=("octaves", 38, 96),
        drums=("chip", 0), energy=0.8, color=0.0, keychange=2, keyp=0.7,
        swing=False),
    "fireside": dict(
        title="Fireside Jazz", lead=(11, 72, 96, 0.9), lead2=(66, 0, 88), intro=4,
        acc=("comp", 4, 52, 70, 62), pad=None, bass=("walk", 32, 90),
        drums=("brush", 0), energy=0.35, color=0.75, keychange=0, keyp=0,
        swing=True),
    "cathedral": dict(
        title="Cathedral", lead=(19, 74, 100, 1.0), lead2=(52, -12, 70), intro=14,
        acc=None, pad=(19, 52, 70, 72), bass=("pedal", 19, 80),
        drums=("bells", 0), energy=0.0, color=0.0, keychange=0, keyp=0,
        swing=False),
    "orchestral": dict(
        title="Orchestral", lead=(73, 79, 98, 0.95), lead2=(9, 12, 52), intro=68,
        acc=("arp", 46, 55, 79, 50), pad=(48, 50, 72, 64), bass=("root", 43, 84),
        drums=("timpani", 1), energy=0.45, color=0.0, keychange=1, keyp=0.5,
        swing=False),
    "synthwave": dict(
        title="Synthwave", lead=(81, 74, 98, 0.85), lead2=(81, 12, 56), intro=88,
        acc=("arp16", 80, 60, 79, 48), pad=(89, 50, 70, 60), bass=("octaves", 38, 96),
        drums=("pop", 0), energy=0.6, color=0.25, keychange=2, keyp=0.6,
        swing=False),
    "celtic": dict(
        title="Winter Folk", lead=(74, 79, 96, 0.9), lead2=(22, 0, 70), intro=24,
        acc=("strum", 24, 52, 69, 64), pad=None, bass=("rootfifth", 32, 80),
        drums=("bodhran", 0), energy=0.65, color=0.0, keychange=0, keyp=0,
        swing=False),
}


class Arr:
    """Notes being written: part -> {program, channel, notes[(s, d, p, v)]}."""

    def __init__(self):
        self.parts = {}
        self.drums = []
        self.order = []

    def part(self, name, program, channel, volume=100, pan=64):
        if name not in self.parts:
            self.parts[name] = dict(program=program, channel=channel, notes=[],
                                    volume=volume, pan=pan)
            self.order.append(name)
        return self.parts[name]["notes"]

    def hit(self, q, note, vel):
        self.drums.append((q, note, max(1, min(127, int(vel)))))


def _vel(v, q, bar_q, pulse_q, amt=8):
    """Downbeat accent, weaker beats a touch softer."""
    pos = q % bar_q
    if abs(pos) < 1e-3:
        v += amt
    elif abs(pos % pulse_q) > 1e-3:
        v -= amt // 2
    return max(1, min(127, int(v)))


def _voicing(pcs, lo, hi, prev=None):
    """Chord tones placed in [lo, hi], the inversion nearest the previous
    voicing (voice leading: the accompaniment moves by step, not leaps)."""
    cands = []
    n = len(pcs)
    for inv in range(n):
        order = pcs[inv:] + pcs[:inv]
        for base in range(lo, lo + 12):
            if base % 12 != order[0]:
                continue
            v = [base]
            for pc in order[1:]:
                x = v[-1] + 1
                while x % 12 != pc:
                    x += 1
                v.append(x)
            if v[-1] <= hi:
                cands.append(v)
    if not cands:
        return sorted(lo + ((pc - lo) % 12) for pc in pcs)
    if prev:
        cands.sort(key=lambda v: sum(abs(a - b) for a, b in zip(sorted(v), sorted(prev))))
    else:
        mid = (lo + hi) / 2
        cands.sort(key=lambda v: abs(sum(v) / len(v) - mid))
    return cands[0]


def _chord_pcs(root, qual, color=False):
    iv = list(CHORDS[qual][0])
    if color and len(iv) == 3 and qual in ("maj", "min"):
        iv.append(11 if qual == "maj" else 10)
    return [(root + i) % 12 for i in iv]


def _bass_note(root, prev, lo=36, hi=52):
    cands = [p for p in range(lo, hi + 1) if p % 12 == root]
    if prev is None:
        return min(cands, key=lambda p: abs(p - 43))
    return min(cands, key=lambda p: abs(p - prev))


def render_pass(arr, tune, st, at, shift, pidx, npass, ident, intro=False):
    """One pass of the tune starting at quarter `at`, transposed by `shift`."""
    bq, pq = tune.bar_q, tune.pulse_q
    sub = pq / 3 if tune.compound else pq / 2
    full = pidx >= 1 or npass == 1
    color = st["color"]

    # --- melody
    if not intro:
        prog, target, vel, legato = st["lead"]
        mean = sum(p for _, _, p in tune.melody) / max(1, len(tune.melody))
        octs = int(round((target - mean) / 12.0))
        lead = arr.part("lead", prog, 0, 110, 64)
        for s, d, p in tune.melody:
            q = at + s
            if st["swing"] and not tune.compound and abs((s % pq) - pq / 2) < 1e-3:
                q += pq / 6
            lead.append((q, d * legato, p + 12 * octs + shift, _vel(vel, s, bq, pq)))
        if full and st["lead2"]:
            p2, interval, v2 = st["lead2"]
            l2 = arr.part("lead2", p2, 1, 96, 40)
            sc = tune.scale()
            for s, d, p in tune.melody:
                base = p + 12 * octs + shift
                if interval in (-3, -4):            # a diatonic third below
                    rel = (base - (tune.tonic + shift)) % 12
                    # nearest scale degree, then two degrees down
                    deg = min(range(len(sc)), key=lambda i: abs(sc[i] - rel))
                    lower = sc[(deg - 2) % len(sc)] - (12 if deg < 2 else 0)
                    pitch = base - (rel - lower)
                else:
                    pitch = base + interval
                if 20 < pitch < 109:
                    l2.append((at + s, d * legato, pitch, _vel(v2, s, bq, pq)))
    else:
        # The intro: the tune's last phrase, quietly, on another instrument.
        prog = st["intro"]
        _, target, vel, legato = st["lead"]
        mean = sum(p for _, _, p in tune.melody) / max(1, len(tune.melody))
        octs = int(round((target - mean) / 12.0))
        il = arr.part("intro", prog, 2, 96, 80)
        span = intro
        start = tune.length_q - span
        for s, d, p in tune.melody:
            if s >= start:
                il.append((at + s - start, d * legato, p + 12 * octs + shift,
                           _vel(vel - 18, s, bq, pq)))

    seg0 = (tune.length_q - intro) if intro else 0.0
    seg1 = tune.length_q

    # --- harmony parts, bar by bar over [seg0, seg1)
    prev_v, prev_pad, prev_b = None, None, None
    acc = st["acc"]
    pad = st["pad"]
    bass = st["bass"]
    drums, from_pass = st["drums"]
    for c_s, c_d, root, qual in tune.chords:
        a, e = max(c_s, seg0), min(c_s + c_d, seg1)
        if e <= a:
            continue
        r = (root + shift) % 12
        col = color > 0 and ident.frac() < color
        pcs = _chord_pcs(r, qual, col)
        rel_a = at + a - seg0
        if pad:
            pp, plo, phi, pv = pad
            prev_pad = _voicing(pcs, plo, phi, prev_pad)
            pl = arr.part("pad", pp, 3, 90, 64)
            for p in prev_pad:
                pl.append((rel_a, e - a, p, pv - (10 if not full else 0)))
        if acc:
            fig, ap, alo, ahi, av = acc
            prev_v = _voicing(pcs, alo, ahi, prev_v)
            al = arr.part("acc", ap, 4, 96, 88)
            _accompany(al, fig, prev_v, rel_a, e - a, a, tune, av, sub)
        if bass:
            fig, bp, bv = bass
            bl = arr.part("bass", bp, 5, 110, 64)
            nxt = tune.chord_at(c_s + c_d + 1e-3)
            prev_b = _bass(bl, fig, r, qual, (nxt[2] + shift) % 12, prev_b, rel_a,
                           e - a, a, tune, bv, sub)
    # --- drums
    if drums and pidx >= from_pass and not intro:
        _drums(arr, drums, tune, at, full, pidx, npass)


def _accompany(out, fig, v, at, dur, src_q, tune, vel, sub):
    """Accompaniment figures, all on the tune's own beat grid."""
    bq, pq = tune.bar_q, tune.pulse_q
    t = 0.0
    if fig == "block":
        while t < dur - 1e-6:
            d = min(pq, dur - t)
            for p in v:
                out.append((at + t, d * 0.9, p, _vel(vel, src_q + t, bq, pq)))
            t += pq
    elif fig == "comp":                     # off-beat stabs (2 and 4)
        while t < dur - 1e-6:
            pos = (src_q + t) % bq
            beat = int(round(pos / pq))
            if beat % 2 == 1 or tune.beats == 3 and beat > 0:
                for p in v:
                    out.append((at + t, pq * 0.55, p, _vel(vel, src_q + t, bq, pq)))
            t += pq
    elif fig == "oompah":                   # bass on 1, chord on the rest
        while t < dur - 1e-6:
            pos = (src_q + t) % bq
            if abs(pos) > 1e-3 and not (tune.beats == 4 and abs(pos - 2 * pq) < 1e-3):
                for p in v:
                    out.append((at + t, pq * 0.5, p, _vel(vel, src_q + t, bq, pq)))
            t += pq
    elif fig in ("arp", "arp16"):
        step = sub if fig == "arp" else sub / 2
        ext = v + [p + 12 for p in v]
        seq = ext + ext[-2:0:-1]
        i = int(round((src_q % bq) / step))
        while t < dur - 1e-6:
            p = seq[i % len(seq)]
            out.append((at + t, step * (1.6 if fig == "arp" else 0.9), p,
                        _vel(vel, src_q + t, bq, pq, 6)))
            t += step
            i += 1
    elif fig == "strum":                    # a guitar's down-up on the beat
        while t < dur - 1e-6:
            for j, p in enumerate(v):
                out.append((at + t + j * 0.02, pq * 0.8, p, _vel(vel, src_q + t, bq, pq)))
            if t + sub < dur - 1e-6:
                for j, p in enumerate(reversed(v)):
                    out.append((at + t + sub + j * 0.02, sub * 0.8, p,
                                _vel(vel - 14, src_q + t, bq, pq)))
            t += pq
    else:                                   # 'hold'
        for p in v:
            out.append((at, dur, p, vel))


def _bass(out, fig, root, qual, next_root, prev, at, dur, src_q, tune, vel, sub):
    bq, pq = tune.bar_q, tune.pulse_q
    rn = _bass_note(root, prev)
    third = 3 if qual in ("min", "min7", "dim") else (5 if qual == "sus4" else 4)
    fifth = 6 if qual == "dim" else 7
    t = 0.0
    if fig in ("root", "pedal"):
        out.append((at, dur * (0.98 if fig == "pedal" else 0.9), rn, vel))
        return rn
    if fig == "rootfifth":
        while t < dur - 1e-6:
            pos = (src_q + t) % bq
            beat = int(round(pos / pq))
            if beat == 0:
                out.append((at + t, pq * 0.8, rn, _vel(vel, src_q + t, bq, pq)))
            elif tune.beats >= 4 and beat == tune.beats // 2 or tune.compound and beat == 1:
                f = rn + fifth if rn + fifth <= 55 else rn + fifth - 12
                out.append((at + t, pq * 0.8, f, _vel(vel - 6, src_q + t, bq, pq)))
            t += pq
        return rn
    if fig == "octaves":
        i = 0
        while t < dur - 1e-6:
            p = rn if i % 2 == 0 else rn + 12
            out.append((at + t, sub * 0.8, p, _vel(vel, src_q + t, bq, pq, 6)))
            t += sub
            i += 1
        return rn
    if fig == "walk":
        beats = max(1, int(round(dur / pq)))
        line = [rn]
        tones = [rn + third, rn + fifth, rn + 12]
        for b in range(1, beats):
            if b == beats - 1:
                target = _bass_note(next_root, rn)
                line.append(target - 1 if target > rn else target + 1)
            else:
                line.append(tones[(b - 1) % len(tones)])
        for b, p in enumerate(line):
            while p > 57:
                p -= 12
            out.append((at + b * pq, pq * 0.9, p, _vel(vel, src_q + b * pq, bq, pq)))
        return rn
    out.append((at, dur * 0.9, rn, vel))
    return rn


def _drums(arr, kit, tune, at, full, pidx, npass):
    """Kits, on the tune's beat grid, for its whole length from `at`."""
    bq, pq = tune.bar_q, tune.pulse_q
    sub = pq / 3 if tune.compound else pq / 2
    nb = tune.bars
    last = pidx == npass - 1
    beats = int(round(bq / pq))
    for b in range(nb):
        b0 = at + b * bq
        if kit == "sleigh":                  # sleigh bells and hooves
            t = 0.0
            i = 0
            while t < bq - 1e-6:
                arr.hit(b0 + t, TAMB, 78 if i % 2 == 0 else 58)
                if full:
                    arr.hit(b0 + t, WOOD_HI if i % 2 == 0 else WOOD_LO, 50)
                t += sub
                i += 1
            if full:
                for j in range(beats):
                    if j == 0 or beats >= 4 and j == beats // 2:
                        arr.hit(b0 + j * pq, KICK, 90)
                    elif j % 2 == 1 or beats == 3:
                        arr.hit(b0 + j * pq, SNARE, 64 if beats == 3 else 78)
        elif kit == "chip":
            for j in range(beats):
                arr.hit(b0 + j * pq, KICK if j % 2 == 0 else SNARE, 100 if j % 2 == 0 else 92)
            t = 0.0
            while t < bq - 1e-6:
                arr.hit(b0 + t, HAT, 60)
                t += sub
        elif kit == "brush":                 # ride in swing, side stick on 2 and 4
            for j in range(beats):
                arr.hit(b0 + j * pq, RIDE, 60 if j % 2 else 70)
                if not tune.compound:
                    arr.hit(b0 + j * pq + pq * 2 / 3, RIDE, 44)
                if j % 2 == 1 and full:
                    arr.hit(b0 + j * pq, STICK, 54)
            if b % 2 == 0:
                arr.hit(b0, KICK, 50)
        elif kit == "pop":
            for j in range(beats):
                if j % 2 == 0 or last:
                    arr.hit(b0 + j * pq, KICK, 100)
                if j % 2 == 1:
                    arr.hit(b0 + j * pq, SNARE, 92)
                    if full:
                        arr.hit(b0 + j * pq, CLAP, 70)
            t = 0.0
            while t < bq - 1e-6:
                arr.hit(b0 + t, HAT if abs(t % pq) > 1e-3 else PHAT, 56)
                t += sub
            if b == 0 and pidx > 0:
                arr.hit(b0, CRASH, 90)
        elif kit == "bodhran":               # frame drum and a shaker
            for j in range(beats):
                arr.hit(b0 + j * pq, WOOD_LO if j == 0 else STICK, 66 if j == 0 else 48)
            t = 0.0
            while t < bq - 1e-6:
                arr.hit(b0 + t, SHAKER, 46)
                t += sub
        elif kit == "bells":                 # a triangle at each phrase
            if b % 4 == 0:
                arr.hit(b0, TRI_OPEN, 70)
        elif kit == "timpani":
            if b % 4 == 3 or b == nb - 1:
                arr.hit(b0, TRI_OPEN, 54)
            if b % 2 == 0:
                arr.hit(b0, KICK, 46)


def arrange(tune, style, ident_name):
    """A whole piece: intro, the tune two to four times (the last perhaps a key
    change higher), an ending. Returns (Arr, bpm, meta)."""
    st = STYLES[style]
    ident = theory.Ident(ident_name, "arrange:" + style)
    pq = tune.pulse_q
    # The felt beat's tempo comes from the TUNE (its natural range, from the
    # recipe; else the source's tempo -20 %..+25 %); the style picks a point in
    # it. Style-owned ranges forced a lullaby to 117 dotted quarters a minute.
    slow, fast = tune.tempo or (tune.bpm / pq * 0.8, tune.bpm / pq * 1.25)
    beat_bpm = slow + st["energy"] * (fast - slow)
    # nudge per identity so two styles of one tune don't share a tempo exactly
    beat_bpm *= 0.97 + 0.06 * ident.frac()
    qbpm = beat_bpm * pq
    secs_per_pass = tune.length_q * 60.0 / qbpm
    npass = max(2, min(4, int(round(150.0 / max(1.0, secs_per_pass)))))
    shift_last = st["keychange"] if ident.frac() < st["keyp"] else 0

    arr = Arr()
    bq = tune.bar_q
    # Intro: the last two bars or so (at least ~4 beats), rounded to whole bars.
    intro_bars = 2 if bq >= 3 else 4
    intro_q = min(tune.length_q, intro_bars * bq)
    render_pass(arr, tune, st, 0.0, 0, 0, npass, ident, intro=intro_q)
    at = intro_q
    shift = 0
    for p in range(npass):
        if p == npass - 1 and shift_last:
            shift = shift_last
        render_pass(arr, tune, st, at, shift, p, npass, ident)
        at += tune.length_q
    # Ending: the tonic, held two bars; the drums sign off.
    _, target, vel, _ = st["lead"]
    mean = sum(p for _, _, p in tune.melody) / max(1, len(tune.melody))
    octs = int(round((target - mean) / 12.0))
    tonic = (tune.tonic + shift) % 12
    final = tune.melody[-1][2] + 12 * octs + shift if tune.melody else 72
    pcs = _chord_pcs(tonic, "maj" if tune.mode == "major" else "min")
    hold = 2 * bq
    arr.part("lead", st["lead"][0], 0).append((at, hold * 0.95, final, vel - 6))
    if st["pad"]:
        pp, plo, phi, pv = st["pad"]
        for p in _voicing(pcs, plo, phi):
            arr.part("pad", pp, 3).append((at, hold, p, pv))
    if st["acc"]:
        fig, ap, alo, ahi, av = st["acc"]
        for j, p in enumerate(_voicing(pcs, alo, ahi)):
            arr.part("acc", ap, 4).append((at + j * 0.08, hold * 0.95, p, av))
    if st["bass"]:
        arr.part("bass", st["bass"][1], 5).append((at, hold * 0.9, _bass_note(tonic, None), st["bass"][2]))
    if st["drums"][0] and st["drums"][0] not in ("bells",):
        arr.hit(at, CRASH, 96)
        arr.hit(at, KICK, 96)
    elif st["drums"][0] == "bells":
        arr.hit(at, TRI_OPEN, 80)
    total_q = at + hold
    meta = dict(style=style, title=st["title"], bpm=qbpm, passes=npass,
                keychange=shift_last, seconds=total_q * 60.0 / qbpm,
                meter=f"{tune.beats}/{tune.unit}",
                key=f"{NOTE_NAMES[tune.tonic]} {tune.mode}")
    return arr, qbpm, meta


# --- writing -------------------------------------------------------------------


def write(path, arr, tune, qbpm, title=""):
    """The arrangement as a Standard MIDI File (format 1, GM)."""
    vq = _midi._vlq_out
    tracks = []
    meta = [(0, b"\xFF\x51\x03" + struct.pack(">I", int(60_000_000 / qbpm))[1:]),
            (0, b"\xFF\x58\x04" + bytes([tune.beats, max(0, tune.unit.bit_length() - 1),
                                         24, 8]))]
    if title:
        t = title.encode("utf-8", "replace")[:120]
        meta.append((0, b"\xFF\x03" + vq(len(t)) + t))
    tracks.append(_midi._track(meta))
    for name in arr.order:
        p = arr.parts[name]
        ch = p["channel"]
        ev = [(0, b"\xFF\x03" + vq(len(name)) + name.encode()),
              (0, bytes([0xB0 | ch, 7, p["volume"]])),
              (0, bytes([0xB0 | ch, 10, p["pan"]])),
              (0, bytes([0xB0 | ch, 91, 40])),
              (0, bytes([0xC0 | ch, p["program"] & 0x7F]))]
        # One voice per pitch: a retrigger ends the note before it (an overlap
        # of the same key is a stuck or doubled note on half the synths).
        by_pitch = {}
        for s, d, pitch, vel in p["notes"]:
            if 0 <= pitch < 128:
                by_pitch.setdefault(pitch, []).append(
                    (int(round(s * TPB)), int(round((s + d) * TPB)), vel))
        for pitch, ns in by_pitch.items():
            ns.sort()
            for i, (on, off, vel) in enumerate(ns):
                if i + 1 < len(ns):
                    off = min(off, ns[i + 1][0] - 1)
                off = max(on + 1, off - 2)
                ev.append((on, bytes([0x90 | ch, pitch, max(1, min(127, int(vel)))])))
                ev.append((off, bytes([0x80 | ch, pitch, 0])))
        tracks.append(_midi._track(ev))
    if arr.drums:
        dr = [(0, b"\xFF\x03\x05drums"), (0, bytes([0xB9, 7, 100]))]
        for s, n, v in sorted(arr.drums):
            on = int(round(s * TPB))
            dr.append((on, bytes([0x99, n, v])))
            dr.append((on + TPB // 8, bytes([0x89, n, 0])))
        tracks.append(_midi._track(dr))
    header = b"MThd" + struct.pack(">IHHH", 6, 1, len(tracks), TPB)
    with open(path, "wb") as fh:
        fh.write(header)
        for t in tracks:
            fh.write(t)
    return path


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        sys.exit("usage: arrange.py FILE.mid [parts lo hi first end]")
    f = sys.argv[1]
    pmap, *_ = parse_parts(f)
    for (k, c), p in sorted(pmap.items()):
        ps = [n[2] for n in p["notes"]]
        print(f"t{k}c{c:<3} {p['name'][:20]:20s} {len(ps):5d} notes  "
              f"mean {sum(ps) / len(ps):5.1f}  {min(ps)}..{max(ps)}")
