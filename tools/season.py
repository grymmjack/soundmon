#!/usr/bin/env python3
"""Make a seasonal music pack: every candidate, a rater page, then the picks
into the app's music folder.

    tools/season.py christmas --year 2026 --sources ~/Downloads/XMAS-2026 show
    tools/season.py christmas --year 2026 show silent-night
    tools/season.py christmas --year 2026 --sources DIR derive compose
    tools/season.py christmas --year 2026 --server rtx songs beds
    tools/season.py christmas --year 2026 previews rater
    tools/season.py christmas --year 2026 promote picks.json --to ~/git/DRAW/ASSETS/MUSIC/SEASONS

The recipe is seasons/<holiday>.json (see seasons/christmas.json). The year
is not in it: it is the command line's, and it is in every identity, so next
year the same recipe makes different takes: another tempo, another key change,
other pieces from the composer, other seeds for the songs.

WHAT IT MAKES (into ~/soundmon-gallery/seasons/<HOLIDAY>/<YEAR>/)

    derive    every public-domain tune in every style: arranged anew by
              arrange.py and written as General MIDI (.mid). The chip styles
              also render on the 2A03 (.ogg, and a .mod)
    compose   originals from soundmon's composer: --chip (.ogg + .mod),
              --opl (.ogg + .rad)
    songs     original songs with sung lyrics (ACE-Step, GPU)
    beds      instrumental music (Stable Audio 3, GPU, needs --force-fp32)
    previews  an mp3 of every candidate, rendered the way the app plays it:
              a .mid through OPL3 FM (what DRAW plays MIDI with when no
              soundfont is set), a .mod through libxmp, a .rad through Nuked OPL3
    rater     rater/: index.html + the mp3s, to publish as an artifact (each
              candidate rated 1-5, saved as you go)
    promote   the picked candidates copied into <to>/<HOLIDAY>/<YEAR>/ under
              readable names ("Silent Night - Music Box.mid")

Every step is restartable: a candidate whose files exist is skipped. The
manifest (candidates.json) is rebuilt from what is on disk each time.

COPYRIGHT is decided in the recipe, not here: a tune is arranged only if its
entry names who wrote it and when (`pd`), and a source folder file the recipe
does not account for is reported, never read.
"""
import argparse
import concurrent.futures as cf
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
SOUNDMON = os.path.join(ROOT, "bin", "soundmon")
PY = os.path.expanduser("~/ComfyUI/.venv/bin/python")
if not os.path.exists(PY):
    PY = sys.executable

MUSIC_EXT = (".mid", ".mod", ".xm", ".s3m", ".it", ".rad", ".ogg", ".mp3", ".wav", ".flac")


def load_recipe(name):
    path = name if name.endswith(".json") else os.path.join(ROOT, "seasons", name.lower() + ".json")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def seed_of(*parts):
    return int(hashlib.sha1("/".join(map(str, parts)).encode()).hexdigest()[:8], 16) % (2 ** 31)


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def stage_dir(a, rec):
    return os.path.expanduser(a.stage or os.path.join(
        "~/soundmon-gallery/seasons", rec["holiday"], str(a.year)))


def run(cmd, log):
    with open(log, "a") as fh:
        fh.write("\n$ " + " ".join(cmd) + "\n")
        fh.flush()
        r = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT,
                           stdin=subprocess.DEVNULL)
    return r.returncode


def newest(pattern):
    hits = glob.glob(pattern)
    return max(hits, key=os.path.getmtime) if hits else None


# --- the tunes -----------------------------------------------------------------


def read_tune(rec, key, sources):
    import arrange
    e = rec["tunes"][key]
    if not e.get("pd"):
        raise ValueError(f"{key}: no `pd` line - not arranged (copyright is the recipe's call)")
    if e.get("notes"):
        t = arrange.parse_notes(e["notes"], e.get("meter", "4/4"), e.get("pickup", 0),
                                e.get("key"), e["title"], e.get("chords"))
    else:
        path = os.path.join(sources, e["file"])
        kw = {k: e[k] for k in ("parts", "lo", "hi", "bars", "pickup", "key", "shift", "meter",
                                "stretch", "quantize", "harmony", "end_home") if k in e}
        t = arrange.extract(path, title=e["title"], **kw)
    if e.get("tempo"):
        # the felt beat per minute: a quarter in x/4, a dotted quarter in 6/8 and 3/8
        t.tempo = tuple(float(x) for x in e["tempo"])
    return t


