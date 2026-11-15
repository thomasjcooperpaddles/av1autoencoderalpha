# AV1 Pipeline — changelog

Build numbers move by **0.001 on every change**. `VERSION` in
`av1_pipeline_v0_1.py` is the source of truth; `av1_metadata.py`,
`av1_subs.py` and `av1_warp.py` carry copies and selftest fails if they
disagree.

---

> **0.257 onward is the repair pass after the 2026-09-06 → 10-12 batch.**
> Every error in that run's log, what caused it, the documentation each
> fix was taken from, and what was tested is in
> `REPAIR_ROADMAP_2026-10-13.md`. The pre-repair files are in
> `_backup_v0.256_2026-10-13\`.

> **0.272 onward is the 2026-10-21 fix-verify pass**: each bug from the
> month-long run re-checked against its three sources, one at a time.
> Sources, tests and results per bug: `FIX_VERIFY_2026-10-21.md`.

## 0.309 — 2026-11-14 — one GPU job at a time; the name first; HDR keeps its own size; ten-minute visual check; bug check

Tom (2026-11-14), answering the five questions of 0.308: "1. run in cue on GPU. 2. only measure the first 10 minutes
of a film and try to match those frames against anything to verify. After the first 10 minutes, determine
unverifyable and go with best-guess from file name and other data. file name and folder tree names of the film takes
absolute top priority when determining what film it is; as everything in my libaray is majority properly named.
3. Keep them at their own size. 4. recue and delete the incorrect encodes. 5. keep HDR/4k." And: "ensure the files
are named correctly; fix the incorrect 1080p tags. reset, remove bad encodes, and re-cue the files from 11-13 ...
When you are done all those changes, please run another bug-check of the entire code-base."

- **One GPU job at a time (`GPU_LOCK`, `one_gpu_job`, `whisper_in_gpu_queue`).** The encode, the sample encodes, the
  AI upscale, whisper and the visual check's decode each hold one queue while they run. The background pass (one
  thread, so one CPU job) still prepares the next film beside the encode: probe, crop analysis, the audio mix for
  transcription, the Japanese translation. Its whisper step waits for the card, and the log says so.
  - Until now whisper overlapped the encode on purpose; that was measured as near free at the time (10.9 s together
    against 10.6 s for the encode alone). It is serial now because Tom asked for it.
  - The AI upscale's own worker threads call nothing that takes the queue, so they cannot stall on it; a 24 s clip
    was run through the whole upscale path to confirm (below).
- **The file name comes first (`av1_metadata.NAME_FIRST`).** An id stored inside a file (a TMDB or IMDB tag) used to
  be looked up before the name was read. Now the name, with its folders, is searched first, and the stored id is the
  fallback for a name that finds nothing. When the two disagree the log says which was used. An id pinned to a file
  name in `av1_name_overrides.json` is part of the name's evidence and still comes before both (`"pinned"`).
  The runtime rule still decides every match.
- **The visual check reads the first ten minutes (`VERIFY_FIRST_SEC` 600, one frame a second).** It never decided a
  name; now it also stops costing a pass over the film. Nothing close in the window logs "unverifiable from the
  first 10 minutes; the name found from the file name stands". Measured on three finished films: 22, 26 and 43 s
  (the last a 13 GB 4K film that could not finish in 15 minutes before 0.308). All three read unverifiable, including
  one the whole-film pass had confirmed at 1 h 41 min in: fewer films will be confirmed this way, as expected.
- **An HDR picture under the standard height keeps its own size (`HDR_KEEP_OWN_SIZE`, config `hdr_keep_own_size`).**
  No lanczos stretch; the note is `hdr_kept_at_own_size_WxH`. An HDR source that is already AV1 has its picture
  copied in that case, since there is nothing to re-encode it for.
- **Files on Z:.** Record: `moves_2026-11-14_requeue_1113.txt`; journal before:
  `journal_backup_2026-11-14_before_1113_requeue.json`.
  - **The rename pass finished: all 9 passed-through AV1 films renamed**, each with its real height. Two came out
    without a universe number (their source names carry none) and were numbered by hand from the gaps in the
    library: The Last Jedi `StarWars_09`, Deadpool 2 `Marvel_36`.
  - **Height labels audited: none wrong.** Every finished file's `AV1_NNNNp` was compared with its stored height. The
    only two wrong ones were the Dune and No Time to Die copies already set aside.
  - **The four muddy 11-13 encodes re-queued** (Apocalypse Now, Black Hawk Down, Gladiator, Blade Runner); their
    outputs are in the holding folder's `bad_encodes_2026-11-13`. The other two films of 11-13 (A Lobster Tale, The
    New Guy) were ordinary 1080p encodes and were left.
  - **Held pairs, HDR / 4K kept:** the SDR Spider-Man: No Way Home and the 1080-line Terminator Salvation removed.
  - **Two more twice-finished films**, visible only once every film carried its TMDB id: The Hunt for Red October
    (8.41 GB removed, 13.43 GB kept) and X-Men: Apocalypse (6.76 GB removed, 7.31 GB kept, renamed to `Marvel_28`).
    Both sides were 4K HDR, so the lower-sized file went.
  - Outputs were moved to `Z:\2_Storage\_DELETE_duplicates_2026-11-14`, not deleted: a delete on the share is
    permanent, so emptying it stays with Tom. Nine more orphan sidecars went with them.
  - Z: now holds 284 videos: 275 finished AV1 films, all in the standard name form, and 9 unconverted originals
    still in the queue.
- **`films_processed.csv` written**: 276 rows. The rename pass now records what it found in the journal, and the 34
  films it had named earlier were back-filled from their `.info` files, so every row carries a TMDB id.
  - Three pairs of different films share an id in the journal's notes (X-Men: Apocalypse had Civil War's, Far From
    Home and Endgame share one, Logan has Thor: Ragnarok's). The names are right; the stored ids are from the
    September runs. Not changed.
- **Bug check of the code base.**
  - `static_check.py` over all seven modules: 0 findings.
  - Every code change since 0.305 re-read as a diff (pipeline, metadata, GUI).
  - The warnings and errors of the 11-05 to 11-14 runs tallied by kind: all accounted for (timestamps and names,
    fixed; audio-end notes inherited from the sources; duplicates set aside as designed).
  - **Found and fixed, all in code added today:**
    - `retire_stale_copy` would have taken the finished film's own `.info` and `.srt` with the old copy when an
      unidentified film kept its source's name stem.
    - An HDR AV1 source under 1080 lines would have been re-encoded at the same size for nothing (see above).
    - `whisper_in_gpu_queue` looked for its logger only as a keyword; it is passed by position.
    - The rename pass did not record identifications in the journal.
  - **Not covered:** the older parts of the 23,000 lines were not re-read line by line; they were covered by the
    static check, the self-test and the run logs.
- **Checked.** Selftest 452/452 (13 new). Name validation `t_e8.py`: 181 exact, 0 different (the 182nd source is no
  longer in the folder, as before). End to end on S:, three clips through the whole pipeline: an 802-line HDR clip
  came out AV1 at 1920x802, still HDR; a 720p clip went through whisper, the AI upscale (576 frames in, 576 out)
  and the visual check with the queue in place; a third clip failed on my own cut (a mid-scene MP4 copy carries
  lead-in frames), not on the pipeline.
- Installers rebuilt at 0.309; `verify_installers.py` 27/27. Backup of 0.308: `_backup_v0.308_2026-11-14`.

## 0.308 — 2026-11-14 — duplicates cleared and prevented; a log of finished films; the visual check on the GPU

Tom (2026-11-14): "have a check over the code again ... to make sure everything is running as efficiently as
possible ... when you pass through AV1 files, you still need to repair the metadata, naming, and captions ... We also
have multiple copies of the same film? Please keep a log of all films processed and make sure not to duplicate them.
Search for and list any duplicates now; remove the lower sized variant."

- **Duplicates on Z:, found and set aside (not deleted).** 320 video files were probed. Record:
  `moves_2026-11-14_duplicates.txt`; journal before: `journal_backup_2026-11-14_before_dedupe.json`. Everything went
  to `Z:\2_Storage\_DELETE_duplicates_2026-11-14` for Tom to empty, since a delete on the share is permanent.
  - **26 unconverted original copies beside the finished AV1 of the same film.** They are what the 10-29 bulk copy
    left; each became a second copy the day its AV1 finished. In 25 pairs the original was the smaller file. In one,
    Avengers: Endgame, the original (7.43 GB) was the larger and the AV1 (4.71 GB) the smaller; the original was
    still the one removed, because keeping it would have discarded the conversion. Every original was first checked
    to exist on P: at the identical size.
  - **2 films finished twice, lower-sized file removed:** Dune (5.09 GB third-party AV1 copy removed, 5.32 GB kept)
    and No Time to Die (8.60 GB removed, 9.63 GB kept). Their sources are marked `duplicate_discarded`.
  - **2 films finished twice, HELD for Tom** because the smaller file is the better picture: Spider-Man: No Way Home
    (4.11 GB HDR against 6.05 GB SDR) and Terminator Salvation (7.54 GB 4K HDR theatrical cut against 9.78 GB
    1080-line AI upscale of the 117-minute cut).
  - **121 orphan sidecars** (`.info`/`.srt` of original copies no longer on Z:) moved to the holding folder's
    `orphan_sidecars`.
  - **Deadpool (2016) re-queued.** Its finished AV1 had kept its source's name, and the 10-29 copy of the source
    overwrote it; the file on Z: under that name is the HEVC original.
  - Avengers: Endgame's journal entry pointed at an old name (`Marvel_40-...`); corrected to `Marvel_22-...`.
  - The journal and Z: now agree: 284 finished entries, 1 without its file (Cloudy with a Chance of Meatballs, the
    known 10-22 audio failure).
- **Why the duplicate check had not caught them.** The two third-party AV1 copies could not be identified when they
  ran (the year-stamp names, fixed in 0.304), so they had no TMDB id to compare. Spider-Man and Terminator Salvation
  were both finished in September and October, before the check existed (0.301).
- **Prevention 1: the stale copy (`retire_stale_copy`, `RETIRE_STALE_COPY`).** When a film finishes, a file in the
  destination with the SOURCE's own name and exact size is moved, with its sidecars, to
  `_DELETE_replaced_originals` beside the destination folder. Never the finished file itself, never a file of another
  size, never deleted. Eight unconverted originals are still on Z: (Point Break, 28 Weeks Later, Despicable Me,
  Wheelman, Beetlejuice, Toy Story 1-3, plus Deadpool); each will be set aside as its AV1 arrives.
- **Prevention 2: the log (`films_processed.csv` in the destination).** One row per finished film: date, title, year,
  TMDB id, height, how it was made (encoded, AI upscaled, lanczos upscaled, brought down, picture copied), output file
  and size, source file and size. It is rewritten whole from the journal after every film and at the end of every
  run and rename pass, so it cannot drift from the journal.
- **AV1 pass-through films not renamed.** Nine third-party AV1 films still carried their source names: their sound
  and subtitles were done on 11-06 (2 audio tracks, 3 to 5 subtitle tracks each), but the 11-07 rename pass stopped
  after three files. The pass was run again for the nine on 0.308.
- **Rename-pass naming bug fixed.** `metadata_pass` gave `tag_and_rename` no height, so the name fell back to 1080:
  the 11-07 pass named a 1606-line Dune `AV1_1080p` and a 1596-line No Time to Die the same. The plan now carries
  the finished file's own height.
- **Efficiency: the visual check decodes on the GPU (`av1_metadata.VERIFY_HWACCEL`).**
  - **Measured cost.** Of the 83 h the 95 films of 11-05 to 11-13 took, 65.6 h was encoding, 5.2 h was before it, and
    12.5 h was after it, of which the visual check (frames compared with TMDB stills) was 9.7 h. It decoded every
    frame of the finished file on the CPU to keep one in fifty. On 4K films it ran into its 900 s limit and fell back
    to 24 frames: 12 of the 53 "unverified" verdicts were that.
  - **Fix.** The card decodes, the fps filter drops unwanted frames while they are still on the card, and only the
    sampled frames are downloaded at full size. Measured on a 77-minute 1080p film: 63 s against 170 s, all 2,316
    hashes identical. A 4K film projects to about 6 minutes instead of failing at 15. A GPU pass that runs out of
    time is not repeated on the CPU; a file the card cannot decode still falls back to the CPU.
  - Shrinking the frames on the card first was tried: no faster, and it moved the hashes by 1.4 bits on average, so
    it is not used.
- **Found, not changed (awaiting Tom).**
  - **Why the 11-13 upconverts look muddy.** Apocalypse Now, Black Hawk Down, Gladiator and Blade Runner are HDR
    sources about 800 lines tall. The AI upscaler is SDR-only, so they were stretched to 1080 lines with lanczos, which
    adds pixels but no detail, and then held to the source's size by the no-growth rule (0.301), which applies to
    anything not AI upscaled. Their samples asked for 143 to 213 pct of what the cap allowed (Blade Runner: 19.2 Mbps
    wanted, 9.0 allowed) for a picture with 1.8 times the pixels of the source. The September and October upconverts
    were AI upscaled at CQ 20-21 with no cap and came out 1.1 to 2.3 times their source.
  - The visual check itself: 42 confirmed, 53 unverified. With the timeouts gone, 41 still have a closest match of 5
    to 18 bits, against 0 to 5 for the confirmed ones. Making it decisive needs a measured wrong-film baseline.
  - Whisper transcription runs on the GPU in the background pass while the encode runs.
- **Checked.** Selftest 439/439 (8 new): the log's rows, order, fields and "how"; the stale copy moved with its
  sidecar, a different-size file left, the finished file never taken for its own stale copy; the CSV written; the
  rename pass carrying the height.
- Backup of 0.307: `_backup_v0.307_2026-11-14`.

## Housekeeping — 2026-11-14 — the five timestamp-faulted films re-queued (no code change)

Tom, asked whether to put them back now the fault is fixed (0.306): "move them back into the cue."

- Fanboys, Beetlejuice and Toy Story 1, 2 and 3: each source and its `.info` moved from `Movies\faulted` back to
  `Movies` (sizes checked), and their journal entries set from `faulted` to `requeued`.
- Their faulty outputs and fault reports went to the Recycle Bin: four `.part.mkv` files, the finished Fanboys file
  with its `.info` and `.nfo`, four `.diag.log` and one `.fault.txt`.
- The Simpsons: Yellow Mirror stays in `faulted`; its source file is damaged and needs re-acquiring.
- Record: `moves_2026-11-14_faulted_requeue.txt`. Journal before the change:
  `journal_backup_2026-11-14_before_faulted_requeue.json`.

## 0.307 — 2026-11-14 — "Cap at target" checkbox: the target as a hard ceiling

Tom (2026-11-14): "please include a checkbox in the gui to cap the output resolution to the desired setting."

- **What it had to mean.** The Target dropdown already caps: 1080p, 720p and 480p bring every taller source down to
  that height, and 4K brings anything over 2160 lines down. The one exception is a source that is already AV1, whose
  picture is copied untouched at its own size (0.302) however tall, so a 4K AV1 film stays 4K under a 1080p target.
  Asked which behaviour the box should have, Tom chose "hard ceiling, AV1 too" over "cap only, no upconverting" and
  "unticked = pass-through".
- **The switch (`CAP_TO_TARGET`, off by default; config `cap_to_target`, command line `--cap-res`).** With it on,
  `av1_copy_video` refuses to copy an AV1 picture whose stored height is over the target, so the film goes through
  the normal plan and is encoded down to the target like any other source. The log says so ("already AV1, but at
  2160 lines it is taller than the 1080-line target and the cap is on: encoded down to it").
  - Unchanged with it on: smaller films are upconverted as before; an AV1 source at or under the target is still
    copied; an unreadable height still copies.
  - Off is the 0.306 behaviour exactly.
  - It applies to films not yet done. A film the journal already counts as done is not redone.
- **The GUI.** A "Cap at target" checkbox sits beside the Target dropdown, with a tooltip. Like Target and Skip SR it
  starts from the config every time the window opens and is not saved to `gui_settings.json`; a change applies to
  that run only.
- **Checked.** Selftest 431/431 (6 new): off by default; at 1080, 4K and 1608-line AV1 re-encoded, 1080-line copied,
  800-line upconverted, unreadable copied; at 4K only over 2160; at 720; and a 4K AV1 film at a 1080 target is
  planned as a 1080-line encode. The GUI passes `--cap-res` only when ticked; the window was opened to confirm the box
  is there, starts unticked and the row fits (856 of 900 px). No encode was run.
- Installers rebuilt at 0.307; `verify_installers.py` 27/27. Backup of 0.306: `_backup_v0.306_2026-11-14`.

## 0.306 — 2026-11-14 — bug check: the duplicate-timestamp fault fixed; three size-watch defects fixed

Tom (2026-11-13): "please bugcheck the code with fable." The check covered the 0.305 changes line by line against
`_backup_v0.304_2026-11-08`, and the logs of the two 0.305 runs (11-12 and 11-13).

- **The "timestamps" fault was the pipeline's, not the sources' (open since Fanboys, 11-05).**
  - **What was found.** Six films were in `faulted` for frames sharing a timestamp. Five showed the same figure:
    exactly 7 frames in every 24 (Fanboys 37,628 of 129,010; Beetlejuice 38,645 of 132,498; Toy Story 34,009 of
    116,605; Toy Story 2 38,766 of 132,912; Toy Story 3 43,240 of 148,252).
  - **Cause.** ffmpeg gives the encoder a clock of one tick per frame and rounds every frame's timestamp to it, even
    with `-fps_mode passthrough`. These sources' timestamps sit half a frame off that grid (21, 63, 104, 146 ms...),
    so with millisecond rounding each one falls just above or just below the half-way point and rounds up or down by
    turns; pairs of frames land on one tick. Reproduced in 6 s outside the pipeline, with software and GPU decoding
    alike, and with every encoder setting tried (no B-frames, hq, uhq, temporal filter off): the encoder is not
    involved.
  - **Fix (`KEEP_SOURCE_TIMESTAMPS`, config `keep_source_timestamps`).** `build_cmd` adds `-enc_time_base filter`
    after `-fps_mode passthrough`, so the encoder runs on the filter chain's clock and each frame keeps the source's
    own timestamp. Only the normal encode path uses passthrough; the upscale path builds its picture from numbered
    frames at a fixed rate and is unchanged.
  - **Measured (15-20 s clips, production picture settings).**

    | Source | Shared timestamps before | After | Picture bytes |
    |---|---|---|---|
    | Toy Story 2 (faulted) | 140 of 480 | 0 | identical |
    | Beetlejuice (faulted) | 105 of 360 | 0 | identical |
    | Fanboys (faulted) | 105 of 360 | 0 | identical |
    | Dr. No (ordinary MP4) | 0 | 0 | identical, timestamps identical |
    | A Minecraft Movie (ordinary MKV) | 0 | 0 | identical, timestamps identical |

  - **End to end.** A 90 s clip of the Toy Story 2 source went through the whole 0.306 pipeline on S: (samples,
    capped encode, mkvmerge assembly, every finished-file check): done, no fault, and the finished file's 2,160 frame
    timestamps are the source's exactly (same checksum).
  - **The Simpsons: Yellow Mirror is a different case.** Its 1,536 of 37,828 is 4 pct, not 7 in 24; its first 60 s
    encode cleanly either way, and ffmpeg reports damage inside the source file ("Element ... exceeds containing
    master element", "Invalid track number 0"). That one does need re-acquiring.
  - The five sources and their faulty outputs are still in `faulted`; nothing was moved.
- **Size watch: a sound track with no stated bitrate was over-counted (0.305 defect).**
  - On 11-13 the watch read three films' pictures 21 to 60 pct too small (The New Guy, A Lobster Tale, Honey We
    Shrunk Ourselves), so it could not have caught an overrun on them. Their copied AAC tracks state no bitrate, and
    `audio_args_bytes` assumes 192 kbps a channel: 1,152 kbps for a 5.1 track that really runs 257.
  - No harm came of it (the finished-file check still applies, and all three fitted). On the other 19 capped encodes
    of those runs with projections logged, the projection was within about 6 pct of the final size.
  - **Fix.** `measure_audio_bps` reads such a track's packets at six 20 s points (nothing is decoded; 4 to 10 s per
    film) and `info_with_measured_audio` hands the watch a copy of the file's details with that rate filled in. The
    audio plan still sees "no bitrate stated", so nothing else changes. Measured against every packet of four films:
    within 1.7 pct each.
- **Size watch: the stop code could be mistaken (0.305 defect).** `RC_SIZE_WATCH` was 123, which ffmpeg itself exits
  with after repeated interrupt signals; the caller would have treated that as a size stop and, with no watch running,
  crashed on that film. It is now -1001, which no process returns.
- **Size watch: off when mkvmerge assembly is off (0.305 defect).** In that mode ffmpeg writes fonts and subtitles
  into the same file, up front, and they would have been read as picture. The default configuration was not affected.
- **Checked and found sound in 0.305:** the tolerance at both size checks and in the review line, the prediction
  threshold, the retry ladder (each step only moves to a tighter one; the strict ceiling is never watched), and the
  config keys. Neither run had needed the tolerance or an early stop: every capped picture landed at 82 to 99 pct of
  its source.
- **Checked.** Selftest 425/425 (11 new): the encoder-clock flag present, absent on a copied picture and with the
  switch off; exit 123 from the process itself is a failure, not a size stop; the audio measurement (rate, six
  sample points, short clips read whole, only unstated tracks measured, the original details untouched, a picture
  track refused, unreadable gives 0).
- Installers rebuilt at 0.306; `verify_installers.py` 27/27.
- Backup of 0.305: `_backup_v0.305_2026-11-14` (its pipeline file is byte-for-byte the 0.305 installer's payload size,
  704,404 bytes).

## 0.305 — 2026-11-08 — a 10 pct tolerance on every size cap; oversized encodes stopped early

Tom (2026-11-08), choosing option 1A from the encoder research that morning: "1A but also allow a ~10% buffer on
size caps."

- **Why.** Akira (4K) was encoded twice on 11-08. Its samples needed 162 pct of the picture budget, so it went
  straight to the average-bitrate encode, aimed at 3,031 kbps (96 pct of the 3,158 kbps budget). NVENC averaged about
  3,316 kbps over the whole film, 9.4 pct over its target, and the picture landed at 102 pct of the source. The
  strict-ceiling encode that followed took another 3 h 22 min. The 0.296 aim assumed NVENC runs ~4 pct over; on a
  hard 4K film it ran more than twice that.
- **The tolerance (`SIZE_CAP_TOLERANCE_PCT` 10, config `size_cap_tolerance_pct`, 0 to 50).**
  - Every encode still **aims at the cap**: the budgets, the average-bitrate target and the strict ceiling are
    unchanged. A picture landing up to 10 pct past its cap is now **kept** instead of being encoded again.
  - It applies to every cap: not AI upscaled (+0 pct, so a picture may reach 110 pct of its source), AI (+50) and AI
    720p (+100), through `size_cap_limit()`. The retry check after each encode and the final review both use it; a
    file kept inside the tolerance gets the note `size_cap_within_tolerance` and a log line saying so.
  - The size prediction widens with it: a film now goes straight to the capped encode when its samples pass 88 pct of
    the budget (80 pct of the cap plus its tolerance), since a CQ encode landing inside the tolerance is kept.
  - 0 restores the strict 0.304 behaviour.
- **The live size watch (option 1A; `SIZE_WATCH`, config `size_watch`).**
  - While a capped encode runs, `run_encode` projects the picture's finished size from what ffmpeg has written: the
    total so far, less the sound's share (estimated from the encode's own audio arguments, as `audio_args_bytes`
    counts it), scaled to the whole film (`size_watch_verdict`).
  - When the projection passes the cap plus its tolerance for three progress reports in a row (one minute), the
    encode is stopped there (`RC_SIZE_WATCH`, 123) and the next, tighter size step starts at once: CQ → average
    bitrate → strict ceiling, the same ladder a finished oversized file climbs. The note is
    `size_watch_stop_<mode>_at_<pct>`. The strict ceiling is never watched; it cannot overrun.
  - Average-bitrate encodes are judged from 15 pct in. CQ encodes wander more, so before 50 pct they are stopped only
    when heading 8 pct past the limit, and from 50 pct at the limit itself (`SIZE_WATCH_CQ_MARGIN`,
    `SIZE_WATCH_CQ_SURE_PCT`).
  - If the sound's share cannot be worked out, that attempt runs unwatched, as before.
- **Replayed on real encodes.** The trace logs' 22 capped encode attempts from 11-05 to 11-08 were replayed through
  the pipeline's own `size_watch_verdict`, using their logged progress and finished sizes.
  - **Average-rate encodes are steady.** Their projections held within about 2 pct from 10 pct in. CQ encodes swung up
    to 10 pct; Star Trek Generations finished at 106 pct of its cap but projected 116 pct at 20-25 pct.
  - **A first rule wrongly stopped that film.** It judged CQ encodes like average-rate ones, and the 106 pct is inside
    the tolerance. Hence the CQ margin.
  - **With the final rule:**
    - 1 correct stop: Return of the King's CQ encode at 51 pct, saving about half of that encode.
    - 0 wrong stops, 0 missed, 20 attempts left to finish.
  - **Four of those encodes would now be kept first time** inside the tolerance, avoiding a second encode each: Akira
    (102 pct), Batman vs. Robin (101), Lethal Weapon (103) and Star Trek Generations (106).
- **Checked.** Selftest 414/414 (17 new):
  - the limit, no cap, tolerance 0, and Akira's 102 pct inside it;
  - the prediction at 88 pct and Lethal Weapon now encoded at its CQ (it replaces the 0.304 check that sent it
    straight to the cap);
  - the watch's verdicts: early, over, ok, already past, nothing written, and the CQ margin before and after 50 pct;
  - `run_encode` against a stand-in ffmpeg: stops one heading for 120 pct at 15 pct, lets one heading for 95 pct
    finish, and never stops an unwatched one.
  - No encode was run for this change. The 11-08 batch running at the time is on 0.304 and is unaffected; 0.305 takes
    effect from the next run.
- Installers rebuilt at 0.305 (Windows `.exe`, macOS `.command`); `verify_installers.py` 27/27, no TMDB key in either.
- Backup of 0.304: `_backup_v0.304_2026-11-08`.
- **Found in the same research, not changed (Tom chose 1A only).**
  - The slow 4K encodes (0.6x, NVENC idle about half the time) are bound by the CPU, not the GPU. The `deblock`
    filter has no slice threading in ffmpeg 8.1.2, so the whole 4K chain waits on one core; one ffmpeg thread
    measured 94 pct of a core while the rest sat near 25 pct.
  - The resource log line "the NVENC encoder engine is saturated" is wrong for these films. It trusts single GPU
    readings, which swing between 0 and 100 pct on an engine fed in bursts.
  - The 5060 Ti has one NVENC engine, so split-frame encoding does not apply.
  - Options offered: chunked 4K encodes run in parallel (copied to S: first, to keep to one disk job on P:), a
    lighter `deblock`, GPU deband and sharpening, and a fix to the resource line.

## Housekeeping — 2026-11-07 (no code change)

Tom: "please clean up all temp files and working directories that are no longer needed."

- **The October trial folders.** `Software_TRT_trial` (3.4 GB, nearly all a Python environment for the TensorRT trial)
  and `Software_ENC_trial` (90 MB, encoder research) went to the Recycle Bin. Neither is used by the pipeline:
  TensorRT runs from the main Python, and the code only names them in comments.
  - Their 122 files that existed nowhere else were first copied to `trial_records_2026-10\<folder>\`, each checked
    byte-identical: the write-ups (`TRIAL_RESULTS_2026-10-25.md`, `ENCODER_FINDINGS_2026-10-28.md` and the rest), the
    GPU logs and the test scripts with their results.
  - So the comments in `av1_pipeline_v0_1.py` that name those folders still lead to the files, under
    `trial_records_2026-10`.
- **Also to the Recycle Bin:**
  - a stray 10-byte file named `encoder=av1_nvenc` in Software (a shell accident on 11-03);
  - the Python caches;
  - a scratch folder left on `S:\SCRATCH\av1_scratch` by the run stopped on 11-07.
- **Kept on purpose.**
  - The move records (`moved_*`, `moves_*`) and the two journal backups from 11-05. The backups are the undo record
    for the `_DELETE_*` holding folders, which are still waiting for Tom.
  - The `_backup_v0.2xx` version folders (2-3 MB each, rollback points), and `Output\` (the 10-29 to 10-31 runs'
    journal and logs).
  - The `_DELETE_*` holding folders on Z: are Tom's to empty, because a delete there skips the Recycle Bin.

## 0.304 — 2026-11-07 — third-party AV1 names identified; the size prediction trusted less

Tom (2026-11-07) answered "yes" when asked whether to fix the year-stamp naming problem (and rename those films) and
add the safety margin to the size prediction.

- **Why the names failed.** Eleven films from the 11-06 and 11-07 runs could not be named and kept their source names.
  The third-party AV1 releases end in an encode-date stamp such as `...nahomAV103-Jul.-2020`, and guessit read that
  stamp's year as the film's. Mad Max: Fury Road (2015) was looked up as a 2020 film; Joker got through only because
  its stamp, 2020, is within a year of 2019. Several are also run together, e.g. `Huntforredoctober19904khdr2160p`,
  `Notimetodie2021...`, and TMDB's search finds nothing for a title with no spaces.
- **`av1_metadata.clean_release_name`, used at the top of `parse_path`.**
  - The `AVdd-Mon.-YYYY` stamp is removed.
  - A year glued between a title and its tech words is set apart.
  - A resolution or "4k" glued to letters is split off.
  - `Thor20114khdr2160pbdrip` now reads as Thor, 2011. Names without the stamp or a glued year are unchanged; the
    selftest pins four of them.
- **`av1_metadata.lookup_with_fallbacks`.** When `tmdb_lookup` finds nothing, it tries two more things, and the
  runtime rule still decides every match:
  - **Release names stored inside.** The file's container title, and its source's (`release_names_for` in the
    pipeline), read like a file name. The universe from the real file name is kept. Dune and No Time to Die carry
    their proper release names.
  - **A run-together title.** It is compared, with spaces removed, against TMDB's films of its year, most popular
    first (`GLUED_TITLE_PAGES` 15). "huntforredoctober" matches The Hunt for Red October, and "ghostbustersafterlife"
    matches Ghostbusters: Afterlife.
  - Both `tag_and_rename` and the pre-encode `tmdb_meta_for` use it.
- **`av1_name_overrides.json` (new, beside the pipeline; not shipped in the installer).** It pins TMDB ids to text in a
  source name, for names nothing can read. An id there is looked up as an explicit id, and the runtime rule still
  checks it. There are four entries; each TMDB runtime was checked against the file:
  - Guillermo del Toro's Pinocchio, 555604. The name is mangled ("20222 160P") and the file carries no title.
  - Star Wars: The Last Jedi, 181808.
  - Zack Snyder's Justice League, 791373.
  - Deadpool 2, 383498. This is the Super Duper Cut at 134 min against 120, accepted as an extended cut.
- **`--metadata-only --only TEXT` (new).** It renames just the named finished files and leaves the rest of the library
  alone. Without `--only` the pass reads every .mkv in the destination, which is now hundreds of films plus the 74
  copied originals.
- **The size prediction's headroom (`SIZE_CAP_PREDICT_HEADROOM` 0.80, config `size_cap_predict_headroom`).**
  - **The problem.** The samples read low. On 11-06 Return of the King sampled at 96 pct of the cap and came out at
    115 pct; Lethal Weapon sampled at 86 pct and came out at 103 pct. Each was encoded twice, losing about 2 h and
    50 min. Actual over sampled ran 1.06 to 1.20.
  - **The fix.** A film whose samples reach 80 pct of the cap now goes straight to the size-capped encode
    (`predicted_over_cap`). The log line gives the share.
- **Checked**
  - **All 27 third-party AV1 names identified correctly**, through the new path with each source's real runtime. Before
    the change 7 of the 11-06 batch failed. The first attempt found 24 of 27; *Snyder's Justice League*, *Deadpool 2*
    and *The Last Jedi* then needed overrides (and *The Last Jedi* a retry after a dropped TMDB request).
  - **Name validation `t_e8.py`:** 181 exact, 0 different. The 182nd source, the 1080p *Half-Blood Prince*, is now in
    `duplicates_discarded`. A copy routed through `lookup_with_fallbacks` and reading each source's stored title,
    with that folder added, gave **182 exact of 182**.
  - **Selftest 397/397 (11 new):**
    - the stamp, the glued year and four unchanged names;
    - the run-together and stored-release-name fallbacks against stand-ins for TMDB;
    - "nothing found keeps its name";
    - the Pinocchio override;
    - the headroom on the two real cases, one comfortable case and no samples.

## 0.303 — 2026-11-05 — the size cap measures the picture only

Tom (2026-11-05): "AUDIO does not count towards total size measurement. Only VIDEO. Make sure the total size
measurement only counts the video encode compared to origonal file total size measurement, not the audio going
forward. ... Keep audio settings aside from this one change, as is. Identify any files that have been encoded after
the size limit was imposed, where audio takes up over 30% of the size and re-que them."

- **What changed.**
  - **The cap is on the picture.** The finished file's VIDEO TRACK is compared with the source FILE's whole size.
    The limits are unchanged: +0 pct, or +50 pct and +100 pct for AI upscales.
  - **Nothing is set aside for sound.** Until 0.303, `plan_size_cap` first took off an estimate of the sound,
    subtitles and fonts (`nonvideo_bytes`), and the picture got only the rest. A film whose audio ran to 30 pct or
    more of the file had its picture squeezed by that much: Now You See Me 2's FLAC left it 0.31 GB.
  - **Before the encode.** The picture's budget is the cap itself (`other` = 0).
  - **The retry.** The check that triggers the size-capped re-encode reads the picture track (`video_track_bytes`),
    not the file size.
  - **The final check.** It logs the picture's size and share of the source file, with the whole file's size
    alongside, and reviews only a picture that is over.
  - **Following automatically.** The upscale path's per-chunk budget, the 4K measuring and the 0.301 prediction all
    read the same budget.
  - **The 4K budget.** `uhd_budget` (uhd_max_gb or the source's size) no longer subtracts the kept tracks' bitrate
    either, so the picture gets the whole of it. `uhd_overhead_mbps` and `nonvideo_bytes` are now unused by the
    pipeline; they are kept, still tested, and still describe what the sound costs.
  - **Audio settings are not touched.**
- **The scan.** Every film finished since the cap arrived (0.295, 2026-10-28) was checked. That is 19 films: in both
  journals, read from the journal backup made before today's moves, measured wherever each file now is.
  - **Over 30 pct audio: three**, Now You See Me 2 (90.6 pct), Everything Is Illuminated (68.4 pct) and The Godfather
    (42.5 pct). All three were already re-queued under 0.301, so nothing new was moved.
  - **Next highest:** Avengers: Endgame 28.3 pct and Spider-Man: Brand New Day 27.5 pct, both under 30 pct and left
    as they are.
- **Checked:** selftest 386/386, with 2 new tests:
  - a 4.5 Mbps DTS track takes nothing from the picture's budget;
  - the 4K budget takes no sound reservation.
- **Moved by hand, no code change.** Tom: "re-que those 27 files", meaning the third-party AV1 films copied to the
  library raw, with no generated subtitles, no boosted a1, and their original names.
  - 26 were moved; Spartacus, the 27th, was already re-queued under 0.301.
  - Each raw copy on Z: was checked identical to its source by size and the first and last 4 MiB, then moved with
    its sidecars to `Z:\2_Storage\_DELETE_raw_av1_copies_2026-11-05`.
  - Each source went from `temp_EncodedAlready` back into `Movies`, and its journal entry says `requeued`.
  - 126 moves, none failed. The journal was backed up first to `journal_backup_2026-11-05_before_av1_requeue.json`.
  - Under 0.302 these get their picture copied untouched and everything else done. The queue now holds 55
    re-queued films.
- **Tool fix (2026-11-06), `tools/finished_sources.py`.** It walked the whole source folder, including the set-aside
  folders (`failed`, `faulted`, `duplicates_discarded`), so it counted 440 sources and offered Scrooged's discarded
  copy as finished. It now skips them, as the pipeline's `SET_ASIDE_DIRS` does, and counts 370. It then moved the 15
  sources the 11-06 run finished, with their sidecars (`moved_sources_2026-11-06.txt`).

## 0.302 — 2026-11-05 — AV1 sources at full height: picture copied, everything else done

Tom (2026-11-05): "av1 sources; please still fix audio, subtitles, pull metadata, rename."

- **What changed.** Until now (0.301 included) an AV1 source at 1080 lines or more was skipped whole: no audio
  layout, no subtitles, no TMDB name or tags, and no copy to the library. Tom had copied 27 of them to Z: by hand.
  Now (`av1_copy_video`, replacing 0.301's `av1_skip`) such a source goes through the pipeline with its PICTURE
  STREAM-COPIED (`-c:v copy`), never re-encoded.
  - **Picture: none of it, because none of it is needed.** No crop, deinterlace, filters, colour conversion, Dolby
    Vision strip, 4K budget, VMAF gate or size cap. A copied picture cannot be made smaller without re-encoding it,
    which is the one thing it must not get. If the finished file is bigger than the source, it goes on the review
    list.
  - **Everything else, as for any film.** The fixed audio layout and the boosted a1, generated and translated
    subtitles, the timestamp, duration and audio-length checks, the TMDB lookup, rename, tags and the .info sidecar.
  - **Not changed.** An AV1 source under 1080 lines is still upconverted (0.301). A `force_reencode` journal entry
    (Spartacus) is still re-encoded.
  - `copy_video_plan` turns build_plan's result into the copy plan, named after the stored frame. `build_cmd` emits
    `-c:v copy` with no hardware decode. `build_plan` skips the 4K budget for a copied picture, so its log no
    longer claims a budget for something that is never encoded. A journal entry `skipped_av1` from an older version
    is processed now instead of skipped.
- **Checked**
  - Selftest 384/384 (3 new; the AV1 tests were reworded for the copy rule):
    - the copy plan cancels every picture step;
    - the command copies the picture with no filter, encoder or `-hwaccel`;
    - a normal file is unchanged.
  - **Real run, under 5 min:** a 3-minute stream-copied clip of Bad Boys for Life (AV1, 3840x1606, two English MP3
    tracks) run through the pipeline into a scratch folder.
    - The picture was copied, and source and output video packets have the same framemd5.
    - a1 was the boosted English Opus and a2 the English MP3 copied; the duplicate English track was dropped.
    - Subtitles came out as Off, English (Whisper) and Japanese (argos).
    - 99 pct of the source size, done in 0.6 min. The 3-minute clip correctly could not be named, since TMDB has no
      3-minute Bad Boys for Life.
  - **A first attempt failed the duration check, correctly.** That clip was cut mid-GOP, so the MP4 hid 3.7 s of
    pre-roll behind an edit list, and a copy into MKV kept those frames. The duration gate is what stops such a
    source.
  - The test folder was removed afterwards.

## 0.301 — 2026-11-05 — faulted folder, AV1 sources under 1080 lines, duplicates, no growth without AI

Tom (2026-11-05): "major faults like that, log and toss in a 'faulted' folder. I will attempt to re-aquire the
media"; "skip whole UNLESS under 1080 lines, then que for upconversion"; "when duplicates encountered, use the highest
quality one for the encode, discard the lower quality one"; "make sure only english and japaneese audio is kept
unless there are no english or japaneese audio tracks"; and, after the size scan: "the goal of the tool is to reduce
or maintain data usage, not take up more of it. The ONLY time a film should be using more space is if it has been AI
upconverted and more data has been created." "Make sure you are logging what you've been changing and why it changed
to the change log."

- **Faulted folder.** Faults where the media is broken, not the tool (`FAULT_STAGES`), now go to the SOURCE folder's
  `faulted` folder instead of `failed`. The source and its sidecars go there, so it leaves the queue. Anything made
  from it goes there too, so a broken file never reaches the library, and so does the diagnostic. The journal says
  `faulted`. Three stages count as faults:
  - **`timestamps` (new).** Before the file is finished, every video packet's timestamp is read. It is a fault when
    more than 0.1 pct of the frames (at least 24) share a timestamp. Fanboys had 37,628 of 129,010 frames sharing a
    timestamp; the right frame count and length passed every other check. A handful under the threshold goes on the
    review list. An unreadable file is never faulted by this check.
  - **`source_damaged` and `source_audio_short`** (the source's own sound ends more than 10 min early). These were
    already "the source is damaged" diagnoses; they now set the source aside as well.
  - A source moved back out of `faulted` is queued again.
  - `failed`, `faulted` and `duplicates_discarded` folders are never queued (`SET_ASIDE_DIRS`).
- **AV1 sources (`av1_skip`).** An AV1 source at 1080 lines or more is still skipped whole. Under 1080 it goes through
  the pipeline like any other file: upscaled, subtitled, and its audio laid out. An older `skipped_av1` journal entry
  is re-read. A journal entry marked `force_reencode` is never skipped (Spartacus, below). In the queue now:
  Masters of the Universe (2026), 800 lines.
- **Duplicates (`duplicate_decision`, `retire_replaced`).**
  - **Matching.** Before a source is encoded, its TMDB record is looked up. The lookup is shared with the animation
    check, so it is still one lookup per film (`tmdb_meta_for`). A finished film counts as the same film only when
    all three agree: the journal's TMDB id, the TMDB title in the finished file's name, and a runtime within 10 pct.
    The id alone is not proof: Spider-Man: Far From Home and Avengers: Endgame were both recorded under id 92804.
  - **Comparing.** The SOURCES are compared (`source_quality`): the wider picture wins, then HDR, then bit depth, then
    video bitrate.
  - **Outcome.** A source no better than the finished film is moved to `duplicates_discarded` and not encoded. A
    better one is encoded; once it has passed every check, the old film and its source are moved there before the
    new file takes the name. If the old source cannot be found, nothing is moved or encoded and the film goes on the
    review list.
  - **Supporting changes.** Finished entries now record `src_q`/`src_dur` for this comparison. Config: `duplicates`,
    `done_dir` (blank = `temp_EncodedAlready` beside the source folder).
  - **Dry run** over the 319 queued sources, TMDB and probes only, nothing moved, 312 s. Three duplicates:
    - The Road is a better source than the film already finished, so it will replace it.
    - The Fantastic Four: First Steps 1080p WEBRip and Lethal Weapon (BONE) will be set aside; both are already
      finished from better sources.
- **Size: nothing grows unless AI upscaled.**
  - **The scan.** 67 of 228 finished films were bigger than their source. 37 were AI upscaled (allowed). 30 were not:
    23 passed through or repaired, 6 lanczos upscaled, and Back to the Future III enlarged to 2160 by the old pad
    band. The worst were Black Hawk Down 242 pct, Blade Runner 221 pct and Trainspotting 185 pct.
  - **The cause.** 0.295's cap allowed +50 pct on every file.
  - **The new cap.** `size_cap_bytes(..., ai=)`: a file that is not AI upscaled is now capped at its source's size
    (`SIZE_CAP_PCT_DIRECT` 0; -1 turns it off). AI upscales keep +50 pct (+100 pct for 720p sources). Lanczos
    upscales are not AI, so they get the 0 pct cap. The 4K budget's measuring already counts the hard cap, so a
    repaired 4K source (Akira) can no longer aim past its source either.
  - **Predicted, not encoded twice (`SIZE_CAP_PREDICT`).** Before a capped file that is not AI upscaled encodes, 5 x
    10 s samples at its planned CQ give its picture bitrate; a 4K master reuses the 0.300 measurement. If that is
    over what the cap leaves the picture, the encode goes straight to the size-capped VBR attempt instead of a whole
    CQ encode that is then thrown away. Checked on Everything Is Illuminated: CQ 23 sampled 3,631 kbps against a
    2,141 kbps budget, in 22 s. Its 11-05 encode had done exactly that the slow way: a full CQ 23 encode over the
    cap, then a second encode at 1,233 kbps.
- **Audio languages.** Already true and now pinned by tests. With English, the tracks kept are English (a1 boosted,
  a2 original) and Japanese (a3). With no English, one track is kept, Japanese first. A scan of all 255 AV1 files
  on Z: found no other language, apart from one third-party AV1 copy (Pinocchio) whose only track is untagged.
- **Padded or awkward LOSSY tracks become Opus at the source's own bitrate, not FLAC (`audio_slot_args`,
  `opus_srcrate`).** Tom ruled "Opus, source bitrate" when asked.
  - **Why.** A lossy original track that ends before the picture gets silence added, so it cannot be copied. The
    same goes for a codec outside `AUDIO_COPY_OK`. Since 0.297 both became FLAC, and decoded lossy 5.1 as FLAC runs
    about 2.5 Mbps. On Now You See Me 2 that track was 2.81 GB of a 3.33 GB file (from a 189 kbps AAC), and the
    size cap left the picture 0.31 GB, about 320 kbps. Everything Is Illuminated (1.84 GB of FLAC) and The Godfather
    (1.20 GB) were the same.
  - **Now.** Such a track is Opus at the source track's bitrate: at least 32 kbps a channel and at most Opus's
    256. A track with no stated rate gets the usual Opus rate for its channels. Channel mapping family 1 is set for
    surround. Lossless masters still become FLAC; a1 is unchanged.
  - **Checked.** Selftest (4 tests), and 20 s of Now You See Me 2's real source run through the built arguments,
    sound only. ffmpeg rc 0; a2 came out Opus 5.1 at 192 kbps, against the source's 189 kbps AAC.
- **Re-queued all 26 remaining films that were bigger than their source without AI upscaling** (Tom: "Re-queue all
  26"). They are the 21 passed-through or repaired, the 4 lanczos-upscaled and Back to the Future III, from
  Trainspotting at 185 pct to Star Trek Generations at 101 pct. Their finished files and sidecars went to
  `Z:\2_Storage\_DELETE_reencode_replaced_2026-11-05`, their sources went back into Movies, and the journal says
  `requeued`. 125 moves, none failed, all listed in `moves_2026-11-05_0.301.txt`. With Black Hawk Down, Blade Runner
  and Spartacus that makes 29 to re-encode.

**Moved by hand on 2026-11-05.** Nothing was deleted; the list is in `moves_2026-11-05_0.301.txt`. The journal was
backed up first to `journal_backup_2026-11-05_before_0.301_moves.json`.
- **Fanboys** (the timestamp fault) went to `Movies\faulted`: its source, its finished file and a note. The source
  itself checked clean, so moving it back out re-queues it.
- **Re-queued at Tom's request** (finished files too big): Black Hawk Down (20.6 GB from 8.5) and Blade Runner 1982
  (16.8 GB from 7.6). Spartacus (17.3 GB) was never encoded; it was already AV1 and only copied. Their finished files
  went to `Z:\2_Storage\_DELETE_reencode_replaced_2026-11-05` and their sources back into `Movies`. The journal says
  `requeued`, with `force_reencode` on Spartacus.
- **Duplicates finished twice:** the 1080p Dark Knight Rises and the 1080p Half-Blood Prince, both from 1080p
  sources, went to `Movies\duplicates_discarded`, with their sources. The 2160p and 1600p versions from 4K sources
  stay. Scrooged's identical second remux copy and its lower-quality H.265 re-encode went there too.
- **The 10-29 bulk copy:** the 245 originals under 1080 lines, with 464 sidecars, went to
  `Z:\2_Storage\_DELETE_lowres_copies_2026-11-05` (`moved_lowres_copies_2026-11-05.txt`). Each one was first checked
  against its source on P: by name, size, and the first and last 4 MiB.
- **Driver 621.14** (installed 11-04 20:02, was 610.88). Checked without encoding: the encoder options, CUDA,
  TensorRT 11.4 and both cached upscaler engines load. The 11-05 run on it finished 9 encodes and 8 Whisper runs
  with no driver errors.

**Checked**
- Selftest 381/381 (26 new). The tests cover:
  - the AV1 rule, including 720 targets and `force_reencode`;
  - the timestamp counter on Fanboys' 41/0/84/42 pattern, one stray duplicate (not a fault) and an unreadable file;
  - the quality order;
  - six duplicate decisions on a stand-in library: discard with its sidecar, replace, a different cut, the
    92804-style id clash, retiring the old film, and an old source that cannot be found;
  - set-aside folders not queued;
  - the 0 pct cap and its off switch;
  - the four audio-language cases.
- No film was encoded for these checks. The real-media steps were the duplicate dry run (nothing moved) and the
  size prediction's samples (22 s).

## 0.300 — 2026-11-03 — 4K films are measured before encoding, not predicted

Tom (2026-11-03) asked why Spider-Man: Brand New Day shrank to 17 pct of its source while Akira grew to 150 pct, then
chose the first fix offered: make the size prediction right so clean 4K sources get the quality the budget allows.

- **What was wrong.** The 4K budget predicted size from ONE number (`UHD_BPP_REF`, measured on a grainy 1988 film
  scan), the same for every title. On the 11-03 run, Spider-Man (clean digital, 3832x1600) was predicted at 7.87 Mbps
  at CQ 32 and came out at about 3.1. The budget believed it had no room and drove it to the quality floor, CQ 32,
  when the film had room for more than twice the bits.
- **What it does now.** After the hard size cap is worked out and before the encode, a 4K master is sampled:
  - Five 10 s windows, spread from 3 to 97 pct of the runtime, are encoded with the film's real command (`build_cmd`:
    the same filters, encoder, colour and VBV ceiling), picture only. The samples are deleted.
  - The first sample runs at the planned CQ. Then the film's own measured curve picks the next CQ to try, up to three
    rounds (`uhd_measure_next`).
  - The encode uses the best CQ whose measured rate is at least 8 pct under the picture's budget (`UHD_MEASURE_AIM`
    0.92). That budget is the 4K budget or the hard cap's picture budget, whichever is smaller.
  - It is never better than the tier table's own CQ, and never worse than `uhd_cq_ceil` (32). A failed sample leaves
    the planned CQ exactly as it was.
  - New: `uhd_measure_model`, `uhd_measure_next`, `uhd_measure_pick`, `uhd_measure_fit`, `uhd_sample_mbps`. The plan
    now carries `uhd_cq_start` and `uhd_repairing`. Config `uhd_measure = 1` (0 restores the prediction alone). Two
    log lines show every measured rate and the chosen CQ, and the plan notes say `uhd_measured_cq_A_to_B` or
    `uhd_measured_cq_A_kept`.
- **Nothing else moves.** Files under 4K, the upscale path, sound, sync, the size cap and the soft-cap rule are
  untouched.

**Checked**
- Selftest 355/355 (11 new). The search was tested on stand-in films: a Spider-Man-shaped source gets CQ 27 instead
  of 32 in three samples; an over-budget one stays at 32 after one; a tiny one stops at the tier's CQ; an
  under-prediction is corrected upward to no worse than 32; a failed sample changes nothing. The sample command,
  with the seek, cut and no-sound options taken out, matches the real encode's command word for word.
- Real sources, sampling only (the films were not re-encoded):
  - **Spider-Man: Brand New Day:** CQ 32 = 3.25 Mbps (the full film measured about 3.1), CQ 28 = 4.86, CQ 25 =
    6.54. It would encode at **CQ 25** against a 7.37 Mbps picture budget. 105 s.
  - **Akira:** CQ 32 = 5.11 Mbps against a 3.81 Mbps hard-cap budget. It stays at **CQ 32**, the floor, and the
    hard cap's re-encode still applies, as on 11-03. 96 s.

## 0.299 — 2026-11-02 — no-upconversion files run first; 720p and 480p targets

Tom (2026-11-01): "next time the tool runs, scan the folder for all the content that does not need upconverting and
run that content before running anything that needs an up conversion"; "put in the gui dropdown, settings for
producing outputs at 720p and 480p" (asked whether as AVI: "Both MKV AV1, no AVI").

- **Run order.** `order_upscale_last`:
  - Before the first file, each queued source's stored picture height is read from its header. On the 334-file
    library that took 27 s, and files the journal already counts as done, skipped or failed are not read.
  - Under the standard height (1080, or the 720/480 target) is "to upconvert". Those run after everything else;
    each group keeps the largest-first order.
  - A film whose bars are baked into a full-height frame only shows it needs upconverting once its crop is measured.
    `process_file` then returns `deferred` before any subtitle or encode work, and the run appends it to the back of
    the queue (journal status `deferred_upscale`).
  - Config `upscale_last = 1`; 0 restores one largest-first queue.
  - On the current library: 67 files needing no upconversion first, then 267 to upconvert.
- **720p and 480p targets.** `target_res` / `--target-res` / the GUI dropdown now offer 720 and 480 besides 1080 and
  2160. They finish EVERY file at that height: bigger pictures brought down, smaller ones upscaled to it, AI upscaler
  included (its single reduction and `pick_sr_scale` follow the target). The output is the same AV1 MKV.
  `std_lines()` / `scale_to_lines()` replace the hard-coded 1080 in the plan builder, the upscaler tail and the run
  order. 1080 and 2160 behave exactly as before.

**Checked** (2026-11-02):
- Selftest **344/344**:
  - run order: the right grouping and order, journal-done files not probed, deferral before any work is spent;
  - every 720/480 path: down from 1080 and 2160, up from 480 and 360, AI upscale factor at 720.
- Real encodes, from a test copy of the code with TMDB off: a 25 s 1080p clip (Memento) and a 50 s DVD clip (Year
  of the Carnivore) in one queue.
  - Target 720: 1690x720 and 1310x720.
  - Target 480: 1128x480 and 872x480.
  - Both runs: the 1080p film first, the DVD (AI upscale, frame check exact) second.

Not changed: the 4K mode's pass-through rule, the size caps, the audio.

## 0.298 — 2026-10-28 — above 1080 lines is pass-through; a1 halfway dynamics; NVENC's full bitrate range

Tom (2026-10-28): "anything above 1080 vertical lines, after any bars or modifications are made, is to be purely
pass through; no upscaling"; "maintain audio boosted main track 1, go with a halfway point between squeezed and
normalized"; "expand the bitrate limit to fit nvec parameters".

- **Pass-through above 1080 lines** (4K mode, the default). A picture taller than 1080 lines once the bars are off
  keeps its own size. Before:
  - a 4K-wide source within 10% of 2160 lines was padded UP to 2160 (Scrooged's 3840x2076 came out 3996x2160);
  - any other source over 1080 lines (1440p, say) was brought DOWN to 1080.

  Now only a picture over 2160 lines comes down, to 2160. At or under 1080 lines nothing changes (the 1080 standard,
  AI upscale included). `target_res = 1080` still brings everything to 1080.
  - `uhd_pad_band_pct` / `UHD_PAD_BAND_PCT` and the `uhd_padded` plan field are removed.
  - `uhd_min_width` / `uhd_min_pixels` now decide only whether the 4K artifact repair may run.
  - Animation is still sharpened on the pass-through path, as on every path that does not bring the picture down.
- **a1, the boosted track: halfway dynamics.** `dynaudnorm=f=500:g=15:m=2:p=0.891` ahead of the -1 dBFS peak limiter.
  - Measured against the midpoint of 0.296 (loudnorm) and 0.297 (limiter alone), loudness range / loudness:
    - Scrooged 10.9 LU / -16.4 LUFS (midpoint 11.4 / -14.5);
    - Thank You for Smoking 12.5 / -18.2 (11.4 / -18.0);
    - Jurassic World Rebirth 21.8 / -20.9 (20.9 / -20.5);
    - Moon 4.8 / -15.2 (5.5 / -17.3).
  - Rejected after measuring:
    - a fixed compressor reacts to each film's absolute level, so it hit Scrooged's midpoint but squeezed Thank You
      for Smoking harder than loudnorm did;
    - a 50/50 blend of the two chains came out quieter AND more squeezed than either, because loudnorm shifts phase
      and the mix partly cancels.
  - **Timing is 0.296's exactly**, measured on real content: 36.98 ms through the chain, and the same latency-trim
    result on Greenland (9.00 ms against 0.296's 9.27).
  - **This also fixes a 0.297 fault:** its limiter-only chain, followed by the timestamp-based latency trim, put a1
    4.5 ms late on surround sources. 0.297 never shipped.
- **Bitrate ceiling = NVENC's limit.** `ENC_RATE_CEIL_KBPS` 1,000,000 -> 2,147,483 kbps, the most ffmpeg's NVENC
  options accept (2,147,483,647 bps, a 32-bit int). Proven on the encoder: 2147483k accepted, 2147484k refused
  ("Result too large").
- **4K budget, sound reserved at its real rate** (`uhd_overhead_mbps`, found in this pass's review). The budget kept
  a flat 2.5 Mbps for sound and subtitles, sized for Opus copies. With the master copied (0.297), a DTS-HD MA 5.1 is
  about 4.5 Mbps and TrueHD Atmos about 6, so the picture was given room the sound already used and the 10 GB target
  was overrun by the audio alone. Under `audio_mode` auto/copy the reservation is now:
  - the bitrates of exactly the tracks the layout keeps (`audio_slots`, so dropped dubs and commentaries are not
    reserved for; a lossless track with no stated rate at 640 kbps a channel);
  - plus a1;
  - plus 0.5 Mbps for subtitles and the container;
  - never less than 2.5.

Found and fixed by this pass's bug check and review:
- **Duplicate sharpening.** On the pass-through path, animation briefly got `cas` twice (an edit re-added a filter
  that was still there). A selftest now counts `cas` on every path: one for animation except on a downscale, none
  for live action.
- **`audio_mode aac` did nothing in the fixed layout.** The originals came out as Opus whatever it said. They are now
  AAC under `aac`; a1 stays Opus.
- **Settings text that contradicted the code** (config, instructions, GUI help, CLI help):
  - the audio layout was still described as the pre-0.245 four-track all-Opus one;
  - the GUI's audio help said the setting "changes nothing" in the fixed layout;
  - `audio_eng_stereo_only`, `audio_mix_first`, `audio_keep_all`, `audio_add_stereo_mix`, `audio_downmix` and
    `audio_denoise` described effects only the older layout (`audio_fixed_layout = 0`) has, and are now marked so;
  - "NVENC's adaptive quantisation is at maximum" (UHQ ignores it) is corrected;
  - the 4K text still described the pad band.
- `anim_cq_offset` and `nvenc_tf_level` (0.296) are now documented in the instructions.

**Checked** (2026-10-28):
- Selftest **336/336**. All modules compile. All 95 config keys are read; every GUI flag exists; the GUI and pipeline
  audio-mode lists agree.
- Comparison set, variant `F_v0298` (`S:\SCRATCH\av1_compare_2026-10-28`): 9 clips, every frame present, no ERROR lines.
  - Scrooged 3840x2076 (pass-through; 0.297 padded it to 3996x2160);
  - Empire 3840x1608;
  - Greenland 3840x2160;
  - everything at or under 1080 lines unchanged.
- `repair_tests_2026-10-28\t_audio_master.py`:
  - a2 is the master byte for byte (DTS-HD MA, AAC, E-AC3; MP3-in-AVI from its first complete frame);
  - a2 lag 0.0 ms everywhere;
  - a1 lag 0.0 ms on Scrooged and Greenland (0.297: 4.5 / 4.75), and unchanged elsewhere (0 ms, or the accepted
    38 ms on tracks starting more than 50 ms in);
  - a1 loudness range Scrooged 11.1 LU, Thank You for Smoking 12.5, Simpsons 14.2.
- Final regression on the finished code (after the bug-check fixes): all 13 clips of the comparison set through
  `F_v0298`. Every frame present in every output; no ERROR or REVIEW line in any log; every original track starts
  where the source's does; the audio check repeats the figures above exactly.
- Installers rebuilt at 0.298 (Windows `.exe`, macOS `.command`); `verify_installers.py` 27/27, no TMDB key in either.

## 0.297 — 2026-10-28 — 4K by default, the master audio copied untouched (superseded by 0.298 before release)

Tom (2026-10-28): "4k sources mean produce a 4k output"; "the audio sounds much more compressed on the high quality
source output compared to the master, use less compression for the audio; don't attempt to save space here".

- **`target_res` defaults to 2160** (config, code, GUI default). The month-long run already used it, from the GUI. The
  GUI's fallback no longer shows 4K when the config explicitly says 1080.
- **The master audio is copied.**
  - a2 (English original), a3 (Japanese) and a foreign lead are now the source track itself: no re-encode, nothing
    lost, timestamps unmoved.
  - A track that needs the end-of-film silence pad, or (under auto) has an awkward codec, becomes FLAC: lossless.
  - `audio_mode` auto is now the config default, the GUI default and the saved setting in `gui_settings.json` (was
    opus; Tom had set Opus on 08-03). opus/aac keep the 0.296 behaviour.
  - Measured: a2 is byte-identical to the master on DTS-HD MA, AAC and E-AC3 sources. MP3-in-AVI is identical from
    the first complete frame; only the broken fragment a mid-stream clip cut leaves was dropped.
- **What Tom heard** was a1, the default track. loudnorm squeezed Scrooged from 14.7 to 8.8 LU and made it 7 dB louder.
  0.297 replaced it with a peak limiter alone (14.1 LU), and Tom chose the halfway point instead (0.298). a1 is now
  256 kbps (was 192).
- **Size cap estimate.**
  - Copied tracks addressed by position (the Dolby Vision path's `1:a:N` maps) were counted as zero bytes; now
    counted.
  - A copied lossless track with no stated bitrate is counted at 640 kbps a channel (lossy at 192).
  - FLAC is estimated too.
- **NVENC bitrate overflow (pre-existing).**
  - The 4K budget's ceiling is the budget times 1.5. On a 41 s 4K clip that came to 3.1 Gbps, past NVENC's limit, and
    every encode attempt was refused, so the file failed. A full film never gets near it (about 17 Mbps); a short 4K
    extra would.
  - `enc_args` now clamps target, ceiling and buffer to `ENC_RATE_CEIL_KBPS`.
- Backup of 0.296: `_backup_v0.296_2026-10-28`, taken from the 0.296 installer's payload (see the README there).

## 0.296 — 2026-10-28 — upscale sync fix, animation-only sharpening, temporal filter on, GPU first

Tom's instructions for this build (2026-10-28): sync is the top priority and what worked must not change; always
encode on the GPU, the CPU only when the GPU can't; only animation gets sharpening; the temporal filter stays on;
animation gets a slower GPU setting; keep detailed notes. Research, measurements and sources:
`Software_ENC_trial\QUALITY_SIZE_SPEED_2026-10-28.md`. Side-by-side clips: `S:\SCRATCH\av1_compare_2026-10-28`.

### Sync: the AI upscale lost the source's picture start (found in the pre-test bug check)

**What was wrong.** The upscale path builds the new picture from frame 0, so it starts at zero; the sound is read
from the source, where ffmpeg measures it from the source's own zero (its earliest track). When the source's picture
starts AFTER that zero, the upscaled picture landed that much early against the sound.

**How common.** A header scan of `P:\...\Movies` (391 films waiting): **164** have a picture starting after the
file's zero - mostly YIFY-style MP4s, picture 83 ms (116 films) or 125 ms (25) after the sound, the encoder's B-frame
delay left in the timestamps. **130** of them are stored under 1080 lines and SDR, so they take the upscale path.
Of the 209 already-encoded sources (`temp_EncodedAlready`) only one was materially affected: John Wick: Chapter 2,
42 ms (three more at 5 ms). That is why the full-scale runs looked right: films that start at zero are untouched.

**Measured** on the first 60 s of Moon (2009), cut without seeking so its offsets are the film's own:
source picture +83 ms after the sound; normal path +83 ms; upscale path **0 ms** (sound 83 ms late). Thank You for
Smoking (a mid-film cut with subtitles at zero): source +142 ms, upscale path 0 ms.

**Fix.** `picture_start_offset()` measures the source picture's start against the file's zero (every track, not
only the audio). The upscale path's final mux puts the upscaled picture back there with `-itsoffset`. A source whose
picture starts at zero (almost every MKV) gets no offset and the same command as before. After the mux the result is
measured again; a miss over 2 ms is logged and goes on the review list as `SYNC` - nothing is moved automatically.
The Dolby Vision guard (`master_video_lead`) had the same blind spot (it compared the picture with the audio only)
and now measures against every track.

Checked and deliberately NOT changed (Tom: don't change what was working): the boosted track a1 is rebased to the
picture when its source track starts within 50 ms of zero (so a +32 ms start comes out at 0), and keeps a larger
offset with the filters' 37 ms latency left in. Both are inside ITU-R BT.1359. A 1.000 s audio start (Jurassic World
Rebirth) comes through on both tracks exactly.

### Sharpening: animation only

- CAS (`cas_strength` 0.30) now runs on **animation only**, on every path: AI upscale, plain upscale, exactly 1080 and
  native 4K. The one exception is a 4K source brought down to 1080, which the downscale already leaves crisp.
- Live action is never sharpened. Before, CAS ran on ANY exactly-1080 or native-4K source, live action included, and on
  the AI upscale only when the model's x4 landed within 15% of the target - with every CUDA model at x4, that meant
  sources under about 310 lines.
- On the AI upscale the sharpen now runs AFTER the reduction to 1080; before the reduction it would have worked on a
  frame 16 times larger and been mostly undone.
- **Animation is detected per file** (`detect_animation`): `content_type = auto|animation|live` (config). auto asks
  TMDB's genre list first - the same lookup that names the file, now made once before the encode too, cached - then
  the folder and file names (anime, animation, animated, cartoon as whole words). Unknown = live action. The log
  says `content: animation (tmdb_20352_animation)`; the journal notes carry `content_animation_...`.
  Checked on 15 real files through TMDB: 15/15 right (9 animation incl. Simpsons episodes, the Movie, Maggie,
  two DC animated films, Despicable Me, Corpse Bride, Mulan, Gotham Knight; 6 live action).

### Encoder settings

- **NVENC temporal filter ON** (`nvenc_tf_level = 4`, was 0). Tom: "keep it on." MEASURED: plain `-tune uhq` is
  byte-identical to `hq` + 7 B-frames + lookahead level 3 + `tf_level 4`, so 0.295's `tf_level 0` was switching off
  part of UHQ. BD-rate (VMAF-NEG + XPSNR, 6 clips x 4 CQs): **-2.9%** mean at equal quality, -20.4% clean 1080p live
  action, -3.0% Simpsons Movie, -2.4% 4K SDR, +4.5% on plain-stretched SD (that metric scores fidelity to the
  source's noise, which the filter removes); encode 13% slower, hidden behind the model on upscaled files.
  `nvenc_tf_level = 0` restores 0.295. The old reason for off (it can soften rain or leaves) is what variant C in the
  comparison set is for.
- **Animation: there is no slower GPU setting left**, so it gets `anim_cq_offset` (default 0) - its own quality
  offset, the only GPU lever remaining. MEASURED: lookahead 40 against 32 changed nothing (0.0% on all 6 clips; the
  driver ignores depth past 40 and ffmpeg caps at 51); 15 or 31 B-frames are refused by ffmpeg 8.1.2 (NVIDIA's new
  hierarchical mode is not exposed); p7/UHQ/full-res first pass are already the slowest. Variant D shows -2.
- **Adaptive quantisation is decided by UHQ.** MEASURED: under `-tune uhq` the driver ignores `-spatial-aq`,
  `-temporal-aq` and `-aq-strength` (byte-identical files in every rate-control mode). Under `hq` they work. The
  flags stay for a card without UHQ. The earlier note that they were inert under hq as well was wrong.

### GPU first

- `pick_encoder`: an AI-upscaled file now encodes on NVENC whenever NVENC works. Under `encoder = auto` (the default
  for new installs) it used to go to the CPU encoder; NVENC is separate silicon from the cores the model runs on and
  the two already overlap. The CPU encoder runs only when preflight finds NVENC unusable or the config says svtav1.
- CPU fallback quality mapping: `SVTAV1_CRF_OFFSET` +5 -> **-12** (floor 10). MEASURED from the 10-28 sweep: SVT-AV1
  preset 6 needs a CRF 11-17 lower than NVENC's CQ for the same picture on live action (about 5 lower on animation);
  +5 left CPU-encoded files ~4 VMAF points under the GPU's.

### Measurement fixes

- **VMAF gate**: frames are paired by number (`settb=1/1000,setpts=N` on both sides) and each window starts half a
  frame into a frame. With `PTS-STARTPTS` an MP4 source (timebase 1/24000) against the MKV encode (1/1000) paired
  frames with their neighbours: good encodes scored 76-85 instead of 96-97 and were re-encoded bigger.
- **Size cap**: the average-bitrate retry aims 4% under the budget (`SIZE_CAP_VBR_AIM = 0.96`); NVENC's average ran
  ~4% over on the 0.295 tests and forced the strict third encode.

### Not changed, noted

- On a very low-bitrate SD source the size cap can leave the picture less data than the sound (Simpsons DVD clip:
  picture 312 kbps, the original stereo kept at 247 kbps Opus to match the source AAC, the boosted stereo 172 kbps).
  Audio policy, not sync; Tom's call.

**Checked** (2026-10-28):
- Selftest **317/317** (21 new checks: animation detection and forcing, sharpening per path and per content, GPU
  first, CPU mapping and floor, the sync placement and its verification, the DV guard, VMAF pairing, VBR aim,
  temporal filter on/off, animation offset).
- `repair_tests_2026-10-28\t_animation_detect.py`: 15/15 real files called right through TMDB.
  `t_animation_library.py` on the 391 films waiting: 59 animation, 332 live action; of 24 TMDB could not identify
  (mostly 4K files with mangled names), two are animation and will be treated as live action - Guillermo del Toro's
  Pinocchio and Chip 'n Dale: Rescue Rangers (both 4K; force with `content_type` if wanted). List in
  `results\animation_library_2026-10-28.txt`.
- `t_vmaf_gate_align.py`: on an MP4 source the 0.295 gate scored a good encode 82.4/96.5/**54.8**; 0.296 scores the
  same encode 97.4/97.5/99.6.
- The side-by-side set (`Software_ENC_trial\trial_tests\t50_compare.py`; outputs, logs and `COMPARE_INDEX.md` in
  `S:\SCRATCH\av1_compare_2026-10-28`): 13 clips x variants A (0.295) / B (0.296) / C (0.296, temporal filter off) /
  D (0.296, animation -2), 47 runs. All finished, no ERROR lines, every frame in every output. Sync against the
  source, ms of sound start against picture, A -> B:

| clip | source | 0.295 | 0.296 |
|---|---|---|---|
| Moon, first 60 s (picture +83 ms after the sound) | -83 | **0** | **-83** |
| Thank You for Smoking (picture 142 ms after the subtitles' zero) | +261 | **+397** | **+262** |
| Jurassic World Rebirth (sound starts at 1.000 s) | +1000 | +1001 | +1001 |
| every other clip | - | unchanged | unchanged |

  Size against the source, A -> B (temporal filter on, sharpening moved to animation): Captain America 0.56 -> 0.52,
  Greenland 4K 0.26 -> 0.25, Empire HDR grain 0.56 -> 0.52, Scrooged DV 0.14 -> 0.13, Simpsons Movie 0.49 -> 0.51
  (now sharpened), Despicable Me 1.35 -> 1.31; the capped SD/720p clips unchanged (the cap decides them). Time per clip
  unchanged within a few seconds.
- The first pass of the verification raised a false `SYNC` review on Thank You for Smoking (it compared against a
  file whose subtitles were not added yet); changed to compare the picture's own start, re-run on the three upscale
  clips with the final code: no review entry, sync as above.
- Installers rebuilt at 0.296 (Windows `.exe` and macOS `.command`); `repair_tests_2026-10-13\verify_installers.py`
  27/27: both carry the current files byte for byte, neither carries the TMDB key. (The 0.294 and 0.295 changes ship
  in these too; the previous installers were 0.293.)

## 0.295 — 2026-10-28 — a hard size cap on every file

Tom: "never more than +50% the file size of the original file, even after the uprez. For sources at 720p, +100%."
Upscaled small sources were coming out far bigger than they went in; a 720p short came out at 1.86× its source.

- **The cap:**
  - every file: at most `size_cap_pct` = 50 per cent bigger than its ORIGINAL source file;
  - 720p sources: `size_cap_pct_720` = 100.

  "720p" is decided on the source's stored width (1100–1699), so 1280×720 and letterboxed 1280×528 both count.
  0 switches a cap off.
- **The budget is fixed before encoding.** The picture gets what is left under the cap (aiming 3 per cent under)
  after the sound, the subtitles and the fonts:
  - sound from the bitrates the encode will use, plus 6 per cent for Opus running over;
  - subtitles and fonts from the source's own sizes;
  - a small allowance for generated subtitles and the container.

  The log says it: `size cap: X GB source, at most Y GB out (+N pct) ... the picture may average K kbps`.
- **Normal path.** The file is encoded at its planned quality as before. If it fits, nothing changes. If it is over,
  it is encoded again with the picture's budget worked out from what the file ACTUALLY holds besides the picture:
  - first as an average-bitrate encode, peaks allowed to 1.5×;
  - if that still misses, under a strict ceiling with a one-second buffer, which cannot overrun.

  VMAF retries, which only make files bigger, are dropped once the cap has stepped in.
- **Upscale path.** Re-encoding afterwards would mean upscaling the film again, so each chunk is encoded at its
  planned quality under a ceiling of 1.5× the average still left. A guard keeps half of that average back for the
  rest of the film, and the last chunk gets exactly what remains, so the total cannot run past the budget. Quiet
  scenes leave room for busy ones.
- **Every finished file is checked against the cap.** The log line is `size: X GB, N pct of the source (cap +M pct)`.
  A file still over goes on the review list as `SIZE`.
- `enc_args` gained a buffer-size and an average-target mode. The 4K budget keeps its two-second buffer.

Fixed in the same pass (bug check):
- **Dolby Vision.** The cap is measured against the original file; after the DV strip, the probe describes the
  picture-only intermediate.
- **Notes.** `single_audio_track_kept_*` and `audio_foreign_primary_unboosted_*` were added again every time the
  audio was planned. The check looked for a different string from the one it wrote.

**Checked** (2026-10-28; `repair_tests_2026-10-28\t_size_cap.py`, report in `repair_tests_2026-10-28\results\`).
Every job held its cap:

| job | uncapped | capped | limit |
|---|---|---|---|
| Underworld 720p, upscale | 1.88× | 1.80× | 2.0× |
| Thank You for Smoking 720p, upscale | 3.62× | 1.79× | 2.0× |
| Maggie 720p, anime model | 1.86× | 1.74× | 2.0× |
| Year of the Carnivore DVD, upscale | 2.53× | 1.28× | 1.5× |
| Justice League: Doom, upscale | 1.14× | 1.13× | 1.5× |
| Justice League: Doom, normal path | 1.17× | 1.17× | 1.5× |
| Year of the Carnivore, normal path (VBR retry) | 2.42× | 1.49× | 1.5× |
| JL: Doom, normal, test cap +10% (VBR retry) | – | 1.01× | 1.1× |
| Carnivore, normal, test cap +5% (VBR, then strict) | – | 1.03× | 1.05× |
| Carnivore, upscale, test cap +10% | – | 0.92× | 1.1× |

The frame-count "failures" in that report are the test reading AVI clips' frames wrongly (it counted 947 against 255
on a clip the pipeline's own frame check passed); not a pipeline fault.

## 0.294 — 2026-10-28 — the AI upscaler runs as a TensorRT engine

The TensorRT trial (`Software_TRT_trial`, 2026-10-25 → 27) is now production, at Tom's decision. The model is the
same and so are the weights; TensorRT compiles them into one engine per card. On Galaxy Quest the upscale stage went
from 10h37m to 3h52m in the full-film run, and the finished files are as close to the source as before.

- `av1_upscale_cuda.py` has two new options:
  - `--engine trt` runs SRVGG models (general-x4v3, animevideov3) through a cached TensorRT engine, tiled, fp16.
  - `--channels-last` lays the PyTorch model out NHWC.

  Both default off for a hand run; the pipeline passes both. Anything the engine cannot take falls back to PyTorch
  inside the upscaler and the log says so:
  - no TensorRT installed, a failed build, or a corrupt cache;
  - RRDB models (x4plus, x4plus-anime);
  - `--fp32`;
  - a patch outside the profile.
- Engine memory is allocated through torch, so the VRAM ceiling still covers it.
- Engines are built once per card (about 20 s) into `models_cuda\trt_cache`. The cache is keyed on the weights'
  hash, the TensorRT version and the card, checked by sha256, and written atomically.
- New config keys:
  - `sr_engine = trt|torch` (default trt)
  - `sr_channels_last = 1|0` (default 1)
- The log names the engine per file:
  - `sr engine: TensorRT ...` or `sr engine: torch ... TensorRT not used: <why>`
  - `engine=` in the sr summary
  - a journal note `sr_engine_tensorrt` / `sr_engine_torch`
  - a warning if any patch had to run on torch
- When the upscale fails, its reason is now in `pipeline.log` as well as the diagnostic file.

**TensorRT itself** is the `tensorrt_cu12` 11.4.0.106 Python package, with `onnx` 1.23.2. On this machine it was
installed on 10-28 into the same user site-packages as torch, without a download:
- the libraries came from the wheel already in pip's cache;
- the rest was copied from the trial venv, and every file was checked against pip's install record;
- all 11 TensorRT DLLs carry valid NVIDIA signatures.

The installer does not install TensorRT, as it does not install torch. A client without it runs exactly as 0.293 did
on torch, now with channels_last.

**Checked** (2026-10-28; `repair_tests_2026-10-28\t_trt_deploy.py`, report in `repair_tests_2026-10-28\results\`):
- Six jobs through production on short clips. Every one finished, with no ERROR lines, scratch left empty and every
  frame in the output (451/451, 517/517, 974/974, 415/415, 358/358, 451/451).
- The general and anime models ran on the TensorRT engine with no patch falling back. The RRDB model fell back to
  torch and said why ("not an SRVGG network"). `sr_engine = torch` ran on torch.
- Picture against the trial copy: 51.2–56.2 dB PSNR. A freshly built engine is not bit-identical to the trial's
  cached one; that is normal.
- The two "failures" in the report are the test's own audio-end rule on AVI clips, whose packet times it reads
  wrongly; the full AVI files start and end sound and picture together. Not a pipeline fault.
- Selftest 296/296. The HDR suite (`t_hdr_passthrough.py`) passes 7/7 on 0.295.

## 0.293 — 2026-10-27 — SDR to HDR removed; HDR sources keep their own HDR

Tom's decision after the 10-26/27 trial: SDR files are never converted to HDR, and the option is gone. Files that
already have HDR are encoded with the HDR they have, exactly as before.

What went:
- The `SDR to HDR` checkbox in the window, with its tooltip.
- The `sdr_to_hdr` and `sdr_to_hdr_saturation` config settings.
- The libplacebo SDR→HDR filter (`placebo_filter`), its saturation clamp, and the Vulkan trial it added to the
  startup check.
- The `--sdr-to-hdr` help line and its entries in the instructions.

The flag is still accepted so an old shortcut or script starts, but it does nothing. The log says
`--sdr-to-hdr was removed in 0.293 and is ignored`. An old `sdr_to_hdr = 1` line in a config is ignored too.

That path had a measured defect, which goes with it. On the upscale path it encoded the SDR picture unchanged but
labelled it HDR10, so a TV showed it 6–7× too bright (Galaxy Quest averaged 124 nits against a real conversion's 18).
See `Software_TRT_trial\SDR_TO_HDR_RESULTS_2026-10-27.md`.

Unchanged: the HDR handling of HDR sources.
- HDR10, and Dolby Vision 7/8 through their base layer, go out as HDR10 with the source's mastering data.
- HLG still becomes PQ through libplacebo where it exists.
- Dolby Vision 5 is still set aside.

Checked:
- Selftest passes. Its SDR→HDR saturation tests are replaced by three checks that the path is gone.
- `repair_tests_2026-10-27\t_hdr_passthrough.py` re-ran the 0.256-era regression clips through 0.293: DV8, DV7,
  HDR10 with a short audio tail, SDR 4K, and the CUDA upscale. It added an HDR10 and an HLG source run with the old
  flag, and an SDR source run with it. **8 of 8 pass.** In every case:
  - Every frame is kept, and sound starts and ends within 10 ms of where it did.
  - HDR10 / DV7 / DV8 / HLG all come out as bt2020 / PQ, and the HDR10 and DV sources keep their mastering data
    unchanged.
  - The SDR source with the old flag comes out SDR, its encode commands contain no libplacebo, and the log carries the
    "ignored" warning.
- In the window, the checkbox is gone and the command line it builds never carries the flag.
- Both installers were rebuilt at 0.293 and `verify_installers.py` passes 27 of 27 (no TMDB key, blank scratch path,
  payload byte-identical).

## 0.292 — 2026-10-24 — the metadata tool works in the same scratch area

`av1_metadata_tool.py` downloaded into `%TEMP%\av1_meta_tool`. It now uses the pipeline config's `sr_tmp_dir`
when one is set (here `S:\SCRATCH\av1_meta_tool`), else the system temp folder as before.

## 0.291 — 2026-10-24 — whisper never leaves a transcript in the model folder

Twenty `.srt` files were found in `C:\ProgramData\whisper` beside the models: six from the 10-12 dead-disk night,
one language check, and thirteen from August. The first whisper attempt ("bare names, cwd at the model folder") is
the one that survives ffmpeg's filter parser. It writes its transcript into the model folder and moves it out
afterwards. Two paths skipped the move and left the file there: an attempt that exited non-zero, and a move that
failed (the scratch disk gone). Both now remove it. The attempt order is unchanged, because it works.

Tested by `repair_tests_2026-10-21\t_whisper_strays.py`, with the model in its own folder. On 0.288 both failure
cases left `x.eng.srt` in the model folder (FAIL). On 0.291 all six checks pass, and `t_90_whisper_exit0.py` still
passes all 11 checks. The twenty strays were deleted; the two model files are untouched.

## 0.290 — 2026-10-24 — av1_warp's hand-run work folder follows the config

`av1_warp.py --workdir` defaulted to a fixed `S:\temp`, one machine's disk and no longer its scratch folder. The
default is now the pipeline config's `sr_tmp_dir\av1_warp` (here `S:\SCRATCH\av1_warp`), else the system temp
folder. `--workdir` still overrides it. The pipeline's own conform calls pass their session folder and are
unaffected.

## 0.289 — 2026-10-24 — scratch goes to S:\SCRATCH on this machine; installers do not carry it

Tom moved the scratch folders into `S:\SCRATCH`. The working config now sets `sr_tmp_dir = S:\SCRATCH`, so a run
works in `S:\SCRATCH\av1_scratch\s<pid>-<time>`. A run that dies leaves a session that the next run's sweep
removes. The end-of-run sweep of the named folder matches only the pipeline's own file names (`*.sr`, `*.va.mkv`,
`*.eng.srt`, ...) at its top level; nothing else in `S:\SCRATCH` (Adobe, DaVinci and Lightroom caches) matches.

That path belongs to this machine, so both installer builds now blank `sr_tmp_dir` in the staged config as they
blank the TMDB key, and a client still chooses its scratch disk automatically. `verify_installers.py` checks it,
on both.

Checked:
- A session opened and closed through the pipeline's own functions with the working config landed in
  `S:\SCRATCH\av1_scratch\s3268-...` and was removed at close.
- Nothing else in `S:\SCRATCH` changed.

Cleared in the same pass:
- From `S:\SCRATCH`: an August upscale folder and August benchmark frames (`av1_bench`), the dead 10-13 run's
  session with Gattaca's partial upscale, the 10-13 Dolby Vision test outputs, and an empty `av1_test`.
- Not reachable: `F:\av1_scratch` (F: is a removable drive reporting 0 GB and refusing access).
- Not removed: `S:\temp`, which is empty. Removing it was refused by the safety check as a system-looking folder.

## 0.288 — 2026-10-22 — a "failed" folder in the source tree is not queued

Tom set aside the 61 sources whose encodes failed in `Movies\failed`. `scan_sources` walks the whole source
tree, so the next run would have queued all 61 again under new names (`failed/...`). Their journal entries
would not have matched, and their results would have been written under a `failed` folder in the
destination. A folder named `failed` (any case) below the source folder is now skipped, the same rule the
destination side already uses. A run pointed at `Movies\failed` itself still queues what is in it, and moving
a film back out puts it back in the queue.

Checked:
- Selftest 281 checks, with two new ones: a failed folder at any depth is skipped, a file named `failed.mkv`
  is not, and a run pointed at the folder still queues it.
- Static check 0 findings.
- A read-only scan of the real `Movies` queues 327 files and none from `failed`. Pointed at `Movies\failed`,
  it finds the 61.

## 0.287 — 2026-10-21 — the installer never kills a process it cannot identify

The Windows installer's "Stopping anything already running" step meant to stop only pythons running from the
install folder. A process whose executable path could not be read (another user's, an elevated one) gave an
empty path, which skipped the check and went on to `Kill()`. Now an unidentifiable process is left alone.

Noted, not changed: python.exe normally lives in Program Files, not the install folder, so the step rarely
finds a running pipeline at all. It is non-critical, and reinstalling during a batch is not something this
setup does; making it work would mean reading process command lines.

Both installers rebuilt; `verify_installers.py` 25/25.

## 0.286 — 2026-10-21 — a command that times out no longer kills unrelated processes

`run()` executes almost every external tool. On a timeout it ran `taskkill /IM <image> /T /F`, which kills
EVERY process with that image name on the machine, not the command that timed out:
- The upscaler's per-chunk fallback is a python command run by the pipeline's own python, so a hung chunk
  (after its 2-hour timeout) would have ended the pipeline itself, and the GUI with it.
- A background-preparation ffmpeg timing out (crop analysis, 300 s) would have killed the MAIN encode's
  ffmpeg. That reads as an encoder failure, and the ladder would retry without the colour conversion: the
  Deadpool outcome by another route.

**Measured before the fix** (`repair_tests_2026-10-21\t_run_timeout.py`): the test process, a same-image
decoy and any other `python.exe` on the machine were killed; the test never printed a result.

`run()` now starts the command with Popen and, on a timeout, kills that process and its own children by
PROCESS ID (`kill_tree_by_pid`) while the tree is still intact, so the original reason - a GPU tool's helper
holding video memory - is still covered.

After: the grandchild killed, the decoy and the test alive, 4/4. Selftest pass; static check 0 findings; all
seven `t_final.py` paths pass; `t_e6.py` and `t_94_sr_retry.py` pass. (`kill_tree_by_image` is no longer
called anywhere.)

## 0.285 — 2026-10-21 — reinstalling no longer throws away the TMDB key

Both installers rewrite `av1_pipeline_config.txt` from the template, and the template's key is blank so the
development machine's key never travels (0.267). But neither kept the key the machine ALREADY had:
- The Windows installer's key box starts empty.
- The macOS installer always wrote "".

So an in-place reinstall produced a config with no key, and every later batch kept its source names with
nothing saying why. The Windows installer's log even claimed "Naming still works from the filename", which is
not so: with no key there is no lookup and no rename. (A timestamped backup of the old config was always made,
so nothing was unrecoverable.)

Now:
- Windows: an empty key box means "keep the key already in the config". With no key at all, it warns
  plainly.
- macOS: the existing key is read before the template is copied in, and written back.
- Neither installer can carry the development machine's key: the payload is still blanked at build time.

Checked first: your desktop shortcut runs the Software folder copy, whose config has its key, and no installed
copy exists under `%LOCALAPPDATA%\AV1Pipeline`. So no batch of yours has been affected.

Tests: the C# `ReadKeyValue` compiled on its own with the in-box csc and run against three configs (key with
CRLF and a trailing comment, a commented-out key, no key); the macOS sed expression against the same three;
`bash -n` on the script; both installers rebuilt, `verify_installers.py` 25/25.

## 0.284 — 2026-10-21 — two GUI tooltips said what the program does not do

Text only, found reading the GUI line by line:
- **Stop** said "Stop after the current file finishes". `stop()` ends the pipeline and everything it started
  at once (`taskkill /T /F`). That is safe - finished files are kept, the journal re-queues the file in
  progress, and the next run sweeps its scratch - but that file starts again from the beginning. The tip now
  says so.
- **Audio** explained copy/opus/aac without saying that, with `audio_fixed_layout = 1` (the standard, and the
  config today), the choice does nothing: every track is Opus in the fixed a1/a2/a3 layout. It now says that
  first.

## 0.283 — 2026-10-21 — advice for a failed assembly

A file can fail at stage `mux` (both mkvmerge assembly sites), but that stage had no entry in the advice table,
so its diagnostic said only "See details below." It now says what the stage is, where mkvmerge's own error
line is, and the usual causes. Text only.

(Seen at the same time: the `sync_drift` and `sync_offset` entries are never reached - no code fails a file
at either stage since the conform was switched off - so their advice, which mentions av1_warp `--apply`,
cannot be shown. Left in place; the selftest reads them.)

## 0.282 — 2026-10-21 — upscaler weights download all or nothing

`av1_upscale_cuda.py` fetched a missing model's .pth straight to its final name. A fetch cut short (network
drop, reboot) left a truncated file that existed, so it was never fetched again, and every later start failed
with "PytorchStreamReader failed reading zip archive". The PyTorch and Hugging Face forum threads collected
for bug 94 trace that error to exactly this. It now downloads to `.part` and renames only when complete.
Never hit on this machine (the weights are installed); it would be on a new install.

Tests: a simulated interrupted fetch leaves no `.pth` and no `.part`; a real fetch of realesr-animevideov3
into a temporary folder completes, is renamed, and loads ("ready": true).

## 0.281 — 2026-10-21 — generated subtitles land early when the audio track starts late

Found by the code audit. A transcription WAV always starts at the audio track's first sample, and a WAV cannot
record an offset. MEASURED: with English audio starting 3.000 s into the film, a beep at 5.000 s on the film's
clock sat at 2.000 s in the WAV, so every generated cue would land early by the track's start: Turning Red
3.0 s, Spider-Verse 2.4 s.
- `av1_subs.shift_srt()` moves cues by a set amount.
- `place_transcript()` in the pipeline measures where the transcribed track starts against the picture of
  the same file, and shifts the transcript by that much before it is tidied, translated or muxed.
- All three whisper sites are covered (English, English-for-translation, Japanese).

Also found and left: on a late-starting track the dialogue chain's 37 ms latency trim cannot act (`atrim`
works on timestamps that already start at 3 s), so such cues come out 37 ms late. That is imperceptible for
subtitles. The LISTENING track a1 is in sync: measured with a timed tone, 0.3 ms through both its stereo and
5.1 chains.

Tests: `t_asr_offset.py`, real whisper on 170 s of real dialogue: the same speech placed 3.000 s late gives
cues a median of 3.000 s later on the film's clock (25 cues matched by text). `direct_subs_on` passes
(transcript moved +0.003 s, the clip's own offset); `t_e7.py` 8/8; selftest 279; static check 0 findings.

## 0.280 — 2026-10-21 — untagged HD sources were encoded with shifted colour

Found by the full code audit (`CODE_AUDIT_2026-10-21.md`). An SDR source with no colour matrix tag is
converted by swscale as **BT.601, whatever its size** (measured on 8.1.2). The output is tagged BT.709, and
ffmpeg 8 negotiates the conversion toward that tag, so every swscale step, even the plain
`format=yuv420p10le` at the head of the chain, converted untagged HD as 601 to 709. HD material is BT.709, so
the result was wrong: greens lifted about 8 levels on saturated colour, reds and blues shifted less.

Proof, HD colour bars encoded as BT.709 and left untagged, through the real pipeline, compared pixel by
pixel with the source read both ways:

| Path | Before: matches | After: matches |
|---|---|---|
| native 1080 | BT.601 (1.23 vs 6.46) | **BT.709** (0.92 vs 6.67) |
| upscaler, 1920x800 | BT.601 (1.70 vs 6.83) | **BT.709** (1.52 vs 6.70) |
| lanczos, 1920x800 | - | **BT.709** (1.03 vs 6.70) |
| SD 720x480, both paths | BT.601 (correct) | BT.601 (unchanged) |

Fix: `untagged_matrix()` names the matrix by the rule players use for untagged video (H.273 leaves it to the
application): BT.709 for HD (width at least 1280 or height over 576), BT.601 for SD. Tagged and HDR sources
are untouched.
- The encode chain starts with `setparams=colorspace=...`.
- The upscaler's extraction gets `scale=in_color_matrix=...`, because measured there, setparams does NOT
  change the YUV->RGB conversion.

For SD this is what swscale assumed anyway, so SD output is identical.

Affected: about 200 untagged HD sources in the library (37 at 1080 lines or more, 164 between 577 and 1079).
**Films already encoded from untagged HD sources carry the shift**; re-encoding them is Tom's call.

Tests: five bar cases above; selftest 278; static check 0 findings; all seven `t_final.py` paths pass.

## 0.279 — 2026-10-21 — review of the 0.272-0.278 fixes

- **0.275 was wrong both ways.** `af_whisper.c`, read line by line: a failed `whisper_full()` keeps its
  audio and retries it on the next call, so ONE failure loses nothing. 0.275 would have failed a good film
  and run whisper three times on it. "failed to detect VAD" drops nothing either. Speech is lost only when
  audio is left at the end ("Remaining audio buffer N samples ... after stopping", N > 0) or after two or
  more failures (the second overruns the buffer). Only those now fail the attempt; a single recovered
  failure is logged as a warning. Checked against real whisper on 63.7 s of dialogue and 20.3 s of silence:
  neither prints either marker. `t_90_whisper_exit0.py` covers all four cases (11/11).
- **`fail_file` could still raise** (0.274 said it could not): `json.dumps` of info/analysis/plan had no
  `default=`, so a set or a Path raised TypeError before the journal entry. Real probe data is JSON-safe
  today; now `default=str`. Test: `t_failfile_robust.py` 7/7.
- **`mkvmerge_report` returned nothing** when mkvmerge printed only banners. It now falls back to the raw
  lines, or "(mkvmerge printed nothing)".
- Checked and fine: no library file carries a cover ahead of the film (24 with covers, all flagged and
  after it), so 0.272 changes nothing for existing films. Nothing reads the journal `sync` value.

Regression: selftest 277; static check 0 findings; all seven `t_final.py` paths pass.

## 0.278 — 2026-10-21 — picture-check rationale corrected against its source (bug 93)

Comment only; behaviour unchanged. The 0.266 note said Krawetz's dHash guidance (0 the same, 1-10 a possible
variation, over 10 different) "is for ONE comparison". Read again today, it was measured by searching
150,000 diverse photos for altered copies of one picture, and even there dHash gave false positives; his cure
is a column hash added to the row hash. The real reason the old rule failed on films is the one rentafounder
gives: unrelated pictures of similar composition collide and no threshold separates them, and this check
takes the minimum of about 94,000 comparisons of often dark or flat frames. The 0.266 rules stand.

Re-verified (`t_e9.py`, live TMDB images): the clip's own frames are CONFIRMED (0 bits, two references); all
eight wrong films stay unverified, including Scrooged at 12 bits, which the old rule would have confirmed.
Selftest 276.

Not done: Krawetz's row+column (128-bit) hash. The thresholds would have to be re-measured on whole films,
and no test over five minutes runs without Tom's word.

## 0.277 — 2026-10-21 — a dateless TMDB stub can no longer name a film (bug 92 follow-up)

Found re-verifying bug 92. The review list for the Scrooged test clip read "named as Scrooged ():", with the
year empty. The lookup had picked TMDB id 628897, a stub entry titled "Scrooged" with no release date and no
runtime, over 9647, the real 1988 film, whose id is embedded in the file. The file still got "(1988)" only
because the name builder fell back to the year in the file name.

Cause: the 0.270 name-only fallback ("dont skip, process anyway. flag in the log") accepted a candidate whose
year gap was UNKNOWN. A record with no release date has no year to agree with, and its unknown runtime always
counts as inside the 0.6-1.6x band. So whenever the real film's runtime falls outside that band (a clip here;
a truncated source in a batch), a stub entry wins. When the file has a year, the fallback now requires the
candidate to be within one year of it. A file with no year is unchanged.

Tests (live TMDB, Scrooged with its embedded id):
- 45 s: left unnamed and flagged (was: the stub).
- 101 min: 9647, runtime match, no flag.
- 70 min (a truncated copy): 9647 from the embedded id, flagged.

Regression: `t_e8.py` 182 of 182 exact; `t_e8rename.py` all pass (Marvel_01 numbering, _SDR, sidecar, title
tag). Selftest 276; static check 0 findings.

## 0.276 — 2026-10-21 — the journal says when audio was padded (bug 96 follow-up)

0.267 made the journal's `sync` field say `preserved_ledger_clean` for every finished film with audio,
instead of the dead default `no_audio`. Re-checked against PEP 20 ("explicit is better than implicit";
"refuse the temptation to guess"): for a film whose source audio really stops early and gets silence
appended (`plan_tail_pad`, Tom's ruling 1), "clean" claims more than happened. Such a film is now recorded
as `preserved_audio_tail_padded_<n>s_src<idx>`, taken from the plan's own note. Every other value is
unchanged.

Tests: Empire tail clip, `sync = preserved_audio_tail_padded_5s_src2` (audio now ends with the picture);
Greenland clip, `sync = preserved_ledger_clean`. Selftest 276; static check 0 findings.

## 0.275 — 2026-10-21 — whisper failing inside an exit-0 run fails the file (bug 90)

Read in ffmpeg's own `libavfilter/af_whisper.c`: when `whisper_full()` fails, the filter logs "Failed to
process audio with whisper.cpp" and returns from a void function. The error never reaches the exit code, so
ffmpeg ends 0 with that stretch of speech missing. 0.264 judged a whisper attempt by its exit code only, so
this read as "ran cleanly, nothing usable" (no speech, a normal result), and the film would ship without its
generated subtitles. That is bug 90 by another route.

`av1_subs.whisper_failed_inside()` reads the filter's own error lines ("failed to process audio with
whisper.cpp", "failed to detect vad") from stderr at `-v info`. Such an attempt counts as failed, its partial
.srt is deleted, the next attempt is tried, and if none runs cleanly the file fails at `subtitles` as 0.264
intended.

Also from the source, not changed: a VAD model that fails to load is silently ignored by the filter (no
error, plain transcription). VAD is opt-in here and off by default; subtitles still come out.

Tests: `repair_tests_2026-10-21\t_90_whisper_exit0.py` (staged: SubtitleError quoting whisper's line, no
partial transcript left, and the same run without the line is still "no speech"); `t_e7.py` 8/8 on the real
model; the Brave New World dialogue clip with subtitles generated: whisper succeeded on the first attempt,
4319 frames in and out, three subtitle tracks. Selftest 276.

## 0.274 — 2026-10-21 — a failure handler that cannot crash; mkvmerge's real error in the log (bugs 84/85 follow-up)

Found verifying bugs 84 and 85: Dial of Destiny run from a working folder whose paths passed Windows' 260
characters. The Dolby Vision strip itself verified (1046 frames, 43.627 s against 43.668), but the assembly
mkvmerge exited 2, and two defects showed:

- **The failure handler crashed.** `fail_file` created `dst\failed` and wrote the diagnostic before it
  updated the journal. An `OSError` there - the path, or the destination disk itself gone, as on 10-11 -
  raised out of the handler: the file "escaped every handler", the journal never said `failed`, and the
  "FAILED at" line never reached the log. Now the folder and the write are guarded; the diagnostic falls
  back to av1_trace.log, and the journal and the log line always happen.
- **The assembly's mkvmerge failure printed its first eight lines**, which are always banners. The manual:
  on exit 2 mkvmerge "stops right after printing the error message", so the error is LAST.
  `mkvmerge_report()` gives the Warning:/Error: lines, or else the last lines with banners removed; both
  assembly sites use it, and the diagnostic keeps the same lines rather than the first 400 characters.

Tests: the same long-path run on 0.274: the log now reads `mkvmerge: Error: The file '...part.mkv' could not
be opened...`, then `FAILED at mux, diagnostic: av1_trace.log (could not write ...)`; journal `failed / mux`;
the diagnostic is in the trace. Selftest 275; static check 0 findings. Dolby Vision on all four films that
failed in the run (F1, Dial of Destiny, Kung Fu Panda, Scrooged profile 7): frames in = frames out, DV
removed, audio within 51 ms at both ends.

## 0.273 — 2026-10-21 — DURATION tag re-verified against ffmpeg's source (bug 82)

No code change. `matroska_convert_tag` in `libavformat/matroskadec.c`
appends `-<lang>` for ANY language but "und", and a default-flagged tag
produces both keys. `tag_duration()` already accepts every `duration-`
suffix and takes the larger, and it is the only reader of the tag. Added
a selftest for a non-English suffix and for both keys present. Real
master (Empire, nahom release, `DURATION-eng` only): picture 7646.9 s,
not 0.0. Selftest 274.

## 0.272 — 2026-10-21 — a cover carried as a video TRACK is not the film (bug 81)

The ffmpeg manual's answer to cover art is the stream type `V`: video that
is not an attached picture. 0.258 followed it for flagged covers. Testing
that against the manual found the case it misses: when a cover image is
muxed into Matroska ahead of the film, it becomes an ordinary one-frame
MJPEG video TRACK with no `attached_pic` flag and a nominal 25 fps.
`probe_file` took it as the film (vidx 0), and the frame and duration
helpers, which selected `v:0`, measured 1 frame and 0.04 s.

- `pick_picture_stream()`: the first video stream that is neither an
  attached picture nor a still-image codec; a film that really is MJPEG
  is still found by the fallback. `probe_file` uses it.
- `probe_video_duration`, `probe_video_frames` and
  `probe_last_video_packet` select the picture by its index, not `v:0`.
- the census drops still-image tracks when a real picture is present, so
  a stage comparison cannot report "video tracks went from 2 to 1".

Tests: `repair_tests_2026-10-21\t_81_cover_first.py` (cover track first:
picture found, 480 frames, 20.04 s); both Captain America masters census
clean (read-only); the Brave New World clip, which carries a flagged PNG
cover, end to end through the pipeline: 311 frames in and out, audio
offsets within 10 ms. Selftest 273.

## 0.271 — 2026-10-13 — the window said V0.24

The GUI's title was a string typed into `av1_pipeline_gui_v0_1.py` by
hand, and it had said "AV1 Pipeline V0.24" since 0.24. The engine it
launches was always the current one; only the label was stale. The title
is now read from the pipeline file beside it, so it cannot drift again.

## 0.270 — 2026-10-13 — a film is named even when the runtime disagrees, and flagged

Tom: "dont skip, process anyway. flag in the log. i will manually
inspect later."

0.265 left a file unnamed when no candidate's runtime agreed. Now the
best candidate that is the same **title** in the same **year** is used,
and the name is flagged: `REVIEW [NAME]` in the log and a line in
`review_after_batch.txt`. An id embedded in the file is preferred for
this. It is still bounded — the lengths must be within 0.6×–1.6× of each
other, so a short is never offered for a feature and a 25-minute stub of
a film is left alone. A file that cannot be identified at all is encoded,
keeps its source name, and is listed too.

## 0.269 — 2026-10-13 — universe numbers are Tom's own

Tom: "use my current/original numbering sequence for moving file names
and universes."

0.265 numbered every universe by release date, which replaced the numbers
already on his source files (his `Marvel_01` is Captain America: The
First Avenger; release order made it Blade) and folded his separate
`Marvel_x01…x09` X-Men run into one sequence.

Each universe is now numbered one way, set under `"numbering"` in
`av1_universe_order.json`:

- **source** — Marvel, 007, Star Trek, Star Wars: the number is the one
  on the source file name, as written (`Marvel_27`, `Marvel_x05`,
  `007_25`, `StarWars_02`, `StarTrek_10`; `007_21Casino_royale` is read
  too). A source in one of these with **no** number is named
  `Marvel-Title-…` without one and put on the review list.
- **release** — DC, Disney, HarryPotter, LOTR, MadMax, which he never
  numbered: release order from the table, as before.

`universe_numbering = release` in the config forces release order
everywhere. A finished name keeps its number when read back.

**This is my reading of one sentence** — in particular that the
universes he never numbered stay on release order. If that is wrong it is
one word per universe in the table file.

**Z: is not changed.** The 70-odd universe films renamed on 10-13 still
carry release-order numbers; for the four source-numbered universes those
now disagree with what new encodes will be called.

## 0.268 — 2026-10-13 — the review list

Tom: "log any incident of audio/video ending at different times and i
will manually investigate after the batch has completed to verify sync."

New `review_after_batch.txt` beside `pipeline.log`: one line per item a
person should look at, with the file it is about. The same items appear
in the log as `REVIEW [...]`. It is a list, not a gate — nothing in it
changes what the pipeline does.

- `AV_END` — any audio track ending more than 0.5 s before **or after**
  the picture, in the source as it arrived or in the finished file, and
  any file that had trailing silence appended.
- `FAILED` — any file failed over track lengths (`audio_short`,
  `source_audio_short`, `duration`, `source_damaged`, `dv_strip`).
- `NAME`, `UNIVERSE` — see 0.270 and 0.269.

The tail-silence fix (0.260) stays on, so those sources finish and are
listed rather than failing.

### Three crash-on-error bugs, all older than this repair

`process_file` and `main` each had an `import traceback` inside one late
exception handler. An import is an assignment, so the name became local
to the whole function and every **other** handler that formatted a
traceback raised `UnboundLocalError` instead. In `main` that was the
handler for "no scratch disk could be chosen": the run would have ended
rather than fallen back. Found with `repair_tests_2026-10-13\
static_check.py` (written because pyflakes is not installed); it reports
none now, in any source file.

**Not re-verified at 0.270:** selftest (272 checks), the static check and
one real clip run passed after these changes. The 182-name validation and
the full-length rename test were stopped before finishing and were not
re-run under the new numbering, on instruction.

## 0.267 — 2026-10-13 — three small things the log kept saying

- **The resident upscaler gets one retry.** On 10-07 its first start
  failed reading the weights (`PytorchStreamReader failed reading file
  data/43: invalid header or archive is corrupted`) and the same file
  loaded 80 s later in the per-chunk fallback — a read that failed once,
  not a bad file. Falling back costs a torch import and a new CUDA
  context on every chunk of the film, so the start is tried twice. The
  warning now quotes the exception rather than the tail of its traceback
  (it used to read "…e_decode_ascii(location)").
- **"sr scale x2 requested but … only offers x4" is gone on CUDA.** Every
  CUDA model runs at its native x4 and the result is reduced once, so
  `sr_scale` chooses nothing there. The warning described the old Vulkan
  binary's separate weights and printed on every run as though something
  were misconfigured.
- **The journal's `sync` field.** It said `no_audio` for all 184 finished
  films: that was the default, and the only code that changed it is the
  audio conform, which is off and stays off. A finished file with audio
  now records `preserved_ledger_clean`.

Also: a short **source** no longer prints `LEDGER master:` at ERROR. It
is a fact about the file as delivered, logged as a warning; what is done
about it is said by the tail-silence planner on the next line.

One selftest check added (256).

### The installers, and the API key that was in them

Both installers rebuilt at 0.267 and verified byte for byte against the
source folder (`repair_tests_2026-10-13\verify_installers.py`).

**The 0.256 Windows installer carried the TMDB API key in clear text.**
Both build scripts copied `av1_pipeline_config.txt` into the payload as
it stood, and that file is the working config. The macOS installer packs
the same file inside its tar.gz. Both builds now blank the key in the
staged copy (on bytes, in Python) and fail if one is still there; the
working config is untouched. The old `AV1PipelineSetup.exe` — including
the copy in `_backup_v0.256_2026-10-13\installer\` — still contains it.
If that file ever left this machine, the key should be regenerated at
themoviedb.org.

`av1_universe_order.json` travels in both installers as a **seed**: it
is written only when not already there, because the pipeline adds new
films to it and a reinstall must not put an older copy back.

### The metadata tool

`av1_metadata_tool.py` tested `if not runtime_agrees(...)`. That function
returns a tuple, which is always true, so the tool has never reported a
runtime disagreement. It reads the verdict now and says which kind.

### A mistake of mine during this pass, caught and repaired

One edit was applied by a script written through a shell heredoc, which
collapsed `\\b` to `\b` — and Python wrote two **backspace bytes** into
`av1_metadata.py` where a regex word boundary belonged. The file still
parsed. A selftest check that had passed a minute earlier failed, which
is how it was found. Repaired, every source file scanned for stray
control bytes (`repair_tests_2026-10-13\fix_ctl.py`: none), and every
later edit script written as a file rather than through the shell.

## 0.266 — 2026-10-13 — the picture check "confirmed" the wrong film

Shang-Chi, misnamed Loki, was reported `visual check: confirmed (closest
7 of 64 bits)`. The rule was "12 or fewer is a match".

The published guidance for a difference hash — 0 the same, 1–10 a
possible variation, over 10 different — is for **one** comparison. This
check makes about 3,900 frames × 12 images × 2 crops ≈ 94,000 and reports
the minimum, and the minimum of 94,000 unrelated comparisons is small by
itself. The batch's own log shows it: across 154 films the closest
distance is spread smoothly from 0 to 19, its bulk at 5–12, with no gap.
A threshold of 12 "confirmed" 102 of them and separated nothing. Dark and
flat frames made it worse: they hash to almost no bits, and any two such
hashes are close.

Now:
- a hash with fewer than 10 (or more than 54) of its 64 bits set is not
  evidence — frames and reference images alike;
- **one** pair confirms only within 4 bits;
- otherwise it takes **two different reference images**, each matched
  within 6 bits, by frames at least 30 s apart;
- anything else is `unverified`, which has always meant "no evidence
  either way", never "wrong". The sidecar says which rule decided.

The check still only adds confidence. It runs after the lookup, which
will not name a film whose runtime disagrees, so it cannot outvote the
runtime.

Tested with controls on a 3-minute clip: its own frames, regraded and
rescaled the way a backdrop is, are confirmed at distance 0; against the
real TMDB backdrops of eight other films it is never confirmed — where
the old rule confirmed two of the eight (Scrooged and Toy Story, both at
12). Six selftest checks added.

**Limit of the test:** a 3-minute clip gives 88 frames, not 3,900. The
thresholds are set from the batch's distribution and the sources, not
from a full-length false-positive measurement.

## 0.265 — 2026-10-13 — names: runtime is a required witness, universe first

Ten of the 182 films the batch finished came out misnamed or unnamed,
and a `--metadata-only` pass would have renamed the library back to the
old shape. Three causes, all in `av1_metadata.py`:

1. **`Marvel_26_…` was read as season/episode 26.** guessit took the
   curated universe prefix for a series, the file was searched as
   television, and Shang-Chi came out `Loki-(2021)-S2021E26-…`.
2. **The best-scoring search result was used whatever its score** — one
   film was named on a score of −82.6 — and a runtime TMDB did not have
   counted as agreement.
3. **Runtime only nudged the score** (+3 / −2). Popularity could outvote
   it, and television was never checked at all.

### What changed

- **The universe prefix comes off before parsing**, with its number, and
  the name is parsed as a film (`split_universe_prefix`). Words that are
  part of the titles themselves stay in the search ("Star Wars", "Harry
  Potter"); labels that are not ("Marvel", "DC", "Disney", "007") go.
- **Runtime is required.** The length used is the finished file's
  **picture** (not the container, which a long subtitle stretches). Every
  candidate's runtime is fetched and classed:

  | class | meaning | what else it needs |
  |---|---|---|
  | match | within 6 %, or the PAL 25/24 ratio | the year, or failing that the title |
  | longer | file runs 6–40 % longer | an extended cut **of the film named**: own title and a known, agreeing year (or a "special edition" marker in the file name) |
  | unknown | TMDB has no runtime | exact title **and** exact year |
  | off | shorter, or over 40 % longer | **rejected** |

- **Ranking is by trust, not by score**: year first, then how the runtime
  and title agree, then title closeness, and popularity only as the last
  tie-break.
- **No acceptable candidate means no name.** The file keeps its own name
  and the log says how long the picture is. A wrong name is worse than
  none — it is what Jellyfin identifies the film by.
- **An embedded TMDB/IMDb id is checked against the length too.** If they
  contradict each other the id is not trusted.
- **Universe first**: `Marvel_07-Iron_Man-(2008)-AV1_1600p.mkv`. The
  number comes from `av1_universe_order.json` by TMDB id (173 films, nine
  universes), so it is the film that is numbered, not its source name.
  The old trailing `-MCU-` / `-007-` field is gone from film names. An
  SDR encode of a film whose name is already taken at that height gets
  `…_1608p_SDR`.
- **A new film in a universe**: if it is the latest release it takes the
  next number and is added to the table; if it belongs in the middle it
  is named `Marvel-Title-(Year)…` with **no number**, because numbering it
  would renumber films already on disk. That is yours to decide.

Smaller readings added because real files needed them: a feature-length
"episode" is tried as a film first (`Anna_2019__(…s95_joy)`,
`Blade_runner_1982_final_cut`, `310_To_yuma_(2007)_x_1600`); a trailing
copy number is dropped (`War_inc-1`); part numbers count (`Part Three` ≠
`Part One`); TMDB's alternative titles are compared (`Indiana Jones ARK`
is Raiders); a collection in front of a title is peeled off
(`Despicable_me_minions`); a misspelt universe film is found through the
table (`Star_trek9_inssurection`); and a finished name reads back as the
same film, so the metadata-only pass is repeatable.

### Tested

- **Against ground truth.** The 182 finished films, whose names on Z:
  were checked and corrected by hand: source file name and real length
  in, name out. **182 of 182 exact**, including the ten the old code got
  wrong.
- **Against the 418 unprocessed sources** (no ground truth): 393
  identified, 25 left alone. Of 112 universe-prefixed files, 104 landed
  on their own entry in the table; the other 8 are files that were
  already AV1 with squashed names (the pipeline skips those) or were hit
  by a probe that returned no length. That run found three wrong names,
  which is why the extended-cut and year rules above are as tight as
  they are: a Kiss concert for *1984*, a 2009 Spanish film for *Rango*,
  Part One for Parts Two and Three of a trilogy. All three are fixed and
  re-checked.
- 26 selftest checks added (249 at this version).

**What this costs:** some files that used to get a name now get none —
a director's cut with no year in its name (`Donnie_darko-4`), a cut
shorter than TMDB's figure (`Battle Royale II`, 133 min against 155).
They are listed in the log and can be named by hand.

- **The rename step itself, inside the pipeline.** Every real clip is
  under five minutes, so its runtime rightly matches nothing and its name
  is left alone — the rename never ran in any clip test. So
  `tag_and_rename()` was run on synthetic files of a film's real length
  (a blank picture, about a minute to make, nothing from the library):
  `Marvel_01_Captain America - The First Avenger 2011 …` at 124.2 min
  became `Marvel_13-Captain_America_The_First_Avenger-(2011)-AV1_1600p.mkv`,
  a second SDR encode of it took the `_SDR` name, `Tremors.1990…` became
  `Tremors-(1990)-AV1_1080p.mkv`, and each got its tags and a sidecar
  carrying `runtime_match (file 124.2 min, TMDB 124 min)`.

**Still not exercised:** a real full-length encode going through the
rename. The pieces are each tested against the real library and the
rename is tested with real lengths, but not both in one real run.

## 0.264 — 2026-10-13 — a subtitle error fails the file; "no speech" does not

Until now any error while generating subtitles was a warning —
"subtitle acquisition failed, continuing without it" — and the film was
finished and shipped missing the track it was supposed to have. In a
month-long batch nobody reads the warnings.

New `av1_subs.SubtitleError`. It is raised when:
- the audio cannot be extracted for transcription;
- **every** whisper attempt exits non-zero (or cannot be launched);
- a text subtitle track that is the translation source cannot be read;
- a translation fails completely, mostly (under half the cues), or comes
  back in the wrong script;
- the file needs a track generating and there is no whisper model.

`process_file` then fails the file at a new stage `subtitles`, before any
encode starts, with the real error line in the diagnostic (the old
message quoted ffmpeg's input banner, "Guessed Channel Layout: mono", as
the reason every time).

**Not an error, and unchanged:** whisper runs cleanly and finds nothing
usable — silence, music, a film with no dialogue. That still returns
"nothing made" and the film is finished normally. A failed *language
check* on a 60 s sample is also still only a check.

Found while testing, and fixed: the handler crashed on its own
diagnostics. `process_file` imports `traceback` further down in another
handler, which makes the name local to the whole function, so
`traceback.format_exc()` here raised `UnboundLocalError` and the file was
reported as "exception". That line has been there since before 0.256.

Tested three ways, generation switched on in all of them: a tone-only
clip (whisper ran, found nothing, file finished, no failure); the same
clip with whisper made to exit non-zero on all three attempts (failed at
`subtitles`, no encode started, nothing in the destination, scratch
empty); and a real 3-minute dialogue scene (English transcribed, Japanese
translated by argos, both muxed into their slots). Three selftest checks
added, one changed (226).

## 0.263 — 2026-10-13 — a dead disk is not an encoder fault

When the scratch NVMe stopped answering on 10-11, every encode failed to
open its output. The fallback ladder — `full`, then without the colour
conversion, then with every optional encoder argument removed — treated
that as "this build rejected something" and walked on. Deadpool was
encoded **without its colour conversion** in a moment when the drive
answered, and 77 more files were each failed in turn.

- **In the ladder.** After a failed attempt, `storage_problem()` writes a
  small file to the scratch and destination folders, flushes it to the
  device, reads it back, compares and deletes it, and reads the first
  bytes of the source. If that fails the file is failed at a new stage
  `storage`, and **no weaker variant is tried**. ffmpeg reports a dead
  disk and a bad argument with the same words ("Invalid argument"), so
  the folders are tested rather than the message parsed.
- **In the batch.** After any failed file the same test runs over
  scratch, destination and source. If storage is gone the batch **stops**,
  leaving the rest of the queue pending instead of marking it failed.
  The source folder is only listed — nothing is ever written into the
  source library.

Tested by staging it: an encode wrapper removes the scratch folder and
reports a failed open, with `storage_problem` itself untouched. Result:
one attempt, no `no_colorconv`, no `minimal`, the file failed at
`storage`, the batch stopped, the second file never started and is not in
the journal as failed. Four selftest checks added (223).

A scratch folder that has merely been tidied away between files does not
count: the batch check first tries to create it, and only a failure to do
that is a storage problem.

## 0.262 — 2026-10-13 — a damaged source is refused before the upscale, not after

Predator: Badlands has a Matroska structure error at 5.59 GB: 152,964
frames where its 6440 s implies 154,578. The upscale path lays frames out
at a constant rate from the frame **count**, so that picture could never
match the audio — and the pipeline upscaled it for most of a day, then
failed it at the duration check for being 67 s short.

The same comparison, with the same 1.0 s tolerance, is now made as soon
as the frames are counted (`sr_timeline_problem`), before the upscaler
starts. It raises `SourceDamaged`, the file fails at a new stage
`source_damaged`, and the diagnostic says how much picture is missing and
that no setting fixes it. Because the test and tolerance are the ones the
finished-file check already applies, it cannot refuse anything that would
have passed.

This is diagnosis, not repair: the source needs replacing.

Tested end to end on a synthetic 40 s clip with a 3 s hole cut in its
picture: refused in seconds — "3.0 s of picture is missing (about 72
frames)" — with nothing left in scratch. Four selftest checks added (219).

## 0.261 — 2026-10-13 — Greenland: a colour matrix swscale cannot read

Greenland failed all three encoder variants with `Function not
implemented`, and nothing was wrong with the encoder. The source — 8-bit
SDR H.264 — is tagged with matrix `bt2020c`, BT.2020 **constant**
luminance. The chain's `format=` step makes ffmpeg insert swscale, and
`sws_test_colorspace()` in libswscale accepts unspecified, RGB, 709,
470BG, 170M, FCC, 240M and BT2020_NCL and nothing else. No graph with a
scaler in it can be built on that link, which is why dropping the colour
conversion and going "minimal" changed nothing: neither removes the
scaler.

The fix I planned — `setparams` at the head of the chain — **does not
work** on 8.1.2; the scaler is inserted in front of it. What works is
restating the matrix in the bitstream, before the decoder, with an input
bitstream filter: `-bsf:v h264_metadata=matrix_coefficients=9` placed
immediately before `-i` (`input_retag_args`). Works with and without
`-hwaccel cuda`.

What it is restated **as** was decided by looking. Two frames decoded
three ways: 709 and BT.2020 non-constant nearly identical, constant
luminance washed out with lifted blacks. The content is not constant
luminance, so the tag is a mis-typed `bt2020nc` and that is what it
becomes; `ZM` gained the entry so zscale is told the same thing.

Tested on a 40 s cut of Greenland, end to end: variant `full` first
time, 944 frames in and out, output tagged BT.709. Applied to the direct
encode and to the upscale path's frame extraction. **Not** applied to the
VMAF reference decode, which would only matter if the VMAF gate were on
for such a file. Three selftest checks added (215).

`VERSION_DATE` had been left at 2026-08-17 by the previous four bumps;
it moves with the version again.

## 0.260 — 2026-10-13 — a source whose audio stops before its picture

**The audio-length gate is not relaxed.** `AUDIO_SHORT_LIMIT_SEC` is
still 5.0 and still fails any finished file whose audio ends more than
that before its picture.

Four masters really do have audio that stops early — measured, last
packet of each stream: Empire 5.3 s, Attack of the Clones 6.0 s, Brave
27.2 s (English; the Italian runs on), Gladiator II 231.3 s. The extra
picture is silent: dubbing and localisation credit cards appended after
the film's own credits (frames inspected on Gladiator II).

`plan_tail_pad()` now measures that shortfall on the master before the
encode and appends exactly that much silence, last in the chain:
`apad=pad_dur=<measured>`.

- Nothing is moved; silence goes after the final sample. This is not a
  sync correction.
- It is the **source's** shortfall, not "whatever is missing" —
  `whole_dur` is deliberately not used. Audio lost during an encode still
  comes out short and still fails the gate.
- Only above 3 s, only for tracks the file will actually use, and never
  more than `audio_tail_pad_max_sec` (600): past that the file fails
  **before** encoding as `source_audio_short`.
- `audio_tail_pad = 0` turns it off; such sources then fail as before.

`audio_args` was split into `audio_slots` + `audio_slot_args` so the
planner asks the same question the encoder does. Not applied on the
legacy (non-fixed) audio layout.

Tested on the real last 80 s of Empire: source audio ended 5.289 s
before the picture; the output's audio ends at 69.860 s against a
69.861 s picture and its first packet is where it was. Six selftest
checks added (212).

**This is a judgment call against ruling C and Tom should confirm it.**
The gate is untouched, but the alternative reading of C is that these
four files should keep failing.

## 0.259 — 2026-10-13 — the Dolby Vision strip: right frame rate, picture only

Four Dolby Vision films failed before the disk fault: F1 and Dial of
Destiny with the picture 4.1 % short, Scrooged and Kung Fu Panda with
"lost audio". One command caused all four:

```
mkvmerge -o dvfree clean.hevc --no-video master
```

**No frame rate.** A raw elementary stream has no timestamps and a
WEB-DL's bitstream carries no timing, so mkvmerge assumed 25 fps: 9313 s
became 8932 s, exactly 23.976/25. Reproduced on 60 s of F1 — 1490 frames
wrapped as 59.600 s without `--default-duration` and 62.146 s with it,
which is 1490 × 1001/24000. The master's exact rational rate is now
passed (`--default-duration 0:24000/1001p`).

**Every audio and subtitle track went through it too**, and the strip
then failed the film when the copy's audio came out short. But the encode
has read its audio from the master since 0.24x and its subtitles always
did — that copy's audio was produced, damaged and gated on for nothing.
The intermediate is now **picture only**. No audio passes through the
strip, so none can be lost in it. `graft_master_streams()` gives the
encode one `info`: picture facts from the stripped file, track lists and
stream numbers from the master.

Verification replaces the audio comparison: frames are **counted** in the
intermediate, multiplied by the master's frame time, and must land on the
master's picture (tolerance 0.5 s). A wrong rate, a dropped run of frames
and a truncated copy all fail that one check. The ledger compares the
stage on the picture alone.

Refused rather than guessed, with the reason in the diagnostic:
- a Dolby Vision master that is not constant frame rate;
- a master whose picture starts more than 21 ms after its audio (the
  rebuilt picture starts at zero, so it would land early). None of the
  five DV masters in the library does.
- a stripped picture that does not itself start at zero. Found by
  testing: a 45 s clip cut from the middle of Scrooged opens with two
  pictures ahead of its first keyframe, ffmpeg takes each input's own
  start as zero, and with picture and audio now in separate files the
  picture came out 83 ms early. Every full master opens on a keyframe at
  0.000 (checked on three), so this guards an invariant rather than
  fixing a film — but it is the kind of shift nothing else would notice.

Also: mkvmerge's warnings are now found by their `Warning:` prefix. The
old code printed the first twelve lines of output, which are all "Using
the demultiplexer for the format…" banners — on Scrooged and Kung Fu
Panda the actual warning was never in the log, which is why that fault
could not be diagnosed from it. A DV source is assembled with mkvmerge
even if `mux_mkvmerge = 0`, since nothing else can fetch its subtitles.

Tested end to end on a 60 s cut of F1 (profile 8): 1403 frames in, 1403
frames out at 24000/1001, HDR10, both audio tracks and all kept subtitles
from the master, ledger clean at every stage, scratch empty afterwards.
Four selftest checks added (206).

**Not proven:** Scrooged is profile 7 and 50 GB, and its failure happened
45 minutes into a remux; no five-minute test reproduces that. The cause
is removed by construction — its audio no longer goes through the remux —
but the first full-length profile 7 run is the real test.

## 0.258 — 2026-10-13 — the ledger failed good files three different ways

The audio-length gate is unchanged (`AUDIO_SHORT_LIMIT_SEC` 5.0, stage
tolerance 2.0). What changed is what it is handed. Measured on the real
masters, last packet of every stream:

| file | the run said | the file actually is |
|---|---|---|
| Captain America: The First Avenger | audio 7450 s under an 8148 s picture | picture 7450.2 s. The 8148 s was the **cover art** |
| Captain America: Brave New World | audio 304 s short in the source | picture 6753.5 s, audio 6753.0 s. Cover art again |
| Turning Red | audio lost 3.0 s at assemble | audio **starts** at 3.003 s; nothing lost |
| Spider-Verse | audio lost 2.4 s at assemble | audio starts at 2.419 s; nothing lost |

1. **Cover art is a video stream to ffprobe.** An embedded `cover.jpg`
   is listed as mjpeg video carrying the container's duration, and the
   container's is its longest track's. `track_census` took the longest
   "video" as the picture. Attached pictures are now excluded
   (`is_attached_picture`: the disposition, with a still-image-codec
   backstop).
2. **`DURATION-eng`.** ffmpeg appends a tag's language to its name, and
   the census asked ffprobe for the exact key `DURATION`, so every
   mkvmerge-v51-era release opened its ledger with `master 0.0s`.
   `tag_duration` accepts either; `probe_video_duration` and
   `audio_track_durations` use it too.
3. **ffmpeg's DURATION is an end, mkvmerge's is a span.** Proven on one
   set of packets through both muxers with a 3 s audio offset: ffmpeg
   tagged 240.008, mkvmerge 237.007. Every census entry now carries an
   `end`, the checks compare ends, and where the tag cannot be trusted to
   be one — the track starts more than 0.25 s late, or there is no tag —
   the end is **measured** from the track's last packets
   (`probe_stream_end`). Turning Red: 3.9 s to measure, 5984.731.

Seven selftest checks added (202). The four files above now pass the
same gate that failed them. Empire, Clones, Brave and Gladiator II do
**not** — their audio really does stop before the picture — and are
0.260's business.

## 0.257 — 2026-10-13 — the whisper "quoted path" attempt could never parse

`whisper_srt`'s third attempt wrapped the two-backslash drive colon in
single quotes: `model='C\\:/ProgramData/...'`. Inside quotes the text is
literal, so both backslashes reach the option parser, the first escapes
the second and the colon arrives bare — `No option name near
'/ProgramData/whisper/...'`, every time the attempt was reached. It was
my 0.253 change and the docstring table that justified it was wrong.

Measured on the installed 8.1.2, argument list, no shell:

| form | result |
|---|---|
| unquoted, two backslashes | parses |
| quoted, **one** backslash | parses |
| quoted, two backslashes (0.253–0.256) | parse error |
| quoted, no backslash | parse error |

New `quote_filter_path()` builds the quoted form; `esc_filter_path()` is
unchanged and its docstring now carries the measured table. Two selftest
checks added (197).

In the run this never cost a subtitle — the bare-name attempt succeeds
first on real speech — but it turned every silent language-check sample
into twelve lines of ffmpeg error and a "whisper could not transcribe"
warning, which is what made real subtitle failures hard to see.

## 0.256 — 2026-08-17 — a ceiling on the SDR→HDR saturation, and an audit

New `sdr_to_hdr_saturation`, **hard-capped at 1.30**. That path may never
boost saturation by more than 30 %, whatever the config asks for; the
clamp is in `sdr_hdr_saturation()` rather than only at config load, so no
caller can route around it. The floor is 0.25, and values below 1.0 are
the useful direction. Default 1.0, which omits the option entirely.

### What the measurement actually showed, including my own error

Tom reported the SDR→HDR output looking far more saturated than previous
files. The first measurement appeared to confirm it — source SATAVG 12.90
against output 51.74, **4.0×**.

**That was wrong, and it was a harness error.** `signalstats` reports RAW
code values, and the source is 8-bit while the output is 10-bit: the same
colour is four times the code value. Measured like for like, with the
source forced to 10-bit:

| | SATAVG |
|---|---|
| source at 10-bit | 57.20 |
| shipped HDR output | 56.44 |
| **ratio** | **0.99×** |

The expansion does not boost encoded chroma. Isolating libplacebo
confirms it from the other direction: at default gain it *reduces*
measured chroma to 0.43× of source, which is what a correct
BT.709→BT.2020 primaries conversion should do — a wider gamut needs
smaller chroma excursions for the same colour. A PNG round trip through
the SR path was also tested as a suspect and cleared: 1.88× against
1.84× for the direct path, i.e. no difference.

So what Tom is seeing is real but is a **rendering** difference, not a
data one: the file is tagged bt2020nc/smpte2084, so a display switches to
HDR mode where SDR-derived material looks brighter and more saturated
than the SDR original. This gain is the lever for that.

Measured response of the filter, relative chroma at each gain, so a value
can be chosen rather than guessed:

| gain | 1.00 | 0.60 | 0.50 | 0.40 | 0.35 | 0.30 |
|---|---|---|---|---|---|---|
| relative chroma | 1.00× | 0.57× | 0.47× | 0.36× | 0.31× | 0.26× |

Five selftests cover the ceiling, the floor, pass-through, an unreadable
value falling back to neutral, and the default applying no lift. The
generated filter string was run through ffmpeg at four gains to confirm
it parses and executes.

### Audit

Static pass over all six modules, 14,376 lines: **zero undefined names,
zero duplicate dict keys, zero mutable default arguments, zero
unreachable statements, zero bare excepts, and no config key that nothing
reads.** The only three hits were `__file__`, which the analyser does not
know as a module builtin.

**195 checks, 0 failures.**

---

## 0.255 — 2026-08-17 — realesr-general-x4v3 is the default

Changed at Tom's instruction. It is the deeper SRVGGNetCompact (32 conv
against 16) and is the better choice for live action and mixed material,
which is most of what goes through here.

**The cost is time and it is not small**: measured 10.1 fps against
18.1 at 720×480, so roughly **3.0 hours per hour of 480i instead of
1.7** — about 1.8× longer on every sub-1080 file. Video memory is
unchanged at 205 MB. `realesr-animevideov3` remains offered and is the
right pick for an animation batch.

Set in all four places that decide it, because any one of them left
behind would silently win:

| | |
|---|---|
| `SR_MODEL_DEFAULT` | the pipeline's built-in |
| `sr_model` in av1_pipeline_config.txt | what a CLI run reads |
| `DEFAULT_SR_MODEL` in the GUI | what a fresh window shows |
| **`sr_model` in gui_settings.json** | **outranks the config on any GUI run** |

That last one is the one that mattered on 2026-08-17: the 0.249 default
change reached the config but not the saved settings, and a GUI run
carried on with x4plus for 22 projected hours. The old installer's
config template is updated too, so it cannot reintroduce the previous
default on a fresh install.

Verified by resolving the value through every route rather than by
editing and hoping: pipeline, config, saved GUI settings and GUI constant
all report `realesr-general-x4v3`, it is in the offered list, and
`sr_model_present()` resolves it. **190 checks, 0 failures.**

---

## 0.254 — 2026-08-17 — two models back, and a correction to 0.251

`realesr-general-x4v3` and `realesrgan-x4plus-anime` are installed and
offered alongside the default. **Tom spotted that the second of these is
one of the two models 0.251 removed** — the names differed because the
pipeline uses the ncnn-style lowercase names and the estimate table used
the upstream `.pth` names. `realesrgan-x4plus-anime` IS
`RealESRGAN_x4plus_anime_6B`. That was not made clear and should have
been.

### The reason 0.251 gave for removing them is void

0.251 said the x4plus pair were 4x-only networks with no x2/x3 weights,
computing sixteen times the pixel area for a sub-1080 source. **0.253 is
what made that wrong**: the PyTorch release of animevideov3 is x4-only
too, so on CUDA every model computes x4 and the output is reduced once to
the target. The x2/x3 distinction was an ncnn property throughout.

What surviving reason there is, is speed — and speed is a tradeoff for the
operator, not grounds for removing a choice. The actual fault on
2026-08-17 was settings precedence: a stale `gui_settings.json` pinned
x4plus and outranked the config. That is fixed where it belongs.

### Measured before installing, not estimated

24 real frames at 720×480 (the active picture of NTSC 480i), tile 768,
output 1964×1080, fp16, projected to the 107,892 frames in one hour:

| model | network | fps | 1 h of 480i | peak VRAM |
|---|---|---|---|---|
| **realesr-animevideov3** | SRVGG, 16 conv | 18.1 | **1.7 h** | 204 MB |
| **realesr-general-x4v3** | SRVGG, 32 conv | 10.1 | **3.0 h** | 205 MB |
| **realesrgan-x4plus-anime** | RRDB, 6 blocks | 2.1 | **14.6 h** | 2912 MB |
| realesrgan-x4plus — not offered | RRDB, 23 blocks | 0.7 | 43.1 h | 2682 MB |

All four load **strictly clean** — zero missing and zero unexpected keys —
which is what proves the architecture table rather than merely suggesting
it. **VRAM is not the constraint on a 16 GB card**: the worst of them
peaks at 2.9 GB, 18 % of the board. And tile size is nearly irrelevant to
throughput — 640, 768, 1024 and no tiling span 4 % — so the tile ladder
is about fitting, not speed.

An earlier estimate in conversation put these at 1 h / 2 h / 8 h / 30 h.
**Those were optimistic by 1.4–1.7×**, because they extrapolated from a
model-only rate and ignored the per-frame host transfer, GPU resize and
download. The table above replaces them.

### The architecture dispatch was a substring guess

`load_model` tested `"animevideov3" in name`, then `"anime" in name`, then
fell through to a 23-block RRDB. `realesr-general-x4v3` contains neither
substring, so it would have been built as the wrong network entirely —
and it needs `num_conv=32`, which `build_srvgg` had hardcoded to 16. It
was only safe because strict loading turns a wrong architecture into a
loud failure instead of quiet rubbish.

Now an explicit `MODEL_ARCH` table quoted from `inference_realesrgan.py`,
with the substring logic kept only as a last resort for an unknown name
and a printed note when it fires. Three selftests assert every offered
model has an architecture entry, has a weights URL, and that the table
matches the reference implementation.

**190 checks, 0 failures.**

---

## 0.253 — 2026-08-17 — one reduction, and two things that were quietly broken

### The upscale threw away 38 % of what the model produced

The chain was `640×352 → model x4 → 2560×1408 → reduce to 1280×704 →
PNG → ffmpeg lanczos back UP to 1964×1080`. On a 352-line source x2 is
704 lines, so 704 lines of real model output were discarded and then
interpolated back. MEASURED on 20 real frames, mean absolute laplacian
as a proxy for retained detail:

| | detail |
|---|---|
| plain lanczos upscale, no model | 0.515 |
| **the route that shipped** | **0.740** |
| **one reduction straight to 1080** | **1.021** |
| model native x4 | 1.275 |

Now one reduction, on the GPU, straight to the size the plan asked for
(`--out-w/--out-h`), and `SCALE_1080` comes out of the filter chain
because nothing is left for it to do. The blend leg follows the same
size, since blend refuses mismatched inputs.

**The requested scale factor buys nothing on CUDA.** All three released
`.pth` files are x4 networks — ncnn ships separate x2/x3 weights, the
PyTorch release does not — so the model computes x4 whatever is asked
for. `sr_scale` now only affects how many pixels the encoder sees.

Cost: 1.19× → 1.06× realtime, because the PNGs are 2.35× the pixels.
Worth it for 38 % more detail.

### A VRAM estimate sized from the wrong number

`sr_tile_for` and the headroom gate took the REQUESTED factor, so asking
for x2 budgeted the x2 cost while the model allocated x4 tensors. It
happened to be safe here (3328 MB budgeted, 2125 MB used) but that is
luck, and this is the one place where being wrong resets the display
driver. Both now use `SR_CUDA_NATIVE_SCALE`.

### The whisper filter could never take an absolute path

`esc_filter_path` escaped a Windows drive colon with ONE backslash.
ffmpeg escapes in layers and it needs two. MEASURED on 8.1.2, from
Python with an argument list — through Git Bash the test is worthless,
because it rewrites anything path-shaped and turns `C\:/x` into nonsense
that reads as an ffmpeg failure:

| | |
|---|---|
| `model=C\:/...` (what shipped) | **FAILS** — `No option name near '/ProgramData/...'` |
| `model=C\\:/...` | WORKS |
| `model='C:/...'` | FAILS |
| `model='C\:/...'` | WORKS |

So two of whisper_srt's three fallbacks could never work, and only the
bare-name-with-cwd form ever transcribed anything. The destination is now
escaped too, so that attempt writes where it was told rather than into
whichever directory it was run from. The old code also replaced
backslashes *after* turning them all into forward slashes — a step that
could never match. Three selftests pin it.

**Subtitles themselves were never broken**: a two-file run generated
none because those clips contain almost no dialogue (whisper returned
`*Squad*` and `- -`), and the pipeline correctly declined to build a
track from that.

### Frame verification: sample the film, not 24 guesses

`verify_by_frames` drew 24 frames — 0.018 % of a feature — each through
its own ffmpeg process and seek. The obvious fix, aligning the sample to
the reference's timecode, **is impossible**: TMDB's image records carry
`aspect_ratio, file_path, height, width, iso_3166_1, iso_639_1,
vote_average, vote_count` and nothing else. VERIFIED against the live API.

So the whole film is sampled instead, one decode pass with an `fps`
filter, plus a second **centre-crop hash** per frame because a difference
hash is not crop-invariant and a reference at a different crop changes
effectively every bit.

On Dead Space: Downfall, the same title, same four reference images:

| | verdict | closest |
|---|---|---|
| before | unverified | 17 of 64 bits, 24 frames |
| **after** | **confirmed** | **1 of 64 bits**, 2164 frames, matched at 276.0 s |

One of those backdrops *is* a frame from the film. The old sampler never
looked at it. Cost is 163 s on a 74-minute file, paid only when the text
evidence conflicts, which is already when screenshots run.

`verdict` now distinguishes **`no_reference_images`** from
`unverified` — the database having nothing to compare against says
nothing about the title, and reporting it as a failed match was
misleading. The report names how it matched, where, and at what density.

**Rejected optimisation, recorded in the code so it is not retried:**
`-skip_frame nokey` returned 1849 frames in 0.09 s against 31 in 2.20 s —
25× faster and 60× denser. It is neither. The file has 13 keyframes and
the flag re-emits the last decoded one for every frame it skips: 1849
outputs, **13 distinct hashes**, the first of them `0x0`. Trusting the
count would have shipped a worse sampler that reported a better one.

### Verified

**188 checks, 0 failures.** Two clips end to end at both NTSC rates:
29.97 → 1860 counted in, 1860 out; 23.976 → 1500 in, 1500 out; audio
short by exactly the declared filter latency in both. Note both fixtures
carry an `nb_frames` tag one higher than `count_packets` — the pipeline
uses the count, which is bug 61's fix behaving correctly, and the tag is
wrong in the cut file.

---

## 0.252 — 2026-08-17 — the GPU does the work now

The upscale ran at **0.27× realtime** and the log's own accounting said
why: `3368.3 s of that was model inference (20% of wall)`. The card was
doing one fifth of a cycle it was supposed to own. Now **1.19×**, with
the model at **79% of wall** — measured on the same 640×352 source,
same model, same tile.

| per 300-frame chunk | 0.251 | 0.252 |
|---|---|---|
| model (GPU) | 7.2 s | 6.2 s |
| CPU downscale x4→x2 | **12.2 s** | on the GPU, 0.6 s |
| torch import, per chunk | 3.2 s | once per file |
| ffmpeg extract | 1.0 s | under the model |
| NVENC chunk encode | 4.6 s | under the model |
| deliberate pause | 2.0 s | 0 |
| **wall** | **36.3 s** | **8.4 s** |

### The downscale was on the CPU

`realesr-animevideov3`'s PyTorch release ships **x4 weights only**, so
`sr_scale = 2` runs the network at x4 and reduces afterwards. That
reduction was a PIL LANCZOS resize of a 2560×1408 frame, on the main
thread, after the frame had already crossed PCIe — **40.7 ms a frame
against 1.9 ms on the card**, 12.2 s of a 28.9 s chunk, more than the
model itself.

It now happens in `gpu_resize()` before the frame comes back, which also
makes the transfer a quarter of the size. Quality was measured rather
than assumed, on 20 real frames against the old LANCZOS output:

| | PSNR vs LANCZOS | ms/frame |
|---|---|---|
| **bicubic + antialias** | **55.73 dB** | 1.5 |
| bilinear + antialias | 54.46 dB | 1.5 |
| area (box) | 54.15 dB | 1.6 |
| PIL LANCZOS | — | 41.0 |

Bicubic is both the closest and the fastest, so there is no tradeoff to
declare — and 55.7 dB is well clear of the 52.9 dB accepted for the whole
ncnn-to-CUDA switch.

### One upscaler process per file, not per chunk

`--serve` keeps `av1_upscale_cuda.py` resident, taking one job per line
on stdin. Saves the 3.2 s torch import 447 times over, and stops building
and tearing down a CUDA context 447 times per film — the operation most
likely to upset a driver on a card this new. `SrServer` owns it; the tile
step-down ladder restarts it, which costs one import rather than a file,
and the old one-process-per-chunk path remains as the fallback if the
resident one will not start.

### Three stages at once

Extract for chunk i+1 and the NVENC encode for chunk i-1 now run while
the model works on chunk i, across three rotating slot directories.
NVENC is a **separate hardware block** from the CUDA cores — the trace
recorded it as idle for the whole upscale — so this is not contention.
Measured on chunk 4 of the test: model 6.2 s with a 5.5 s encode running
underneath it and **0.00 s** spent waiting on it.

The model stays strictly one chunk at a time. It is the genuinely
GPU-bound part; overlapping two would make each slower and raise peak
video memory for nothing.

### Two load limits lifted

- **`sr_chunk_pause_sec` 2.0 → 0.0.** Once a chunk is 6 s rather than
  36 s, two seconds is 20% of it — a quarter of an hour per film of
  deliberate idling. It was added when the lockups were thought to be a
  load problem; they were the 2022 Vulkan binary, and the card died cold.
  `gpu_temp_max_c` and `gpu_wait_for_cool` remain and are the real
  protection: they refuse work when the card is actually hot.
- **`sr_prefetch_during` = 1, new.** The next file's probe, crop analysis
  and whisper pass run during the upscale again. Held back since
  2026-08-09 for the same disproven reason.

**If the machine locks up during a CUDA upscale, reverse these two
first** — both are config keys, not code edits, so they can be turned off
from the other side of a hard reboot.

### Verified

62-second clip end to end: **1860 frames in, 1860 out**, 1860 decoded
from the finished file, picture 62.062 s against a 62.062 s source
timeline, and the audio short by exactly the same 1,762 samples (36.7 ms)
as the declared filter latency. **185 checks, 0 failures.**

One bug found and fixed during the work, which is the reason for the
verification above: the first version of the overlapped loop had the
model and encode stages one indentation level out, so they ran **once
after the loop** instead of once per chunk. Every chunk was extracted and
counted, the frame check passed at 1860 in / 1860 out, and the file still
went out 2 seconds long — the duration gate caught it. `made` is now
asserted against the chunk count, and the frame check alone is not
sufficient evidence that the parts exist.

---

## 0.251 — 2026-08-17 — one upscale model

**`realesr-animevideov3` is now the only model offered.** The x4plus pair
are removed from `SR_MODELS` in the pipeline and the GUI, from the
config comments, and from both installers' config templates.

They are 4x-only networks with no x2 or x3 weights, so a sub-1080 source
is computed at **sixteen times** the pixel area and most of it is thrown
away in the downscale to 1080. Measured on 60 identical frames at tile
640: **11.51 fps against 1.53** — a 7.5× penalty, larger than the CUDA
switch itself.

### What prompted it

The first real run after 0.250 reported **0.06× realtime, 22 h
remaining** for one 74-minute film. The log line was unambiguous:

```
sr upscale start: realesrgan-x4plus
WARNING  sr scale x2 requested but realesrgan-x4plus only offers x4
```

The 0.249 default change reached `av1_pipeline_config.txt` but **not**
`gui_settings.json`, which the GUI writes on save and which outranks the
config — and the GUI's own `DEFAULT_SR_MODEL` was still x4plus, so
re-saving would have restored it either way. Both corrected; the saved
setting is rewritten to animevideov3.

`model_scales()` still answers for the 4x-only names, because a stale
config or an old command line can still name one. What must not happen
is one of them being *selectable*, and four selftests now assert that:
the tuple holds only animevideov3, the default is in it, nothing
matching `x4plus` is in it, and everything in it supports x2.

`--sr-model` rejects an unknown name outright (argparse `choices`); a
config or saved-GUI value that names one is reset to the default with a
printed note.

**185 checks, 0 failures.** Both installers rebuilt.

---

## 0.250 — 2026-08-16 — nothing runs at 100 %

The CUDA upscaler shipped in 0.249 **capped nothing**. It was the one
process on the machine with no ceiling on either resource — an omission,
since the ncnn path had the whole GPU budget machinery around it.

- `UTILISATION_CEILING_PCT = 98`. `GPU_MAX_PCT` and `CPU_MAX_PCT` are
  clamped to it at startup whatever the config asks for, with a printed
  note when a value is lowered. Nothing may take 100 % of anything: an
  allocation that does not fit on a GPU resets the display driver rather
  than failing politely, and a machine pinned at 100 % CPU stops
  responding to the person trying to find out why.
- `--vram-pct` on the CUDA backend, enforced by
  `torch.cuda.set_per_process_memory_fraction()`. **Verified directly:**
  with the ceiling at 10 % of a 16 GB board, a 3 GB allocation is
  refused with a catchable `OutOfMemoryError`.
- `--cpu-threads` caps torch's own pool, which otherwise sizes itself to
  every core it can see and ignores `cpu_max_pct` entirely.
- Exit code **3** for out-of-memory, so the tile step-down ladder can
  tell "the tile was too big" from "the tool is broken".

### Two memory bugs in 0.249's upscaler, fixed

The image pipeline submitted **every** load up front and retained
**every** save future to the end. At 300 frames a chunk that is ~200 MB
of decoded input plus up to **3.2 GB** of finished 2560×1408 output held
in RAM waiting on the disk — a footprint that grew with chunk length and
had no ceiling. Both queues are now bounded to a few frames of lead.
Measured cost: 19.56 → 18.09 fps, with `io_wait_s` at 0.03 s, so the GPU
is not being starved.

### Metrics added

`vram_cap_pct`, `vram_cap_mb`, `peak_vram_pct_of_board`, `cpu_threads`,
`io_threads`, `io_wait_s`. On this machine a real chunk peaks at
**13 % of the board**.

### Not proven

The exit-3 OOM handler is **written but unexercised**. Forcing the
ceiling to 2 % of the board during a real run did not trigger it — the
run completed at a reported 1422 MB peak, which is above that ceiling
and should have refused. The ceiling is provably enforced for a single
large allocation, but its behaviour inside the real inference path is
not yet understood and should not be relied on until it is.

---

## 0.249 — 2026-08-16 — Vulkan → CUDA upscaler

**The upscaler moves from ncnn/Vulkan to CUDA.** ncnn remains as the
fallback and is still the only option on machines without CUDA.

### Why

`realesrgan-ncnn-vulkan.exe` is dated **2022-04-24** — roughly three
years older than the Blackwell silicon it runs on. Blackwell requires
**64 KB resource alignment where earlier architectures accepted 4 KB**,
and a mismatch produces a *GPU lockup rather than a clean error*
([vkd3d-proton #2913](https://github.com/HansKristian-Work/vkd3d-proton/issues/2913)).

That matches this machine's freezes exactly:

| observation | fits |
|---|---|
| no `Display` 4101 | a wedged device is not a driver *timeout* |
| no bugcheck, no minidump | dumps are enabled with a 65 GB pagefile — the kernel never got to write one |
| nvlddmkm Event 153 storm | NVIDIA's internal recovery attempts, failing |
| card cold at 19 W of 180 W | it is stuck, not working |
| 10 of 10 resets inside a compute window | on 2026-08-16 |

Corroborated by [ncnn #6843](https://github.com/tencent/ncnn/issues/6843),
an RTX 5060 + ncnn Vulkan crash on the same GPU family.

**Superseded hypotheses, recorded so they are not revisited:** it is not
a TDR (no 4101 anywhere in 14 days, so `TdrDelay` is irrelevant); it is
not power (crashes do not track GPU error volume, and one crash had zero
GPU errors); Event 153 *count does not predict crashes* — 08-04 survived
1667 of them, 08-16 died on 10.

### Measured, 120 real frames, 640×352 → 2560×1408, tile 640

| | end-to-end | model only | peak VRAM |
|---|---|---|---|
| ncnn / Vulkan | 6.07 fps | — | ~4.2 GB budgeted |
| CUDA | **19.56 fps** | 39.75 fps | **2.1 GB** |

Output difference **52.9 dB PSNR, 0.03 % mean absolute** — fp16
rounding, visually identical.

### The model matters more than the backend

| model | params | CUDA | ncnn |
|---|---|---|---|
| `realesr-animevideov3` | 0.62 M | **11.51 fps** | 6.09 fps |
| `realesrgan-x4plus` | 16.70 M | 1.53 fps | 1.30 fps |

The config was on `realesrgan-x4plus`, which is why a real run sat at
0.05× realtime. **Default changed to `realesr-animevideov3`.**
Combined with the backend switch that is roughly **8.8× faster** than
the previous default.

### Changed

- `av1_upscale_cuda.py` — new. Real-ESRGAN on torch, same CLI shape as
  the ncnn binary (`-i -o -n -s -t -g`) so the call site barely moved.
  Networks defined in-file rather than via `realesrgan`/`basicsr`,
  which import `torchvision.transforms.functional_tensor` and break on
  modern torchvision. Weights load **strictly** — a key mismatch fails
  loudly instead of producing quiet rubbish.
- `sr_backend()` — probes torch for kernels matching this card's
  compute capability, not merely "is CUDA available". Cached.
- Threaded image I/O in the upscaler. The first CUDA benchmark ran
  **4.3 s of model inside a 66 s run** because PNG decode/encode was
  single-threaded — the GPU idle for 94 % of a GPU-bound-looking job.
  Now `compress_level=1` on intermediates and a read-ahead/write-behind
  pool.
- `use_sr` now asks the backend, not `TOOLS["realesrgan"]`. A CUDA-only
  machine was being sent down the lanczos path for want of a 2022
  Vulkan exe it no longer needs.
- `sr_model_present()` understands both backends.
- New config `sr_backend = auto | cuda | ncnn | off`.
- Per-chunk telemetry: backend, device, compute capability, torch and
  CUDA versions, precision, tile, model-only fps against wall fps, and
  peak VRAM — into the log and the plan notes, so the next regression
  is visible without reproducing it.

### Requires

`torch` with CUDA (`torch==2.9.1+cu128` for Python 3.14) and `pillow`.
Note the CUDA wheel index lags the CPU one, so this **downgrades torch
from 2.13.0+cpu to 2.9.1+cu128**. Nothing else here depends on torch —
argos uses ctranslate2.

---

## 0.248 — 2026-08-16 — sync-exact upscale timeline

- **Any deviation in length breaks sync**, so the upscale chunker is now
  frame-exact. `-t 10` selected frames by *duration*, and ten seconds is
  not a whole number of frames at any NTSC-fractional rate: 23.976 gives
  239.76 and ffmpeg emitted 240; 29.97 gives 299.7 and it emitted 300.
  Every chunk rounded **up**. Measured gains were exactly
  `1 − fractional part`: +0.242 frames/chunk at 23.976 and +0.302 at
  29.97, which over ~450 chunks became +108, +112 and +135 frames — and
  112 ÷ 23.976 = 4.67 s, precisely the drift that failed the file.
- Chunks now bounded by `-frames:v` with an exact count, starts derived
  from cumulative frame position.
- Source frame count is **counted** (`-count_packets`, ~4 s, no
  decoding), not computed from `duration × fps`.
- A short chunk is padded with a **duplicate frame** rather than
  allowed to shift everything after it.
- The length check now **fails the file**. It previously warned — and it
  did warn, correctly, on all four failures — then let them run 90
  minutes to a duration error. A warning nobody acts on is not a check.
- `Journal.save()` no longer kills a file. `os.replace()` is an atomic
  rename that SMB can refuse (`PermissionError: [WinError 5]` on
  `\\192.168.2.50\shared`), and it fired inside
  `journal.update(status="analyzing")`. Now retries, falls back to a
  direct write, and never raises.
- `probe_video_duration()` reads the **last video packet** before
  falling back to container duration, which is the length of the
  *longest track*. Trigun's Japanese FLAC runs 5463.5 s against 5433.4 s
  of picture; a correct 9 GB encode was failed for being 30 s short of a
  figure that never described the picture.

## 0.247 — 2026-08-16
- Subtitle track naming; `probe_file` now collects source track titles.

## 0.246 — 2026-08-15
- Subtitle language verified by **content**, not by tag.
- argos pair detection: checked the *languages* rather than the directed
  *pair*, so with `en→ja` installed a `ja→en` lookup silently returned
  nothing and never downloaded the model.
- A failed translation no longer writes the untranslated original and
  labels it English.

## 0.245 — 2026-08-13
- Fixed audio/subtitle track layout: a1 English boosted, a2 English
  original, a3 Japanese unboosted; s1 forced/English/blank, s2 English,
  s3 Japanese.

## 0.244 — 2026-08-12
- Upscaler falls back to lanczos when its model is absent, instead of
  failing every sub-1080 file.

## 0.243 — 2026-08-12
- Startup banner no longer tells the operator to set `sr_tmp_dir` when
  blank is the recommended setting.

## 0.242 — 2026-08-12
- Portability: GPU generation detection (RTX 30/40/50), video-memory
  reserve sized to the actual card, automatic scratch-disk selection
  with a self-removing session directory, and startup no longer refuses
  to run on a machine with no NVENC.

## 0.241 — 2026-08-11
- Adopted three-decimal build numbers moving by 0.001 per change, with
  selftest enforcing that all four modules agree. `av1_metadata` had
  been stamping **"0.2"** into every `.info` sidecar.
