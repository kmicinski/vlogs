# KrisVideos — notes for Claude

Daily-vlog editor. Python + ffmpeg core, FastAPI/vanilla-JS GUI, `vlog` CLI. See README.md.

## The weekly workflow (2026-11-27) and the money rule
Kris's normal path: **New vlog → This week's footage** → the week picker (clips other vlogs used start unpicked)
→ **F / ✦ Make first pass** (length, optional "focus on / skip") → download + local analysis + plan + apply +
preview render in one job → **N** record the voiceover (the strip under the player) → Export. Sections below:
picker/chrono/ai, First pass (planner.py), Voiceover.
**Never spend money.** No paid API, ever: the Smart planner runs headless `claude` on Kris's claude.ai subscription
only (`planner.claude_subscription_ok`, `_clean_env` strips API keys / cloud credentials); the default engine is
Quick (local, free); `engine="auto"` means local. Don't add anything that calls a pay-per-use API.

## How to help Kris edit a vlog
The user wants to say things like "cut to a title card 'Lunch' at 0:32" or "mute the second clip
and speed it up" and have it happen. Do it by editing the project's `project.yaml` directly (the
GUI reloads it within ~3s) or with the CLI, then run a preview:

```sh
vlog show 2026-10-22                      # see ids, timeline times, source in/out
vlog title-at 2026-10-22 0:32 "Lunch"     # timeline-time → splits the clip there
vlog cut 2026-10-22 0:12 0:15             # "cut out 12 to 15 s": ripple delete in timeline time, through every track
vlog over 2026-10-22 s5 s6 --at 0:40      # "put those clips over me talking from 0:40" (track V2, see Two video tracks)
vlog keep 2026-10-22 0:12 0:15            # "keep just 12–15 s of that clip": trim to the range
vlog image 2026-10-22 ~/Desktop/map.png --at 0:31 --for 4 --size small --pos tr   # picture over the video
vlog set 2026-10-22 s4 mute=true speed=1.5
vlog preview 2026-10-22                   # out/preview.mp4 (half-res, seconds)
vlog render 2026-10-22 --open             # final 1080p
```
Title cards: `title:` (+ `subtitle`, `kicker` small line above, `bg`/`fg`, `layout`) or `image:`
(a still, `fit: contain|cover`; text optional). New vlogs start with the intro from `cli.add_opening`:
masthead image card → fade → black card (`bg: '#000000'`, its length = hold + both fades) → date
card with kicker "Daily Vlogs". The masthead lives in config (`masthead_image`) and is copied to
`<project>/assets/`. A camera take recorded with the playhead at a segment's start is inserted in
front of that segment (so recording at 0:00 puts Kris before the masthead); otherwise it appends.
`project.stings` are the music: cues anchored to segment ids (`from`/`to`, `start` offset into the
file, `fade_in`/`fade_out` — None = automatic (2026-11-20): `render.sting_fades` gives `STING_FADE_IN` 0.6 /
`STING_FADE_OUT` 1.0 except none at an end where another cue starts or stops within 0.05 s, so cues stacked back to
back and the pieces of a split join without a dip; a number forces it; the JSON carries the effective numbers plus
`fade_in_auto`/`fade_out_auto`, PATCH with null/"" returns to automatic, the inspector's fields show "auto · n" when
empty; `addMusic` no longer forces 1.5/2 s fades on a continuation — `loop`, `credit` text + `credit_pos`/`credit_for`); `render.sting_span` maps them
to timeline times (a cue stops where the next segment crossfades in, so a cue on that segment never plays on top of it:
Kris's end card faded in over 0.5 s and the same song played twice half a second apart, 2026-11-20); they are mixed before the (legacy, looping) music bus and never duck clips.
`edits.split_segment`/`cut_range` keep a cue over both pieces of a split clip; `edits.split_sting`
splits a cue at a timeline time into two seamless pieces (splitting the clip there), `continue_sting`
/`last_cue_with` pick a song up where it stopped. Server: `POST stings` takes `from`/`to`, `range:
[a, b]` (splits the clips at both ends) or `whole: true`, plus `continue: true`; `POST stings/{id}/
split {at}` and `/continue`. When Kris says "put music over 0:32 to 1:10" → `vlog sting PROJ song
--range 0:32 1:10`; "split the music here" → `vlog sting PROJ split --id m1 --at T`; "the music
should keep going into the next clip" → `--continue` or change `to`. A credit (license text) on a cue
is drawn by `titles.render_credit` in a corner (`style.credit_position`/`credit_seconds` defaults)
when the cue starts; `render.credit_spans` lists them. `project.music` (the green loop under
everything) still exists for old projects; the GUI offers "Turn into music over the clips". GUI menu
(`musicItems`, the last group of **+ Add**): "Continue the intro song here" is the default (target = marked range > the
selected clips — with several selected, the whole span from the first to the last, `musicTarget().many` > the one selected clip >
clip under the playhead), "Other music here…" opens `musicSheet` (song picker, `GET/POST
/api/projects/{name}/songs`, draggable start window with audition).
The intro sting comes from config `intro_sting`.
Renaming: `edits.retitle(p, title)` (cards showing the old title follow), `edits.redate(p, date, new_name)`
(the opening date card and a title that was just the date follow), `cli.move_project` renames the folder;
`POST /api/projects/{name}/rename {title?, date?, name?, today?}` returns `{project, name}`; GUI: switcher
"Rename this vlog…" / "Move this vlog to today". When Kris says "I forgot to make yesterday's vlog, make this
one today's" → `vlog rename PROJ --today`; "call it Lake day" → `vlog rename PROJ --title "Lake day"`.
Projects live in `~/Vlogs/<name>/` (configurable: `vlog config`). Times in the YAML are
*source-clip* seconds for `in`/`out`; `vlog title-at` takes *output-timeline* time.
`in`/`out` accept `12.5` or `0:12.5`. Segment ids (`s3`) are stable; the GUI shows them in `vlog show`.

Markers are `segment.markers` (source-clip seconds, so trims/splits keep them on their moment):
Space during a camera / screen recording (M during a voice take) posts them to `record/{id}/marker` (kept in
the recording manifest, so recovered takes keep them); `finalize_recording` puts them on the new clip, or for
narration on the clips that were playing. `vlog show` prints them in timeline time (`markers@1:02.1,…`): when
Kris says "add these pictures at my markers", place `images` entries at those times.

Pictures over the video are `project.images` (`ImageLayer`: `at`/`for` in timeline time, `box`
x/y/w fractions or none for full screen, `fit`, `fade`); `render.py` overlays them on the joined
picture (PNG from `titles.render_layer`), the GUI shows them on the pink lane above the clips and
in the player (`paintLayers`, drag/resize in `layerPointer`). Server `commit()` runs
`edits.follow_content(before, after)` so pictures and voiceovers stay on their frames through any
clip edit (except raw script saves); CLI trim/rm/move do the same.

Picture in picture: a clip segment may carry `pip:` (`Pip`: `clip`, `offset`, `speed`, `box` x/y/w[/h]
fractions, `fit`, `shape` round|rect|circle, `hidden`) and `box:` (where the main picture goes; None =
whole frame). pip time = `offset` + `speed` × main source time (`Pip.time`), so trims/splits never
touch it and the inset can run at its own speed (a 4x timelapse in a frame); `edits.swap_pip` exchanges
the two (mapping in/out/markers through offset/speed and keeping the piece's length),
`edits.insert_pip(p, t, src, in, out, speed, layout, pos)` puts a video over the clip at
timeline time `t` (splits the clip so it comes in at `t` and goes away when the in→out part ends; with no
`out` the file's whole length is used, so it never runs past its footage); layout `full` = B-roll (the inset
covers the picture: `box (0.5,0.5,1,1)`, rendered as a plain overlay with no mask/shadow) while the clip's
sound carries on; `Pip.volume` (0 = silent, default) mixes the inset's own sound in, level-matched like a
clip (`amix` after the clip's chain). Server `POST segments {kind: "pip", src, at_time, in, out, speed,
layout: "full" | "corner:br", volume?}`; `PATCH segments/{id} {pip: {volume}}`; CLI `vlog frame PROJ file
--at 0:32 --layout full [--in 0:05 --out 0:20 --speed 4 --sound 0.3]`, `vlog pip PROJ s3 --layout full
--sound 0.5`; the trimmer's targets "Over the video at the playhead" (default label) and "In a small frame…"
use it. When Kris says "put this clip over the video while I keep talking" → `--layout full` (sound off);
"let me hear it a bit" → `--sound 0.3`. When the footage runs out before the clip piece does (a trim that
outgrew it), the inset dissolves out over `render.PIP_FADE` (0.5 s, alpha fade + `eof_action=pass`, its sound
`afade`s with it) and the clip shows again; the live player mirrors it (`syncPip`: `pend`, `PIP_FADE`) and
never calls play() on an ended `<video>` (that restarts it from frame 0: the old first/last-frame flicker).
A full inset can't be dragged. Clip `speed` takes any positive number
(GUI: log slider 0.1–1000× + typed number); above `render.MUTE_ABOVE` (20×) the clip's audio is
dropped; the live player steps frames for clips faster than 16× (`VP.drive`). `edits.pip_layout(seg, corner|corner-large|stacked|hidden,
(W, H), aspect, pos)` sets the standard layouts (the JS `pipLayoutBoxes` mirrors it). `render.py` places
the main in its box (scale + pad) and overlays the inset (Pillow mask PNG + `alphamerge`, shadow PNG).
Screen takes: the recorder's *Screen* tab records the shared screen and the camera as two
MediaRecorders in one session (`record/start` body `pip: {...}`, chunks with `?track=pip`,
`record/{id}/sync` posts the start offset); `finalize_recording` ingests both (`REC_<id>-screen.mp4`,
`REC_<id>-cam.mp4`) and builds the segment. GUI: `VP.syncPip` shows the inset from its proxy in
`#pipBox` (drag/resize → `PATCH segments/{id}` `pip: {box}`); inspector `pipInspectorHtml` uses
`pip_layout: "corner:br"`, `pip_swap`, `pip: null`. CLI: `vlog pip`; `vlog show` prints `pip=…`.
When Kris says "show the screen big and me small" → `pip_layout corner` (or `--swap` first if the
camera is the main clip); "put me on top" → `stacked`; "just the screen" → `hidden`.

**Two video tracks, and edits through every track (2026-12-02).** Kris wanted what Premiere gives him: record
himself on camera with the mic (the main track, "A-roll"), lay the other videos over it wherever he likes while he
keeps talking ("B-roll"), and have a split or a cut go through everything at once ("when I split, I want everything
to split"; editing narration and video separately "sucks compared to Premiere").
- **V2 = `project.videos`** (`VideoLayer`: `clip`, `at` timeline seconds, `in`/`out`, `speed`, `volume` 0 = silent
  (default: the main track's sound carries on), `fit` contain|cover, `fade` = dissolve seconds (0 = cut), `channel`
  /`polish`/`mic`/`cam`/`lens` like a clip, ids `bN`). It lives in timeline time like narration and pictures: it can
  sit anywhere, run across cuts and title cards, overlap another (the later one is on top). Pictures (`images`) are
  **V3** now (the lane label changed), V1 is the timeline. The old per-clip `pip` with layout `full` still renders
  for old vlogs, but "over the video" in the trimmer, `vlog frame --layout full` and everything new make a V2 layer.
- Render: `build_plan` overlays each layer on the *joined* picture, before the pictures. On the output's frame grid
  a layer is frames `F0..F1-1` of the whole vlog; a window shows `Fa..Fe-1` and frame `Fa` plays the file from
  `(Fa - F0)` frames in, so shards equal a single pass (test: PSNR ≥ 44 dB incl. iPhone HDR at 28×, which takes the
  keyframes-only path like a clip). Two traps, both hit: the layer's stamps go 0.4 frame *early* (`settb=AVTB,
  setpts=PTS+(fa-0.4)/FPS/TB`) because the joined picture's stamps carry microsecond rounding and an exact tie
  repeats every third frame; and the overlay is `eof_action=repeat` with `enable=between(t, …)` ending it —
  framesync drops a `pass` input one *tick* after its last stamp, i.e. before the output frame that belongs to it
  (the last frame of every shard showed the main track). Its sound (volume > 0) is mixed like an unlinked clip's
  (a synthetic `Voiceover(kind=clip)` in the audio pass). Layers cover the main clips' captions (also the burned
  narration captions): known, not handled.
- Edits (`edits.py`): `split_all(p, t)` = the razor through every track (clip, narration + unlinked sound via
  `split_voiceover`, V2 via `split_video`); `ripple_layers(p, a, b)` takes [a, b) out of every other track (trim /
  split around / remove, pictures shortened, later ones move up); `cut_range(..., linked=True)` and
  `remove_many(..., linked=True)` call it (a deleted segment's span, last first; music cues are re-anchored by
  `_reanchor_music`); `lift_segments(p, ids, at)` moves clips from V1 to V2 from `at` one after another (V1 closes
  up; refused for clips with an inset, or when nothing would stay on V1); `drop_video(p, bid)` puts a layer into
  V1 at its start (a cutaway). `follow_content` moves layers with their frames on every other edit (`time_map`).
- Server: `POST split {time, all: true}` → `pieces`; `POST cut {…, linked}`; `POST segments/remove {ids (sN/vN/bN),
  linked}` → `removed`, `also`; linked edits `commit(p, follow=False)` (the tracks are already where they belong);
  `POST segments/lift {ids, at}` → `new_ids`; `POST videos {src|items, at, in, out, speed, volume}` → `new_ids`,
  `end`; `PATCH|DELETE videos/{bid}`; `POST videos/{bid}/split {at}`, `/drop`. Project JSON `videos[]` (`at`,
  `end`, `duration`, `in`, `out`, `proxy_url`, `smooth_speed`, …). A layer's file counts as used (picker, other
  vlogs' "used", `prepare_missing`, the state signature).
- GUI: lane `#v2Lane` between V3 and V1 (`renderV2Lane`: filmstrip blocks, drag = move, drag an end = trim, both
  snap to the playhead / cuts / other blocks; a V1 block dragged up onto the lane is lifted there); **B** (`overKey`)
  lifts the selected clip(s) to V2 starting at the playhead (the playhead must be outside them: click the ruler
  first) or puts a selected layer back into V1; inspector `renderVideoInspector` (start, in/out, speed, its own
  sound, fit, cut / dissolve, split, into the main track, delete); the live player shows the top layer in `#vL0/
  #vL1` (`VP.syncLayers`, the second element preloads the next). **⛓ All tracks** (toolbar, `LINKED()`,
  localStorage `kv.linked`, on by default): S / ✂ splits everything under the playhead, ⌫ on a marked part or on
  selected clips removes that stretch from every track (the toast says what else went); off = the old
  one-track behaviour (S splits the clip, or the selected sound / layer).
- CLI: `vlog over PROJ s4 s5 --at 0:32` (lift), `vlog over PROJ file.mov --at 0:32 [--in --out --speed --sound]`,
  `vlog over PROJ b2 --down`, `vlog split PROJ 0:45` (every track), `vlog cut PROJ a b` now cuts every track
  (`--one-track` = the old way), `vlog set PROJ b2 at=|in=|out=|speed=|volume=|fade=`, `vlog show` prints `OVER` rows.
- When Kris says "put the timelapses over me talking" → record the take (R), then lift the clips (`vlog over PROJ
  s5 s6 … --at <the take's start>`, or in the GUI select them, click the ruler on the take, B); "show me again
  here" → trim / split+delete the layer there; "cut this bit out of everything" → mark it, ⌫ (All tracks on).
- Also fixed on the way: the player could push the timeline off the bottom of the window (inspector closes while
  the picture is as wide as its box: the box grew with the picture and stayed) — `#app` has a bounded row and
  `#stage` `min-height: 0` now.
- Tests (scratchpad `v2/t/`): `render_check.py` (serial = parallel, every layer on exactly its frames, none
  repeated), `api_check.py` (21: split all, linked delete / cut, undo, lift / drop, layer CRUD), `ui_v2.py` (28,
  Playwright: lane, B, drag up, drag / trim, player in step, S, ⌫, One track, inspector).

**Scenes in the voice recorder (2026-12-02).** While narrating Kris can cut to himself: the strip's `#voScenes`
buttons / keys **1 Footage** (the status quo), **2 Me** (the camera fills the picture), **3 Me in the corner** (a
framed camera over the footage), switched any time, also mid-take. narrate.js: the camera opens the first time a scene
needs it (`nrOpenCam`, then with the strip while `kv.narrCam` is on; ⋯ "Turn the camera off"), is shown live as the
vlog will show it (`#voCam`), and is recorded by its own MediaRecorder with the same microphone as the session's
second stream (`record/start {pip: {name: cam}}`, `chunk?track=pip`, `record/{id}/sync {offset}`); each switch is
`POST record/{id}/scene {t, scene}` (kept in the manifest: a recovered take keeps its cuts). `finalize_recording`:
when a scene showed him the stream becomes `clips/REC_<id>-cam.*` and each such stretch a V2 layer (`take` = the
narration file, `box` for the corner, sound off: the narration is the sound), lined up with the words by the two
files' sound (`media.audio_offset`, searched ±0.4 s around the page's own measurement); a take that never showed
him keeps no camera file. A new take over a stretch replaces his old picture there with his old words
(`edits.punch_videos`), a redo drops them (`drop_take`). `VideoLayer.box` / `shape` = a framed layer (mask + shadow
like an inset; inspector *Where*; `PATCH videos/{id} {layout: "full" | "corner:br"}`). Test: scratchpad
`v2/t/ui_scenes.py` (18, fake camera + mic).

**A camera that records on its own, paired by sound (2026-12-02, the first facilities).** Kris wants a much better
camera than the webcam for his picture; it cannot stream into the browser, so it rolls separately and its file is
paired afterwards. `pairing.py`: `match(take, cam)` = a coarse search of the whole camera file on loudness envelopes
(200 values / s, cached `cache/<file>.env.npy`; accepted on peak height ≥ 8 sd and likeness ≥ 0.15 — measured: true
matches 14–48 sd, other takes ~4) then the exact offset from the waveforms (phase-weighted cross-correlation, at the
start and the end → the clocks' drift as `rate`). No clap is needed (speech is enough; simulated other mic + echo +
noise + 40 ppm drift: within 1 ms; a far noisy mic with the camera started mid-take still matches). `find(p, cam)` =
every in-use take recorded here (`REC_*` on V1, as an inset, on V2) the file also recorded; `apply` swaps the picture
(V1 clip: sound unlinked to A2 first so the app's microphone keeps speaking, then `src`/in/out through lag + rate;
V2 layer / inset likewise; `cam`/`lens` cleared; a piece keeps speed 1 unless drift inside it would show; the
import's untrimmed whole-file clip leaves the timeline). Flow: the file is imported like any clip → `pair_check`
(an `ON_LAND` hook, slow lane) → `cache/pairs.json` → project JSON `pairs` → the editor's one bar `#pairBar`
"X also recorded 2 takes you made here · Use its picture / Not now" → `POST /api/projects/{name}/pair {src}` (one
undo step; `{dismiss: true}`; `GET …/pair?src=` lists matches). CLI `vlog pair PROJ FILE [--dry-run]`. Not built
yet: pairing a scene take recorded with no webcam at all, re-pairing after more takes are made, multi-camera.
Test: `v2/t/ui_pair.py` (10). When he says "use the Sony's footage for my talking bits" → `vlog pair PROJ file`.
**The sync blip (2026-12-07; Kris: "I hit record on the camera, then I click record here and you emit a blip track …
merge later by a unique click track / GUID for each clip", "a unique end blip too so in the camera we can cut it up and
sync it exactly").** `blip.py` is the spec and the reader: `record/start {blip: true}` hands out a 16-bit code
(`new_code`, in the manifest, returned as `blip`); the recorder (`playBlip` in recorder.js, option `#recBlip` /
localStorage `kv.blip`, default on) plays seven 80 ms tones through the speakers on the recorder's `start` event — markers
600 Hz then 3600 Hz, the code as four 4-bit tones on 1000 + k·150 Hz, a check tone (xor of the nibbles ^ 0x5) — and
again with the markers reversed as the take ends (`stopRecording` plays the end blip, then stops ~0.8 s later;
`REC.ending`). `blip.decode(path, cache_dir)` (Goertzel energy of the 18 tones, 20 ms windows every 10 ms; a marker =
one bin holding ≥ 45 % of the energy for ≥ 40 ms, the other marker right after, symbols read mid-slot, check must
agree; onset to ~1 ms from the marker's energy in 1 ms steps; cached `<name>.blips.json`) → `[{code, at, kind:
start|end}]`; synthetic: ±3 ms through echoes/speech/noise/AAC, no false reads in speech + steady tones.
`finalize_recording` cuts a clip take to between its blips (`in` = start + BLIP_LEN + 0.05, `out` = end − 0.05;
response `blip: {code, heard}`). `pairing.find` reads the camera's blips first (`_blips`): a take whose code it heard gets
`match(hint=lag, rate_hint=(cam span / take span))` (`how: "blip"`, score 1) — the exact step still refines to the sample,
the blip rate is used when the take is too short to measure drift from its sound; the loudness search stays the
fallback (`how: "sound"`). `pairs_json` carries `blips`, the bar says "by their sync blip"; `vlog blip FILE…` lists what a
file heard; `vlog pair` prints "its sync blip". The picker (`day_candidates`) marks each file: `pair` = {takes, blips, seconds}
when `cache/pairs.json` says it recorded takes still in use (card tag "⟷ recorded a take · blip", the *Camera takes* filter,
the lightbox button "Use its picture…" → `pkPairLb` → `POST /pair`, then the day is read again), `paired` = the file
names of the other half once applied (a timeline clip of the camera's file whose sound is a kind-clip layer `from_seg` it:
both cards get a blue tag, "⟷ picture · sound from REC_…" / "⟷ sound · picture from C0105.MP4", a blue inner ring, and
hovering one lights the other (`pkMates`); `is_take` = a REC_ file). A paired camera file is dated from its take
(`record.date_from_take`, run by `pair_check`: the take's REC_ time minus `lag/rate`, when the file's own time is the file
date, a never-set clock (`chrono._clock_unset`: Jan 1 before 06:00 or before 2015 → `how: clock`, picker tag "clock not
set") or > `CLOCK_SLACK` 120 s off; `note_source(shot, how="paired", paired_from)`, `shot_at` keeps a recorded `how`; a clip
that came from Immich also gets the date in Immich via `Immich.set_date` so the picker files it under the right day — Kris's
Sony said 2026-01-01 00:02 after a battery change on 2026-12-07 and the file was hand-dated the same way that day).
Reading was fixed the same day against the Sony's file (a room's hum on 600 Hz made the first marker look long: the symbol
clock is the change to the second marker; the silence gate is 2 % of the file's median level, not 4×; a symbol is judged
among the symbol tones only). Not done: the voice recorder's takes (narrate.js) play no blip. Tests:
`dev/blip_check.py` (synthetic, no server) and `dev/blip_e2e.py` (through the record routes, import and pair; needs a
sandbox `KRISVIDEOS_CONFIG_DIR`).

**Make clips · Mix, and takes past the end of the vlog (2026-12-02, evening).** Kris recorded himself in the voice
recorder (scene Me) in a brand-new vlog and the take was cut off after 2.5 s: a take ended where the vlog ended and
could not start there ("now i can't actually insert myself past the end of the video or record a long clip!!"), then:
"what i want is to be able to switch into 'making clips' mode before we mix everything together mode".
- **Make clips** = the camera / screen recorder as a page of its own (it was a sheet): the header's `#modeSw`
  **Make clips · Mix** switch, key **R** (in the editor: opens it; on the page: starts / stops a clip), Esc = back to
  Mix (never while a clip records; clicking Mix mid-clip ends the clip, keeps it, then leaves). app.js
  `openRecorder` builds the same `#recBox` (all the recorder's ids and logic are unchanged) into a page-sized sheet
  (`sheet(html, {page: true})`, `#sheet.page`, `body.making` dims + Add / Export / ⚙ / the vlog menu), with the live
  camera large and the list **Clips you've made** on the right (`recMade()` = `REC_*` clips on the main track, in
  order; click = play it back where the camera is (`recPlayClip`), ✕ = off the vlog, ⌘Z works). Every clip made there
  goes onto the **end** of the main track (`at: 1e9`), however long: 100 s tested, chunks go to disk as they come
  and the page keeps a copy only of the first 150 MB (`REC_KEEP`; a longer take that fails to save is in Recover).
  Space while recording is still a marker. The toolbar's ⏺ Camera button is gone (the switch is its one home).
  This is the mode he asked for by name; the older rule stands for *narration*: the voice strip never hides the
  timeline. Test: scratchpad `v2/t/ui_make.py` (16), `ui_long.py`.
- **The voice recorder no longer stops at the end.** An open take (from the playhead) that reaches the end goes on
  (`take.past`, `nrPast`; the clock is the take's own), and N with the playhead at the end starts there (a vlog with
  no clips opens the strip at the end). Past the end there is no footage, so the picture is his camera whatever the
  scene (`nrAtEnd()`: `#voCam` full frame, black without a camera, "2 shows you"), and the camera's recorder now
  starts *before* the microphone's when the camera is open (`nrCamSync`, a negative `offset`), so his picture is
  there from the first word. `finalize_recording` (server/record.py; `TAIL_MIN` 0.3 s): `head` = the part within the vlog,
  `tail` = the rest. A take that **began at the end** with the camera on = one clip of him on the main track with
  its own sound (`made: "clip"`, no narration layer, the VO file is deleted): one thing to trim / split / move, the
  same thing Make clips produces. A take that **crossed** the end keeps his voice in one piece (the narration layer,
  untrimmed) and the main track goes on under it with his camera, muted, from the moment the vlog ended; black card
  (`title: ''`, bg black) for any stretch with no camera picture (no camera at all → the whole tail). Everything a
  take adds to the main track carries `Segment.take` (the take's file, like `VideoLayer.take`): a redo
  (`edits.drop_take`) removes it and records from the same end (`tgt.end` in narrate.js; the response has `take`,
  `made`, `span`, `grew`). Marked-part / selection takes still stop at their end. Test: `v2/t/ui_tail.py` (25).
- Not built: a video on V2 cannot yet hang past the end of the main track (the export ends with V1).

**One home for each action (2026-12-02).** Kris: the UI "has gotten out of control"; "no slop". The header is
Make clips · Mix (the mode switch) · + Add · ● Voiceover · Export · ⚙; the toolbar is play · ✂ Split · ⛓ All tracks ·
(marked-range chip) · zoom · ?. Removed as duplicates: Pick clips (it is + Add's first item, key P), Script (project menu:
"Edit the script…"), Render preview (first item of Export, ⌘⏎), Mark in / Mark out (keys I / O, ⇧-drag on the ruler),
Title here and + Title (+ Add ▸ "Title card at the playhead…", key T), the record items inside + Add. Music lives in
+ Add (its last group, "Continue the intro song here" first): the toolbar's ♫ Music button was the first cut, Kris
looked for the item in + Add and asked for it back (2026-12-02), so the toolbar button went instead.
**Do not add a second entry point for something that has one, and do not add a button for something a key or an
existing menu does**; a new feature gets one place.

A clip's unlinked sound follows its pictures piece by piece (2026-12-07; Kris slowed a frame piece in the middle of the
paired camera clip to 0.5× and the take's one long sound layer, anchored at its start only, ran 2.9 s ahead for the rest of
the vlog — "unusably broken"): `follow_content` sends every kind-clip layer whose `at` the edit did not touch through
`edits._sound_pieces(p, old, new, v, t0)`: for each old placed stretch under the layer it finds the new pieces showing that
clip's source range (same id, or a piece split off it) and emits (at, src_in, src_out, speed·new/old speed) per piece — split,
trimmed, moved, slowed, deleted (that sound goes), a card between — adjoining pieces merged; the first piece updates the
layer, the others are new layers (`_fresh_vo_id`), none left = the layer is removed; None (no picture under it / unreadable
file) = the old start-only behaviour. Narration still only follows its start frame. Test `dev/sound_follow_check.py`.
Timeline edits in output time live in `edits.py` (`split_segment`, `insert_index_at`, `title_at`,
`cut_range`, `keep_range`, `set_in`): they keep overlays on their frames and move voiceovers with
their pictures. Since 2026-11-20 a cut takes the sound with it: `_cut_voiceovers(p, a, b)` (called by `cut_range`
with the span actually removed, and by `keep_range` for each of its spans, later span first — all on the old
timeline, then `_remap_voiceovers` closes the gap) shortens a narration or unlinked-sound layer that runs into the
range, drops the head of one that starts inside it (it then starts where the range started), splits one that spans
it into two pieces with the middle gone (fresh v-id, `_layer_end` probes the file when there is no out point),
and removes one that lies inside; `_music_follows_cut` re-anchors a cue to the first/last surviving segment of its
span and drops a cue whose span is gone. Scratchpad test `test_cut_sound.py`. Server: `POST /split` `/cut` `/keep`; `POST /segments` takes `in`/`out` and
`at_time` (insert at a timeline time, splitting there) and returns `new_id`. Imports take
`add: false` (Immich jobs report `added`) so the GUI can open the clips in the trimmer instead.

**Timelapse export cost and each clip's "quick speed" (2026-12-01).** A long export is CPU-bound, not
core-starved: 6 parts at once already keep all 32 threads busy (11 at once measured no faster), and most of the
work is decoding every frame of the sped-up footage. A clip sped up so far that the output wants a frame no more
often than the file has keyframes exports from its keyframes alone (`render.KEYFRAMES_ONLY_MARGIN` = 1.0: never
repeat a picture). That speed is `media.smooth_speed` = keyframe gap × fps: **28x for iPhone footage** (a keyframe
every 28 frames); at exactly it (or twice it) each output frame is one keyframe. Measured on a 2-minute slice: 20x
= 99 s, 28x = 43 s, both smooth. Do NOT lower the margin to make 20x quick: tried, 21 distinct pictures a second,
Kris saw it at once ("it's not smooth anymore"). Details that matter: GPU inputs use `-skip_frame nokey`, CPU inputs
`-discard:v nokey` (the CPU decoder's skip is as slow as decoding everything; discard stamps frames up to 0.17 s
early); `render._on_keyframes` moves such a piece's seek point by up to half a grid step so the keyframes sit on
the grid's ticks (without it a mid-clip seek half a step off the keyframes repeated every 4th frame). The editor
shows it (`app.js speedZone` / `speedHint`): a clip from 4x up to its quick speed is marked ⚠ on the timeline and
in the inspector, with "Use 28×" (and one button for a whole selection); `planner.quick_speed` moves planned
speeds near it onto it (20/24/32 → 28, 48/64 → 56). The gap is measured once per clip into `cache/<clip>.gop.json`
(`media.keyframe_gap`; in the background on first load, the state signature picks it up).

Preparing clips runs in three background lanes (since 2026-11-29) so cheap, visible things never wait behind slow ones:
`media._thumbs` (every clip's thumbnail first, written atomically), `media._pool` (proxy, then loudness: what the editor
needs to play the clip), `media._later` (the polished sound for renders, `prepare_polish`). The queue is in memory, so a
server restart strands whatever was waiting: `media.prepare_missing(p)` (called by `GET /api/projects/{name}`, i.e. on
open and on every refresh poll) re-queues each clip once per process (`_seen`; `_inflight` stops double work;
`land=False` = no ON_LAND / AI hooks again). Before this, the Nov 27 restarts left 54 of 101 clips with no thumbnail
and 68 with no proxy for good, and the GUI polled "pending" forever.
Proxies are keyframe-dense since 2026-11-29 (`media.PROXY_GOP` 15 frames, no B-frames, `PROXY_BITRATE` 3M, `hw.h264(...,
gop=)`): the live player shows a clip faster than 16x by seeking 30 times a second, and with NVENC's default GOP (250
frames, 8 s) every seek decoded ~125 frames, so 20x timelapses stuttered. `PROXY_VERSION` + a `<proxy>.json` marker:
an older proxy stays in use until `make_proxy` (via `prepare_missing`) has replaced it; proxy URLs carry `?v=<mtime>`.
GUI (same day): `setProject` keeps the playhead on its frame when lengths change (`playheadAnchor` / `anchoredTime`:
same clip, same source time, only when the clips before it are the same ones — a speed change used to leave the time
alone, so the player jumped to other footage); `layoutTimeline` always leaves `0.6 * avail * zoom` px beyond the
`MIN_BLOCK` floors (with 150 clips every block used to be pinned to the floor: no lengths visible, zoom dead until 4x).
Headless check: Playwright's Chromium has no H.264, so the live player shows black there; test logic, not pictures.
Never kill test servers with `pkill -f` / `pgrep -f` from a compound shell command (it matches the shell itself):
kill by listening port (`ss -ltnpH 'sport = :8799'`).
Speed with a big vlog (150 clips, 2026-11-29): the server's `peek(name)` is the project parsed once per version of
project.yaml, for requests that only look (`/strip`, `/wave`, `/frame`, `/state`) — `load(name)` re-parses (YAML via
libyaml's `CSafeLoader`) and is for handlers that change things. `GET /api/projects/{name}/state` → `{sig}`
(`state_sig`: project file, each timeline clip's thumbnail/proxy mtime or failure, AI queue, renders, undo state; the
project JSON carries the same `sig`); the page's one poll (2 s, not while playing / a sheet / a job) compares it and
refetches the project only on change — never an unconditional `setProject`. A clip whose preparation failed is in
`media.FAILED` (segment JSON `prep_failed`) and no longer counts as "Preparing…". Filmstrips of ≤ `SEEK_STRIP_MAX`
frames seek to each frame (0.1 s for an 11-minute clip). ffmpeg commands that read a clip's sound name the stream
(`probe().audio_index`, `-map 0:a:N`): an iPhone clip has a second, undecodable spatial-audio stream (`apac`).
Measured on the real week vlog: load to network idle 16 s → 1.2 s; a cached strip request 28 ms → 1.4 ms.
**Run tests and one-off scripts with the service's PATH** (`PATH=$HOME/.local/opt/ffmpeg/bin:$PATH`): the shell's
`ffmpeg` is Ubuntu's 4.4, which fails on the iPhone's spatial-audio stream (`apac`) and on `anlmdn`, and makes
different proxies. The service's stdout is not in the journal (no `[media] … failed` lines to grep).
Filmstrips come from a clip's *thumbnail track* (2026-12-07; Kris: moving the 9.5-min Sony clip was "really slow" — every
move changed the block's width, each width asked for a new strip, and a 24-frame strip of that 3.8 GB 10-bit 4:2:2 file
decoded every keyframe across it: 34 s, several at once): `media.make_track` tiles one `TRACK_H` 96-px frame every `step`
seconds (≤ `TRACK_MAX` 600 frames, from the proxy when there is one, keyframes only when they come at least that often) into
`cache/<name>.track.jpg` + `.track.json` (`v, size, mtime, step, count, cols, rows, fw, fh`); `prepare` builds it after the
proxy, `filmstrip` asks `track_async` for one the first time it has none; `_strip_from_track` crops the nearest frames
(Pillow, the sheet kept decoded in `_track_images`: ~5 ms) whenever the strip's frames are ≥ step/2 apart, otherwise the
seek paths: `_strip_by_seeks` (n > `SEEK_STRIP_MAX`, frames ≥ 1 s apart, no track yet: one ffmpeg per frame, 8 at a time,
2 s for the Sony) or the one-ffmpeg multi-input seek. `probe` records `pix_fmt`/`profile` (`PROBE_VERSION` 2 re-reads older
caches) and `browser_playable` wants `BROWSER_PIX_FMTS` (8-bit 4:2:0): the Sony's yuv422p10le H.264 looked like plain 1080p
H.264, was handed to the browser as its own proxy and showed nothing — it gets a 540p proxy now. Test `dev/strip_check.py`.
A clip's sound alone: `media.make_audio` → `cache/<name>.audio.m4a` (AAC copied, else encoded; faststart), built by `prepare`
after the track and by `audio_async` when `project_json` meets a kind-clip layer without one; the layer's `url` is that file
(the live player's <audio> for an unlinked take used to be the take itself, 848 MB of video, one element per piece), and
`waveform` decodes from it. HEIC pictures are converted by Pillow (+pillow-heif if installed) or ffmpeg, sips last
(`server.timeline._browser_image`; the sips-only version 500'd on sonic). The console prints `[kv] POST …/split 63 ms ·
render 41 ms` for every edit (`PERF` in app.js: the server's part, then the page's) so slowness can be told apart.
Preparing clips (`media.prepare`, run by `prepare_async` at low priority via `_nice`): thumbnail, loudness
(`_audio_stats` uses `ebur128`, not `loudnorm`'s measuring mode which is 10× slower), the loudness after the
voice polish measured *without* the denoiser (`voice_chain(..., measure=True)`: loudness-neutral, seconds per
minute saved), and a proxy only when `media.needs_proxy(info)` (= not `browser_playable`: HDR, HEVC, >1080p).
`filmstrip` decodes keyframes only with `-hwaccel videotoolbox -skip_frame nokey` when the frames are ≥
`KEYFRAME_STRIP_SPACING` apart (falls back to a full decode). The Immich job downloads everything, makes
thumbnails and calls `prepare_async`; nothing waits on a transcode. The GUI trimmer (`TR.items`) plays a
clip's own file when the browser can (`canPlaySource`: HEVC on a Mac) instead of waiting for a proxy.
Trimmer queue: each item keeps `in/out/speed/take`; Enter = `trQueue`, N = `trSkip`, deciding the last one
runs `trAddAll` → `POST /api/projects/{name}/segments/batch {items: [{src, in, out, speed}], at_time?}`
(one undo step; `POST /segments` kind clip also takes `speed`). The preview plays at the item's speed
(`trRate`; >16× is stepped).

GUI timeline (`app.js`): blocks get log-scaled widths (`layoutTimeline`, `TL`), time is linear
inside a block, and `tToX`/`xToT` map everything (ruler, lanes, marks, playhead). Marks are `MK`
(timeline time). The trimmer (`openTrimmer`, `TR`) is the source viewer for import queues, library
clips and re-trimming a timeline clip. Mic warnings: `micQuality` (GOOD_MIC / BAD_MIC label regexes
plus trusted labels in localStorage `kv.goodMics`).

GUI player: `web/app.js` `VP` plays the timeline live from clip proxies (two `<video>` layers +
two HTML title-card layers so fades/dips crossfade; `AUD` plays music + narration `<audio>` with
approximate ducking and per-clip LUFS gain) and switches to `out/preview.mp4` when it is newer
than project.yaml. Timeline blocks show per-range filmstrips (`GET /strip`) and waveforms
(`GET /wave`). Every mutating endpoint goes through `commit(p)` which records undo history
(`cache/history.json`, `POST /undo` `/redo`, `vlog undo`). Segment joins: runs of cuts use one
`concat` with v+a together; fades join runs with xfade/acrossfade.
Recording: MediaRecorder chunks are POSTed to `record/start` → `record/{id}/chunk?seq=n` (appended
+ fsynced to `cache/recordings/<id>.part`) → `record/{id}/finish`; `GET /recordings` lists
unfinished sessions for recovery. The legacy one-shot `POST /record` still exists;
`media.ingest_recording` *remuxes* a browser-playable take (`-c copy`, milliseconds) to `clips/REC_*.mp4`
(or `.webm`), makes the thumbnail, and leaves proxy + loudness to `prepare_async`; it only transcodes
when the copy fails (odd codec, HDR, >1080p). Voiceovers become `audio/VO_*.m4a`. Until a proxy
exists, `project_json` reports the source itself as `proxy_url` for `media.browser_playable` files. Voiceovers are
`project.voiceovers` (output-timeline `at`), mixed in `render.py` after the segment join with
sidechain ducking of clip audio; music ducking keys off that bus. Level matching uses cached
per-file LUFS (`cache/*.loud.json`, `media.measure_loudness`) with ±12 dB gain toward
`audio.target_lufs`. `fit: cover` clips are excluded from the auto-orientation vote.
Clip `channel:` (auto | stereo | left | right | mix): `media.audio_analysis` measures per-channel RMS with
the LUFS pass (`cache/<name>.loud.json`, `one_sided`), `media.effective_channel` resolves `auto` (a one-sided
take → that channel to both ears, via `media.CHANNEL_PAN` in render.py's clip audio chain; LUFS for the
gain are measured on that result, `cache/<name>.loud.<ch>.json`); the live player routes the element through
Web Audio (`VP.route`) and the inspector has a *Channels* select. When Kris says "my mic only recorded on
the right / the audio is only in one ear" → `vlog set PROJ sN channel=right` (auto usually already did it;
`vlog show` prints `audio=auto→right to both ears`).
Voice polish: `media.voice_chain(denoise, model, pregain)` (pre-gain to -23 LUFS, highpass 90 Hz, anlmdn
denoise or arnndn if `<config>/rnnoise.rnnn` exists, deesser, EQ 250/3k/9k, acompressor 2.5:1) goes on every
clip and voiceover when `audio.polish` (default on; `segment.polish`/`voiceover.polish` auto|on|off override,
`render.polish_on`); level matching uses the loudness measured after the chain (`media.voice_filters`, cache
`*.loud[.ch].voice.json` keyed by the chain string) and `media.VOICE_LIMITER` follows the gain. GUI: inspector
*Voice* select, settings *Polish voices* + *Noise reduction*; the live player approximates with pre-gain + EQ
(`VP.route(el, mode, fx)`). CLI: `vlog set PROJ s4 polish=off`, `vlog set PROJ audio polish=off denoise=6`.
When Kris says "my audio sounds muffled/noisy/harsh" → check polish is on, raise/lower `denoise`; "leave this
clip as recorded" → `polish=off` on that segment. A take remembers its microphone (`segment.mic`: the browser's
device label, sent by the recorder as `record/start {mic}`, kept in the manifest); `render.polish_on(p, setting, mic)`
treats `auto` as off for a good mic (`media.good_mic`, the Python twin of app.js `GOOD_MIC`: DJI, Rode, Shure, interfaces…),
so DJI takes stay as recorded and the Anker webcam-class takes get polished. Clips imported from files have no `mic`.
`finalize_recording` writes `polish: off` onto a good-mic take so the decision is remembered on the clip itself;
changing it needs an explicit force: `PATCH segments/{id} {polish: "on", force: true}` (409 without it), the GUI's
Voice select asks "Clean it up anyway?", `vlog set PROJ sN polish=on --force`. Mics Kris marks as good in the recorder
("trust this mic") go to config `good_mics` (`PUT /api/settings {good_mics}`) and count like the built-in list
(`media.good_mic(label, cfg.good_mics)`; segment JSON `good_mic`). Level matching (gain only) still applies to them.
On 2026-11-15 Kris wanted the polish off "most of the tracks": the one-channel takes were the DJI receiver, the stereo
desk take the Anker, so `audio.polish: false` + `polish: on` on the Anker pieces.
The polished sound of each clip is cached as `cache/<name>.voice.<ch>.<hash>.flac` (`media.polished_audio`, 16-bit,
written `VOICE_HEADROOM` down): the denoiser is single-threaded at ~9× realtime and ffmpeg runs the whole filter graph
in one thread, so with it inline a 15-min export took 25 min. `media.prepare` builds it in the background after import;
`render.render` builds the missing ones in parallel first (`render.voice_jobs` → `media.polish_many`, `status()` →
`job.message` "polishing voice tracks…"); `build_plan` uses the file as an extra `-ss in -t len -i` input when it is
there, else the inline chain (same sound within 0.1 dB). Faster-than-1× clips and insets put `fps=N` right after the
`setpts` speed change so the HDR tone-map / scale only see kept frames (a 4× HDR B-roll: 0.5× → 1.6× realtime).
Jobs: `POST render` while an export runs returns the running job (the GUI joins it; a preview no longer cancels an
export); `openProject` re-attaches to a running job after a reload (`GET /api/jobs`).
The final master (`render.MASTER_LUFS` -16) is a static gain + true-peak limiter when `match_levels` is on
(single-pass `loudnorm` is an AGC that pumped room noise up between phrases); `loudnorm` only when it is off.
Lens correction (the wide-angle webcam's barrel distortion): a take remembers its camera
like its mic (`segment.cam`: the browser's device label, sent by the recorder as `record/start {cam}`, kept in the
manifest; on a screen take it goes on whichever picture came from the camera, `Pip.cam` for the inset, and
`edits.swap_pip` moves it along). Config `lenses: [{match, k1, k2}]` (`match` = substring or regex on the camera label,
`config.lens_for`, `clean_lenses`; `PUT /api/settings {lenses}`, `vlog config lenses='[{match: Anker, k1: -0.12}]'`) says
how to straighten each camera; a clip can say `lens: off` or carry its own `lens: {k1, k2}` (`Segment.lens`: None =
the camera's entry, "off", or a tuple; `project.lens_value` parses all spellings; `PATCH segments/{id} {lens: null |
"off" | {k1, k2}}`, `vlog set PROJ sN lens=-0.12,0.02|off|auto`). `render.lens_params(seg.lens, seg.cam, cfg.lenses)` →
`render.lens_filter` puts `lenscorrection=k1=..:k2=..:i=bilinear` in the clip's `vchain` right after the speed `setpts`
and before the scale (after the HDR tone-map for HDR sources: the filter is 8-bit); the inset's `pchain` gets it for
`pip.cam`. `build_plan(..., lenses=)` defaults to `Config.load().lenses`. Segment JSON: `cam`, `lens` (own setting),
`lens_effective` (what the export applies), `lens_source` (camera | clip | off), `lens_match` (the config entry hit).
`vlog show` prints `cam='…'  lens=-0.120,+0.020 (camera|this clip)`. GUI inspector *Lens*: k1/k2 sliders
(-0.5…0.5, step 0.005), mode *For this camera* (rewrites the matching `lenses` entry, or adds one named after the
label) / *Every clip in this vlog* (`POST segments/patch {ids: all clips, patch: {lens}}`; `lensModeOf` reads it back
as `all` when every clip carries the same own setting) / *This clip only* / *No correction*; a clip with no `cam` gets a
*shot with…* select (`knownCameras()`: the vlog's takes, the config entries, the browser's cameras → `PATCH {cam}`),
the multi-selection inspector has a *Lens (every clip)* row (same as the first / each camera's own / off), the recorder
shows `#recLens` under the camera (straightened, or "straighten it…" → `openCalibration`), and a corrected still from
`GET /api/projects/{name}/frame?src&t&k1&k2&w`
(one ffmpeg JPEG, cached in `cache/<name>.frame.<t>.<k1>.<k2>.<w>.jpg`, debounced 250 ms). The live player applies it
too: `VP.lensApply(video, k, fit)` lays a WebGL canvas twin (`canvas.lensgl`, shader = the lenscorrection formula,
r² = 4(dx²+dy²)/(w²+h²)) over the `<video>` (which keeps playing with `visibility: hidden`; the twin copies its
opacity/geometry each frame, so fades and boxes still work); `present` uses `segment.lens_effective`, `syncPip` the
inset's `pip.lens_effective` (pip JSON), the inspector sliders preview through `VP.lensOverride(segId, k)`.
Automatic calibration (`calib.py`): `GET /calibration` is a printable 10×7 checkerboard (24 mm squares,
`calib.pattern_png`); the GUI sheet `openCalibration(camLabel)` (inspector "Measure it automatically…", settings
"Straighten a camera lens…") opens the camera, POSTs a JPEG every 650 ms to `POST /api/calibration/{id}/frame`
(`/start {cam}` first); `calib.find_board` (OpenCV `findChessboardCornersSB`) returns the inner corners, each
distinct view (centroid moved ≥3 % of the width) is kept, `coverage` is a 3×3 grid; `/solve` runs `calib.fit`
(plumb-line: `undistort_points` inverts ffmpeg's dst→src model by Newton, `straightness` = RMS distance of each
board row/column from its best-fit line, coarse grid over k1 ∈ [-0.6, 0.3] × k2 ∈ [-0.3, 0.3] then three refinements)
→ `{k1, k2, rms_before, rms_after, improvement, boards, coverage}`; the sheet auto-solves once the grid is covered
(≥6 views, or 14 anywhere), shows the live picture corrected through the same WebGL twin, and `/save` writes the
entry via `calib.save_lens` (updates the `lenses` entry the label already falls under, else adds `{match: label}`).
`/preview.jpg?k1&k2` remaps the last frame with `cv2.remap` (same model). CLI `vlog calibrate CAM img...`
(`--pattern out.png`, `--dry-run`). Synthetic check: a board distorted with `lenscorrection=k1=0.22:k2=0.05` fits to
k1 ≈ -0.206, lines 0.56 → 0.035 px; ffmpeg with the fit → 0.02 px. When Kris says "the webcam makes the walls bend /
fix the fisheye" → calibrate (or set the camera's entry, k1 ≈ -0.1 … -0.2 for a 110° webcam, k2 small); "leave this
clip as shot" → `lens=off`.

Selection, groups, unlinked sound (GUI `SELS` set + primary `sel`/`selVo`; `select(id, {toggle, range})`,
`selectVo`, `selectAll`, `paintSelection`): click = the clip and its group, ⌘-click toggles, ⇧-click = the range of
timeline indices from the last clicked (`selAnchor`); `renderMultiInspector` for >1 selected (Group ⌘G / Ungroup ⇧⌘G
→ `POST segments/group|ungroup {ids}`, Mute, Unlink/Link ⌘L, Delete ⌫ → `POST segments/remove {ids}` (segments and
vN layers, one undo step, `edits.remove_many`), speed/voice/transition for all → `POST segments/patch {ids, patch}`
(`apply_patch` = the PATCH body applied per segment), Move ←/→ = `moveSelection`); drag-and-drop moves the whole
selection; `Segment.group` is a tag (`edits.group` → `p.next_group()`, `ungroup`); `.block.grouped` draws a coloured
bar (`--gc`). Unlinking: `edits.detach_audio(p, sid)` turns the clip's sound into a `Voiceover` of `kind: clip`
(`file`=the clip, `in`/`out`/`speed`/`channel`/`mic`/`from` = the segment id, `at` = its timeline start; the clip
gets `mute: true`), `relink_audio(p, vid)` reverses it; `POST segments/{sid}/unlink` → `new_id`, `POST
voiceovers/{vid}/link` → `seg_id`; `PATCH voiceovers/{vid}` also takes `in`/`out`/`speed`/`channel` for that kind;
segment JSON `audio_unlinked` (layer id), `group`; layer JSON `kind, from, from_present, in, out, speed, channel,
mic, duration, url (proxy/src), lufs, channel_effective, polished, pregain`. GUI: A1 block of an unlinked clip is
hatched "⛓ on A2"; kind-clip layers draw on an **A2** lane (`.snd`, waveform from `/wave?start&end`, rows packed when
they overlap, `voDrag` moves them in time → `PATCH {at}`), narration stays on VO; `AUD` plays them from the clip's
proxy/src at `in + (t-at)·speed`, `playbackRate = speed`, routed like a clip. `render.py` already mixes kind-clip
layers through `sound_chain` (`-ss in -t len` input). `edits.follow_content` keeps them on their frames through clip
edits. CLI `vlog group|ungroup PROJ s3 s4`, `vlog unlink PROJ s3`, `vlog link PROJ v2`; `vlog show` prints
`group=g1` and `SOUND … (unlinked from s3)`. When Kris says "move these three together" → group them; "I want the
sound of this clip under the next one" → unlink, drag the A2 block (or `PATCH at`).
Every audio layer (narration too, since 2026-11-20) plays the part of its file `in`→`out` (None = the end) at `speed`
(clip kind only) through its `channel` setting: `render.py` has one path for both kinds (`sound_chain(... v.channel,
v.polish, v.mic)`), the layer JSON carries `in/out/duration/channel/one_sided/channel_effective/lufs/pregain` for both,
`PATCH voiceovers/{vid}` takes `in`/`out`/`channel` for both (a channel change re-measures the loudness), and
`media.ingest_recording` no longer downmixes narration to mono (`-ac 1` gone) so a receiver on one side is detected
(`one_sided`) and sent to both ears like a clip's. `edits.split_voiceover(p, v, t, file_duration)` splits a layer at
timeline time `t` into two pieces of the same file (`src_out` = cut / `src_in` = cut, same settings; `relink_audio`
drops every piece of a clip's sound); `POST voiceovers/{vid}/split {at}` → `new_id`; GUI: inspector "✂ Split at
playhead" (`splitVo`), the toolbar ✂ splits the selected layer when the playhead is inside it (`voUnderPlayhead`,
`updateCtx`) and the clip otherwise, the inspector shows *In → out*, *Channels* and *Voice* for narration too, the
player routes narration through `VP.route` from `in`; CLI `vlog voiceover PROJ split --id v2 --at 0:45`, `vlog set
PROJ v2 channel=right|in=|out=|at=` (`_seg` resolves layer ids). Scratchpad tests: `test_vo.py`, `cdp_vo.py`. When
Kris says "my voiceover is only in one ear" → it should already be auto; else `vlog set PROJ v1 channel=right`; "cut
the narration here and move the rest later" → split at the playhead, drag the second piece (or `set v2 at=`).

Parallel export (`render.render(p, mode, workers=)`, config `render_workers` 0 = one per core, `--workers` on
preview/render, settings `render_workers`): `render_parallel` cuts the timeline into shards at safe points
(`shard_bounds`: candidates every half second on whole frames outside `no_split_zones` — transitions, title cards,
caption/picture/credit fades, inset dissolves, global fades, `EDGE_GUARD` 0.6 s; never < `MIN_SHARD` 4 s, about
`SHARDS_PER_WORKER` 3 per worker), runs one video-only ffmpeg per shard (`build_plan(..., window=(t0, t1),
part="video")` → `<project>/cache/render/<mode>/vNNN.mp4`) on a thread pool plus one audio-only pass
(`part="audio"` → `audio.m4a`), then stitches with the concat demuxer `-c copy`. Exactness: every segment is cut to
`nf = round(end·FPS) − round(start·FPS)` frames (`fps=N,tpad=stop=3:stop_mode=clone,trim=end_frame=nf`, inputs read
+0.25 s spare), so shards match a single pass frame for frame (PSNR ≥ 43 dB vs serial in tests) and never drift from
the audio; `window_layout` clips the layout to a window (`Placed.skip`/`cut_end`, captions and `timed_overlay` images
/credits clipped, global fade-in only in the first window / fade-out in the last); inputs get `-an`/`-vn` so a video
shard never decodes sound; `_hwdec` adds `-hwaccel videotoolbox` for HDR HEVC. A 15-min real vlog: ~8 min single
pass → 185 s (≈4.9× realtime) on 14 cores. `workers=1` is the old single pass (tests that inspect the graph use it).
Two export bugs found on 2026-11-19 (the picture ran 1.7 s ahead of the sound by the end, and an unlinked take's sound
played over the intro): (1) a screen take stores a frame only when the screen changes (a still screen: one a second,
`REC_*-screen.mp4` is VFR), and a browser take's sound outlasts its picture by up to a second, so a piece whose seek
landed in such a gap, or ran past the last frame, came out short (`tpad=stop=3` padded 3 frames) and every later
picture was early. Every clip (and inset) is now read from `SEEK_BACK` (3 s) before its in point and never past
`probe.video_end - 1` (`_lead_in`), and `_grid_chain` heads the video chain with `fps=FPS/speed` (the grid first: gaps
are filled by cloning, a faster clip is decimated before the tone-map/scale), `tpad=stop=N:stop_mode=clone` (the last
frame cloned on for as long as the piece needs), `trim=start=back:end=…` (the lead-in off again), `settb=AVTB` (fps
leaves a 1/rate timebase that would wreck the later `setpts=PTS/speed`), `setpts=PTS-STARTPTS`; the `exact` tail pads
with `tpad=stop=nf`; the sound read along with the picture gets `atrim=start=back`; `window_layout` drops a piece that
rounds to no frame. (2) ffmpeg 7.1's `adelay` stamps the silence it inserts with garbage pts when its input was seeked
(`-ss`: an unlinked AAC take, a polished cache read from its in point), so the layer played at 0: every delay goes
through `_delay(seconds)` = `adelay=…:all=1,asetpts=N/SR/TB`. Kind-clip layers also end at their out point
(`atrim=duration`). (3, 2026-11-20) `sidechaincompress` closes its output the moment its main input ends and throws
away whatever of that input is still queued (1-2 s, varying with thread timing): a single-pass export with narration had
28-29 s of sound under a 30 s picture (the parallel export's audio-only pass happened not to). Every ducking site goes
through `_duck(key, compressor, total)` = `apad` on the main input, the compressor, `atrim=duration=total`. Scratchpad tests: `test_vfr.py` (frame gaps / short footage, serial = parallel), `test_layers.py`
(layer placement, raw and polished).

HDR export (2026-11-20; Kris: iPhone clips "look like shit" after export — measured: the SDR export's tone-map equals
Apple's own `avconvert` SDR conversion to within 1 % and the encoder loses < 1 dB, so the loss is HDR→SDR itself).
`output.hdr: true` (GUI presets "HDR · 1080p HEVC" / "4K · HDR HEVC", `vlog render --hdr`, `vlog set PROJ output
hdr=true`; `vlog set` now takes `audio|output|style` sections) makes `build_plan` run a 10-bit graph (`hdr_out`, `PIX`
= `yuv420p10le`, every `overlay` gets `:format=yuv420p10` or it would drop to 8-bit): HLG sources pass through
untouched (bit-identical through scale at the same size), PQ sources go `zscale` → HLG at 1000 nits
(`_hdr_passthrough`), SDR videos get `TO_HLG_YUV` after their scale/pad and PNGs `TO_HLG_RGB` (zscale to BT.2020 HLG
with `npl=203`: SDR white → 75 % HLG = 203 nits, BT.2408; measured 721/1023), RGBA overlays go through `png_frames`
(split → alphaextract / colour via zscale → alphamerge, 8-bit: zimg drops alpha and alphamerge is 8-bit only), the
final `HLG_TAGS` setparams, encoder `hw.hevc(br, ten_bit=True)` (Main 10 on VideoToolbox / NVENC / libx265) with `-pix_fmt p010le` at the full `br` (16 Mb/s
at 1080p30) with BT.2020/arib-std-b67 flags. Previews stay SDR. The software SDR fallback `_hdr_chain("sw")` is now
zscale + `tonemap=hable` (the old swscale options don't exist in this ffmpeg). zscale IS available in this ffmpeg
(only drawtext is missing). Scratchpad test `test_hdr.py` (tags, frame count, white card / white clip at 721, caption
drawn, HLG clip PSNR ≥ 38 dB vs source, serial = parallel, SDR still 709). Lens correction is skipped on HDR sources
in either mode (8-bit filter). When Kris says "the iPhone clips look dull/washed out in the export" → the HDR preset
(or explain SDR); "make it play everywhere" → an SDR preset.

## The server package (2026-12-03)
`src/krisvideos/server/` is the web API (it was one 2,900-line `server.py` whose routes all lived inside a
`create_app(cfg)` closure). Plain module-level routes on one `app`; nearly every mutating route is `p = load(name)` …
`commit(p)` … `return project_json(p)`.

| file | what is in it |
|---|---|
| `core.py` | what the routes share, no routes: `app`, `cfg`, `REMOTE`, `Job`/`JOBS`, `History`/`HISTORY`, `project_dir`/`load`/`peek`/`commit`, `project_json` (+ `pip_json`, `ai_json`, `state_sig`), `pairs_*`, `chrono_at`, `autocut_added`, `file_duration`, `start_render` |
| `projects.py` | `/`, `/static`, `/media`, strips and waveforms, undo/redo, settings, the project list / new / rename / delete / yaml / PATCH, preview + render + jobs, files picked on the server's machine (`/api/uploads`, `/api/pick`) |
| `timeline.py` | segments (`apply_patch`), group, reorder, title-at, split / cut / keep, V2 `videos`, pictures (`images`), `/frame` |
| `footage.py` | import / upload / prepare, Immich, the day / week picker, the first pass, `on_analyzed` |
| `record.py` | takes (`record/start` … `finish`, `finalize_recording`), voiceovers and unlink / link, narration fit + captions, camera pairing (`pair_check`, `/pair`) |
| `sound.py` | songs and the library, music cues (`stings`) |
| `calibration.py` | lens calibration sessions |

- The modules register their routes when `server/__init__.py` imports them (footage first: `projects.py` calls its
  `import_immich`). Paths that could answer the same request must stay in one module, in order.
- `cfg` is one object, loaded in `core.py`; `create_app(cfg)` (what `serve` calls) copies the caller's settings onto it,
  makes the vlogs folder and adds the `media.ON_LAND` / `ai.AFTER` hooks. The hooks are *not* added at import: the CLI
  imports this package for `HISTORY` and must not start pairing or analyzing. The vlogs folder is always
  `cfg.vlogs_path` (there is no `root`).
- A route that is never exercised hides a missing name until someone clicks it: run pyflakes over the package after
  moving code (`uv run --with pyflakes python -m pyflakes src/krisvideos/server`).
- `dev/check.sh [BASE_REF]` runs one recorded session (`dev/golden.py`: every read view, ~90 API edits and the CLI on
  a shadow copy of the real vlogs, then a vlog made in the sandbox from synthesized clips for everything that writes
  media: imports, recorded takes, pictures, songs, pairing, the AI's cut, a preview render) against a commit and the
  working tree, plus the page in headless Chromium, and prints what differs. A refactor must come out identical.
  `KV_CHECK=<dir>` is its sandbox; ports 8791 / 8792; ~8 min. The shadow vlogs' `clips/` `audio/` `assets/` are links
  to the real folders: never add a step there that writes media.

## Running on sonic (Linux server)
Since 2026-11-26 the app is hosted on the `sonic` server and Kris uses it from the Mac in a browser window.
- `hw.py` picks the platform: VideoToolbox on a Mac; on Linux NVENC (RTX 3050) or libx264, HDR via
  zscale+tonemap (`hdr_mode "zs"`, falls back to `"sw"`); `KRISVIDEOS_ENCODER` forces one. Fonts on Linux come
  from fontconfig (`titles._fc_match`); a missing family (Avenir Next) falls back to Lato.
- `server.REMOTE` (Linux, or `KRISVIDEOS_REMOTE=1`): no macOS dialogs/Finder. The GUI's `pickPaths(kind)` uses
  the browser file chooser and `POST /api/uploads` (saved in `<vlogs>/.uploads/`), clip imports upload straight
  to `/projects/{name}/upload`, "Show in Finder" becomes Download. Deleted vlogs go to `<vlogs>/.trash/`.
- Service: `systemctl --user {status,restart} krisvideos` (`~/.config/systemd/user/krisvideos.service`), listens
  on 172.17.0.1:8765 for Caddy (`/srv/caddy/Caddyfile`). Vlogs: `/mnt/nvme2tb/kmicinski/Vlogs`; config
  `~/.config/krisvideos/config.yaml`. Needs a modern ffmpeg in `~/.local/opt/ffmpeg/bin` (`scripts/get-ffmpeg.sh`; Ubuntu's 4.4 is too old). Use 8.1: the 9.x builds need NVIDIA driver ≥ 610 for NVENC (sonic: 595), and `hw.encoder()` silently falls back to libx264 when NVENC won't open.
- After a code change: `systemctl --user restart krisvideos`; the browser just reloads.
- Kris reaches it at https://videos.kmicinski.com (Caddy + Authelia, 90-day remember-me; LAN clients resolve it to
  sonic via dnsmasq, so video stays on the LAN). HTTPS is what lets the browser use the Mac's camera/mic.
- Quick capture: `?record` (`?record=screen`) opens today's vlog (created with the intro if missing),
  seeks to the end and opens the recorder (`quickRecord` in app.js); `?record=voiceover` opens the voice strip instead. `scripts/mac-launchers.sh` (run on the Mac)
  makes `KrisVideos.app` and `Record Vlog.app`, chromeless Chrome windows on those URLs. When Kris wants recording
  even faster, this is the path to shorten.

## Music library, and settings from the Mac (added 2026-11-28)
- `library.py`: songs kept on the server for every vlog, in `cfg.music_path` (config `music_dir`, "" = `<vlogs>/.music/`);
  `library.yaml` there remembers what each was last used with (`credit`, `volume`, `start`). `GET .../songs` returns
  `library: [{path, file, name, size, credit, volume, start}]` (songs already in the vlog's `audio/` left out) next to
  `songs` (which carry the remembered `credit`/`volume`); the music sheet lists them under "Your music", picking one
  `POST .../songs {path}` copies it into the vlog and fills the credit + volume in (`recall`; a credit Kris typed is
  kept). A song chosen from a file (an upload) joins the library (`library.add`, the `<stamp>-` upload prefix dropped);
  `POST stings` with a credit / volume → `library.remember`. To add songs by hand: drop files into the folder.
- From the Mac: `scripts/mac-push-settings.sh` (run on the Mac: `ssh -p 2222 kmicinski@ssh.kmicinski.com 'cat
  ~/projects/vlogs/scripts/mac-push-settings.sh' | bash`; sonic cannot reach into the Mac) tars config.yaml, the
  masthead / intro song / default music files, every song in `<vlogs>/*/audio/` (not `VO_*`) and each project.yaml to
  `<vlogs>/.from-mac/`; `vlog import-mac [DIR] [--dry-run]` (`library.import_mac`) merges: every setting but the
  machine's own (`library.MACHINE_KEYS`: vlogs dir, Immich, port, AI, workers), the pointed-at files → `<config>/assets/`,
  songs → the library with their last credit/volume/start (a vlog's `sting.*` copy of the intro song is skipped), then
  restart the service. Test: scratchpad `mactest/` (fake Mac home, `stat`/`ssh` shims, `ui.py`).

## Day picker, shooting order, local AI (added 2026-11-27)
- `chrono.py`: `shot_at` gives each clip one UTC shot time, trusting in order Immich's fileCreatedAt (kept in
  `cache/sources.json` by `note_source` when a clip comes from Immich), Apple's `com.apple.quicktime.creationdate`
  (has its offset), a date+time in the file name (local wall time in config `timezone`, default this machine's zone
  *by name*), `creation_time` (read as local wall time for GoPro/DJI/Insta360, which write local time labelled UTC),
  then the file date (`how: file`, shown as "time?"). Config `clock_offsets: {device: seconds}` fixes a camera whose
  clock is off. `used_index(root, exclude)` = which other vlogs' timelines use a clip (keys `immich:<id>` and
  `file:<name>:<size>`). `insert_index` / `sort_timeline` keep clips in shooting order; a title card stays with
  the clip after it, the intro stays first. Every add path (picker, drop, files, Immich library, trimmer queue)
  inserts in shooting order; recordings still go at the playhead.
- Picker (`web/picker.js`, `GET /api/projects/{name}/day?date=`, `POST .../day/apply {days: [{date, picked}],
  remove_unpicked, trim}`, `POST .../sort`, `GET /api/immich/video/{id}` Range proxy for hover scrubbing).
  Clips used in another vlog start unpicked ("used Nov 24"); clips < 1 s too. Apply = download, add in order,
  take unpicked ones off the timeline: one undo step. Keys: arrows, Space, Enter (closer look), A / ⇧A, [ ], ⌘⏎,
  W day/week, F first pass.
- `ai.py` (optional extra `uv sync --extra ai` — a plain `uv sync` REMOVES torch/whisper/ultralytics; models via
  `scripts/get-ai-models.sh` into config `ai_models_dir`): per clip `cache/<name>.ai.json` (`VERSION` 2) = samples
  ~1/s `[t, people, area, conf, luma, sharp, motion]` (YOLO yolo11s fp16 on keyframes), `sig` (per sample, 128
  base64 chars: 8×8 Y + 4×4 CrCb thumbnail) + Whisper large-v3-turbo words. CTranslate2 needs CUDA 12 cuBLAS/cuDNN
  from the nvidia-*-cu12 wheels (`_cuda12_libs` preloads them; torch is CUDA 13). `empty_spans` = nobody in frame and
  nothing said for ≥ `ai_min_gap` (3 s), padded 0.5 s; `keep_ranges`, `summary`, `activity` (5-s footage log rows),
  `scenes(a, min_len=4)` (coherent stretches split on a view change / drift / people or talking starting or
  stopping: start, end, people, people_frac, motion, luma, speech, words, said, rep = typical sharp frame time, sig)
  derive from the raw signals; `similar(sig1, sig2)` 0–1 (≥ 0.7 same place, other rooms ~0.3–0.5), `sig_distance`,
  `sig_at(a, t)`. Speed: frames decode on NVDEC (`hw.keyframe_decode_args`, redone on the CPU if ffmpeg fails) in a
  reader thread while YOLO runs batches of 16 and Whisper listens in parallel: 24-min HEVC clip 85–160 s → 9–13 s,
  a 61-min set of 23 clips in 61 s. Whisper: Silero VAD defaults (shorter silences clipped replies), plus
  `hallucination_silence_threshold`, dropping loops / unsure / lone "Thank you." segments; words clamped to ≤ 1.5 s.
- Auto-cut: a clip landing (`media.prepare_async` → `media.ON_LAND`, before thumbnail/proxy) → `ai.analyze_async`
  (one worker; `ai.GPU` lock held by every `analyze`) → `on_analyzed` (server) →
  `ai.autocut_ready` cuts segments listed in project.yaml `ai.pending` (set by `autocut_new` when a clip is added
  before its analysis exists); a clip with nobody in it is removed. Events go to `ai.log` (GUI toast); one undo step.
  Clips with a pip or overlays are left alone. CLI `vlog analyze PROJ`, `vlog autocut PROJ [sN...]`.
  Many clips: `ai.analyze_many(folder, srcs, cfg, progress(done, total, src, step), cancel=Event, errors={})` →
  {src: analysis}; cached ones at once, joins jobs already queued, a bad file goes to `errors` and the rest go on.
- Week flow ("take the week's footage, make a vlog I only narrate"): a week vlog is named after its first day,
  `2026-11-21-week` (sorts with the day vlogs; `2026-W48` also works), titled "Week of Nov 21". `openPicker({start,
  end})` / `openPicker()` on a week vlog / W in the picker = week mode: one grid, a sticky header per day ("Monday,
  Nov 23 · 19 videos · 43 min", All/None per day), gaps > 1 h as cells in the flow, a 7-day strip in the top bar
  (click = scroll there), `[ ]` move a week; days are fetched in parallel (`GET /day` each, Immich searches cached
  60 s). In week mode actions cover the week on screen; in day mode the day plus days whose picks changed
  (`PK.touched`). Picker state uses uids `"<date>|<key>"` (`PK.flat`, `PK.byU`). F (or "✦ Make first pass") opens
  the panel: length 3–20 min, "anything to focus on or skip?", Smart (Claude) / Quick (local) (localStorage
  `kv.fpEngine`, `kv.fpMinutes`, `kv.fpPrompt`) → `POST /api/projects/{name}/firstpass {days: [{date, picked}],
  minutes, prompt, engine: claude|local|auto}` → a `Job` of kind `firstpass` with `job.stage` (download | analyze |
  plan | apply) and `job.info` (`stages` [{key, label, lo, hi}], `clips`, `footage`, `current` {name, thumb_url,
  duration, local}, `done`/`total`, `bytes`/`total_bytes`, `eta`, `step`, at the end `plan` {title, summary,
  engine, target, total, warnings, pieces} and `render_job`). Stages: `fetch_picked` (the shared downloader, also
  used by `day/apply`; `Immich.download(progress=, cancel=)`) → `analyze_picked` (`ai.analyze_many` when it exists,
  else `ai.analyze` per clip on `ai._pool`) → `planner.make_plan` (Claude failing falls back to local with a
  warning) → `planner.apply_plan` + `commit` (one undo step) → `start_render(name, "preview")`. The progress view
  (stages, the clip being looked at, a reel, ETA) minimizes to the job bar (Esc; a click on the bar reopens it,
  `fpReattach` after a reload); when done the picker closes and a result card shows the plan; N narrates
  (`openNarrate()`, the voice strip). New vlog sheet: "This week's footage" / "One
  day" (`kv.newKind`), also on the welcome screen.
- Dev sandbox: `KRISVIDEOS_CONFIG_DIR=/mnt/nvme2tb/kmicinski/kv-dev` (own config + vlogs, real Immich, test clips in
  `raw/`), headless Chromium for UI checks in `kv-dev/pw` (Playwright, `PLAYWRIGHT_BROWSERS_PATH=kv-dev/pw/browsers`).

## First pass (planner.py, added 2026-11-27)
"Take all my footage and make a vlog I only have to narrate": `vlog firstpass PROJ [--minutes 10] [--prompt "…"]
[--engine local|claude] [--dry-run] [--all] [--last]`. Clips = the timeline's clips + the ones the last plan
used (`project_sources`; every video in `clips/` when the timeline has none, or `--all`), whole files; missing analyses
run first. It prints the plan (output time, clip, in→out, speed, on-screen length, shot time, note), then replaces
everything after the intro cards with it (one undo step). Voiceovers/pictures/music stay; new segment ids never reuse
old ones. `--last` re-applies `cache/plan.json` without planning.
- `make_plan(folder, srcs, target_secs, prompt, engine, cfg, progress, cancel, model)` → `Plan` (`pieces: [Piece]`:
  kind clip|title, src, in_/out/speed, `note` = the narrator's teleprompter beat, `mute`, `role` talk|work|broll|day,
  `cand`, `when`); `apply_plan(p, plan, keep_intro)`; `load_plan(folder)`; `plan_text(plan)`.
- Local engine (deterministic, ~0.1 s for a day): per clip, *talk* = Whisper words grouped into sentences (cut at
  word edges ± `TALK_PAD`, a dangling fragment after the last full stop / before the first one dropped, ≥ 4 words),
  kept at 1×; worth most when it stands out from silent work (`chatter` = speech share of ±60 s around it), least when
  it is part of > 90 s of unbroken talk (`long_talk`: on Nov 24 that was a true-crime podcast playing in the shop);
  *work* = the rest minus `ai.empty_spans` and dark runs, split only at a real change of view (`ai.scenes` neighbours
  with `ai.similar` < 0.2 and ≥ 20 s each side; him walking past the lens drops similarity to ~0.25; else luma
  jumps); *broll* = a short clip with nobody in it (≤ 4 s, gone when squeezed hard). Work is grouped into *activities*
  (≤ 10 min apart, same day, same steadiness, same place = signatures `ai.similar` ≥ 0.25, else similar light); the
  activity's total length sets its speed (`SPEED_CURVE`: 20 s → 2×, 5 min → 16×, 1 h → 60×; `snap_speed` to 2, 3,
  4, 6, 8, 12, 16, 24, 32, 48, 64, 100…), its first/last piece `REVEAL` 1.5× slower; a lone piece > 5 min gets its own
  start/middle/finish. `fit` bisects one compression factor (0.3–6×, short activities resist via `k`) to hit the
  target (+3 %), thins talk beyond 40 % of the target (lowest value first), drops the lowest-value pieces only if
  even 6× is too long, always keeps the best talk. Clips faster than 2.5× are muted. Synthetic checks: scratchpad
  `test_planner.py` (curve, fit, determinism, 100 clips in 0.3 s, never all talk dropped, day cards, sentences).
- Claude engine ("Smart"): **never spends money**. It runs only with `engine="claude"` (`auto` = local, the CLI
  default is local) and only after `claude_subscription_ok()` → (ok, why) — `claude auth status` JSON must say
  loggedIn, authMethod "claude.ai", apiProvider "firstParty", a subscriptionType — checked right before each run with
  the same `_clean_env()` the run gets (every ANTHROPIC_*/CLAUDE_* (but CLAUDE_CONFIG_DIR)/AWS_*/GOOGLE_*/Vertex/
  Bedrock/Azure variable removed, so no API key, gateway or cloud billing can be picked up). Otherwise: the local
  plan + "Smart needs this server's Claude subscription login (…); used Quick instead". `cache/plan/claude/` gets `footage.md` (per clip: time, candidates with ids, activity table),
  `sheets/sheetNN.jpg` (labelled keyframes "IMG_7829 1:23 c12", ≈ 4 + 3·√minutes per clip, ≤ 1100 tiles, frames
  cached in `cache/plan/frames/`), `prompt.md`, `answer.json`. `run_claude` = `claude -p --safe-mode --tools Read
  --permission-mode dontAsk --permission-prompts none --strict-mcp-config --json-schema …` with CLAUDE*/ANTHROPIC*
  env (above), 15-min timeout, stream-json progress. `_repair`
  validates (clip exists, times clamped, overlaps trimmed, shooting order) and re-fits with `fit` when its total is
  outside 0.9–1.1× the target. Any failure → the local plan with a warning. A day (47 clips, 3 h) took 2:40.
- When Kris says "make it 8 minutes" → `vlog firstpass PROJ --minutes 8` (re-plans from the same clips; the local
  engine is instant); "more of the cabinet, less driving" / "skip the errands" → `--prompt "…" --engine claude`;
  "put the last plan back" → `--last`; "undo the first pass" → `vlog undo PROJ`.

## Voiceover: the voice recorder strip (2026-11-29; replaces the full-window booth of 2026-11-27 and the recorder's Voiceover tab)
- **One way to record voice**, inside the editor: `web/narrate.js` `openNarrate()` docks a dark strip (`#voBar`, in
  `index.html` between the player and the timeline; CSS block "the voice recorder" in style.css). Every entry point
  is that strip: key N, header "● Voiceover" (toggles), Add ▸ "Record voiceover…", `?record=voiceover`, the first
  pass's "Start narrating", `openRecorder('voiceover')` (redirects). The Make clips page (`openRecorder`, R, the
  header switch) is camera + screen only and closes the strip. Kris hated the booth because it locked him in ("the narration view
  sucks, it locks me in"): never build a mode that hides the timeline again. The strip is non-modal — clicks,
  marks, selection, Space = play, ⌘Z, every edit work while it is open; Esc / ✕ / the header button close it at once
  (no summary screen; a take in progress is ended and kept, it saves in the background).
- **Where a take goes** (`nrTargets` / `nrTarget`, shown as chips in the strip, the one in force lit; a dashed red
  band `#voSpan` on the timeline): the marked part (I / O) > a selection made for it (several clips: first to last; or selected
  narration blocks on VO = re-record exactly that piece) > from the playhead (open-ended). One selected clip is
  only where he last clicked, so it stays a chip he can pick and the playhead wins, until he picks it once.
  Clicking a chip overrides until the marks / selection change; playhead-vs-selection then sticks as a habit
  (`kv.narrTarget` sel | head; unset = the rule above). A take
  over a stretch starts at its start (not the playhead) and stops by itself at its end: the mic runs `NR_TAIL`
  0.25 s on and the server cuts the layer at `until` (`record/start {until}` → `vo.src_out`), so it covers the
  stretch to the millisecond. Opening with the playhead at 0 or at the end moves it to the first clip.
- **Keys with the strip open**: N records (or the red button; count-in 3-2-1 over the picture unless switched off,
  `kv.narrCount`); while a take is counted in / recorded the keyboard and the timeline belong to it (`body.vo-rec`:
  header, toolbar, timeline, inspector take no clicks): Space / N / Esc / Enter end it (kept; the playhead stays
  where the words stopped, so N again carries on = a new take), ⇧N starts it over (thrown away, session deleted), M
  drops a marker on the clip playing. Idle: ⇧N / "↺ Redo" redoes the last take (same stretch; `record/start
  {replaces: <its file>}` → `edits.drop_take` removes every piece of the old take in the same commit, one undo
  step brings it back), L / "▶ Listen" plays it back, ⌘Z / ⇧⌘Z are the editor's (a take = one step; `#voLast`
  shows "undone"). Everything else is the editor's own key.
- Player hooks in app.js, `LIVE = {noVoice, duck, forceLive}`: while the strip is open the player is always the
  live timeline (never the rendered preview, which has the old narration baked in); while a take records the
  narration layers are silent (`AUD.sync` skips `kind != clip`) and clip sound is ducked as if narration played.
  The recorder starts, and on its `onstart` the timeline plays, so the layer's `at` is where the take started.
  `jobDone` hands a finished render to `nrJobDone` (no seek under a take). A project that arrives mid-take is
  applied when the take ends (`NR.pendingP`). Opening another vlog closes the strip (`nrTick`).
- In the strip: state + what will happen ("from 0:32.1, stops by itself after 0:08.9 · replaces 0:04.2 of
  narration"), L/R meter with peak hold + CLIP, mic select (`kv.mic`, shared with the camera recorder), Redo, Listen,
  ⋯, ✕; second row: the note of the clip under the playhead (the teleprompter, small; `kv.narrNote`), mic hints
  (clipping, very quiet, one side only, `micQuality` + "It's fine" → `trustMic`), the last take (click = go there).
  **⋯** (`nrMore`): count-in on/off, note on/off, "Go to the next clip without narration" (`nrSilent`), "Slow the
  timelapse(s) that end before your words do" (fit pictures to voice), "Captions file (.srt)", "Put captions on
  the video" / "Take the captions off the video".
- Takes stream through the crash-safe recorder endpoints: `record/start {kind: voiceover, at, mime, mic, punch:
  true, until?, replaces?}` → chunks → `record/{id}/finish` (finishes are chained client-side, so takes never race
  on project.yaml). **Punch-in everywhere**: `punch` in the manifest makes `finalize_recording` call
  `edits.punch_in(p, at, at + layer length, keep=new id)`: every other narration layer (`kind: voice` only —
  unlinked clip sound is never touched) overlapping the take is trimmed (`out` to the take's start, or `in`/`at` to
  its end), split around it (`split_voiceover`) or removed (< `MIN_PIECE` left), in the same commit as the new layer
  = one undo step; the response carries `punched {removed, trimmed, split, seconds, redone}`. Narration never lies
  over narration: a recovered take (Recover bar; the manifest keeps punch / until / replaces) and the one-shot
  `POST /record` with kind voiceover punch the same way. (`POST /voiceovers`, importing an audio file, does not.)
- `narration.py` extras behind ⋯: **fit pictures to voice** (`GET|POST /api/projects/{name}/narration/fit {ids?}`:
  a timelapse (speed > 1.5) whose narration runs past its end is slowed — never below 1× — so the words end
  `FIT_MARGIN` before it does; k = (b − a′)/(E − a′) with a′ where the words enter the segment, since
  `follow_content` keeps them on their frames) and **captions** (`POST .../narration/captions {burn}`: Whisper
  (`ai._whisper`) on each narration file, words cached in `cache/<file>.words.json`, only the part of a layer that
  plays, grouped into ≤ 42-char / ≤ 3.5 s cues → `out/<title>.srt` (`GET .../narration/captions.srt`); `burn: true`
  puts them on the clips as caption overlays, remembered in project.yaml `narration_captions` so a rerun / `DELETE
  .../narration/captions` replaces only those; a fit re-lays burned captions in the same commit).
- When Kris says "redo the narration over the table saw part" → select that clip (or mark the part with I / O), N,
  N: the take covers exactly that stretch and replaces what was there; "that take was bad" → ⇧N; "narrate from
  here" → click there, N, (with a clip selected: the "From the playhead" chip, once — it sticks), N, Space when
  done; "fix just that sentence" → select its narration block on the VO lane, N, N. From the CLI: `edits.punch_in`, or delete/trim the layers (`vlog set PROJ v3
  in=/out=`). When he says recording voice is clumsy, shorten *this* path; do not add a second one.
- Tests (scratchpad, Playwright + `--use-fake-device-for-media-stream`; VP9/WebM clips so the headless player
  shows pictures): `ui_voice.py` (72 checks: the four entry points are one strip, Esc/✕, timeline usable under it, M marker,
  takes at the playhead / resume / marked range auto-stop / selected clip / selected narration, punch-in inside,
  straddling, covering, redo, start-over, undo/redo, listen, ⋯ fit, ✕ mid-take, camera + screen recorder intact,
  reload mid-take → Recover), `ui_live.py` (live player forced while open, a render finishing under a take),
  `check_render.py` (the fake mic's beeps are in the preview only where the layers are).

## Development
- `uv sync`; run with `.venv/bin/vlog ...`; GUI: `.venv/bin/vlog serve --port 8799`.
- Test with synthetic clips (`ffmpeg -f lavfi -i testsrc2=size=1080x1920:rate=30 ...`) and
  `KRISVIDEOS_CONFIG_DIR=<tmp>` so the real config/vlogs are untouched.
- `vlog preview PROJ --dry-run` prints the ffmpeg command. Rendering goes through one
  `filter_complex`; segments are joined pairwise with `concat` (cut) or `xfade`/`acrossfade`.
  Every segment must end at `settb=AVTB`, `yuv420p`, 48k stereo, with `fps=N` placed *after*
  trim/setpts/fade (those drop the constant-frame-rate flag and xfade then refuses the input).
- This ffmpeg (Homebrew 7.1) has **no drawtext** (zscale and tonemap are there): all text is Pillow PNG
  overlays (`titles.py`), HDR→SDR goes through VideoToolbox `scale_vt` with a zscale/tonemap fallback.
- `ffmpeg -vsync` is gone; use `-fps_mode`.
- Rebuild the app bundle after moving the repo: `uv run python scripts/make_app.py`.