def cmd_show(a, rec):
    import arrange
    if a.args:
        for k in a.args:
            t = read_tune(rec, k, a.sources)
            print(arrange.describe(t))
        return
    print(f"{rec['label']} {a.year}: sources {a.sources}")
    known = {e.get("file") for e in rec["tunes"].values()} | set(rec.get("inspire_only", {})) \
        | set(rec.get("skipped", {}))
    for k, e in rec["tunes"].items():
        try:
            t = read_tune(rec, k, a.sources)
            st = f"{len(t.melody):4d} notes {t.bars:3d} bars {t.beats}/{t.unit} " \
                 f"{arrange.NOTE_NAMES[t.tonic]} {t.mode}"
        except Exception as ex:
            st = f"ERROR {ex}"
        print(f"  arrange  {k:<18} {st}   ({e.get('pd')})")
    for f, why in rec.get("skipped", {}).items():
        print(f"  skipped  {f:<18} {why}")
    for f, why in rec.get("inspire_only", {}).items():
        print(f"  feel     {f:<18} {why}")
    if a.sources and os.path.isdir(a.sources):
        for f in sorted(os.listdir(a.sources)):
            if f.lower().endswith(MUSIC_EXT) and f not in known:
                print(f"  ??       {f:<18} not in the recipe - add it to tunes, skipped "
                      f"or inspire_only (it is not read until then)")


def cmd_derive(a, rec, st):
    import arrange
    out = os.path.join(st, "derived")
    os.makedirs(out, exist_ok=True)
    log = os.path.join(st, "derive.log")
    jobs = []
    for key in rec["tunes"]:
        if a.only and key not in a.only:
            continue
        t = read_tune(rec, key, a.sources)
        for style in rec["styles"]:
            ident = f"{rec['holiday']}/{a.year}/{key}/{style}"
            arr, bpm, meta = arrange.arrange(t, style, ident)
            base = f"{key}--{style}"
            mid = os.path.join(out, base + ".mid")
            title = f"{t.title} - {meta['title']}"
            arrange.write(mid, arr, t, bpm, title=title)
            with open(os.path.join(out, base + ".json"), "w") as fh:
                json.dump(dict(meta, tune=key, tune_title=t.title, title=title), fh, indent=1)
            if style in rec.get("chip_styles", []):
                # --seconds 600: --from-midi reads only --seconds of the file
                # (60 by default) - the whole arrangement is wanted
                jobs.append([SOUNDMON, "--chip", "--from-midi", mid, "--midi-start", "0",
                             "--seconds", "600",
                             "--write-mod", "--ogg", "--no-open", "--output-to", out,
                             "--name", base + "--2a03", "--seed", str(seed_of(ident))])
            print(f"  {base:<34} {meta['seconds']:5.0f}s {meta['passes']}x "
                  f"{meta['bpm']:.0f}bpm {meta['meter']} {meta['key']}"
                  f"{'  +%d key change' % meta['keychange'] if meta['keychange'] else ''}")
    todo = [j for j in jobs if not newest(os.path.join(out, j[j.index('--name') + 1] + "_s*.ogg"))]
    print(f"  2A03 renders: {len(todo)} to make")
    with cf.ThreadPoolExecutor(a.jobs) as ex:
        for rc in ex.map(lambda c: run(c, log), todo):
            if rc:
                print(f"  ⚠ a render failed - see {log}")


def cmd_compose(a, rec, st):
    log = os.path.join(st, "compose.log")
    jobs = []
    for o in rec.get("originals", []):
        for eng in o.get("engines", ["chip"]):
            out = os.path.join(st, eng)
            os.makedirs(out, exist_ok=True)
            name = o["name"]
            if newest(os.path.join(out, name + "_s*.ogg")):
                continue
            c = [SOUNDMON, "--" + eng, name.replace("-", " "), "--name", name,
                 "--mood", o["mood"], "--seconds", str(o["seconds"]), "--ogg", "--no-open",
                 "--output-to", out, "--seed", str(seed_of(rec["holiday"], a.year, name, eng))]
            if o.get("bpm"):
                c += ["--bpm", str(o["bpm"])]
            if o.get("key"):
                c += ["--key", o["key"]]
            c += ["--write-mod"] if eng == "chip" else ["--write-rad"]
            jobs.append(c)
    print(f"  originals: {len(jobs)} to make")
    with cf.ThreadPoolExecutor(a.jobs) as ex:
        for rc in ex.map(lambda c: run(c, log), jobs):
            if rc:
                print(f"  ⚠ a render failed - see {log}")


def _gpu(a, rec, st, what):
    out = os.path.join(st, what)
    os.makedirs(out, exist_ok=True)
    log = os.path.join(st, what + ".log")
    n = 0
    for e in rec.get(what, []):
        name = e["name"]
        if newest(os.path.join(out, name + "_*.ogg")):
            continue
        seed = seed_of(rec["holiday"], a.year, name)
        if what == "songs":
            lyr = os.path.join(out, name + ".lyrics.txt")
            with open(lyr, "w") as fh:
                fh.write(e["lyrics"])
            c = [SOUNDMON, "--song", e["style"], "--lyrics-file", lyr,
                 "--seconds", str(e["seconds"]), "--bpm", str(e["bpm"]), "--key", e["key"]]
        else:
            c = [SOUNDMON, "--music", e["prompt"], "--seconds", str(e["seconds"])]
        c += ["--name", name, "--seed", str(seed), "--ogg", "--no-open", "--output-to", out]
        if a.server:
            c += ["--server", a.server]
        print(f"  {what[:-1]} {name} ...", flush=True)
        run(c, log)
        # count the FILE, not the exit code: a render that fails on the farm
        # can still exit 0 (the run finished, the job didn't)
        if newest(os.path.join(out, name + "_*.ogg")):
            n += 1
        else:
            print(f"  ⚠ {name} failed - see {log}; run the step again to retry it")
    print(f"  {what}: {n} made")


# --- the manifest ----------------------------------------------------------------


def candidates(rec, st):
    """Every candidate on disk: one per FILE the app would play."""
    titles = {k: e["title"] for k, e in rec["tunes"].items()}
    out = []

    def add(**c):
        if c["file"] and os.path.exists(c["file"]):
            c["file"] = os.path.relpath(c["file"], st)
            out.append(c)

    for meta_f in sorted(glob.glob(os.path.join(st, "derived", "*.json"))):
        m = json.load(open(meta_f))
        base = os.path.splitext(meta_f)[0]
        key = os.path.basename(base)
        add(id=key, group=m["tune_title"], kind="arranged", label=m["title"].split(" - ", 1)[1],
            title=m["title"], format="MID", file=base + ".mid", seconds=round(m["seconds"], 1),
            note=f"{m['meter']} {m['bpm']:.0f} bpm, {m['key']}"
                 f"{', key change +%d' % m['keychange'] if m['keychange'] else ''}")
        ogg = newest(base + "--2a03_s*.ogg")
        if ogg:
            add(id=key + "--2a03", group=m["tune_title"], kind="arranged",
                label=m["title"].split(" - ", 1)[1] + " (2A03)", title=m["title"] + " (2A03)",
                format="OGG", file=ogg, note="rendered on the NES chip")
            mod = os.path.splitext(ogg)[0] + ".mod"
            add(id=key + "--mod", group=m["tune_title"], kind="arranged",
                label=m["title"].split(" - ", 1)[1] + " (MOD)", title=m["title"] + " (MOD)",
                format="MOD", file=mod, note="ProTracker module")
    for o in rec.get("originals", []):
        nice = o["name"].replace("-", " ").title()
        for eng, alt in (("chip", "mod"), ("opl", "rad")):
            ogg = newest(os.path.join(st, eng, o["name"] + "_s*.ogg"))
            if not ogg:
                continue
            what = "NES 2A03" if eng == "chip" else "AdLib OPL3"
            add(id=f"{o['name']}--{eng}", group="Originals", kind="original",
                label=f"{nice} ({what})", title=f"{nice} ({what})", format="OGG", file=ogg,
                note=f"{o['mood']}, composed")
            add(id=f"{o['name']}--{alt}", group="Originals", kind="original",
                label=f"{nice} ({alt.upper()})", title=f"{nice} ({alt.upper()})",
                format=alt.upper(), file=os.path.splitext(ogg)[0] + "." + alt,
                note=f"{o['mood']}, {'ProTracker module' if alt == 'mod' else 'Reality AdLib Tracker'}")
    for s in rec.get("songs", []):
        ogg = newest(os.path.join(st, "songs", s["name"] + "_*.ogg"))
        if ogg:
            add(id=s["name"], group="Songs", kind="song", label=s["title"], title=s["title"],
                format="OGG", file=ogg, note=s["style"])
    for b in rec.get("beds", []):
        ogg = newest(os.path.join(st, "beds", b["name"] + "_*.ogg"))
        if ogg:
            nice = b["name"].replace("-", " ").title()
            add(id=b["name"], group="Instrumentals", kind="bed", label=nice, title=nice,
                format="OGG", file=ogg, note=b["prompt"])
    return out


def cmd_previews(a, rec, st):
    pv = os.path.join(st, "previews")
    os.makedirs(pv, exist_ok=True)
    log = os.path.join(st, "previews.log")
    cands = candidates(rec, st)

    def one(c):
        mp3 = os.path.join(pv, c["id"] + ".mp3")
        if os.path.exists(mp3):
            return mp3
        src = os.path.join(st, c["file"])
        wav = os.path.join(pv, c["id"] + ".wav")
        fmt = c["format"]
        if fmt == "MID":
            tmp = os.path.join(pv, "_opl")
            os.makedirs(tmp, exist_ok=True)
            run([SOUNDMON, "--opl", "--from-midi", src, "--midi-start", "0", "--seconds", "600",
                 "--no-open",
                 "--output-to", tmp, "--name", c["id"], "--seed", "1"], log)
            src = newest(os.path.join(tmp, c["id"] + "_s*.wav"))
        elif fmt == "MOD":
            # libxmp either way - the replayer DRAW (QB64-PE) and pixel-viewer
            # use: render-mod.py wraps pixel-viewer's build of it, the xmp
            # command line is the same library when that build isn't there.
            run([PY, os.path.join(HERE, "render-mod.py"), src, "-o", wav], log)
            if not os.path.exists(wav) and shutil.which("xmp"):
                run(["xmp", "-q", "-o", wav, src], log)
            src = wav
        elif fmt == "RAD":
            run([PY, os.path.join(HERE, "render-rad.py"), src, "-o", wav], log)
            src = wav
        if not src or not os.path.exists(src):
            return None
        # Previews are LEVELLED to one loudness (gain, then a limiter), so the
        # rater compares music, not volume: a .rad renders 12 dB under a song.
        # Only the preview - the file that ships is never touched here.
        gain = PREVIEW_LUFS - _lufs(src)
        run(["ffmpeg", "-y", "-v", "error", "-i", src, "-ac", "2", "-ar", "44100",
             "-af", f"volume={gain:.2f}dB,alimiter=limit=0.89:level=disabled",
             "-b:a", "96k", mp3], log)
        for f in (wav,):
            if os.path.exists(f):
                os.remove(f)
        return mp3 if os.path.exists(mp3) else None

    with cf.ThreadPoolExecutor(a.jobs) as ex:
        res = list(ex.map(one, cands))
    for c, mp3 in zip(cands, res):
        c["preview"] = os.path.relpath(mp3, st) if mp3 else None
        if mp3 and not c.get("seconds"):
            c["seconds"] = round(_dur(mp3), 1)
    with open(os.path.join(st, "candidates.json"), "w") as fh:
        json.dump(cands, fh, indent=1)
    miss = [c["id"] for c in cands if not c.get("preview")]
    print(f"  {len(cands)} candidates, {len(cands) - len(miss)} previews"
          + (f"; no preview: {', '.join(miss)}" if miss else ""))


PREVIEW_LUFS = -16.0


def _lufs(path):
    """Integrated loudness (ffmpeg ebur128); -16 when it can't be read."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-af", "ebur128",
                        "-f", "null", "-"], capture_output=True, text=True)
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)
    try:
        v = float(m[-1])
        return v if v > -70 else PREVIEW_LUFS
    except (IndexError, ValueError):
        return PREVIEW_LUFS


def _dur(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "csv=p=0", path], capture_output=True, text=True)
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def cmd_rater(a, rec, st):
    cands = json.load(open(os.path.join(st, "candidates.json")))
    rd = os.path.join(st, "rater")
    if os.path.isdir(rd):
        shutil.rmtree(rd)
    os.makedirs(os.path.join(rd, "p"))
    items = []
    for c in cands:
        if not c.get("preview"):
            continue
        shutil.copy2(os.path.join(st, c["preview"]), os.path.join(rd, "p", c["id"] + ".mp3"))
        items.append({k: c.get(k) for k in ("id", "group", "kind", "label", "title", "format",
                                            "seconds", "note")})
    tpl = open(os.path.join(ROOT, "seasons", "rater.html"), encoding="utf-8").read()
    data = json.dumps({"holiday": rec["holiday"], "label": rec["label"], "year": a.year,
                       "emoji": rec.get("emoji", []), "items": items, "theme": rec.get("theme", {}),
                       "warn": a.warn or rec.get("warn", "")}, ensure_ascii=False)
    page = tpl.replace("__DATA__", data.replace("<", "\\u003c"))
    with open(os.path.join(rd, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(page)
    print(f"  rater: {len(items)} candidates in {rd}")


def picks_path(a, rec):
    """seasons/picks/<holiday>-<year>.json: the ratings that made a pack, kept
    in the repo so the pack can be made again."""
    return os.path.join(ROOT, "seasons", "picks", f"{rec['holiday'].lower()}-{a.year}.json")


def cmd_promote(a, rec, st):
    keep = picks_path(a, rec)
    picks_f = a.args[0] if a.args else keep
    if not os.path.exists(picks_f):
        sys.exit(f"promote: no picks - pass the rater's JSON, or save it as {keep}")
    picks = json.load(open(picks_f))
    # {id: rating} or [{id, rating}]
    if isinstance(picks, list):
        picks = {p["id"]: p.get("rating", 0) for p in picks}
    if os.path.abspath(picks_f) != os.path.abspath(keep):
        os.makedirs(os.path.dirname(keep), exist_ok=True)
        with open(keep, "w") as fh:
            json.dump(dict(sorted(picks.items())), fh, indent=1)
            fh.write("\n")
        print(f"  picks kept in {os.path.relpath(keep, ROOT)} (commit it: it is the pack's record)")
    cands = {c["id"]: c for c in json.load(open(os.path.join(st, "candidates.json")))}
    dest = os.path.join(os.path.expanduser(a.to), rec["holiday"], str(a.year))
    os.makedirs(dest, exist_ok=True)
    n, landed = 0, []
    for cid, rating in sorted(picks.items()):
        if (rating or 0) < a.min_rating:
            continue
        if cid not in cands:
            print(f"  ⚠ {cid}: picked but not on disk - run the steps that make it first")
            continue
        c = cands[cid]
        src = os.path.join(st, c["file"])
        ext = os.path.splitext(src)[1].lower()
        name = re.sub(r'[\\/:*?"<>|]', "", c["title"]).strip() + ext
        shutil.copy2(src, os.path.join(dest, name))
        print(f"  {rating}★  {name}")
        landed.append((name, c))
        n += 1
    with open(os.path.join(dest, "README.md"), "w", encoding="utf-8") as fh:
        fh.write(pack_readme(a, rec, landed))
    print(f"  {n} file(s) and README.md into {dest}")


def pack_readme(a, rec, landed):
    """The pack folder's README: what each file is and how to make it again."""
    label, year, hol = rec["label"], a.year, rec["holiday"]
    songs = {s["name"]: s for s in rec.get("songs", [])}
    beds = {b["name"]: b for b in rec.get("beds", [])}
    kinds = {"arranged": "Carols", "song": "Songs", "bed": "Instrumentals", "original": "Originals"}
    out = [f"# {label} {year}", "",
           f"DRAW's {label} {year} playlist: **AUDIO > SEASONS > {hol} {year}**, or the "
           f"holiday emoji in the menu bar while it is in season. Any music DRAW plays can be "
           f"added here; it joins the playlist.", ""]
    for kind, head in kinds.items():
        rows = [(n, c) for n, c in landed if c["kind"] == kind]
        if not rows:
            continue
        out += [f"## {head}", ""]
        if kind == "arranged":
            out += ["Public-domain tunes, newly arranged: only the melody comes from the "
                    "original, the harmony and every part are soundmon's. `.mid` files play "
                    "through DRAW's OPL3 FM synth, or your SoundFont if one is set in "
                    "Settings > Audio; `(2A03)` files are rendered on an emulated NES sound "
                    "chip.", "", "| File | Tune |", "|---|---|"]
            for n, c in rows:
                t = rec["tunes"].get(c["id"].split("--")[0], {})
                out.append(f"| {n} | {t.get('title', c['group'])} ({t.get('pd', '?')}) |")
        elif kind == "song":
            out += ["Original songs and lyrics, sung (ACE-Step 1.5).", "",
                    "| File | Style |", "|---|---|"]
            for n, c in rows:
                out.append(f"| {n} | {songs.get(c['id'], {}).get('style', '')} |")
        elif kind == "bed":
            out += ["Instrumental music (Stable Audio 3).", "", "| File | Asked for |", "|---|---|"]
            for n, c in rows:
                out.append(f"| {n} | {beds.get(c['id'], {}).get('prompt', '')} |")
        else:
            out += ["Composed from scratch for the chips.", "", "| File |", "|---|"]
            out += [f"| {n} |" for n, _c in rows]
        out.append("")
    recipe = os.path.basename(a.recipe_path)
    out += ["## Made with soundmon", "",
            f"Every file here was made by [soundmon](https://github.com/grymmjack/soundmon) "
            f"from the recipe `seasons/{recipe}`, and picked with its rater "
            f"(`seasons/picks/{hol.lower()}-{year}.json`). To make the pack again, from the "
            f"soundmon folder:", "", "```",
            f"tools/season.py {rec['holiday'].lower()} --year {year} --server <gpu box> all promote",
            "```", "",
            "See soundmon's README, *Holiday music packs*.", ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recipe", help="seasons/<name>.json, by name (christmas) or path")
    ap.add_argument("steps", nargs="+", help="show derive compose songs beds previews rater promote all")
    ap.add_argument("--year", type=int, required=True)
    ap.add_argument("--sources", default=None, help="the folder of source MIDIs")
    ap.add_argument("--stage", default=None, help="default ~/soundmon-gallery/seasons/HOLIDAY/YEAR")
    ap.add_argument("--server", default=None, help="for songs and beds (soundmon --server)")
    ap.add_argument("--only", default=None, help="derive only these tunes (comma list)")
    ap.add_argument("-j", "--jobs", type=int, default=6)
    ap.add_argument("--to", default="~/git/DRAW/ASSETS/MUSIC/SEASONS", help="promote: the SEASONS folder")
    ap.add_argument("--min-rating", dest="min_rating", type=int, default=4)
    ap.add_argument("--warn", default=None, help="rater: a caution line shown at the top")
    a = ap.parse_args()
    steps = [s for s in a.steps if s in ("show", "derive", "compose", "songs", "beds",
                                         "previews", "rater", "promote", "all")]
    a.args = [s for s in a.steps if s not in steps]
    a.only = set(a.only.split(",")) if a.only else None
    rec = load_recipe(a.recipe)
    a.recipe_path = a.recipe if a.recipe.endswith(".json") else a.recipe.lower() + ".json"
    a.sources = a.sources or rec.get("sources")   # the recipe remembers its folder
    if a.sources:
        a.sources = os.path.expanduser(a.sources)
    st = stage_dir(a, rec)
    os.makedirs(st, exist_ok=True)
    if "all" in steps:      # everything up to the rater; promote only when asked
        i = steps.index("all")
        steps = steps[:i] + ["derive", "compose", "songs", "beds", "previews", "rater"] + steps[i + 1:]
    for s in steps:
        print(f"== {s}")
        if s == "show":
            cmd_show(a, rec)
        elif s == "derive":
            cmd_derive(a, rec, st)
        elif s == "compose":
            cmd_compose(a, rec, st)
        elif s in ("songs", "beds"):
            _gpu(a, rec, st, s)
        elif s == "previews":
            cmd_previews(a, rec, st)
        elif s == "rater":
            cmd_rater(a, rec, st)
        elif s == "promote":
            cmd_promote(a, rec, st)


if __name__ == "__main__":
    main()
