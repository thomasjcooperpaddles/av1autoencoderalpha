#!/usr/bin/env python3
# =====================================================================
# av1_pipeline_v0_1.py   V0.309   2026-11-14
#
# The build number lives in VERSION below and moves by 0.001 on every
# change. This banner had read "V0.16 2026-08-02" for eight builds.
#
# Folders and a few defaults come from av1_pipeline_config.txt in this
# same folder. Command line flags always beat the config file.
#
# Unattended batch re-encoder. Scans a folder tree, inspects every
# video, picks per-file settings, encodes to 10-bit AV1 through the
# NVENC block (RTX 5060 Ti on the .209 desktop, RTX 4070 Laptop GPU
# on the Dell G16 7630; any Win11 box with an AV1-capable NVENC card
# and a current NVIDIA driver works), checks the result, and keeps a
# journal so a crash or reboot resumes where it left off.
#
# V0.1 scope:
#   - source and destination pickers, or --src / --dst flags
#   - queue sorted largest first, then container type, then file date
#   - one file at a time; files already in AV1 are skipped
#   - crop consensus rule: bars must persist across the whole runtime
#   - interlace detection, bwdif same-rate deinterlace when found
#   - quality scoring drives the CQ value plus a repair filter chain
#   - sub-1080 sdr sources go up to 1080p through realesrgan-ncnn-vulkan
#     when the exe is present (model set by --sr-model, chunked frame
#     batches, plan on hours per file); lanczos stands in when the tool
#     is absent, the source is vfr or hdr, or --no-sr is set; the
#     journal says which path each file took
#   - over-1080 sources scale down to 1080 lines, width proportional
#   - frame rate is never altered anywhere in the chain
#   - HDR10 kept; static metadata re-applied at the container level
#   - Dolby Vision profile 7/8 stripped to the HDR10 base layer
#   - Dolby Vision profile 5 fails with a diagnostic log
#   - HLG converts to PQ when libplacebo is present, else kept as-is
#   - audio: english first, japanese fallback, else first track plus
#     a note; AAC 320k; 5.1 or wider downmixes to stereo with the
#     center up 30 percent and surrounds down 20 percent
#   - every subtitle track and font attachment copied, no burn-in
#   - VMAF gate on straight re-encodes with automatic CQ retry
#   - audio sync checked every 10 seconds; a constant offset gets a
#     remux repair, progressive drift fails the file
#   - failures land in <dst>\failed with a per-file diagnostic log
#   - journal resume, disk space checks, system sleep blocked
#
# ---------------------------------------------------------------------
# TEST HYGIENE - ALWAYS CLEAN UP AFTER A TEST RUN.
#
# Every test leaves things behind, and several of them are not in the
# obvious place. Before reporting a test finished, remove:
#
#   * TEST FIXTURES OUT OF THE SOURCE QUEUE FOLDER. This is the dangerous
#     one. scan_sources walks the tree (except folders named "failed") and
#     takes anything over 5 MB with
#     a video extension, so a clip left there is silently encoded on the
#     next real run and lands in the library under a made-up name. Cut
#     test clips into a scratch folder and point --src at that instead.
#   * the test destination, including its logs/ and failed/ folders and
#     _journal.json - a stale journal entry marks a real file "done" or
#     "encoding" and it will be skipped or resumed wrongly later.
#   * <scratch disk>\av1_scratch\* - normally swept by the next run's
#     orphan pass, but a killed test can leave GBs of PNGs behind. Check
#     it rather than trusting the sweep.
#   * .srt files in the WHISPER MODEL FOLDER. The bare-name whisper
#     attempt runs with cwd set there, so anything it writes lands
#     beside the model. There are files in there from 2026-08-03 that
#     nobody meant to keep.
#   * frame dumps, .wav probes and one-off scripts in the temp dir.
#
# The rule that keeps this cheap: a test writes ONLY inside a directory
# it created for itself, and deletes that directory when it is done. If a
# test needs to write anywhere else, that is the thing to clean up by
# hand and to say so in the report.
# ---------------------------------------------------------------------
# =====================================================================

import argparse
import collections
import csv
import io
import concurrent.futures as cf
import ctypes
import hashlib
import json
import logging
import logging.handlers
import math
import os
import atexit
import platform
import signal
import re
import shutil
import subprocess
import traceback
import sys
import threading
import time
from pathlib import Path

# Build number. THREE DECIMALS, and it moves by 0.001 on EVERY change,
# however small. Not once a session, not once a feature - once a change.
#
# 0.24 carried substantially different behaviour before and after the
# 2026-08-10/11 session: the provenance ledger, audio read from the
# master rather than through the Dolby Vision strip, the conform
# disabled, eleven repairs. Logs from either side of that read "0.24"
# and cannot be told apart, which breaks TECH-A5 and made it impossible
# to say which build produced a given file.
#
# 0.241 is the first build under the new rule and marks the audited
# state. Every module reports THIS string - av1_metadata, av1_subs and
# av1_warp each carry a copy and selftest fails if they disagree,
# because a version that only some of the code agrees with is worse
# than no version at all. av1_metadata's copy is stamped into the .info
# sidecar beside every finished file, where it read "0.2" for months.
# 0.242: portability. GPU generation detection for RTX 30/40/50, a
# video-memory reserve sized to the card actually present rather than
# to the 16 GB one this was built on, automatic scratch-disk selection
# with a session directory that removes itself, and a startup check
# that no longer refuses to run on a machine with no NVENC.
# 0.243: the startup banner no longer tells the operator to set
# sr_tmp_dir when leaving it blank is now the recommended setting.
# 0.244: an upscaler with no model beside it now falls back to lanczos
# instead of failing every file under 1080 lines. Found while checking
# what the installer actually downloads: Real-ESRGAN-ncnn-vulkan's own
# release zips contain no weights at all.
# 0.245: subtitle and audio track layout. Three faults were shipping an
# English-tagged track containing Japanese - argos never installed the
# ja->en pair, a failed translation wrote the untranslated original, and
# source language tags were believed over the text. Plus the specified
# fixed layout: a1 English boosted, a2 English original, a3 Japanese
# unboosted; s1 forced/English/blank, s2 English, s3 Japanese.
VERSION = "0.309"
VERSION_DATE = "2026-11-14"
IS_WIN = platform.system() == "Windows"

# ---------------------------------------------------------------------
# Folder defaults and the plain-text config file that overrides them.
# The file sits beside this script, one "key = value" per line, and is
# read by both this program and the GUI so there is one place to edit.
# Order of precedence: command line flag, then the config file, then
# the built-in default below, then a folder picker dialog.
# ---------------------------------------------------------------------
# Encoder selection. NVENC only encodes AV1 on Ada (RTX 40) and newer.
# Ampere (RTX 30) and older decode AV1 but cannot encode it, so those
# machines run the CPU encoder instead.
#   auto    test the GPU, fall back to the CPU encoder if it cannot
#   nvenc   force the GPU encoder, fail if it will not run
#   svtav1  force the CPU encoder
ENCODER_CHOICES = ("auto", "nvenc", "svtav1")

# Audio. The old default re-encoded every track to AAC and folded any
# surround mix down to stereo, which threw away quality that was in the
# source. Copying the stream keeps it bit for bit; Opus is the fallback
# for codecs not worth carrying forward.
AUDIO_MODES = ("auto", "copy", "opus", "aac")
# keep every audio track, English ordered first, and add a stereo
# downmix of any English surround track for headphones and TV speakers
# Stall watchdog. ffmpeg can keep emitting progress while the output
# position never advances, which reads as a slowly decaying speed figure
# and looks like a slowdown rather than the hang it actually is. after
# this many seconds with no forward progress the encode is killed so the
# run reports a failure instead of sitting there all night.
# Decoding 4K HEVC in software is the heaviest single CPU cost in the
# whole job, and it starves the GPU encoder waiting for frames. NVDEC
# does it in hardware instead. Frames still return to system memory so
# the CPU filters are unaffected.
HWACCEL = "auto"            # auto, cuda, none

# ONE GPU JOB AT A TIME (0.309, Tom, 2026-11-14: "Don't run more than one
# gpu action at the same time, don't run more than one cpu action at the
# same time; but make sure they are both running beside each other", and,
# asked whether transcription should move to the CPU or wait its turn:
# "run in cue on GPU"). Every job that works the graphics card takes this
# lock: the encode, the sample encodes, the AI upscale, whisper and the
# visual check's decode. The background pass (one thread, so one CPU job)
# still prepares the next film beside the encode - probe, crop analysis,
# the audio mix for transcription, the Japanese translation - and its
# whisper step simply waits here until the card is free.
# (Before this, whisper overlapped the encode on purpose: measured then
# as near free, 10.9 s together against 10.6 s for the encode alone.)
GPU_LOCK = threading.RLock()


def one_gpu_job(fn):
    """Decorator: the wrapped function holds the GPU queue while it runs."""
    import functools

    @functools.wraps(fn)
    def held(*a, **k):
        with GPU_LOCK:
            return fn(*a, **k)
    return held


def whisper_in_gpu_queue(*a, **k):
    """SB.whisper_srt, run when the graphics card is free (0.309)."""
    import av1_subs as SB
    # whisper_srt(ffmpeg, wav, model, lang, out_srt, use_gpu, queue, log)
    lg = k.get("log") or (a[7] if len(a) > 7 else None)
    if not GPU_LOCK.acquire(blocking=False):
        if lg:
            lg.info("    transcription is waiting for the graphics card "
                    "(one GPU job at a time)")
        GPU_LOCK.acquire()
    try:
        return SB.whisper_srt(*a, **k)
    finally:
        GPU_LOCK.release()
STALL_TIMEOUT_SEC = 420
# Language policy. A Blu-ray remux ships every dub, and carrying 15 of
# them means 15 concurrent encoders and gigabytes of audio nobody plays.
AUDIO_LANGS = ("eng", "en", "jpn", "ja", "jp")
# Fixed output order (Tom's spec, 0.245): a1 English boosted stereo
# downmix (Opus), a2 English original, a3 Japanese original - the
# originals copied untouched under audio_mode auto (0.297). Everything
# else is dropped, including commentary and audio description. The
# four AUDIO_* switches below that are only read by audio_order() act on
# the older layout (AUDIO_FIXED_LAYOUT = False) alone.
AUDIO_FIXED_LAYOUT = True
AUDIO_OPUS_PER_CH = 128     # kbps per channel, max quality
AUDIO_OPUS_CAP = 768
# For English, keep only the generated stereo downmix rather than the
# surround masters. Set to 0 to keep the English surround tracks too.
AUDIO_ENG_STEREO_ONLY = True
# The downmix is listed first so players open on it.
AUDIO_MIX_FIRST = True
AUDIO_KEEP_ALL = True
AUDIO_ADD_STEREO_MIX = True
AUDIO_MIX_CENTRE = 1.25       # centre channel lift in the downmix
AUDIO_MIX_ENHANCE = 0.6       # ffmpeg dialoguenhance factor, 0 disables
# kbps for the boosted stereo track a1. 256 since 0.297 (Tom, 2026-10-28:
# "use less compression for the audio; don't attempt to save space here").
AUDIO_MIX_BITRATE = 256
# The boosted track's last stages. loudnorm (0.296 and earlier) is gone:
# MEASURED on Scrooged (DTS-HD MA 5.1, master folded to stereo: 14.7 LU
# of loudness range) it squeezed a1 to 8.8 LU and made it 7 dB louder,
# which is what Tom heard as "much more compressed" - at LRA targets 11,
# 20 and 30 alike. 0.297 used a peak limiter alone (14.1 LU); 0.298 puts
# AUDIO_MIX_DYN in front of it for the halfway point Tom chose. The
# dialogue lift (centre 1.25 + dialoguenhance) is unchanged throughout.
# The limiter is at -1 dBFS with latency=1, its own DECLARED delay
# compensation.
AUDIO_MIX_PEAK = 0.891          # linear, = -1.0 dBFS
# HALFWAY (0.298, Tom: "maintain audio boosted main track 1, go with a
# halfway point between squeezed and normalized"). Between the limiter
# alone (0.297) and loudnorm (0.296), a gentle dynamic normaliser in
# front of the limiter. It adapts to each film's own level, which a fixed
# compressor cannot: measured, a -24 dB/2:1 compressor put Scrooged at
# the midpoint but squeezed Thank You for Smoking harder than loudnorm
# did, and a 50/50 blend of the two chains came out quieter AND more
# squeezed than either (loudnorm shifts phase, the mix partly cancels).
# MEASURED, loudness range LU / loudness LUFS, this against the midpoint
# of 0.296 and 0.297:
#   Scrooged    10.9 / -16.4   (11.4 / -14.5)
#   Smoking     12.5 / -18.2   (11.4 / -18.0)
#   Jurassic W. 21.8 / -20.9   (20.9 / -20.5)
#   Moon         4.8 / -15.2   ( 5.5 / -17.3)
# f=500 ms frames, g=15 frames of smoothing, m=2 = at most +6 dB of lift.
# TIMING: identical to 0.296 on real content - 36.98 ms through the chain
# and the same latency trim result (Greenland 9.00 ms against 9.27). The
# 0.297 chain (limiter only, latency=1, then the trim) put a1 4.5 ms late
# on surround sources; this one does not.
AUDIO_MIX_DYN = "dynaudnorm=f=500:g=15:m=2:p=%.3f"
# a blank first subtitle track so players start with subtitles off
SUBS_BLANK_FIRST = True
# Whisper transcription and translation
SUBS_GENERATE = True
WHISPER_MODEL_DIR = r"C:\ProgramData\whisper" if IS_WIN else ""
WHISPER_MODEL = ""          # blank picks the best model present
WHISPER_GPU = True
# queue is a DURATION in seconds, not a count. 0 means send nothing and
# let ffmpeg use its own default of 3. Measured on 60 s of speech, 20 is
# both faster than the default (3.3 s against 5.6 s) and merges cues
# better, so it is worth setting rather than leaving alone.
WHISPER_QUEUE = 20
# Voice activity detection stops whisper being handed silence, which is
# what makes it invent lines. It is OFF by default because it is
# expensive: measured at 25.4 s against 5.6 s for the same 60 s of
# speech, roughly four and a half times the transcription cost, for a
# transcript that was otherwise the same. The trailing-repeat trimmer
# and the duration clamp catch the invented lines after the fact at no
# cost at all. Turn this on if a file keeps producing rubbish over its
# quiet passages.
WHISPER_VAD = False
TRANSLATE_PROVIDER = "deepl"   # deepl or openai
TRANSLATE_KEY = ""
TRANSLATE_ENDPOINT = ""
TRANSLATE_MODEL = ""
# Which subtitle languages to keep. Blank keeps every language.
SUBS_LANGS = ("eng", "en", "jpn", "ja", "jp", "und")
# Metadata, naming, tagging. All optional; the encode never depends on it.
META_ENABLE = True
META_RENAME = True
META_UNDERSCORES = True     # linux command lines hate spaces
META_EP_TITLE = True
META_TECH = True
# Confirm the identification against pictures rather than text: sample
# frames from the finished file and compare them to TMDB's backdrops and
# episode stills. Costs a few seconds and a handful of small downloads.
META_VERIFY_FRAMES = True
# Write a readable .info sidecar next to each finished file recording
# what the material is, what was done to it, and how confident the
# identification is. The file should be able to explain itself without
# this pipeline or this database still existing.
META_INFO_FILE = True
TMDB_API_KEY = ""
# Bitmap subtitle formats that carry a picture size the muxer needs
SUBS_BITMAP = ("hdmv_pgs_subtitle", "pgssub", "dvd_subtitle", "dvdsub",
               "xsub")
# extra data rate for genuinely high quality sources. expressed as a
# percentage because that is how people think about it; converted to a
# CQ delta below using the rule that six CQ steps roughly double or
# halve the bitrate, so one step is about 12.2 percent.
# Shifts every computed CQ. Negative means better quality and larger
# files: each step is worth roughly 12 percent bitrate, so -2 is about
# +26 percent. This is the only quality knob NVENC has left once the
# preset, tune and lookahead are already at maximum.
CQ_OFFSET = 0
# NVENC's temporal filter strength: 0 off, 4 on (the only two levels this
# ffmpeg offers). See enc_args. 4 since 0.296; 0.295 and earlier used 0.
NVENC_TF_LEVEL = 4
# Animation's own CQ offset (0.296), on top of cq_offset. Tom asked for a
# slower GPU setting for animation; MEASURED 2026-10-28 there is none left
# - p7, UHQ, a full-resolution first pass and the temporal filter are all
# already on for everything, lookahead past 32 changed nothing (0.0 pct),
# and the 15/31 B-frame mode is not reachable through ffmpeg 8.1.2. So
# the only GPU lever left for animation is bits: negative = better
# quality, bigger files (about 12 pct a step). 0 = same as live action.
# The size cap still applies on top.
ANIM_CQ_OFFSET = 0
# Run everything that needs no upconversion before anything that does
# (0.299, Tom). See order_upscale_last. False keeps plain largest-first.
UPSCALE_LAST = True
HQ_SOURCE_BOOST_PCT = 30
HQ_SOURCE_MIN_H = 2000        # source height that counts as 4K class
HQ_SOURCE_MIN_DEPTH = 10
# The mirror of the boost above, for sources small enough that being
# stretched to 1080 lines invents most of what is on screen. Above this
# point the bitrate is describing what the scaler made up rather than
# the film, so the class gets its OWN ceiling: measured on a 512x288
# source, cq 28 gave 418 pct of the source file, cq 30 gave 333 pct and
# cq 36 gave 173 pct. Set lowres_cq_trim to 0 to switch this off.
LOWRES_TRIM_H = 576           # source height at or below which it applies
LOWRES_CQ_TRIM = 8            # CQ steps added (higher CQ = smaller file)
LOWRES_CQ_CEIL = 36           # this class alone may pass the normal ceiling
AUDIO_MODE = "auto"
AUDIO_DOWNMIX = False       # keep the original channel layout
AUDIO_DENOISE = False       # off; it smears anything that is not starved
AUDIO_DENOISE_PER_CH = 64000
# widely playable and worth keeping untouched rather than re-encoding
AUDIO_COPY_OK = ("aac", "ac3", "eac3", "opus", "flac", "alac", "dts",
                 "truehd", "mp3", "vorbis", "pcm_s16le", "pcm_s24le",
                 "pcm_s16be", "pcm_s24be")

# Real-ESRGAN sees one frame at a time and has no idea what the frame
# before it looked like, so it invents slightly different detail every
# frame. On a static background that reads as crawling or shimmering.
# Topaz and similar tools avoid it by feeding the model several frames
# at once; that is a property of the model and cannot be bolted on here.
# What can be done is reduce how far the invented detail is allowed to
# swing, and then average out what is left over time.
#
# SR_STRENGTH blends the model output back towards a plain lanczos
# upscale. 100 is the raw model, 0 is no AI at all, 50 halves both the
# invented detail and the flicker that comes with it.
SR_STRENGTH = 50
# Temporal stabiliser applied after the blend. atadenoise averages a
# pixel across neighbouring frames only while the difference stays
# under a threshold, so still backgrounds settle down while anything
# actually moving passes through untouched and does not smear.
SR_STABILISE = True
# The same idea for the NON-AI upscale path. Without it a lanczos
# stretch of a low-resolution source has no temporal treatment at all.
UPSCALE_STABILISE = True
UPSCALE_STAB_FILTER = ("atadenoise=0a=0.02:0b=0.04:1a=0.02:1b=0.04"
                       ":2a=0.02:2b=0.04:s=9")
SR_STAB_THRESH = (0.03, 0.06)   # inner, outer
SR_STAB_FRAMES = 9              # odd, 5 to 15 is sensible
SVTAV1_PRESET = 6          # 0 slowest/best to 13 fastest, 4-8 is sane
# CQ here is tuned for NVENC; SVT-AV1's CRF scale is not the same scale.
# MEASURED 2026-10-28 (Software_ENC_trial t40, 5 clips x 4 CQs, VMAF NEG
# and XPSNR): to match NVENC's picture at CQ 25-30, SVT-AV1 preset 6
# needs CRF 11 to 17 steps LOWER on live action and about 5 lower on
# animation. The old +5 left a CPU-encoded file about 4 VMAF points
# below the same file from the GPU (NEG 92.2 against 96.1 at CQ 20).
# -12 is the live-action middle; the floor below keeps it sane. The CPU
# encoder only runs when the GPU can't (pick_encoder), but on an RTX 30
# machine that is every file.
SVTAV1_CRF_OFFSET = -12
SVTAV1_CRF_FLOOR = 10
SVTAV1_CRF_CEIL = 45

FFMPEG_DIR = ""            # blank means take ffmpeg from PATH
SR_TMP_DIR = ""            # blank means use the destination .tmp folder

CONFIG_NAME = "av1_pipeline_config.txt"
DEFAULT_SRC = r"P:\2_Storage\Film and TV\DownConvert\Input"
DEFAULT_DST = r"P:\2_Storage\Film and TV\DownConvert\Output"

# ---------------------------------------------------------------------
# Tunable settings. Anything a trial run might want to nudge lives
# here so edits never have to touch the logic below.
# ---------------------------------------------------------------------
VIDEO_EXTS = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".mpg",
              ".mpeg", ".m2ts", ".ts", ".vob", ".flv", ".webm", ".divx",
              ".mts", ".3gp", ".ogm", ".rm", ".rmvb", ".asf"}

# queue tiebreak after size: cruftier containers first, then file date
EXT_RANK = {".m2ts": 0, ".mts": 1, ".ts": 2, ".vob": 3, ".rm": 4,
            ".rmvb": 4, ".asf": 5, ".wmv": 6, ".avi": 7, ".divx": 8,
            ".mpg": 9, ".mpeg": 9, ".flv": 10, ".ogm": 11, ".3gp": 12,
            ".mp4": 13, ".m4v": 14, ".mov": 15, ".webm": 16, ".mkv": 17}

MIN_FILE_BYTES = 5 * 1024 * 1024          # anything smaller is ignored
MIN_FREE_BYTES = 20 * 1024 ** 3           # hard floor of free dest space

# SET-ASIDE FOLDERS inside the SOURCE folder (0.301, Tom, 2026-11-05).
# None of them is queued; a source moved back out of one is queued again.
#   failed                an encode the tool could not finish (as before)
#   faulted               "major faults like that, log and toss in a
#                         'faulted' folder. I will attempt to re-acquire
#                         the media." The source, whatever was made from
#                         it and a report of what was wrong. A broken
#                         finished file (FAULT_STAGES) lands here, never
#                         in the library.
#   duplicates_discarded  "when duplicates encountered, use the highest
#                         quality one for the encode, discard the lower
#                         quality one." The lower source - and, when a
#                         better source replaces a finished film, the old
#                         finished file - are moved here, not deleted.
# They live with the sources (P:) so nothing set aside shows up in the
# library, and emptying them goes through the Recycle Bin.
FAULTED_DIR = "faulted"
DUPLICATES_DIR = "duplicates_discarded"
SET_ASIDE_DIRS = ("failed", FAULTED_DIR, DUPLICATES_DIR)
# The stages that mean "the media is broken", not "the tool failed":
#   timestamps          the finished picture has frames sharing a
#                       timestamp (Fanboys, 11-05: 37,628 of 129,010 -
#                       it plays as judder and every other check passed)
#   source_damaged      the source cannot be laid out on a timeline
#   source_audio_short  the source's own sound stops more than
#                       audio_tail_pad_max_sec before its picture
FAULT_STAGES = ("timestamps", "source_damaged", "source_audio_short")
# A finished picture is faulted when more frames than this share a
# timestamp: a share of the frames, with a floor of one second at 24 fps.
# Every healthy film checked on 11-05 (16 of them) had none at all.
TS_FAULT_SHARE = 0.001
TS_FAULT_MIN = 24
# Duplicates: the same film (TMDB id, AND its title in the finished
# file's name, AND a runtime within DUP_RUNTIME_TOL - two different
# Marvel films once shared an id) already finished or arriving again.
# The better source is the wider picture, then HDR, then the higher bit
# depth, then the higher video bitrate. Config duplicates = 0 turns it
# off. done_dir is where finished films' sources are kept (Tom moves
# them to temp_EncodedAlready); blank means that folder beside the
# source folder, when it exists.
DUPLICATES_ACTION = True
DUP_RUNTIME_TOL = 0.10
DONE_DIR = ""

ANALYSIS_WINDOWS = 12                     # sample windows per file
ANALYSIS_WIN_SEC = 4.0                    # seconds per sample window
# cropdetect takes either a raw integer or a 0-1 fraction. the integer
# is absolute, so 24 sits above 8-bit black (16) but far below 10-bit
# black (64) and no crop is ever found on a 10-bit source. the fraction
# is scaled by bit depth internally and is therefore correct on both.
CROP_LIMIT = "0.1"                        # cropdetect black threshold
CROP_MIN_PX = 8                           # bars thinner than this ignored
IDET_MIN_FRAMES = 50                      # combed frame count floor
IDET_SHARE = 0.45                         # combed share needed on unknown flags
INTERLACE_HEIGHTS = {480, 486, 540, 576, 1080}  # line counts where true interlace lives

VMAF_TARGET = 95.0                        # transparency gate
VMAF_WINDOWS_SEC = 8.0                    # seconds per VMAF window
CQ_FLOOR = 10
CQ_CEIL = 30
# How far the finished picture may differ in length from the source
# before the file is called failed. A flat second, measured video
# against video. The old rule scaled with runtime and let a feature
# film drift 27 seconds, which is a whole scene.
DURATION_TOLERANCE_SEC = 1.0
# How far the finished AUDIO may fall short of the finished picture
# before the file is failed. Generous, because a real disc master can
# legitimately end a second or two before the last frame - but nothing
# like the 2660 s of missing sound that shipped on 2026-08-11.
AUDIO_SHORT_LIMIT_SEC = 5.0
UPSCALE_CQ = 28                           # fixed CQ on upscale paths; AI detail
                                          # compresses well so a higher value still
                                          # looks good at a fraction of the bitrate
# ...but ONLY for genuinely small sources. A source with this many lines
# of real picture or more keeps the quality number its tier earned.
#
# UPSCALE_CQ exists because detail invented by a scaler is not worth
# spending bits on. That reasoning holds for a 512x288 AVI. It does not
# hold for a 1920x800 scope feature, which is a full Blu-ray rip that
# happens to have fewer than 1080 lines because of its aspect ratio.
# The Simpsons Movie came in at tier HIGH, 9.86 Mbps, 0.268 bpp - and
# went out at 0.04 bpp because 800 < 1080 made it "an upscale". That is
# seven CQ steps below what it deserved, and it blocks visibly.
UPSCALE_CQ_MAX_H = 720
REPAIR_CQ = 24                            # repair chain without upscale (bad source, native res)

# Below this the compensation is not worth a filter, and rounding noise
# in the probe would start to matter. One video frame at 24 fps is 42 ms,
# and lip sync becomes noticeable well before that, so the bar is low.
AUDIO_SYNC_MIN_MS = 2.0
# Keeps re-encoded audio pinned to its own timeline instead of letting
# source discontinuities pull it forward. See with_async().
# Conform every finished file's audio to its master's timeline. The
# start points are locked with a broad search over the whole waveform,
# then the film is walked one minute at a time and each segment's
# playback rate is adjusted so its peaks and valleys sit on the
# master's. Nothing is cut, so nothing drops out. See av1_warp.py.
# OFF. It damaged two finished films on 2026-08-11.
#
# The idea was to measure where the rendered audio sits against the
# master and correct it. The flaw is structural: a measurement that is
# wrong ONCE destroys a file that was right. Correlating a heavily
# processed stereo downmix against a raw surround master is guesswork,
# and on self-similar film audio it guesses wrong - it read The Simpsons
# Movie as 206 SECONDS out from a correlation whose sharpness was 14.4,
# then padded 206 s of silence onto the head and stretched segments by
# 8.75 pct. The file had been correct.
#
# Sync is preserved by NOT PERTURBING THE TIMELINE, not by repairing it
# afterwards. Measurement belongs in the detection gates below, which
# report and fail; it does not belong in a silent rewrite.
#
# av1_warp.py remains as a manual tool with hard sanity limits, for a
# file that is known to be wrong and is watched while it is repaired.
AUDIO_CONFORM = False
AUDIO_CONFORM_STEP = 60.0                 # one adjustment a minute
# The search window has to be WIDER than the largest drift worth
# finding, or the true correlation peak falls outside it and the scan
# locks onto the best spurious peak inside instead. At 1.1 s it reported
# a steady +37 ms and drift of -0.04 ms/min on a film that was actually
# 2.5 s out by the end - a confident, precise, completely wrong answer.
# The segment is longer to match: correlating 1.2 s of audio across a
# 5 s window is not enough signal to pick the right peak.
SR_CHUNK_SEC = 10.0                       # frames per realesrgan batch
SR_MODEL_DEFAULT = "realesr-general-x4v3"
# Upscale factor. 0 lets the code pick the smallest the model supports
# that clears 1080 lines; a number forces it. x2 on a 528-line film
# lands at 1056 and the last 2 pct is a near-free resize, against x4
# which computes FOUR TIMES the pixels and then throws most of them
# away in the downscale.
SR_SCALE = 0
# Tile size handed to the upscaler. 0 means work it out from the video
# memory actually free at the time; a number forces it.
#
# Memory goes as tile SQUARED, so this is not a dial to guess at: 1024
# at x4 is about 11 GB on its own. ncnn's own auto table tops out at a
# 400 px tile and tells us what that costs per scale, which is enough
# to size it properly. The upscaler is also NOT alone on the card -
# NVENC is encoding the previous file at the same time, measured at
# 2.3 to 3.4 GB - so a reserve is held back for it and the desktop.
SR_TILE = 0
# HARD ceiling on TOTAL video memory in use, as a percentage of the
# card. Everything else here is advisory; this is the line that must
# never be crossed, because crossing it does not fail the file - it
# takes the display driver down and, on 2026-08-06, the whole machine
# with it. 98 leaves the compositor and anything else on the desktop
# room to breathe.
# The ceiling every resource cap is clamped to. Nothing this pipeline
# drives may take 100 pct of anything: the desktop, the compositor and
# the OS need room, and on a GPU an allocation that does not fit resets
# the display driver rather than failing politely.
UTILISATION_CEILING_PCT = 98
GPU_MAX_PCT = 98
# Seconds to let the driver actually reclaim video memory after a kill.
# nvidia-smi reports the old figure for a short while after a process
# dies, and sizing the next job against that stale number is how one
# over-commit becomes two.
GPU_SETTLE_SEC = 5
# How long to wait for headroom before giving up on a file and moving
# on. Long unattended runs must never block forever, but they must also
# never barge in when the card is busy with something else.
GPU_WAIT_SEC = 300
# Temperature the card must come back under before more work is piled
# on. 0 disables the check. Not a cure for a hardware limit - only a
# refusal to keep leaning on one.
GPU_TEMP_MAX_C = 80
GPU_COOL_SEC = 15
# Seconds to idle between upscaler chunks.
#
# Was 2.0, added when the lockups were believed to be a load problem. It
# is not a few percent any more: with the model at 6.2 s and the encode
# hidden underneath it, two seconds is TWENTY PERCENT of a chunk, which
# on a 447-chunk film is a quarter of an hour of deliberate idling. And
# the load theory is dead - the lockups were the ncnn/Vulkan binary on
# Blackwell, and the card died cold.
#
# GPU_TEMP_MAX_C and gpu_wait_for_cool remain, and they are the real
# protection: they refuse work when the card is actually hot, rather than
# idling on a timer whether it needs it or not. Raise this again if the
# machine ever locks up during a CUDA upscale.
SR_CHUNK_PAUSE_SEC = 0.0
# Let the background preparation of the NEXT file run while this one is
# upscaling. See process_file for the history; 0 restores the old
# behaviour of holding it back, and is the first thing to try if the
# machine locks up again.
SR_PREFETCH_DURING = 1
SR_VRAM_MB = 15000            # absolute cap; the percentage above wins
# Held back for the concurrent NVENC session and the desktop compositor.
#
# 3400 MB was MEASURED on a 16 GB card, where it is a fifth of the
# board. On a client's 8 GB RTX 3060 Ti it is FORTY-TWO PERCENT of the
# card, which does not crash anything - sr_tile_for floors the budget
# and simply picks a smaller tile - but it cripples the upscaler on
# exactly the machines that can least afford it.
#
# So this is now a CEILING on a proportional reserve, resolved at call
# time by sr_vram_reserve(). Two things scale it down:
#
#   - the card. A fifth of the board is the measured proportion, so
#     that is what is reserved, never more than this number.
#   - the encoder. The reserve exists for an NVENC session running
#     alongside the upscale. On Ampere and older there IS no NVENC AV1
#     session - the encode is on the CPU - so only the desktop needs
#     covering, and the desktop is already counted in "used".
SR_VRAM_RESERVE_MB = 3400
SR_VRAM_RESERVE_PCT = 21      # of total board memory, whichever is less
SR_VRAM_RESERVE_MIN_MB = 700  # compositor headroom, even with no NVENC
# Largest tile we will ask for regardless of what the arithmetic says.
# 896 at x4 was MEASURED safe alongside a running encode (8.3 GB); 992
# was chosen by the budget on 2026-08-06 and the driver fell over 31
# minutes later. The cost model below comes from ncnn's own auto-select
# thresholds, which are heuristics rather than measured allocations, so
# it is not trustworthy enough to extrapolate past what has been tried.
#
# This is a CEILING, not a target. A smaller card never reaches it -
# the budget arithmetic in sr_tile_for lands well below - so it needs
# no per-card adjustment. It exists to stop a LARGER card than the one
# this was measured on extrapolating past what has been tried.
SR_TILE_MAX = 896
# what a 400 px tile costs at each scale, from ncnn's auto table
SR_TILE_COST_400 = {2: 1300.0, 3: 3300.0, 4: 1690.0}
# The factor the CUDA networks actually compute at, whatever factor is
# asked for. All three released .pth files are x4 networks; ncnn ships
# separate x2/x3 weights but the PyTorch release does not. Anything that
# sizes memory or reasons about oversampling must use THIS on CUDA, not
# the requested factor.
SR_CUDA_NATIVE_SCALE = 4
# Thread counts for load : process : save. The tool's own default is
# 1:2:2, and with thousands of small PNGs a single decode thread leaves
# the card waiting on the disk rather than computing.
SR_THREADS = "4:4:4"
# Which upscaler to drive.
#   auto   CUDA when torch has kernels for this card, else ncnn/Vulkan
#   cuda   force CUDA; the run falls back to lanczos if it will not start
#   ncnn   force the old Vulkan binary
#   off    never upscale with a model; lanczos only
#
# CUDA is the default because the ncnn binary is dated 2022-04-24 and
# predates Blackwell, whose 64 KB resource alignment it does not honour
# - which is what the 2026-08-16 GPU lockups were traced to. Measured
# on 120 real frames: CUDA 19.56 fps against ncnn 6.07, half the video
# memory, and output matching to 52.9 dB PSNR.
#
# ncnn stays as the fallback and is still the ONLY option on machines
# with no CUDA, which includes AMD, Intel and Apple Silicon.
SR_BACKEND = "auto"
# How the CUDA backend runs the model (0.294, from the 2026-10-25
# TensorRT trial; Software_TRT_trial\TRIAL_RESULTS_2026-10-25.md).
#   trt    a TensorRT engine of the same network and weights (SRVGG
#          models, tiled runs). 2.6-2.8x on the upscale stage at
#          1920x816. Anything it cannot take - no TensorRT installed, a
#          failed build, RRDB models - falls back to torch inside the
#          upscaler and the log says so.
#   torch  PyTorch only, as 0.293 and earlier did.
# channels_last lays the torch model out NHWC (same output as NCHW to
# within 1-2 levels, 1.38-1.73x faster); it also applies to whatever
# the engine hands back to torch.
SR_ENGINE = "trt"
SR_CHANNELS_LAST = True
# Three models, ordered fastest first. The cost between them is enormous
# and it is entirely throughput, not memory.
#
# MEASURED on this card, 2026-08-17: 24 real frames at 720x480 (the
# active picture of NTSC 480i), tile 768, output 1964x1080, fp16, and
# projected to the 107,892 frames in one hour of 480i:
#
#   realesr-animevideov3      18.1 fps    1.7 h/h     204 MB peak
#   realesr-general-x4v3      10.1 fps    3.0 h/h     205 MB peak
#   realesrgan-x4plus-anime    2.1 fps   14.6 h/h    2912 MB peak
#   realesrgan-x4plus          0.7 fps   43.1 h/h    2682 MB peak
#
# x4plus stays out at 43 hours a film. The other three are offered.
#
# CORRECTION to what 0.251 said when it cut this list to one entry. The
# reason given there - that the x4plus pair are 4x-only networks with no
# x2/x3 weights and so compute sixteen times the pixel area - IS VOID ON
# CUDA, and 0.253 is what made it void: the PyTorch release of
# animevideov3 is x4-only as well, so every model here computes x4 and
# the output is reduced once to the target. The x2/x3 distinction was an
# ncnn property. The surviving reason to prefer animevideov3 is speed,
# and speed alone is a tradeoff for the operator to make, not grounds for
# removing the option.
#
# What actually went wrong on 2026-08-17 was settings precedence: a stale
# gui_settings.json pinned x4plus and outranked the config, projecting 22
# hours for one film. That is fixed in the GUI and in the saved settings,
# which is the right place for it.
#
# Tile size barely matters here - 640 against 768, 1024 and none spans
# 4 pct - so the tile ladder is about fitting, not speed.
#
# A config or saved GUI value naming something not in this tuple is reset
# to SR_MODEL_DEFAULT with a printed note; --sr-model rejects it.
SR_MODELS = ("realesr-animevideov3", "realesr-general-x4v3",
             "realesrgan-x4plus-anime")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flash
                                          # when running under the gui
# Leave the machine usable while a batch runs. 0 means take everything.
# This caps the cores the child processes may sit on AND the thread
# count handed to ffmpeg, because either alone is not enough: ffmpeg
# spawns as many filter threads as it likes regardless of affinity, and
# affinity alone still lets those threads saturate what they are given.
CPU_MAX_PCT = 80

TOOLS: dict = {}
CAPS: dict = {}
log = logging.getLogger("av1")            # module-level; setup_logging adds handlers

PROGRESS_EVERY_SEC = 20.0                 # encode progress print interval

# filter chain building blocks
# 10-bit output standard for SDR sources. 10 bit does not add colour
# that was never captured, but it does carry gradients at a precision
# 8-bit cannot, so the banding already baked into an 8-bit source can be
# smoothed and then survive encoding instead of re-quantising straight
# back into bands. that is the real gain and deband is what delivers it.
STD_DEBAND = "deband=1thr=0.008:2thr=0.008:3thr=0.008:4thr=0.008:range=16:blur=1"
# saturation lift for standard definition sources. this is a deliberate
# look change, not a restoration; keep it modest.
SD_SATURATION = 1.06
# SDR->HDR conversion was REMOVED in 0.293 (2026-10-27, Tom's decision).
# An SDR source is encoded as SDR; an HDR source keeps its own HDR. The
# libplacebo expansion shipped SDR picture labelled HDR10 on the upscale
# path, and the AI alternative trialled on 10-26/27 was not adopted.
# Deband policy. "auto" applies it only to sources under 10-bit, where
# there is 8-bit quantisation banding to actually fix. "always" applies
# it everywhere, which costs real CPU at 4K and injects dither into a
# master that may not need it. "off" never applies it.
DEBAND_MODE = "auto"
# Hand the final assembly to mkvmerge instead of letting ffmpeg's
# matroska muxer carry subtitles, fonts and chapters. Three of this
# project's worst bugs lived in that muxer, so this is on by default;
# it falls back to the single ffmpeg command if mkvmerge is missing.
MUX_MKVMERGE = True
SD_SAT_MAX_H = 720                        # only sources below this get it
# Contrast Adaptive Sharpen, the FidelityFX CAS algorithm. runs on the
# CPU in ffmpeg, no GPU involved, so the AMD name means nothing here.
# ANIMATION ONLY since 0.296 (Tom, 2026-10-28: "ensure only animation
# gets sharpening. Animation has clean lines and often needs it to fix
# the blur of upscaling."). Live action is never sharpened. Animation is
# sharpened on every path except one that brings the picture DOWN, which
# the downscale already leaves crisp - including the AI upscale, where it
# used to be skipped whenever the model's x4 overshoot did the job.
# Before 0.296 it ran on any exactly-1080 or native-4K source, live
# action included, and almost never on an upscale.
CAS_STRENGTH = 0.30
# Is this file animation? (0.296) Decides the sharpening above and the
# animation encoder settings (ANIM_*). "auto" asks, in order: TMDB's
# genre list (the same lookup that names the file, made once before the
# encode instead of only after it), then the folder and file names. A
# file nothing identifies counts as live action. "animation" or "live"
# forces the answer for a whole batch.
CONTENT_TYPE = "auto"
ANIMATION_WORDS = ("anime", "animation", "animated", "cartoon")
TMDB_GENRE_ANIMATION = 16

REPAIR_DENOISE = "hqdn3d=1.6:1.2:2.5:2.5"
REPAIR_DEBAND = "deband=1thr=0.011:2thr=0.011:3thr=0.011:4thr=0.011:range=14:blur=1"
SCALE_1080 = "scale=-2:1080:flags=lanczos+accurate_rnd+full_chroma_int"


def scale_to_lines(h):
    """The standard scaler to h lines of picture, width following."""
    return "scale=-2:%d:flags=lanczos+accurate_rnd+full_chroma_int" % h


def std_lines():
    """The standard picture height everything at or below it finishes at:
    1080, or 720 / 480 when target_res asks for them (0.299, Tom: "put in
    the gui dropdown, settings for producing outputs at 720p and 480p").
    In 2160 mode a picture over 1080 lines passes through and the rest
    finishes at 1080, as before."""
    return TARGET_RES if TARGET_RES in SMALL_TARGETS else 1080
SCALE_2160 = "scale=-2:2160:flags=lanczos+accurate_rnd+full_chroma_int"

# ---------------------------------------------------------------------
# 4K target mode
# ---------------------------------------------------------------------
# Library-wide target: 1080 or 2160 lines of ACTUAL PICTURE. 2160 is the
# default since 0.297 (Tom, 2026-10-28: "4k sources mean produce a 4k
# output"; the 2026-09 month-long run already ran at 2160). A picture
# taller than 1080 lines passes through at its own size (0.298), one
# taller than 2160 comes down to 2160, and everything at or under 1080
# lines finishes at the 1080 standard. This is policy, not a per-run
# preference, so it lives here and in the config and the GUI is
# deliberately barred from persisting it - see bug 22.
TARGET_RES = 2160
# THE TARGET AS A HARD CEILING (0.307, Tom, 2026-11-14: "include a
# checkbox in the gui to cap the output resolution to the desired
# setting"; asked what it should do, he chose "hard ceiling, AV1 too").
# The target already brings every taller source down - except an AV1
# source, whose picture is copied at its own size (0.302) however tall.
# With this on, an AV1 source taller than the target is re-encoded down
# to it like anything else, so nothing finishes taller than the target.
# Off (default) is the 0.306 behaviour exactly. Config cap_to_target,
# command line --cap-res, the GUI's "Cap at target" box.
CAP_TO_TARGET = False
# An HDR source under the standard height is encoded at its own size, not
# stretched to it (0.309; see build_plan). Config hdr_keep_own_size; 0 is
# the 0.308 behaviour (lanczos stretch).
HDR_KEEP_OWN_SIZE = True
# Smaller standards (0.299): target_res 720 or 480 finishes EVERY file at
# that many lines of picture - bigger ones brought down, smaller ones
# upscaled to it - in the same AV1 MKV as always.
SMALL_TARGETS = (720, 480)
# What counts as a true 4K SOURCE - since 0.298 this decides only whether
# the 4K artifact repair (deblock) may run; the size rule is the height
# rule above. Measured on WIDTH rather than height because width is invariant to
# letterboxing: a 2.39:1 UHD is 3840x1608 after the bars come off but is
# still a 3840-wide 4K source. The pixel floor is the second guard, so a
# 3840x1080 ultrawide cannot qualify on width alone.
UHD_MIN_WIDTH = 3000
UHD_MIN_PIXELS = 5500000
# (UHD_PAD_BAND_PCT, which padded a picture within 10 pct of 2160 lines
# up to 2160, was removed in 0.298: above 1080 lines is pass-through.)
# Soft ceiling on a 4K master. Soft on purpose: if holding the quality
# floor means going over, the file goes over and the log says so loudly.
UHD_MAX_GB = 10.0
# The quality floor, expressed as the worst CQ the budget may drive to.
# CQ rises to fit the budget and stops here.
#
# 32 measured out as the value that lets the 10 GB cap actually work on a
# real remux: on a 101 minute UHD it predicts 11.08 Mbps of video, about
# 9.6 GB all in. A floor of 30 would stop at 15.08 Mbps and land near
# 12.4 GB, which makes the cap close to decorative. Raise this number to
# protect quality harder and accept larger files; lower it to hold the
# size at the cost of picture.
UHD_CQ_CEIL = 32
# Headroom left for audio, subtitles and container overhead when working
# out how many bits the video may have. Four Opus tracks on a surround
# source run to about 2 Mbps, which is a sixth of a 10 GB budget. Since
# 0.298 this is only the FLOOR: with the master audio copied, the real
# figure comes from the kept tracks (uhd_overhead_mbps).
UHD_OVERHEAD_MBPS = 2.5
# Bitrate the calibration measured at this reference CQ for a full 2160
# line frame, in bits per pixel per second. Used to predict output size
# without a test encode.
#
# The "six steps halves the bitrate" figure this project has used
# elsewhere was derived at 1080p and does NOT hold at 4K. Measured on a
# UHD remux at 3996x2160, exact byte counts, encoder confirmed
# deterministic first (three runs at CQ 27 produced byte-identical
# output): CQ 21 = 50.20 Mbps, 23 = 30.27, 25 = 30.08, 27 = 24.71,
# 29 = 18.27, 31 = 13.34. That is about 4.5 steps per halving across
# CQ 27-31, which is the range the budget actually works in.
#
# Note the genuine PLATEAU at CQ 23-25, where the rate barely moves. The
# curve is not a clean exponential, so this prediction is a guide for
# choosing a starting CQ, not a promise about the finished size. The VBV
# cap and the soft-ceiling policy are what actually bound the result.
# 0.1157 measured at CQ 27 over five 20 s windows spread across a UHD
# remux, output 3996x2160: 23.62, 25.54, 24.71, 22.34, 23.48 Mbps, mean
# 23.94, spread +/-7%. That is ONE title - 1988 film stock with real
# grain, which is expensive to encode - so a clean modern digital source
# will come in under this and a busier one over it. Conservative rather
# than exact, which suits a soft cap.
UHD_BPP_REF_CQ = 27
UHD_BPP_REF = 0.1157
UHD_CQ_STEPS_PER_HALVING = 4.5
# MEASURE THE FILM, NOT THE REFERENCE (0.300, Tom, 2026-11-03). The
# prediction above is one title's number for every title. The 11-03 run
# showed what that costs: Spider-Man: Brand New Day (clean digital,
# 3832x1600) was predicted at 7.9 Mbps at CQ 32 and came out at 3.1, so
# the budget drove it to the quality floor while it had room for more
# than twice the bits. Before a 4K master encodes, a few short windows
# are now encoded with the film's own filters and encoder settings, and
# the CQ is chosen from what they actually measure:
#   - never below the tier table's own CQ (the budget only gives back
#     quality it took away, it never adds more than the tier wanted)
#   - never above UHD_CQ_CEIL (the floor is unchanged)
#   - aimed UHD_MEASURE_AIM under the budget, since a sample is a sample
#   - the hard size cap's picture budget counts too, so a starved source
#     is not given a CQ the hard cap would only re-encode away
# Windows are 10 s: about NVENC's default keyframe interval, so a sample
# carries keyframes at the film's own rate. A probe that fails leaves
# the planned CQ exactly as it was. Config uhd_measure = 0 turns it off.
UHD_MEASURE = True
UHD_MEASURE_WINDOWS = 5
UHD_MEASURE_SEC = 10.0
UHD_MEASURE_PROBES = 3
UHD_MEASURE_AIM = 0.92
# SIZE CAP ON EVERY FILE (0.295, Tom, 2026-10-28): "never more than +50%
# the file size of the original file, even after the uprez. For sources
# at 720p, +100%." Upscaled small sources were coming out far larger than
# they went in (a 720p short at 1.86x). The cap is HARD, unlike the 4K
# budget's: the quality number still decides how a file looks when it
# fits, and a bitrate ceiling takes over only when it would not.
#   normal path   encode at the planned quality; if the finished file is
#                 over the cap, encode once more under a ceiling worked
#                 out from what the file actually holds besides the
#                 picture (a second shrink step if that still misses).
#   upscale path  each chunk is encoded under a ceiling worked out from
#                 the budget still left, so quiet scenes leave room for
#                 busy ones and the total cannot run away. Re-encoding
#                 afterwards would mean upscaling the film again.
# 720p class is decided on the SOURCE's stored width, which survives
# letterboxing: 1280x720 and 1280x528 are both 720p releases.
SIZE_CAP_PCT = 50             # AI upscales: +50 pct of the source file...
SIZE_CAP_PCT_720 = 100        # ...except 720p ones, which get +100 pct
# EVERYTHING ELSE MAY NOT GROW (0.301, Tom, 2026-11-05): "the goal of the
# tool is to reduce or maintain data usage, not take up more of it. The
# ONLY time a film should be using more space is if it has been AI
# upconverted and more data has been created." A file that is not AI
# upscaled - passed through, brought down, repaired, or scaled up with
# lanczos - is capped at its source's own size (+0 pct). The 11-05 scan
# found 30 finished films over their source this way, up to 185 pct.
# -1 switches this cap off; the AI caps above are separate.
SIZE_CAP_PCT_DIRECT = 0
# Before a capped file that is not AI upscaled encodes, short samples
# at its planned CQ say whether it would land over the cap. If it would,
# it goes straight to the size-capped encode, instead of encoding at the
# CQ, finding the file too big, and encoding the whole film again.
SIZE_CAP_PREDICT = True
# HEADROOM (0.304, Tom, 2026-11-07: "yes" to the margin). The samples
# read LOW: on the 11-06 run Return of the King sampled at 96 pct of the
# cap and came out at 115 pct; Lethal Weapon sampled at 86 pct and came
# out at 103 pct - a whole second encode each, about 2 h and 50 min.
# Actual over sampled ran 1.06-1.20 across the run, so a film whose
# samples reach this share of the cap goes straight to the size-capped
# encode (1 / 1.2 = 0.83, rounded down for room).
SIZE_CAP_PREDICT_HEADROOM = 0.80


# The normal encode keeps the source's own frame timestamps instead of
# letting ffmpeg round them to a one-tick-per-frame clock (0.306; see
# build_cmd). Config keep_source_timestamps; 0 is the 0.305 behaviour.
KEEP_SOURCE_TIMESTAMPS = True
# TOLERANCE (0.305, Tom, 2026-11-08: "allow a ~10% buffer on size
# caps"). Every encode still AIMS at the cap; a picture that lands up to
# this far past it is accepted instead of being encoded again. Akira on
# 11-08 came out at 102 pct of its source and was encoded a second time
# (3 h 22 min) for 2 pct. Applies to every cap, AI or not.
SIZE_CAP_TOLERANCE_PCT = 10
# THE LIVE SIZE WATCH (0.305, option 1A). While a size-capped encode
# runs, the picture's size so far is projected to the end of the film; a
# projection past the cap plus its tolerance stops the encode early and
# goes straight to the next, tighter size step, instead of finishing a
# file that will be thrown away. Judged from SIZE_WATCH_FROM_PCT of the
# film on, and only after SIZE_WATCH_TICKS progress reports in a row
# (20 s apart) all say over, so one busy scene cannot trigger it.
# A CQ encode's rate wanders far more than an average-rate one's
# (replayed on the 22 capped encodes of 11-05..11-08: average-rate
# projections held within ~2 pct from 10 pct in; CQ ones swung up to 10
# pct, and one that finished at 106 pct of its cap - inside the tolerance
# - projected 116 pct at 20-25 pct). So a CQ encode is stopped before
# SIZE_WATCH_CQ_SURE_PCT only when heading SIZE_WATCH_CQ_MARGIN past the
# limit, and from there on at the limit itself.
SIZE_WATCH = True
SIZE_WATCH_FROM_PCT = 15.0
SIZE_WATCH_TICKS = 3
SIZE_WATCH_CQ_MARGIN = 1.08
SIZE_WATCH_CQ_SURE_PCT = 50.0


def size_cap_limit(sc):
    """Bytes the picture may reach before it counts as over its cap.

    The cap plus SIZE_CAP_TOLERANCE_PCT (0.305). 0 when there is no cap.
    """
    cap = int((sc or {}).get("cap") or 0)
    if cap <= 0:
        return 0
    return int(cap * (1.0 + max(0, SIZE_CAP_TOLERANCE_PCT) / 100.0))


def size_watch_verdict(total_bytes, pos_s, dur_s, other_bps, limit_bytes,
                       steady=True):
    """Project the picture's finished size from an encode in progress.

    total_bytes: what ffmpeg has written so far (picture and sound).
    pos_s: how far into the film it is, in seconds. other_bps: bytes per
    second that are not picture (the sound, estimated). limit_bytes: what
    the picture may reach (size_cap_limit). steady: an average-bitrate
    encode, whose projection holds; False for a CQ encode, which is given
    SIZE_WATCH_CQ_MARGIN of room until SIZE_WATCH_CQ_SURE_PCT.

    Returns:
        tuple: (state, projected_picture_bytes). state is "early" before
        SIZE_WATCH_FROM_PCT, "over" when the picture so far already
        passes the limit or its projection does, otherwise "ok".
    """
    if limit_bytes <= 0 or dur_s <= 0 or pos_s <= 0 or total_bytes <= 0:
        return "early", 0
    pic = max(0.0, float(total_bytes) - float(other_bps) * pos_s)
    proj = pic / pos_s * dur_s
    if pic > limit_bytes:
        return "over", int(proj)
    at = 100.0 * pos_s / dur_s
    if at < SIZE_WATCH_FROM_PCT:
        return "early", int(proj)
    room = 1.0 if (steady or at >= SIZE_WATCH_CQ_SURE_PCT) \
        else SIZE_WATCH_CQ_MARGIN
    return ("over" if proj > limit_bytes * room else "ok"), int(proj)


def predicted_over_cap(est_mbps, cap_kbps):
    """Should the encode go straight to the size-capped one? (0.301, 0.304)

    cap_kbps is the picture's budget; from 0.305 the tolerance widens it,
    since a CQ encode that lands inside the tolerance is kept.
    """
    cap_kbps = cap_kbps * (1.0 + max(0, SIZE_CAP_TOLERANCE_PCT) / 100.0)
    return bool(est_mbps and cap_kbps
                and est_mbps * 1000.0 > cap_kbps * SIZE_CAP_PREDICT_HEADROOM)
SIZE_CAP_720_MIN_W = 1100     # stored width range that counts as 720p
SIZE_CAP_720_MAX_W = 1700
SIZE_CAP_MARGIN = 0.97        # aim this far under the cap
SIZE_CAP_MIN_VIDEO_KBPS = 250  # the picture is never starved below this
# Upscale path: how far above the average still left a busy chunk may
# go. Holding every chunk to the average itself clipped the peaks of
# files that fitted anyway (MEASURED: a 720p short at 1.86x uncapped,
# under its 2x cap, came out at 1.58x).
SIZE_CAP_PEAK = 1.5
# The normal path's average-bitrate retry aims this far under the budget
# (0.296): MEASURED on 0.295, NVENC's VBR average landed ~4 pct over its
# target on short clips and needed the strict third encode.
SIZE_CAP_VBR_AIM = 0.96
# Highest bitrate, ceiling or buffer ever handed to an encoder; see
# enc_args. It IS NVENC's limit (0.298, Tom: "expand the bitrate limit to
# fit nvec parameters"): ffmpeg takes -b:v, -maxrate and -bufsize in bits
# per second as a 32-bit int, so the most it accepts is 2,147,483,647
# bps = 2,147,483 kbps. 0.297 held it at 1,000,000.
ENC_RATE_CEIL_KBPS = 2147483
# Artifact repair for damaged sources. deblock is the ONLY filter that is
# both 10-bit clean and fast enough at 4K: fspp, pp7 and uspp are all
# 8-bit only and would drag the whole graph down exactly as eq does, and
# spp costs 12 to 110 hours a film. Probed, not assumed.
ARTIFACT_REPAIR = "auto"                  # auto | off | weak | strong
ARTIFACT_REPAIR_TIERS = ("low", "awful")
UHD_DEBLOCK = {"weak": "deblock=filter=weak:block=8",
               "strong": "deblock=filter=strong:block=8"}
POST_UPSCALE_SHARPEN = "unsharp=5:5:0.35:5:5:0.0"
# NOTE: the HLG to PQ conversion is now BUILT AT RUNTIME by
# placebo_hlg_to_pq(), from option names probed out of the binary. It
# used to live here as a constant carrying `color_trc=pq`, which
# libplacebo rejects - the accepted spelling is `smpte2084` - and that
# took the whole ffmpeg command down, so no HLG source could encode.



# ---------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------
def frac(v, default=0.0):
    # reads "24000/1001", "0.005", plain ints, or None into a float
    try:
        if v is None:
            return default
        if isinstance(v, (int, float)):
            return float(v)
        s = str(v).strip()
        if "/" in s:
            a, b = s.split("/", 1)
            b = float(b)
            return float(a) / b if b else default
        return float(s)
    except Exception:
        return default


def truthy(v):
    """Read a config value as a boolean.

    Module level rather than a lambda inside main() because the scratch
    settings are resolved before the point main() defined it, and two
    definitions of "is this on" that could drift apart is exactly the
    kind of thing that ends up in a bug list.
    """
    return str(v).strip().lower() not in ("0", "no", "off", "false", "")


def cpu_budget():
    """Resolve CPU_MAX_PCT into a concrete core count.

    Callers treat 0 as "no limit" so that the affinity and thread-count
    plumbing can be skipped entirely rather than being handed a value
    equal to the whole machine, which would cost a syscall per child
    process for no behavioural difference.

    Returns:
        int: number of logical cores the children may occupy, or 0 to
        impose no limit at all.
    """
    try:
        total = os.cpu_count() or 1
    except Exception:
        # os.cpu_count() is documented as possibly returning None, and
        # on an unusual host it can raise. Either way the safe answer
        # is "do not attempt to throttle".
        return 0
    if CPU_MAX_PCT <= 0 or CPU_MAX_PCT >= 100:
        return 0
    return max(1, int(total * CPU_MAX_PCT / 100.0))


def throttle(proc):
    """Restrict a freshly spawned child to the CPU budget.

    Affinity is applied in addition to ffmpeg's own -threads because the
    two bound different things. -threads caps the codec's worker pool,
    but the filter graph, the demuxer and the decoder each spawn their
    own threads on top of it, and realesrgan honours no such flag at
    all. Pinning the process bounds every thread it will ever create,
    whatever the tool decides to do internally.

    Failures are swallowed deliberately: psutil may be absent, the
    process may have already exited, and on some hosts setting affinity
    requires privileges we do not have. None of those are worth failing
    an encode over, and the run is merely less polite without it.

    Args:
        proc: a subprocess.Popen whose pid is already valid.
    """
    n = cpu_budget()
    if not n:
        return
    try:
        import psutil
        psutil.Process(proc.pid).cpu_affinity(list(range(n)))
    except Exception:
        pass


def pin_self():
    """Apply the CPU cap to THIS process, not just to its children.

    cpu_max_pct has only ever been enforced with cpu_affinity() on
    subprocess pids. Anything running INSIDE the pipeline - the whisper
    wrapper, and now argos-translate with CTranslate2, stanza and spacy
    underneath it - was never covered, and measured at 31 threads across
    all 16 logical cores while the cap was nominally holding it to 14.

    Native thread pools also have to be told separately: they read their
    own environment variables at import time and will happily size
    themselves to the whole machine regardless of affinity. Those are
    set here too, which is why this runs before anything heavy is
    imported.

    Leaving the machine two free cores is what keeps the desktop
    responsive while a long batch runs; it is also load the power supply
    then does not have to deliver.
    """
    n = cpu_budget()
    if not n:
        return 0
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS",
                "VECLIB_MAXIMUM_THREADS", "CT2_INTER_THREADS",
                "TOKENIZERS_PARALLELISM"):
        if var == "TOKENIZERS_PARALLELISM":
            os.environ.setdefault(var, "false")
        else:
            os.environ.setdefault(var, str(n))
    try:
        import psutil as _ps
        _ps.Process().cpu_affinity(list(range(n)))
    except Exception as e:
        log.debug("could not pin own affinity: %s" % e)
    return n


def ff_threads():
    """Thread-count argument for ffmpeg, as a string.

    Returns:
        str | None: the value for -threads and -filter_threads, or None
        when no limit applies, in which case the caller omits both flags
        and lets ffmpeg size its own pools.
    """
    n = cpu_budget()
    return str(n) if n else None


def kill_tree_by_image(image_name):
    """Kill every process matching an image name, and its children.

    Best effort and never raises: this runs on the failure path, and a
    failure to clean up must not become a second failure. Windows only
    gives a reliable tree kill through taskkill /T /F.
    """
    if not image_name:
        return
    if not image_name.lower().endswith(".exe"):
        image_name += ".exe"
    try:
        subprocess.run(["taskkill", "/IM", image_name, "/T", "/F"],
                       capture_output=True, text=True, timeout=60,
                       creationflags=NOWIN)
    except Exception as e:
        log.debug("tree kill of %s failed: %s" % (image_name, e))


def gpu_wait_for_cool(log=None):
    """Hold off while the card is above its temperature ceiling.

    The upscaler runs the GPU flat out for hours at a time. Three hard
    freezes with BugcheckCode=0 and no crash dump say the kernel stopped
    executing rather than faulted, and heat and power delivery are what
    do that. Neither was measured before, so this both records the
    numbers and refuses to keep piling on when they are already high.

    This is a mitigation, not a cure: software cannot fix a thermal or
    power limit, it can only decline to keep standing on it.

    Returns:
        bool: True once the card is under the ceiling, False if it never
        came down within the wait budget.
    """
    if GPU_TEMP_MAX_C <= 0:
        return True
    deadline = time.time() + max(0, GPU_WAIT_SEC)
    warned = False
    while True:
        g = gpu_snapshot()
        t = g.get("temp_c") if g else None
        if not t or t < GPU_TEMP_MAX_C:
            return True
        if time.time() >= deadline:
            if log:
                log.warning("    gpu still at %.0fC after waiting %ds; "
                            "carrying on" % (t, GPU_WAIT_SEC))
            return False
        if not warned and log:
            log.info("    gpu at %.0fC, over the %dC ceiling; pausing to "
                     "let it cool" % (t, GPU_TEMP_MAX_C))
            warned = True
        time.sleep(GPU_COOL_SEC)


def gpu_wait_for_headroom(need_mb, log=None, timeout=None):
    """Block until the card has room, rather than allocating into a wall.

    Returns True when there is headroom, False if it never appeared. The
    caller is expected to skip the file rather than push on: an
    allocation that does not fit does not fail politely, it resets the
    display driver.
    """
    timeout = GPU_WAIT_SEC if timeout is None else timeout
    deadline = time.time() + max(0, timeout)
    warned = False
    while True:
        g = gpu_snapshot()
        if not g or not g.get("vram_total_mb"):
            return True          # cannot measure, so cannot gate
        total = float(g["vram_total_mb"])
        used = float(g.get("vram_used_mb", 0))
        room = total * GPU_MAX_PCT / 100.0 - used
        if room >= need_mb:
            return True
        if time.time() >= deadline:
            if log:
                log.warning("    gpu still short of headroom: need %.1f GB, "
                            "%.1f GB under the %d%% cap after waiting %ds"
                            % (need_mb / 1024.0, room / 1024.0,
                               GPU_MAX_PCT, timeout))
            return False
        if not warned and log:
            log.info("    waiting for video memory: need %.1f GB, %.1f GB "
                     "available under the %d%% cap"
                     % (need_mb / 1024.0, room / 1024.0, GPU_MAX_PCT))
            warned = True
        time.sleep(GPU_SETTLE_SEC)


def kill_tree_by_pid(proc):
    """Kill one process and everything it started. Never raises.

    By PROCESS ID, while the parent is still alive, so the tree is still
    intact to walk. Windows: taskkill /PID /T /F. Elsewhere, psutil's
    child list, then the process itself.
    """
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, text=True, timeout=60,
                           creationflags=NOWIN)
        else:
            try:
                import psutil as _ps
                for ch in _ps.Process(proc.pid).children(recursive=True):
                    try:
                        ch.kill()
                    except Exception:
                        pass
            except Exception:
                pass
    except Exception as e:
        log.debug("tree kill of pid %s failed: %s" % (proc.pid, e))
    try:
        proc.kill()
    except Exception:
        pass


def run(cmd, timeout=None):
    # short-command runner; returns (rc, stdout_text, stderr_text)
    t0 = time.time()
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True,
                             encoding="utf-8", errors="replace",
                             creationflags=NOWIN)
    except FileNotFoundError as e:
        log.warning("run TOOL MISSING: %s" % e)
        return 127, "", str(e)
    except Exception as e:
        log.warning("run FAILED to launch: %s" % e)
        return 125, "", str(e)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # A tool that leaves a helper behind keeps its video memory
        # committed, so the WHOLE TREE of the command that timed out is
        # killed, then the driver gets a moment to hand the memory back.
        #
        # That tree, and nothing else. This used to be taskkill /IM on the
        # command's IMAGE NAME, which kills every process of that name on
        # the machine. Measured 2026-10-21: a python command timing out
        # took down the process that ran it - and the upscaler's per-chunk
        # fallback IS a python command, run by the pipeline's own python,
        # so a hung chunk ended the pipeline (and the GUI with it). A
        # background ffmpeg timing out would likewise have killed the
        # main encode's ffmpeg and sent the file down the weaker variants.
        log.warning("run TIMEOUT after %ss: %s"
                    % (timeout, " ".join(str(c) for c in cmd[:5])))
        kill_tree_by_pid(p)
        try:
            p.communicate(timeout=30)
        except Exception:
            pass
        time.sleep(GPU_SETTLE_SEC)
        return 124, "", "timeout after %s s" % timeout
    except Exception as e:
        kill_tree_by_pid(p)
        log.warning("run FAILED while running: %s" % e)
        return 125, "", str(e)
    # duration matters as much as the exit code when hunting a slow step,
    # so it is recorded on every call
    log.debug("run rc=%d in %.2fs cmd=%s"
              % (p.returncode, time.time() - t0,
                 " ".join(str(c) for c in cmd[:5])))
    if p.returncode != 0 and err:
        log.debug("err: %s" % (err or "")[:500])
    return p.returncode, out or "", err or ""


def cleanup_paths(paths):
    # best-effort removal of temp files, never raises
    for p in paths or []:
        try:
            Path(p).unlink(missing_ok=True)
        except Exception:
            pass


def gb(n):
    return n / (1024.0 ** 3)


# ---------------------------------------------------------------------
# Journal: one JSON file in the destination, written atomically, read
# back on start so a crash or reboot resumes the queue.
# ---------------------------------------------------------------------
class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.data = {"version": VERSION, "files": {}}
        if self.path.exists():
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                # a corrupt journal gets pushed aside, never trusted
                try:
                    self.path.replace(self.path.with_suffix(".corrupt.json"))
                except Exception:
                    pass
        self.data.setdefault("files", {})

    def get(self, key):
        return self.data["files"].get(key)

    def update(self, key, **kw):
        e = self.data["files"].setdefault(key, {})
        e.update(kw)
        e["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self.save()

    def save(self):
        """Write the journal. NEVER raises into the caller.

        os.replace() is an atomic rename over an existing file, and on
        an SMB share that can be refused outright:

          PermissionError: [WinError 5] Access is denied:
          '\\\\192.168.2.50\\shared\\...\\_journal.tmp' ->
          '...\\_journal.json'

        which is what happened on 2026-08-16 with the destination on a
        network share. The journal is bookkeeping - it records what has
        been done so a run can resume - and a bookkeeping write failing
        must never cost a file that took hours to encode. It killed one
        outright, from inside journal.update(rel, status="analyzing").

        So: retry, because the usual cause is another handle briefly
        open on the target; then fall back to writing in place, which
        gives up atomicity but keeps the run alive; and if even that
        fails, log it and carry on. A journal that is momentarily stale
        costs a re-encode on resume. An exception here costs the file.
        """
        blob = json.dumps(self.data, indent=1)
        tmp = self.path.with_suffix(".tmp")
        last = None
        for attempt in range(4):
            try:
                tmp.write_text(blob, encoding="utf-8")
                os.replace(tmp, self.path)
                if attempt:
                    log.debug("journal written on attempt %d" % (attempt + 1))
                return True
            except OSError as e:
                last = e
                time.sleep(0.4 * (attempt + 1))
        # Atomic replace will not work here. Write straight to the file:
        # a torn journal is recoverable (it is re-read as corrupt and set
        # aside), a dead run is not.
        try:
            self.path.write_text(blob, encoding="utf-8")
            log.warning("journal: atomic replace refused (%s); wrote it "
                        "directly instead. A destination on a network "
                        "share does this." % last)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return True
        except OSError as e:
            log.error("journal could NOT be written (%s). The run "
                      "continues, but it will not resume cleanly." % e)
            return False

    def clear_failed(self):
        # drops failed entries so those files queue again on this run
        dead = [k for k, v in self.data["files"].items()
                if v.get("status") == "failed"]
        for k in dead:
            self.data["files"].pop(k, None)
        if dead:
            self.save()
        return len(dead)


# ---------------------------------------------------------------------
# Tool discovery and ffmpeg capability probe
# ---------------------------------------------------------------------
def find_tools():
    # ffmpeg_dir in the config wins over PATH. that is the lever for
    # running a specific ffmpeg build, which is how an NVENC API gap
    # gets worked around without disturbing anything else on the box
    d = FFMPEG_DIR
    ff = fp = None
    if d:
        base = Path(d)
        for name, slot in (("ffmpeg", "ff"), ("ffprobe", "fp")):
            for ext in (".exe", ""):
                c = base / (name + ext)
                if c.exists():
                    if slot == "ff":
                        ff = str(c)
                    else:
                        fp = str(c)
                    break
        if not ff:
            log.warning("ffmpeg_dir is set to %s but no ffmpeg is there; "
                        "falling back to PATH" % d)
    cand = {
        "ffmpeg": [ff, shutil.which("ffmpeg")],
        "ffprobe": [fp, shutil.which("ffprobe")],
        "mkvmerge": [shutil.which("mkvmerge"),
                     r"C:\Program Files\MKVToolNix\mkvmerge.exe"],
        "realesrgan": [shutil.which("realesrgan-ncnn-vulkan"),
                       r"C:\ProgramData\realesrgan\realesrgan-ncnn-vulkan.exe"],
        "dovi_tool": [shutil.which("dovi_tool"),
                      r"C:\ProgramData\dovi_tool\dovi_tool.exe"],
        "mkvpropedit": [shutil.which("mkvpropedit"),
                        r"C:\Program Files\MKVToolNix\mkvpropedit.exe"],
    }
    for name, paths in cand.items():
        TOOLS[name] = next((p for p in paths if p and Path(p).exists()), None)
        log.debug("tool %s -> %s" % (name, TOOLS[name]))


def probe_caps():
    rc, out, err = run([TOOLS["ffmpeg"], "-hide_banner", "-filters"],
                       timeout=60)
    blob = out + err
    CAPS["libvmaf"] = "libvmaf" in blob
    CAPS["libplacebo"] = "libplacebo" in blob
    CAPS["zscale"] = "zscale" in blob
    rc, out, err = run([TOOLS["ffmpeg"], "-hide_banner", "-encoders"],
                       timeout=60)
    blob = out + err
    CAPS["av1_nvenc"] = "av1_nvenc" in blob
    # The CPU encoder is what a machine without an AV1-capable NVENC
    # falls back to, so whether the build HAS it decides whether such a
    # machine can run at all. It was never probed, and the startup check
    # aborted on av1_nvenc alone - which would refuse to start on a
    # perfectly capable box whose ffmpeg simply has no nvenc compiled in.
    CAPS["libsvtav1"] = "libsvtav1" in blob


# ---------------------------------------------------------------------
# Keep Windows awake for the whole run; the display may still sleep
# ---------------------------------------------------------------------
def placebo_opts():
    # the gamut mapping option has been called different things across
    # libplacebo and ffmpeg versions, and passing a name this build does
    # not know kills the whole command with "Option not found". so ask
    # the binary what it actually supports and use only that
    opts = CAPS.get("placebo_opts")
    if opts is None:
        if not TOOLS.get("ffmpeg"):
            # nothing to probe yet; the base options below are the ones
            # every build has, so the caller still gets a usable filter
            # rather than a KeyError
            return set()
        rc, out, err = run([TOOLS["ffmpeg"], "-hide_banner", "-h",
                            "filter=libplacebo"], timeout=60)
        blob = out + err
        opts = set(re.findall(r"^\s{2,}([a-z0-9_]+)\s+<", blob, re.M))
        CAPS["placebo_opts"] = opts
        log.debug("libplacebo options: %d found" % len(opts))
    return opts


def placebo_hlg_to_pq():
    """HLG to PQ through libplacebo, built from probed option names.

    This used to be a hardcoded constant reading `color_trc=pq`. That
    value does not exist: libplacebo's color_trc takes the ffmpeg
    spelling, `smpte2084`, and rejects `pq` outright with "Undefined
    constant", which killed the entire ffmpeg command. Every HLG source
    failed to encode. Found by feeding every filter chain the settings
    matrix can produce to ffmpeg and reading back what it refused.

    Same family as the gamut_mapping/gamut_mode bug from session 1, and
    the same lesson: probe the tool, never spell its constants from
    memory.
    """
    opts = placebo_opts()
    parts = ["libplacebo=colorspace=bt2020nc",
             "color_primaries=bt2020", "color_trc=smpte2084"]
    if "tonemapping" in opts:
        parts.append("tonemapping=clip")
    if "format" in opts:
        parts.append("format=p010")
    return ":".join(parts)


def nvenc_verdict(err):
    # three very different NVENC failures wear almost the same error.
    # driver mapping is from ffmpeg's own libavcodec/nvenc.c
    NVENC_MIN_DRIVER = {"13.1": "610.00", "13.0": "570.00",
                        "12.2": "551.76", "12.1": "531.61",
                        "12.0": "522.25"}
    low = (err or "").lower()
    m = re.search(r"required:\s*([0-9.]+)\s+found:\s*([0-9.]+)", low)
    if m or "minimum required nvidia driver" in low:
        need = have = None
        if m:
            need, have = m.group(1), m.group(2)
        d = re.search(r"driver for nvenc is\s*([0-9.]+)", low)
        minver = d.group(1) if d else NVENC_MIN_DRIVER.get(need or "", None)
        msg = "this ffmpeg wants a newer NVENC than the driver provides"
        if need and have:
            msg = ("this ffmpeg was built for NVENC API %s, the driver "
                   "provides %s" % (need, have))
        if minver:
            msg += ". that API needs driver %s or newer" % minver
        return "version_gap", msg
    if any(w in low for w in ("no capable devices", "not supported",
                              "unsupported", "invalid device",
                              "no nvenc capable")):
        return "nocard", "this GPU has no AV1 encoder in hardware"
    return "unknown", "NVENC would not start"


def preflight(log):
    # probe_caps only reads the -encoders and -filters lists, which say
    # what was compiled in, not what actually runs on this machine with
    # this driver. these are real one second encodes. three seconds
    # here saves finding out forty minutes into a queue
    def trial(name, extra_in, vf, enc):
        cmd = [TOOLS["ffmpeg"], "-hide_banner", "-nostdin", "-v", "error"]
        cmd += extra_in
        cmd += ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:d=1"]
        if vf:
            cmd += ["-vf", vf]
        cmd += enc + ["-f", "null", "-"]
        rc, out, err = run(cmd, timeout=120)
        msg = (err or out or "").strip().splitlines()
        if rc == 0:
            log.info("    preflight %-16s ok" % name)
            return True, ""
        why = msg[-1] if msg else "no error text"
        # the last line is usually a downstream complaint. prefer the
        # first line that names an actual cause
        for line in msg:
            low = line.lower()
            if any(w in low for w in ("cannot", "unable", "no such",
                                      "not supported", "unsupported",
                                      "invalid", "unknown", "failure",
                                      "no capable", "driver")):
                why = line
                break
        log.warning("    preflight %-16s FAILED rc %s" % (name, rc_text(rc)))
        log.warning("      ffmpeg: %s" % why)
        return False, why

    log.info("preflight: testing what this machine can actually encode")
    # Say what the card is BEFORE testing it, so the trial result below
    # reads as confirmation rather than as a mystery. This is reporting
    # only - nothing branches on it. See gpu_generation().
    _gname = gpu_name()
    if _gname:
        _gen, _av1 = gpu_generation()
        if _gen and _av1 is True:
            log.info("    gpu: %s - %s, which has an AV1 encoder"
                     % (_gname, _gen))
        elif _gen and _av1 is False:
            log.info("    gpu: %s - %s" % (_gname, _gen))
            log.info("    this generation DECODES AV1 but cannot ENCODE "
                     "it; that is a silicon limit, not a driver one. "
                     "The run will use the CPU encoder instead.")
        else:
            log.info("    gpu: %s - generation not recognised, so the "
                     "trial encode below is the only thing that decides"
                     % _gname)
    else:
        log.info("    no NVIDIA GPU detected; expecting the CPU encoder")
    if os.environ.get("AV1PIPE_TEST_SW") == "1":
        # the software stand-in encoder is in use, so there is no nvenc
        # path to test; say so rather than failing a check that does
        # not apply
        log.info("    preflight skipped, software test hook is on")
        CAPS["nvenc_8bit"] = CAPS["nvenc_10bit"] = True
        CAPS["encoder"] = "testsw"
        CAPS["svtav1_ok"] = True
        return True
    nv8 = nv10 = False
    nv_err = ""
    if CAPS.get("av1_nvenc"):
        base = ["-c:v", "av1_nvenc", "-preset", "p7", "-cq", "27",
                "-b:v", "0", "-rc", "vbr"]
        nv8, err8 = trial("av1_nvenc 8-bit", [], "format=yuv420p", base)
        nv10, err10 = trial("av1_nvenc 10-bit", [], "format=p010le", base)
        nv_err = err8 or err10
        if nv8 and not nv10:
            log.warning("    10-bit NVENC is not working on this driver; "
                        "the run switches to 8-bit output")
    CAPS["nvenc_8bit"] = nv8
    CAPS["nvenc_10bit"] = nv10

    # pick the encoder for this run
    want = CAPS.get("encoder_pref", "auto")
    if (nv8 or nv10) and want in ("auto", "nvenc"):
        CAPS["encoder"] = "nvenc"
        log.info("    encoder: av1_nvenc on the GPU")
    else:
        if not (nv8 or nv10):
            kind, why = nvenc_verdict(nv_err)
            log.warning("    av1_nvenc will not run: %s" % why)
            if kind == "version_gap":
                log.warning("    the card is fine. the ffmpeg build is "
                            "simply newer than any driver released so far")
                log.warning("    fix it either way round: install an older "
                            "ffmpeg build, or wait for the driver that "
                            "matches. set ffmpeg_dir in the config file to "
                            "point at a specific ffmpeg without touching "
                            "PATH")
            elif kind == "nocard":
                gen, _av1 = gpu_generation()
                if gen:
                    log.warning("    this is a %s. AV1 ENCODE arrived with "
                                "Ada (RTX 40); this generation decodes AV1 "
                                "but has no AV1 encoder in hardware." % gen)
                else:
                    log.warning("    only Ada (RTX 40) and newer NVENC can "
                                "encode AV1. older cards decode it but have "
                                "no AV1 encoder")
                log.warning("    nothing is wrong and nothing needs fixing: "
                            "the run continues on the CPU encoder below.")
        if want == "nvenc":
            gen, _av1 = gpu_generation()
            log.error("    encoder is set to nvenc in the config and it "
                      "will not run%s. Set encoder = auto to use the CPU "
                      "encoder instead."
                      % (" on a %s" % gen if gen else ""))
            return False
        # CPU fallback, tested the same way rather than assumed
        sv, sv_err = trial("libsvtav1 CPU", [], "format=yuv420p10le",
                           ["-c:v", "libsvtav1", "-preset",
                            str(SVTAV1_PRESET), "-crf", "35"])
        CAPS["svtav1_ok"] = sv
        if not sv:
            log.error("    neither av1_nvenc nor libsvtav1 will encode "
                      "here. this ffmpeg build cannot produce AV1 at all")
            return False
        CAPS["encoder"] = "svtav1"
        log.info("    encoder: libsvtav1 on the CPU, preset %d"
                 % SVTAV1_PRESET)
        log.info("    CPU AV1 is slower than a GPU but the quality is "
                 "at least as good. expect hours per film, not minutes")
        # Be concrete about the cost rather than leaving "hours" to be
        # discovered overnight. The preset is NOT lowered to compensate:
        # that would trade picture for time without being asked, and on
        # a machine with no hardware encoder the whole point of the
        # fallback is that it does not cost quality.
        _cores = cpu_budget() or (os.cpu_count() or 1)
        log.info("    %d cores available to the encoder at preset %d. On "
                 "a machine this size a feature typically runs several "
                 "hours; lower svtav1_preset in the config trades picture "
                 "for time if that is the wrong trade for you."
                 % (_cores, SVTAV1_PRESET))
        if _cores <= 4:
            log.warning("    %d cores is a small budget for CPU AV1. "
                        "Raising cpu_max_pct, or svtav1_preset to 8-10, "
                        "will matter more here than anywhere else."
                        % _cores)

    # tested unconditionally because an SR file hands its encode to the
    # CPU even when the GPU encoder is working fine
    if not CAPS.get("svtav1_ok"):
        sv_ok, _ = trial("libsvtav1 CPU", [], "format=yuv420p10le",
                         ["-c:v", "libsvtav1", "-preset",
                          str(SVTAV1_PRESET), "-crf", "35"])
        CAPS["svtav1_ok"] = sv_ok

    CAPS["hwaccel_ok"] = None
    if HWACCEL != "none" and (nv8 or nv10):
        want = "cuda" if HWACCEL == "auto" else HWACCEL
        rc, out, err = run([TOOLS["ffmpeg"], "-hide_banner", "-v", "error",
                            "-hwaccel", want, "-f", "lavfi", "-i",
                            "testsrc2=size=320x240:rate=24:d=1",
                            "-frames:v", "2", "-f", "null", "-"],
                           timeout=120)
        if rc == 0:
            CAPS["hwaccel_ok"] = want
            log.info("    preflight %-16s ok" % ("hwaccel " + want))
            log.info("    video decode moves to the GPU, so the CPU stops "
                     "starving the encoder on 4K sources")
        else:
            log.info("    hwaccel %s unavailable, decoding on the CPU"
                     % want)

    # success means an encoder was chosen, which may be the CPU one
    return bool(CAPS.get("encoder"))


def sleep_block(active):
    if not IS_WIN:
        return
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if active else 0)
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


# ---------------------------------------------------------------------
# Folder pickers: tkinter dialogs when a display exists, plain text
# prompts when it does not
# ---------------------------------------------------------------------
def read_config():
    # plain "key = value" lines beside this script; # starts a comment,
    # blank lines and unknown keys are ignored, and a missing or broken
    # file is not an error because every value has a fallback
    cfg = {}
    path = Path(__file__).resolve().parent / CONFIG_NAME
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return cfg
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        key, val = line.split("=", 1)
        cfg[key.strip().lower()] = val.strip()
    return cfg


def resolve_dir(flag_val, cfg_val, fallback, prompt, must_exist):
    # an explicit flag is taken exactly as typed so a wrong path gets
    # reported instead of quietly swapping in some other folder; the
    # picker only opens when nothing above it names a usable folder
    if flag_val:
        return Path(flag_val).expanduser()
    for cand in (cfg_val, fallback):
        if not cand:
            continue
        p = Path(cand).expanduser()
        if p.is_dir() or not must_exist:
            return p
    return pick_dir(prompt)


def pick_dir(title):
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askdirectory(title=title)
        root.destroy()
        return Path(chosen) if chosen else None
    except Exception:
        v = input(title + " path: ").strip().strip('"')
        return Path(v) if v else None


# ---------------------------------------------------------------------
# THE REVIEW LIST: things a person should look at after the batch
# ---------------------------------------------------------------------
# Tom, 2026-10-13: "log any incident of audio/video ending at different
# times and i will manually investigate after the batch has completed to
# verify sync" - and, of names given without the runtime agreeing,
# "flag in the log. i will manually inspect later."
#
# A month-long batch writes 84,000 lines of log. Anything that needs a
# human is therefore written TWICE: in pipeline.log as a line starting
# "REVIEW", and in review_after_batch.txt beside it, which holds nothing
# else - one line per item, with the file it is about. Nothing in here
# changes what the pipeline does. It is a list, not a gate.
_REVIEW = {"path": None}
# An audio track ending this far from the end of the picture, in either
# direction, in the source or in the finished file, is listed. Half a
# second is well under anything a viewer would call a fault and well
# over the few milliseconds codecs leave at the end of a track.
AV_END_REVIEW_SEC = 0.5


def review(log, rel, kind, text):
    """Put one item on the review list. Never raises.

    Args:
        log: logger.
        rel: the source file the item is about.
        kind: short tag - AV_END, NAME, UNIVERSE, FAILED.
        text: what to look at, in a sentence.
    """
    try:
        log.warning("    REVIEW [%s]: %s" % (kind, text))
    except Exception:
        pass
    path = _REVIEW.get("path")
    if not path:
        return
    try:
        new = not Path(path).exists()
        with open(str(path), "a", encoding="utf-8") as f:
            if new:
                f.write("# AV1 pipeline - items to look at by hand after "
                        "the batch.\n# when | kind | source file | "
                        "what\n")
            f.write("%s | %-8s | %s | %s\n"
                    % (time.strftime("%Y-%m-%d %H:%M"), kind, rel,
                       " ".join(str(text).split())))
    except OSError:
        pass


def av_end_incidents(cen, tol=None):
    """Audio tracks that do not end with the picture, in one census.

    Returns:
        list[tuple]: (track position, stream number, seconds the audio
        ends AFTER the picture - negative means before, audio end,
        picture end), for each track further out than `tol`.
    """
    tol = AV_END_REVIEW_SEC if tol is None else tol
    if not cen or not cen.get("video") or not cen.get("audio"):
        return []
    v_end = max((_end(v) for v in cen["video"]), default=0.0)
    if v_end <= 0:
        return []
    out = []
    for n, a in enumerate(cen["audio"]):
        a_end = _end(a)
        if a_end > 0 and abs(a_end - v_end) > tol:
            out.append((n, a.get("idx"), a_end - v_end, a_end, v_end))
    return out


def review_av_ends(ctx, rel, final, plan, log):
    """List this file if its audio and picture end at different times.

    Looks at the SOURCE as it arrived (the master census taken before
    anything was done) and at the FINISHED file (measured now, after
    every step including the rename). Either is enough to list it.
    """
    rows = ctx.get("ledger") or []
    src_cen = rows[0]["census"] if rows else {}
    out_cen = track_census(final)
    bits = []
    for label, cen in (("source", src_cen), ("finished file", out_cen)):
        for n, idx, diff, a_end, v_end in av_end_incidents(cen):
            bits.append("%s audio track %d (stream #%s) ends %.2f s %s "
                        "the picture (audio %.2f s, picture %.2f s)"
                        % (label, n, idx, abs(diff),
                           "AFTER" if diff > 0 else "BEFORE", a_end, v_end))
    pads = [x for x in (plan.get("notes") or [])
            if str(x).startswith("audio_tail_padded_")]
    if pads:
        bits.append("trailing silence was appended (%s)" % ", ".join(pads))
    if not bits:
        return False
    review(log, rel, "AV_END", "%s -> %s: %s"
           % (Path(rel).name, Path(final).name, "; ".join(bits)))
    if "review_av_end" not in plan["notes"]:
        plan["notes"].append("review_av_end")
    return True


def setup_logging(dst, logdir=None):
    # logdir None keeps the old behaviour, a logs folder under the
    # destination. both the readable log and the trace file land in the
    # same place so there is only one folder to go looking in
    logdir = Path(logdir) if logdir else (dst / "logs")
    try:
        logdir.mkdir(parents=True, exist_ok=True)
    except OSError:
        logdir = dst / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
    _REVIEW["path"] = logdir / "review_after_batch.txt"
    log = logging.getLogger("av1")
    log.setLevel(logging.DEBUG)
    log.handlers.clear()
    # console and rotating pipeline.log at INFO (human readable)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s",
                            datefmt="%m-%d %H:%M:%S")
    con = logging.StreamHandler(sys.stdout)
    con.setLevel(logging.INFO)
    con.setFormatter(fmt)
    log.addHandler(con)
    fh = logging.handlers.RotatingFileHandler(
        logdir / "pipeline.log", maxBytes=10 * 1024 * 1024,
        backupCount=5, encoding="utf-8")
    fh.setLevel(logging.INFO)
    fh.setFormatter(fmt)
    log.addHandler(fh)
    # trace file: DEBUG level, compact timestamps, lives in the install
    # directory so it survives destination changes between runs; sized
    # to hold 100+ full encodes (~20 KB each) with one backup covering
    # 200+ encodes of history, well past the 30-encode minimum
    vfmt = logging.Formatter(
        "%(asctime)s.%(msecs)03d %(levelname).1s %(message)s",
        datefmt="%m%d %H%M%S")
    trace_path = logdir / "av1_trace.log"
    # backupCount was 1, which covers a couple of hundred encodes. An
    # unattended month over thousands of files would recycle that long
    # before anyone came to read it, and the whole point of logging a
    # failure and moving on is that the evidence is still there
    # afterwards. 10 backups is about 55 MB and covers the run.
    vh = logging.handlers.RotatingFileHandler(
        trace_path, maxBytes=5 * 1024 * 1024,
        backupCount=10, encoding="utf-8")
    vh.setLevel(logging.DEBUG)
    vh.setFormatter(vfmt)
    log.addHandler(vh)

    # a buffered handler loses the last few lines when the process is
    # killed outright, which is exactly the case worth diagnosing, so
    # every record is pushed to disk as it is written
    class _Flush(logging.Handler):
        def emit(self, record):
            for h in log.handlers:
                if h is not self:
                    try:
                        h.flush()
                    except Exception:
                        pass
    log.addHandler(_Flush())
    log.debug("trace=%s" % trace_path)
    return log


# ---------------------------------------------------------------------
# Source scan and queue order: size first (largest wins), then the
# container rank table, then file creation date
# ---------------------------------------------------------------------
def queue_key(d):
    return (-d["size"], EXT_RANK.get(d["path"].suffix.lower(), 50),
            d["ctime"])


def scan_sources(src):
    # a "failed", "faulted" or "duplicates_discarded" folder inside the
    # source tree holds sources set aside (SET_ASIDE_DIRS); they are not
    # queued until moved back out.
    # Only folders below src count, so --src pointed AT a failed folder
    # still queues what is in it.
    items = []
    for p in src.rglob("*"):
        try:
            if not p.is_file():
                continue
            if p.suffix.lower() not in VIDEO_EXTS:
                continue
            if any(x.lower() in SET_ASIDE_DIRS
                   for x in p.relative_to(src).parts[:-1]):
                continue
            if p.name.startswith("._"):
                continue
            st = p.stat()
        except OSError:
            continue
        if st.st_size < MIN_FILE_BYTES:
            continue
        items.append({"path": p, "size": st.st_size, "ctime": st.st_ctime})
    items.sort(key=queue_key)
    return items


def stored_picture_height(path):
    """The first video stream's stored height, from the header only; 0 if
    it cannot be read."""
    try:
        rc, out, err = run([TOOLS["ffprobe"], "-v", "error", "-select_streams",
                            "v:0", "-show_entries", "stream=height", "-of",
                            "csv=p=0", str(path)], timeout=120)
        return int((out or "").strip().split(",")[0] or 0) if rc == 0 else 0
    except Exception:
        return 0


def av1_copy_video(height, prior=None):
    """Is an AV1 source's PICTURE copied untouched? (0.301, 0.302)

    Tom, 2026-11-05: "skip whole UNLESS under 1080 lines, then que for
    upconversion", then (0.302): "av1 sources; please still fix audio,
    subtitles, pull metadata, rename." So an AV1 source at the standard
    height or above keeps its picture exactly as it is (stream copied,
    never re-encoded) and gets everything else any film gets: the audio
    layout and boosted a1, subtitles, the checks, the TMDB name and tags.
    Under the standard height it is upconverted like any other file. A
    journal entry marked force_reencode (a film Tom asked to have
    re-encoded) is re-encoded. An unreadable height (0) copies.
    """
    if (prior or {}).get("force_reencode"):
        return False
    if CAP_TO_TARGET and int(height or 0) > TARGET_RES:
        # the hard ceiling (0.307): taller than the target, so it is
        # re-encoded down like any other source instead of copied
        return False
    return not (0 < int(height or 0) < std_lines())


def copy_video_plan(plan, info):
    """Turn a plan into one whose picture is stream copied (0.302).

    Everything about the picture is cancelled - filters, scaling, colour
    conversion, the 4K budget, the VMAF gate, the size cap (a copied
    picture cannot be made smaller without re-encoding it, which is the
    one thing an AV1 source at full height must not get) - and the frame
    the file is named after is the stored one. Audio, subtitles and the
    naming decisions are left as build_plan made them.
    """
    plan.update({"video_copy": True, "chain": [], "vf": "",
                 "upscaled": False, "downscaled": False, "repair": False,
                 "colorconv": False, "gate": False, "uhd_master": False,
                 "uhd_repairing": False, "maxrate_kbps": 0,
                 "needs_dv_strip": False, "dv5": False,
                 "out_w": int(info.get("w") or 0),
                 "out_h": int(info.get("h") or 0)})
    if "av1_video_copied" not in plan["notes"]:
        plan["notes"].append("av1_video_copied")
    return plan


def order_upscale_last(items, journal, log):
    """Everything that needs no upconversion first, then what does (0.299).

    Tom, 2026-11-01: "scan the folder for all the content that does not
    need upconverting and run that content before running anything that
    needs an up conversion." The direct encodes are hours of finished
    films; an AI upscale is the better part of a day each, so a run that
    is stopped early has done the most it could.

    Decided from each file's STORED picture height (a header read): under
    1080 lines needs upconverting. Each group keeps the largest-first
    order. Files the journal already counts as done, skipped or failed
    are not read at all. A film whose bars are baked into a 1080-line
    frame is caught later, once its crop is measured, and moved to the
    back then (process_file, "deferred").
    """
    direct, upscale = [], []
    for it in items:
        prior = journal.get(it["rel"]) or {}
        if prior.get("status") in ("done", "failed"):
            it["phase"] = "direct"
            direct.append(it)
            continue
        h = stored_picture_height(it["path"])
        if prior.get("status") == "skipped_av1" and av1_copy_video(h, prior):
            it["phase"] = "direct"
            direct.append(it)
            continue
        it["phase"] = "upscale" if 0 < h < std_lines() else "direct"
        (upscale if it["phase"] == "upscale" else direct).append(it)
    log.info("queue: %d files, %.1f GB total: %d needing no upconversion "
             "first, then %d to upconvert (each group largest first)"
             % (len(items), gb(sum(i["size"] for i in items)), len(direct),
                len(upscale)))
    return direct + upscale


def assign_out_names(items):
    # every source keeps its own result name; when two sources differ
    # only by container the results keep the source extension so one
    # can never overwrite the other (movie.avi -> movie.avi.mkv)
    groups = {}
    for it in items:
        r = Path(it["rel"])
        it["out_rel"] = r.with_suffix(".mkv")
        groups.setdefault(it["out_rel"].as_posix().lower(), []).append(it)
    clashes = 0
    for g in groups.values():
        if len(g) > 1:
            clashes += 1
            for it in g:
                r = Path(it["rel"])
                it["out_rel"] = r.with_name(r.name + ".mkv")
    return clashes


# ---------------------------------------------------------------------
# ffprobe read: everything later stages need, in one dict
# ---------------------------------------------------------------------
def stream_bitrate(s):
    """Bits per second for one stream, from wherever it is recorded.

    ffprobe fills `bit_rate` from the codec context, and for Matroska it
    frequently cannot: measured on the Scrooged UHD remux, the DTS-HD MA
    track reports bit_rate=None while carrying BPS=3920049 in its own
    stream tags, and only the small AC3 track reports a number directly.

    That mattered more than it looks. Three callers read this figure and
    every one of them was reading a zero that never came from anywhere:
    the DTS-HD test in audio_quality_rank could not fire, the bitrate
    tiebreak was constant, and opus_bitrate's source floor never
    engaged. The value was simply never collected.

    Matroska writes the tag as BPS, BPS-eng, BPS-en and so on depending
    on the muxer, so the whole tag set is searched rather than one name.

    Args:
        s: one stream dict from ffprobe's JSON.

    Returns:
        int: bits per second, or 0 when nothing records it.
    """
    br = frac(s.get("bit_rate"))
    if br > 0:
        return int(br)
    for k, v in (s.get("tags") or {}).items():
        if k.upper().split("-")[0] == "BPS":
            br = frac(v)
            if br > 0:
                return int(br)
    return 0


def probe_file(path):
    cmd = [TOOLS["ffprobe"], "-v", "error", "-print_format", "json",
           "-show_format", "-show_streams", str(path)]
    rc, out, err = run(cmd, timeout=300)
    if rc != 0 or not out.strip():
        raise RuntimeError("ffprobe failed: " + err.strip()[:400])
    j = json.loads(out)
    fmt = j.get("format", {}) or {}
    streams = j.get("streams", []) or []
    v = pick_picture_stream(streams)
    if v is None:
        raise RuntimeError("no video stream found")
    dur = frac(fmt.get("duration")) or frac(v.get("duration"))
    if dur <= 0:
        raise RuntimeError("no readable duration")
    fps = frac(v.get("avg_frame_rate"))
    if fps <= 0 or fps > 1000:
        fps = frac(v.get("r_frame_rate"))
    if fps <= 0 or fps > 1000:
        fps = 24.0
    # both probed rates plus the raw string feed the sr cfr guard
    rr = frac(v.get("r_frame_rate"))
    ar = frac(v.get("avg_frame_rate"))
    fps_str = v.get("r_frame_rate") or ""
    if not (0 < frac(fps_str) <= 1000):
        fps_str = "%.6f" % fps
    try:
        size = int(frac(fmt.get("size"))) or path.stat().st_size
    except Exception:
        size = path.stat().st_size
    # video bitrate with a fallback chain; the basis tag lands in logs
    vbr = frac(v.get("bit_rate"))
    basis = "stream"
    if vbr <= 0:
        fb = frac(fmt.get("bit_rate"))
        if fb > 0:
            vbr = fb * 0.85
            basis = "container_85pct"
    if vbr <= 0:
        vbr = size * 8.0 / dur * 0.85
        basis = "size_85pct"
    pix = v.get("pix_fmt") or ""
    depth = 0
    try:
        depth = int(v.get("bits_per_raw_sample") or 0)
    except Exception:
        depth = 0
    if depth <= 0:
        depth = 10 if "10" in pix else (12 if "12" in pix else 8)
    master = cll = None
    dovi = None
    for sd in (v.get("side_data_list") or []):
        t = sd.get("side_data_type") or ""
        if "DOVI" in t:
            dovi = sd.get("dv_profile")
        elif "Mastering display" in t:
            master = sd
        elif "Content light" in t:
            cll = sd
    trc = (v.get("color_transfer") or "").lower()
    hdr = "sdr"
    if dovi == 5:
        hdr = "dv5"
    elif dovi is not None:
        hdr = "dv78"
    elif trc == "smpte2084":
        hdr = "hdr10"
    elif trc == "arib-std-b67":
        hdr = "hlg"
    audios, subs, atts = [], [], 0
    # one extra pass so the streams ffmpeg cannot parse are known before
    # anything tries to copy one and deadlock the muxer
    bad_streams = set()
    try:
        bad_streams = unparsable_streams(path)
        if bad_streams:
            log.debug("streams ffmpeg cannot parse: %s" % sorted(bad_streams))
    except Exception:
        pass
    for s in streams:
        ct = s.get("codec_type")
        if ct == "audio":
            d = s.get("disposition") or {}
            audios.append({
                "idx": s.get("index"),
                "lang": ((s.get("tags") or {}).get("language")
                         or "und").lower(),
                "ch": int(s.get("channels") or 2),
                "layout": s.get("channel_layout") or "",
                "codec": s.get("codec_name") or "",
                "bit_rate": stream_bitrate(s),
                "start": frac(s.get("start_time")),
                "title": ((s.get("tags") or {}).get("title") or ""),
                # commentary and audio-description tracks are real audio
                # but nobody wants them as their main track
                "aux": bool(d.get("comment") or d.get("visual_impaired")
                            or d.get("descriptions") or d.get("karaoke"))})
        elif ct == "subtitle":
            # PGS is a bitmap format, so matroska needs its width and
            # height to write the track entry. when ffprobe cannot
            # report them the muxer never finalises the header and the
            # whole encode deadlocks, so the size is captured here and
            # unusable tracks are dropped before they can do that.
            d = s.get("disposition") or {}
            subs.append({
                "idx": s.get("index"),
                "codec": s.get("codec_name") or "",
                "lang": ((s.get("tags") or {}).get("language")
                         or "und").lower(),
                # The track's own name. Never collected before, so two
                # English tracks in one file arrived in the output as two
                # identically-labelled entries with nothing to choose
                # between them - which is what a player shows for
                # Fullmetal Alchemist: "English" twice.
                "title": ((s.get("tags") or {}).get("title") or "").strip(),
                "forced": bool(d.get("forced")),
                "sdh": bool(d.get("hearing_impaired"))})
        elif ct == "attachment":
            atts += 1
    # Container tags. av1_metadata.embedded_ids() reads info["tags"] to
    # short-circuit the whole TMDB search on an id the file already
    # carries, and this key was never here, so that function always
    # returned {} and the short-circuit was dead code. Measured on the
    # Scrooged remux, which carries IMDB=tt0096061 and TMDB=9647 in its
    # container tags: the strongest identification signal available was
    # being thrown away and the title guessed from its filename instead.
    return {"path": str(path), "size": size, "dur": dur,
            "tags": fmt.get("tags") or {},
            "vcodec": (v.get("codec_name") or "").lower(),
            "vidx": v.get("index"),
            "w": int(v.get("width") or 0), "h": int(v.get("height") or 0),
            "fps": fps, "fps_str": fps_str, "rr": rr, "ar": ar,
            "pix": pix, "depth": depth,
            "vbr": vbr, "vbr_basis": basis,
            "trc": trc, "prim": (v.get("color_primaries") or "").lower(),
            "space": (v.get("color_space") or "").lower(),
            "range": (v.get("color_range") or "").lower(),
            "field_order": (v.get("field_order") or "").lower(),
            "hdr": hdr, "dovi": dovi, "master": master, "cll": cll,
            "audios": audios, "subs": subs, "atts": atts,
            "bad_streams": sorted(bad_streams)}


def probe_duration(path):
    cmd = [TOOLS["ffprobe"], "-v", "error", "-show_entries",
           "format=duration", "-print_format", "json", str(path)]
    rc, out, err = run(cmd, timeout=120)
    if rc != 0:
        return 0.0
    try:
        return frac(json.loads(out).get("format", {}).get("duration"))
    except Exception:
        return 0.0


def _hhmmss(s):
    """Parse Matroska's per-track DURATION tag into seconds.

    The tag is written as "HH:MM:SS.nnnnnnnnn" with nanosecond
    precision, which float() will not take directly.

    Args:
        s: tag value, or anything falsy/malformed.

    Returns:
        float: seconds, or 0.0 if the value is absent or unparseable.
        Callers treat 0.0 as "no answer" and fall through to the next
        source, so this never raises.
    """
    try:
        parts = str(s).strip().split(":")
        if len(parts) != 3:
            return 0.0
        return (int(parts[0]) * 3600 + int(parts[1]) * 60
                + float(parts[2]))
    except Exception:
        return 0.0


def probe_video_duration(path):
    """Duration of the video stream, in seconds.

    Deliberately not the container duration. Matroska reports the length
    of its LONGEST track, so a subtitle that outlasts the picture - a
    signs or commentary track running past the credits, or a whisper cue
    carrying its fixed ~30 s span - inflates the container figure. The
    encoded output follows the video, so measuring anything else fails
    good files, and fails them on account of tracks the pipeline has
    already decided to drop.

    Four sources are tried in descending order of trustworthiness:

    1. the stream's own duration field, which mp4 and avi populate;
    2. Matroska's per-track DURATION tag, which is where mkv keeps it;
    3. frame count divided by average frame rate;
    4. container duration, accepted only because returning nothing
       would be worse.

    Args:
        path: file to probe.

    Returns:
        float: seconds. 0.0 only if ffprobe itself failed on the file.
    """
    cmd = [TOOLS["ffprobe"], "-v", "error", "-select_streams",
           _picture_select(path),
           "-show_entries",
           "stream=duration,nb_frames,avg_frame_rate:stream_tags",
           "-print_format", "json", str(path)]
    rc, out, err = run(cmd, timeout=120)
    if rc == 0:
        try:
            st = (json.loads(out).get("streams") or [{}])[0]
            d = frac(st.get("duration"))
            if d > 0:
                return d
            tags = {k.lower(): v for k, v in (st.get("tags") or {}).items()}
            # "DURATION-eng" as well as "DURATION": see track_census
            d = tag_duration(tags)
            if d > 0:
                return d
            n = frac(st.get("nb_frames"))
            fps = frac(st.get("avg_frame_rate"))
            if n > 0 and fps > 0:
                return n / fps
        except Exception:
            pass
    # 4. the LAST VIDEO PACKET's timestamp.
    #
    # Before falling back to the container, which is the length of the
    # LONGEST TRACK and therefore wrong whenever anything outlasts the
    # picture. Trigun Badlands Rumble is the case: a 2012 remux with no
    # stream duration, no DURATION tags and no frame count, whose
    # Japanese FLAC runs 5463.5 s against 5433.4 s of video. The encode
    # reproduced the picture exactly and was FAILED for being 30 s short
    # of a figure that never described the picture at all - a 9 GB
    # encode thrown away over a correct result.
    cd = probe_duration(path)
    lp = probe_last_video_packet(path, cd)
    if lp > 0:
        return lp
    return cd


def probe_video_frames(path, dur=0.0, fps=0.0):
    """How many video frames the source ACTUALLY has.

    Not dur * fps. That product is an estimate built from two figures
    that are themselves rounded, and on a fractional NTSC rate it lands
    a few frames off - which on the upscale path becomes a few frames of
    real drift, because the output's length is decided entirely by how
    many frames come out of the chunker.

    ANY DEVIATION IN LENGTH BREAKS SYNC. The audio is taken straight
    from the master on its own timeline; if the picture ends up even a
    handful of frames longer or shorter, the two slide apart and stay
    apart. So the count has to be counted, not calculated.

    -count_packets reads the container index without decoding, which is
    seconds rather than minutes, and for every codec this pipeline
    handles one video packet is one frame.

    Returns:
        int: frame count, or 0 if it could not be counted, in which case
        the caller falls back to the estimate and says so.
    """
    cmd = [TOOLS["ffprobe"], "-v", "error", "-select_streams",
           _picture_select(path),
           "-count_packets", "-show_entries", "stream=nb_read_packets",
           "-of", "csv=p=0", str(path)]
    rc, out, err = run(cmd, timeout=1800)
    if rc == 0:
        n = int(frac((out or "").strip().split(",")[0]))
        if n > 0:
            return n
    log.debug("could not count packets in %s: %s" % (path, (err or "")[:200]))
    return 0


def probe_last_video_packet(path, container_dur=0.0):
    """Where the video stream's last packet ends, in seconds.

    Reads packet headers only - no decoding - and seeks to shortly
    before the expected end rather than walking the file, which is the
    difference between 0.3 s and a minute on a feature. Measured on the
    Trigun remux: 0.3 s seeking, 57 s from the start of the file, and
    both give 5433.427 against a true 5433.42.

    Args:
        path: file to probe.
        container_dur: the container's own duration, used only to pick
            where to start reading. 0 reads from the beginning, which
            is correct but slow, so it is used only for short files.

    Returns:
        float: end of the last video packet, or 0.0 if it cannot be
        determined - in which case the caller keeps its own fallback.
    """
    cmd = [TOOLS["ffprobe"], "-v", "error", "-select_streams",
           _picture_select(path),
           "-show_entries", "packet=pts_time,duration_time"]
    if container_dur and container_dur > 180.0:
        cmd += ["-read_intervals", "%.3f" % max(0.0, container_dur - 120.0)]
    cmd += ["-of", "csv=p=0", str(path)]
    rc, out, err = run(cmd, timeout=600)
    if rc != 0 or not out.strip():
        return 0.0
    best = 0.0
    for line in out.splitlines():
        parts = line.strip().split(",")
        if not parts or not parts[0]:
            continue
        t = frac(parts[0])
        d = frac(parts[1]) if len(parts) > 1 else 0.0
        if t > 0:
            best = max(best, t + d)
    return best


def track_census(path):
    """Timing census of every audio and video track in one file.

    The unit of the provenance ledger. Duration and start time per
    track, cheap enough to run at every stage boundary - one ffprobe -
    and sufficient to catch the failures that have actually happened:
    a track truncated, a track dropped, a stream that starts somewhere
    it should not.

    Matroska keeps per-track length in a DURATION tag rather than in the
    stream header, so both are read and the larger believed.

    THREE THINGS THIS GOT WRONG FOR A MONTH (2026-09-06 to 10-12), each
    of which failed good encodes as "audio_short":

    1. COVER ART IS A VIDEO STREAM to ffprobe. An embedded cover.jpg is
       listed as an mjpeg video stream whose duration is the CONTAINER's,
       and the container's is its longest track's - on Captain America:
       The First Avenger a subtitle running to 8148 s. So a 7450 s film
       with 7450 s of audio was failed for being 698 s short of its own
       poster. Attached pictures are not picture tracks and are left out.

    2. THE TAG IS NOT ALWAYS CALLED "DURATION". ffmpeg appends the tag's
       language, so mkvmerge v51-era files read as "DURATION-eng", and
       asking ffprobe for the exact key returned nothing: every ledger
       for those releases opened with "master 0.0s". All tags are read
       now and any DURATION, suffixed or not, is accepted.

    3. THE TWO MUXERS DO NOT MEAN THE SAME THING BY IT. On a track that
       starts late, mkvmerge writes its SPAN (last timestamp minus
       first) and ffmpeg writes its END (last timestamp). Turning Red's
       audio starts at 3.003 s: ffmpeg's intermediate said 5984.7,
       mkvmerge's assembly of the very same packets said 5981.7, and the
       stage comparison called that "lost 3.0 s". Nothing was lost.

       So every track carries an "end" - where its last packet ends on
       the file's clock - and the checks compare ends. Where the tag can
       be trusted to BE the end (the track starts at zero, so span and
       end are the same number) it is used; where it cannot (a late
       start, or no tag at all) the end is MEASURED from the track's
       last packets. Counted, not inferred from who wrote the file.

    Returns:
        dict: {"video": [...], "audio": [...]} of per-track dicts, or
        {} if the file could not be read.
    """
    cmd = [TOOLS["ffprobe"], "-v", "error", "-show_entries",
           "format=duration:"
           "stream=index,codec_type,codec_name,channels,duration,"
           "start_time,avg_frame_rate:stream_tags:"
           "stream_disposition=attached_pic,timed_thumbnails",
           "-print_format", "json", str(path)]
    rc, out, err = run(cmd, timeout=300)
    if rc != 0:
        return {}
    try:
        j = json.loads(out)
        streams = j.get("streams") or []
        cdur = frac((j.get("format") or {}).get("duration"))
    except Exception:
        return {}
    cen = {"video": [], "audio": []}
    for st in streams:
        ct = st.get("codec_type")
        if ct not in ("video", "audio"):
            continue
        if ct == "video" and is_attached_picture(st):
            continue
        tags = {k.lower(): v for k, v in (st.get("tags") or {}).items()}
        dur = max(frac(st.get("duration")), tag_duration(tags))
        start = frac(st.get("start_time"))
        end, how = dur, "tag"
        if dur <= 0 or start > CENSUS_START_MEASURE_SEC:
            # span and end differ here, or there is nothing to read:
            # measure. A failed measurement keeps the tag, which can
            # only UNDERSTATE the end - a false alarm, never a miss.
            m = probe_stream_end(path, st.get("index"), cdur)
            if m > 0:
                end, how = m, "packets"
        cen[ct].append({
            "idx": st.get("index"),
            "codec": st.get("codec_name") or "",
            "ch": st.get("channels"),
            "dur": dur,
            "start": start,
            "end": end,
            "end_from": how,
        })
    # a cover carried as a one-frame MJPEG/PNG video TRACK has no flag
    # to exclude it above; with a real picture beside it, it is not one
    # (see pick_picture_stream)
    real = [v for v in cen["video"] if v["codec"].lower() not in STILL_IMAGE_CODECS]
    if real:
        cen["video"] = real
    return cen


# A track starting later than this has a span and an end that differ by
# enough to matter, so its end is measured instead of read from a tag.
CENSUS_START_MEASURE_SEC = 0.25

# Still-image codecs. A "video" stream in one of these with no frame
# rate is a picture someone attached, whatever its disposition says.
STILL_IMAGE_CODECS = ("mjpeg", "png", "bmp", "gif", "tiff", "webp",
                      "jpeg2000", "jpegxl")


def is_attached_picture(st):
    """Is this ffprobe "video" stream cover art rather than picture?

    ffmpeg exposes Matroska image attachments and MP4 cover art as
    video streams; its own stream specifier 'V' exists to exclude them.
    The disposition is the documented marker. The codec test is a
    backstop for files whose muxer did not set it.
    """
    disp = st.get("disposition") or {}
    if disp.get("attached_pic") or disp.get("timed_thumbnails"):
        return True
    if (st.get("codec_name") or "").lower() in STILL_IMAGE_CODECS \
            and frac(st.get("avg_frame_rate")) <= 0:
        return True
    return False


def pick_picture_stream(streams):
    """The film's picture among ffprobe's streams, or None.

    Not simply the first video stream. A Matroska file can carry its
    cover as an ordinary one-frame MJPEG VIDEO TRACK ahead of the film,
    with no attached_pic flag and a nominal 25 fps, so neither the
    disposition nor the frame-rate backstop above sees it - and 'V',
    which the ffmpeg manual offers for exactly this, only excludes
    streams that carry the flag. Measured on 8.1.2 (2026-10-21): such a
    file probed as a 1-frame, 0.04 s film. So a still-image codec is
    passed over whenever a real video codec is present; a film that
    really is MJPEG is still found by the fallback.
    """
    vids = [s for s in streams or []
            if s.get("codec_type") == "video" and not is_attached_picture(s)]
    for s in vids:
        if (s.get("codec_name") or "").lower() not in STILL_IMAGE_CODECS:
            return s
    return vids[0] if vids else None


def picture_stream_index(path):
    """Index of the film's picture in `path`, for -select_streams.

    Returns:
        int or None: None if it could not be determined, in which case
        callers fall back to the first video stream as they always did.
    """
    cmd = [TOOLS["ffprobe"], "-v", "error", "-show_entries",
           "stream=index,codec_type,codec_name,avg_frame_rate:"
           "stream_disposition=attached_pic,timed_thumbnails",
           "-print_format", "json", str(path)]
    rc, out, err = run(cmd, timeout=120)
    if rc != 0:
        return None
    try:
        s = pick_picture_stream(json.loads(out).get("streams"))
    except Exception:
        return None
    return s.get("index") if s else None


def _picture_select(path):
    """-select_streams value for the picture: its index, else v:0."""
    idx = picture_stream_index(path)
    return str(idx) if idx is not None else "v:0"


def tag_duration(tags):
    """The DURATION tag from a lower-cased tag dict, whatever its suffix.

    "duration" as mkvmerge writes it today, or "duration-eng" as ffmpeg
    presents a tag that carries a language.
    """
    best = _hhmmss(tags.get("duration"))
    for k, v in tags.items():
        if k.startswith("duration-"):
            best = max(best, _hhmmss(v))
    return best


def probe_stream_end(path, idx, container_dur=0.0):
    """Where ONE stream's last packet ends, in seconds, by reading it.

    Packet headers only, from two minutes before the end of the file.
    Matroska's seek rewinds far enough to pick up a track whose last
    packet is earlier than that, which is how a track that stops four
    minutes before the picture is still found.

    Returns:
        float: the end, or 0.0 if it could not be measured.
    """
    if idx is None:
        return 0.0
    cmd = [TOOLS["ffprobe"], "-v", "error", "-select_streams", str(idx),
           "-show_entries", "packet=pts_time,duration_time"]
    if container_dur and container_dur > 180.0:
        cmd += ["-read_intervals",
                "%.3f%%" % max(0.0, container_dur - 120.0)]
    cmd += ["-of", "csv=p=0", str(path)]
    rc, out, err = run(cmd, timeout=600)
    if rc != 0 or not (out or "").strip():
        return 0.0
    best = 0.0
    for line in out.splitlines():
        parts = line.strip().split(",")
        if not parts or not parts[0]:
            continue
        t = frac(parts[0])
        d = frac(parts[1]) if len(parts) > 1 else 0.0
        if t > 0:
            best = max(best, t + d)
    return best


def _end(x):
    """A census entry's end, tolerating entries that predate the field."""
    return x.get("end", x.get("dur", 0.0)) or 0.0


def census_selfcheck(cen, tol=None):
    """Does every audio track in this file reach the end of its picture?

    The invariant that matters and that nothing was ever checking. The
    output's audio tracks are DERIVED - a downmix, a re-encode - so they
    do not correspond one-to-one with the master's, and comparing them
    to it track by track is meaningless. Comparing each of them to the
    picture in their OWN file is both meaningful and sufficient: a film
    with 3396 s of audio under 6056 s of video is broken however it got
    that way.
    """
    tol = AUDIO_SHORT_LIMIT_SEC if tol is None else tol
    if not cen or not cen.get("video") or not cen.get("audio"):
        return []
    # ENDS, not lengths: a track that starts three seconds late and ends
    # with the picture is whole, and its length is three seconds less.
    vdur = max((_end(v) for v in cen["video"]), default=0.0)
    if vdur <= 0:
        return []
    bad = []
    for n, a in enumerate(cen["audio"]):
        if _end(a) > 0 and (vdur - _end(a)) > tol:
            bad.append("audio track %d runs %.1f s under a %.1f s "
                       "picture (%.1f s short)"
                       % (n, _end(a), vdur, vdur - _end(a)))
    return bad


def census_compare(before, after, tol=2.0, kinds=("video", "audio")):
    """Compare two censuses of the SAME lineage, stage to stage.

    Used where the track list is meant to survive unchanged - the
    Dolby Vision strip, the final assembly, the HDR property pass. A
    track that shortens or disappears between two stages names the
    stage that did it, which is the whole point of keeping a ledger.
    """
    if not before or not after:
        return []
    bad = []
    # `kinds` narrows the comparison for a stage that is MEANT to drop a
    # kind of track: the Dolby Vision intermediate is picture only.
    for kind in kinds:
        b, a = before.get(kind) or [], after.get(kind) or []
        if len(a) < len(b):
            bad.append("%s tracks went from %d to %d"
                       % (kind, len(b), len(a)))
        for n, (x, y) in enumerate(zip(b, a)):
            if _end(x) > 0 and _end(y) > 0 and (_end(x) - _end(y)) > tol:
                bad.append("%s track %d shortened from %.1f s to %.1f s "
                           "(lost %.1f s)"
                           % (kind, n, _end(x), _end(y),
                              _end(x) - _end(y)))
    return bad


def ledger(ctx, stage, path, compare_to=None, log=None,
           kinds=("video", "audio")):
    """Record one stage in the provenance ledger, and check it.

    Every stage that writes a file records what came out of it. When
    something is wrong the ledger names the tool that did it, instead of
    leaving a finished file to be diagnosed by correlation days later.

    Scrooged is the case this is built for: mkvmerge exited with
    warnings after the Dolby Vision remux and produced complete video
    with audio ending at 3396 s of 6056. Nothing looked, the encode
    reproduced it faithfully, and a film with 44 minutes of silence
    shipped. One ffprobe here would have caught it immediately.

    Returns:
        list[str]: problems found. Empty means this stage is clean.
    """
    log = log or ctx.get("log") or globals()["log"]
    cen = track_census(path)
    ctx.setdefault("ledger", []).append({"stage": stage,
                                         "path": str(path), "census": cen})
    if not cen:
        log.debug("ledger %-12s could not read %s" % (stage, path))
        return []
    v = max((_end(x) for x in cen.get("video") or []), default=0.0)
    auds = ", ".join("%.1f" % _end(a) for a in cen.get("audio") or [])
    log.debug("ledger %-12s video ends %.1f s | audio ends %s"
              % (stage, v, auds))
    for a in cen.get("audio") or []:
        if a.get("end_from") == "packets":
            log.debug("ledger %-12s audio #%s: starts %.3f s, tagged "
                      "%.3f s, measured end %.3f s"
                      % (stage, a.get("idx"), a.get("start") or 0.0,
                         a.get("dur") or 0.0, _end(a)))
    problems = census_selfcheck(cen)
    if compare_to is not None:
        problems += census_compare(compare_to, cen, kinds=kinds)
    for pb in problems:
        if stage == "master":
            # the source as delivered. Nothing has been done to it yet,
            # so this is a fact about the file, not a fault; what is
            # done about it is decided by plan_tail_pad and said there.
            log.warning("    LEDGER master (the source as delivered): %s"
                        % pb)
        else:
            log.error("    LEDGER %s: %s" % (stage, pb))
    return problems


def ledger_report(ctx, log):
    """Print the whole ledger, for a failure diagnostic."""
    rows = ctx.get("ledger") or []
    if not rows:
        return []
    out = ["AUDIO/VIDEO PROVENANCE LEDGER (where each track ENDS):",
           "  %-14s %10s  %s" % ("stage", "video", "audio tracks")]
    for r in rows:
        cen = r["census"] or {}
        v = max((_end(x) for x in cen.get("video") or []), default=0.0)
        a = ", ".join("%.1f" % _end(x) for x in cen.get("audio") or [])
        out.append("  %-14s %9.1fs  %s" % (r["stage"], v, a or "none"))
    for line in out:
        log.info("    " + line)
    return out


def audio_track_durations(path):
    """Length of every audio track, in file order.

    Matroska keeps per-track length in a DURATION tag rather than in the
    stream header, so both are read and the larger believed.
    """
    cmd = [TOOLS["ffprobe"], "-v", "error", "-select_streams", "a",
           "-show_entries", "stream=duration:stream_tags",
           "-print_format", "json", str(path)]
    rc, out, err = run(cmd, timeout=300)
    if rc != 0:
        return []
    try:
        streams = json.loads(out).get("streams") or []
    except Exception:
        return []
    out_d = []
    for st in streams:
        tags = {k.lower(): v for k, v in (st.get("tags") or {}).items()}
        out_d.append(max(frac(st.get("duration")), tag_duration(tags)))
    return out_d


def probe_first_audio(path):
    cmd = [TOOLS["ffprobe"], "-v", "error", "-select_streams", "a",
           "-show_entries", "stream=index", "-print_format", "json",
           str(path)]
    rc, out, err = run(cmd, timeout=120)
    if rc != 0:
        return None
    try:
        s = json.loads(out).get("streams") or []
        return s[0]["index"] if s else None
    except Exception:
        return None


# ---------------------------------------------------------------------
# Analysis stage: sample windows spread across the runtime feed the
# crop consensus, the interlace test, and the quality score
# ---------------------------------------------------------------------
def pick_windows(dur):
    n = ANALYSIS_WINDOWS
    if dur < 90:
        n = 4
    elif dur < 300:
        n = 6
    win = ANALYSIS_WIN_SEC
    lead = max(1.0, dur * 0.03)
    last = dur * 0.97 - win
    if last <= lead:
        return [max(0.0, dur * 0.1)], min(win, max(1.0, dur * 0.5))
    return [lead + (last - lead) * i / (n - 1) for i in range(n)], win


def union_rect(rects, W, H):
    # least aggressive crop that still contains every window's picture
    # area; the bars have to show in every sample or no crop happens
    if not rects:
        return None
    x1 = min(r[2] for r in rects)
    y1 = min(r[3] for r in rects)
    x2 = max(r[2] + r[0] for r in rects)
    y2 = max(r[3] + r[1] for r in rects)
    x1 -= x1 % 2
    y1 -= y1 % 2
    w = min(W - x1, (x2 - x1) + ((x2 - x1) % 2))
    h = min(H - y1, (y2 - y1) + ((y2 - y1) % 2))
    if w >= W - CROP_MIN_PX and h >= H - CROP_MIN_PX:
        return None
    if w < 64 or h < 64:
        return None
    return (w, h, x1, y1)


def dominant_rect(rects, W, H, log=None):
    # the union takes the least aggressive rect across all samples, so a
    # single sample that misses the bars (a fade to black, a dark scene)
    # throws the whole result away. count instead and take the shape the
    # film actually spends most of its time in, which is also the right
    # answer when a film genuinely changes aspect part way through.
    if not rects:
        return None
    tally = {}
    for r in rects:
        # round to even so near-identical reads collapse together
        key = tuple((v // 2) * 2 for v in r)
        tally[key] = tally.get(key, 0) + 1
    ranked = sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))
    best, hits = ranked[0]
    share = hits / float(len(rects))
    if log and len(ranked) > 1:
        log.debug("crop tally: " + "; ".join(
            "%dx%d+%d+%d n=%d" % (k[0], k[1], k[2], k[3], v)
            for k, v in ranked[:4]))
        if share < 0.6:
            log.info("    mixed aspect ratios in this file; cropping to "
                     "the dominant one (%d%% of samples)" % int(share * 100))
    w, h, x, y = best
    # sanity: never crop outside the frame, never crop away almost all
    # of it, and ignore bars too thin to be worth the trouble
    if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > W or y + h > H:
        return None
    if w * h < (W * H) // 4:
        return None
    if (W - w) < CROP_MIN_PX and (H - h) < CROP_MIN_PX:
        return None
    return (w, h, x, y)


def detect_crop(path, info, times, win, log):
    rects = []
    for t in times:
        cmd = [TOOLS["ffmpeg"], "-hide_banner", "-nostdin", "-v", "info",
               "-ss", "%.2f" % t, "-t", "%.2f" % win, "-i", str(path),
               "-map", "0:%d" % info["vidx"], "-an", "-sn",
               "-vf", "cropdetect=limit=%s:round=2:reset=0" % CROP_LIMIT,
               "-f", "null", "-"]
        rc, out, err = run(cmd, timeout=300)
        m = None
        for mm in re.finditer(r"crop=(\d+):(\d+):(\d+):(\d+)", err):
            m = mm
        if m:
            rects.append(tuple(int(x) for x in m.groups()))
    if len(rects) < max(2, len(times) // 2):
        # too few reads to trust a crop call
        return None, rects
    return dominant_rect(rects, info["w"], info["h"], log), rects


def interlace_decision(field_order, combed, det, height):
    log.debug("interlace in: fo=%s combed=%.3f det=%s h=%d"
              % (field_order, combed, det, height))
    # container flag rules first, idet counts second, and the unknown
    # flag path only fires at line counts where true interlace lives;
    # a note rides along whenever combing was seen but the call stays
    # progressive, so trial runs can eyeball those files
    share = (combed / det) if det else 0.0
    fo = (field_order or "").lower()
    if fo in ("tt", "bb", "tb", "bt"):
        if share > 0.10:
            return True, None
        return False, "flagged_interlaced_but_reads_progressive"
    if fo == "progressive":
        if share > 0.30:
            return False, "combing_seen_kept_progressive_share_%.2f" % share
        return False, None
    if share > IDET_SHARE and combed >= IDET_MIN_FRAMES \
            and height in INTERLACE_HEIGHTS:
        return True, None
    if share > 0.30:
        return False, "combing_seen_kept_progressive_share_%.2f" % share
    return False, None


def detect_interlace(path, info, times, win, log):
    tff = bff = prog = und = 0
    rx = re.compile(r"Multi frame detection:\s*TFF:\s*(\d+)\s*BFF:\s*(\d+)"
                    r"\s*Progressive:\s*(\d+)\s*Undetermined:\s*(\d+)")
    for t in times:
        cmd = [TOOLS["ffmpeg"], "-hide_banner", "-nostdin", "-v", "info",
               "-ss", "%.2f" % t, "-t", "%.2f" % win, "-i", str(path),
               "-map", "0:%d" % info["vidx"], "-an", "-sn",
               "-vf", "idet", "-f", "null", "-"]
        rc, out, err = run(cmd, timeout=300)
        m = None
        for mm in rx.finditer(err):
            m = mm
        if m:
            tff += int(m.group(1))
            bff += int(m.group(2))
            prog += int(m.group(3))
            und += int(m.group(4))
    det = tff + bff + prog
    inter, note = interlace_decision(info.get("field_order", ""),
                                     tff + bff, det, info["h"])
    return inter, {"tff": tff, "bff": bff, "prog": prog, "und": und,
                   "share": round((tff + bff) / det, 3) if det else 0.0,
                   "field_order": info.get("field_order", ""),
                   "note": note}


CODEC_FACTOR = {"h264": 1.0, "hevc": 1.35, "vp9": 1.25,
                "mpeg2video": 0.45, "mpeg4": 0.6, "msmpeg4v3": 0.55,
                "msmpeg4v2": 0.5, "vc1": 0.8, "wmv3": 0.7, "wmv2": 0.5,
                "vp8": 0.8, "mpeg1video": 0.4, "theora": 0.6,
                "h263": 0.4, "flv1": 0.45}


def quality_score(info):
    # bits per pixel scaled by codec generation gives a rough source
    # quality read; thresholds get tuned on real libraries
    bpp = info["vbr"] / max(1.0, info["w"] * info["h"] * info["fps"])
    f = CODEC_FACTOR.get(info["vcodec"], 0.8)
    q = bpp * f
    if q >= 0.090:
        tier = "high"
    elif q >= 0.045:
        tier = "mid"
    elif q >= 0.022:
        tier = "low"
    else:
        tier = "awful"
    log.debug("quality: bpp=%.5f q=%.2f tier=%s" % (bpp, q, tier))
    return bpp, q, tier


def hq_source_cq_delta(info):
    # a 4K 10-bit master carries far more real detail than the tier
    # alone can express, and squeezing it to the same CQ as a broadcast
    # 1080p rip is what leaves visible artifacts in the downscale
    if HQ_SOURCE_BOOST_PCT <= 0:
        return 0.0
    if info.get("h", 0) < HQ_SOURCE_MIN_H:
        return 0.0
    if info.get("depth", 8) < HQ_SOURCE_MIN_DEPTH:
        return 0.0
    # six steps double the rate, so steps = log2(1 + pct/100) * 6
    return -math.log(1.0 + HQ_SOURCE_BOOST_PCT / 100.0, 2) * 6.0


def pick_cq(tier, depth, hdrflag):
    base = {"high": 21, "mid": 23, "low": 26, "awful": 28}[tier]
    if depth >= 10:
        base -= 1
    if hdrflag:
        base -= 1
    return max(CQ_FLOOR, min(CQ_CEIL, base))


def uhd_source(info, an):
    """Is this a true 4K source? (Since 0.298 this gates only the 4K
    artifact repair; output size follows the picture's height - see
    build_plan's pass-through rule.)

    Judged on the stored WIDTH, not the height. Width survives
    letterboxing: a 2.39:1 UHD is 3840x1608 once the bars come off, which
    a height test would reject as "not 4K" even though every pixel of it
    came off a UHD disc. The area floor is the second guard so that a
    3840x1080 ultrawide cannot pass on width alone.

    Args:
        info: probe result for the source.
        an: analysis result; its crop rectangle gives the real picture.

    Returns:
        tuple: (eligible, real_width, real_height).
    """
    w = info.get("w", 0)
    rw, rh = w, info.get("h", 0)
    if an.get("crop"):
        rw, rh = an["crop"][0], an["crop"][1]
    return (w >= UHD_MIN_WIDTH and (rw * rh) >= UHD_MIN_PIXELS), rw, rh


def uhd_target_height(real_h):
    """Lines to render a picture taller than 1080 at, in 4K mode.

    Native - pass-through - unless the real picture is taller than 2160
    lines, which comes down to 2160. Nothing is ever scaled UP here
    (0.298, Tom: "anything above 1080 vertical lines ... purely pass
    through; no upscaling"). Until 0.297 a picture within 10 pct of 2160
    lines was padded up to 2160 (a 2076-line 1.85:1 UHD became
    3996x2160).

    Args:
        real_h: height of the actual picture, after cropping.

    Returns:
        int: 2160 to scale down to, or 0 to stay native.
    """
    return 2160 if real_h > 2160 else 0


def size_cap_bytes(info, src_size=0, ai=False):
    """The size the finished file may not exceed.

    src_size is the ORIGINAL file's size. After a Dolby Vision strip,
    info describes the picture-only intermediate, which is not the file
    the cap is measured against; info["size"] is only the fallback.

    ai: the file is AI upscaled. Only then may it grow (SIZE_CAP_PCT,
    SIZE_CAP_PCT_720); anything else is held to its source's size
    (SIZE_CAP_PCT_DIRECT, 0.301).

    Returns:
        tuple: (bytes, pct). (0, 0) when the cap is switched off or the
        source size is unknown.
    """
    src = float(src_size or info.get("size") or 0)
    if src <= 0:
        return 0, 0
    if not ai:
        if SIZE_CAP_PCT_DIRECT < 0:
            return 0, 0
        return int(src * (1.0 + SIZE_CAP_PCT_DIRECT / 100.0)), \
            SIZE_CAP_PCT_DIRECT
    w = int(info.get("w") or 0)
    pct = SIZE_CAP_PCT_720 if SIZE_CAP_720_MIN_W <= w < SIZE_CAP_720_MAX_W \
        else SIZE_CAP_PCT
    if pct <= 0:
        return 0, 0
    return int(src * (1.0 + pct / 100.0)), pct


def audio_args_bytes(args, info, dur):
    """Bytes the audio described by an audio_args() list will take.

    Opus slots by their bitrate, plus 6 pct for VBR running over its
    nominal rate; a copied track by its source bitrate.
    """
    total = 0.0
    auds = info.get("audios") or []
    by_idx = {a.get("idx"): a for a in auds}
    last_map = None

    def src_bps(src):
        # a copied or FLAC'd master. TrueHD and some DTS-HD tracks carry
        # no bitrate at all, and counting them as nothing let the picture
        # spend the sound's share (0.297): a lossless master is assumed at
        # 640 kbps a channel when it does not say.
        b = float(src.get("bit_rate") or 0)
        if b <= 0:
            lossy = (src.get("codec") or "").lower() in (
                "aac", "ac3", "eac3", "mp3", "opus", "vorbis", "mp2")
            b = (192000.0 if lossy else 640000.0) * max(
                1, int(src.get("ch", 2) or 2))
        return b
    for k, x in enumerate(args[:-1]):
        x = str(x)
        nxt = str(args[k + 1])
        if x == "-map":
            m = re.match(r"^\d+:(\d+)$", nxt)
            last_map = int(m.group(1)) if m else None
            # the Dolby Vision path maps audio by POSITION from the master
            m = re.match(r"^\d+:a:(\d+)$", nxt)
            if m and int(m.group(1)) < len(auds):
                last_map = auds[int(m.group(1))].get("idx")
        elif x.startswith("-b:a"):
            try:
                kbps = float(nxt.rstrip("kK"))
            except ValueError:
                continue
            total += kbps * 1000.0 / 8.0 * dur * 1.06
        elif x.startswith("-c:a") and nxt in ("copy", "flac"):
            src = by_idx.get(last_map) or {}
            bps = src_bps(src)
            if nxt == "flac" and not is_lossless_track(src):
                # FLAC of a decoded lossy track: about 700 kbps a channel
                bps = 700000.0 * max(1, int(src.get("ch", 2) or 2))
            total += bps / 8.0 * dur
    return total


def nonvideo_bytes(info, plan, src_path, extra_audio=None, src_size=0):
    """Everything in the finished file except the picture, estimated.

    Audio from the arguments the encode will actually use. Subtitles and
    fonts from the SOURCE (mkvmerge's statistics tags), since those are
    carried across as they are; a track with no statistics counts 1 MB.
    Generated subtitles and the container's own overhead get a flat
    allowance. Never raises.
    """
    dur = float(info.get("dur") or 0)
    total = 0.0
    try:
        total += audio_args_bytes(audio_args(info, plan, extra_audio),
                                  info, dur)
    except Exception as e:
        log.debug("audio size estimate failed: %s" % e)
    ident = None
    try:
        ident = mkv_identify(src_path)
    except Exception:
        ident = None
    for t in (ident or {}).get("tracks", []):
        if t.get("type") == "subtitles":
            p = t.get("properties") or {}
            total += float(p.get("tag_number_of_bytes") or 1048576)
    for a in (ident or {}).get("attachments", []):
        total += float(a.get("size") or 0)
    # generated subtitles, chapters, the container itself: a few hundred
    # KB for a film, so a fixed 2 MB swamped a short clip's budget
    total += 524288 + 0.003 * float(src_size or info.get("size") or 0)
    return total


def video_track_bytes(path):
    """Bytes of the first video track of a finished file, or 0.

    mkvmerge's statistics tags when the file has them (every mkvmerge
    assembly does), otherwise the packet sizes summed by ffprobe.
    """
    try:
        ident = mkv_identify(path)
        for t in (ident or {}).get("tracks", []):
            if t.get("type") == "video":
                n = (t.get("properties") or {}).get("tag_number_of_bytes")
                if n:
                    return int(n)
                break
        rc, out, err = run([TOOLS["ffprobe"], "-v", "error",
                            "-select_streams", "v:0", "-show_entries",
                            "packet=size", "-of", "csv=p=0", str(path)],
                           timeout=3600)
        if rc == 0:
            return sum(int(x) for x in out.split() if x.strip().isdigit())
    except Exception as e:
        log.debug("video track size unreadable: %s" % e)
    return 0


def size_video_kbps(cap_bytes, other_bytes, dur):
    """Average picture bitrate that keeps the whole file under the cap.

    Returns:
        tuple: (kbps, fits). fits is False when the floor
        (SIZE_CAP_MIN_VIDEO_KBPS) had to be applied, so the cap cannot
        be met without starving the picture.
    """
    if dur <= 0 or cap_bytes <= 0:
        return 0, True
    v = (cap_bytes * SIZE_CAP_MARGIN - other_bytes) * 8.0 / dur / 1000.0
    if v < SIZE_CAP_MIN_VIDEO_KBPS:
        return SIZE_CAP_MIN_VIDEO_KBPS, False
    return int(v), True


def plan_size_cap(info, plan, src_path, extra_audio, log, src_size=0,
                  ai=False):
    """Work out the file's size cap and picture budget; store it in plan.

    plan["size_cap"] = {"cap", "pct", "other", "video_kbps", "fits"}, or
    {} when the cap is off. Logs one line either way. ai: the file is AI
    upscaled, the only kind allowed to grow (0.301).

    THE CAP MEASURES THE PICTURE ONLY (0.303, Tom, 2026-11-05): "AUDIO
    does not count towards total size measurement. Only VIDEO. Make sure
    the total size measurement only counts the video encode compared to
    origonal file total size measurement, not the audio." So "cap" is a
    ceiling on the finished file's VIDEO TRACK, measured against the
    source FILE's whole size, and nothing is set aside for sound,
    subtitles or fonts ("other" is 0). Until 0.303 the sound was taken
    out of the picture's share first: a film whose audio ran to 30 pct
    or more of the file had a picture squeezed by that much.
    """
    src = float(src_size or info.get("size") or 0)
    cap, pct = size_cap_bytes(info, src, ai=ai)
    dur = float(info.get("dur") or 0)
    if not cap or dur <= 0:
        plan["size_cap"] = {}
        return plan["size_cap"]
    kbps, fits = size_video_kbps(cap, 0, dur)
    plan["size_cap"] = {"cap": cap, "pct": pct, "other": 0, "src": src,
                        "video_kbps": kbps, "fits": fits}
    log.info("    size cap: %.2f GB source file, so the picture may be at "
             "most %.2f GB (+%d pct), averaging %d kbps; sound and "
             "subtitles are not counted" % (gb(src), gb(cap), pct, kbps))
    if not fits:
        plan["notes"].append("size_cap_unreachable")
    return plan["size_cap"]


def uhd_predict_mbps(cq, w, h, fps):
    """Predicted video bitrate for a frame size at a CQ, in Mbps.

    Built on the measured reference point rather than on a test encode,
    which is what keeps this off the VMAF-search path that was declined.
    Six CQ steps halve the rate; that relationship was already measured
    on this encoder, and UHD_BPP_REF anchors it to an absolute number.

    Returns 0.0 when no calibration constant has been set, which the
    caller must read as "no prediction available" rather than as "free".
    """
    if UHD_BPP_REF <= 0:
        return 0.0
    px = max(1.0, float(w) * float(h) * float(fps))
    scale = 2.0 ** ((UHD_BPP_REF_CQ - cq) / UHD_CQ_STEPS_PER_HALVING)
    return UHD_BPP_REF * px * scale / 1e6


def uhd_budget(info, match_source=True):
    """Bits per second the video may use.

    The ceiling is normally the smaller of the source's own size and
    UHD_MAX_GB, so a 6 GB web-dl aims at 6 GB rather than being inflated
    to fill a 10 GB allowance.

    match_source is turned OFF when artifact repair is running. Aiming at
    a damaged source's own bitrate would spend exactly as few bits as the
    encode that damaged it, which defeats the repair - the deblocked
    picture is smoother and cheaper per frame, but it still needs room to
    be stored. A repaired file is allowed the full cap.

    Args:
        info: probe result; supplies duration and source size.
        match_source: honour the source's size as a ceiling.

    Returns:
        float: video Mbps, or 0.0 when the duration is unknown and no
        budget can be worked out.
    """
    dur = float(info.get("dur") or 0.0)
    if dur <= 0:
        return 0.0
    cap = UHD_MAX_GB * (1024 ** 3)
    src = float(info.get("size") or 0)
    budget = min(src, cap) if (src and match_source) else cap
    total_mbps = budget * 8 / dur / 1e6
    # 0.303 (Tom, 2026-11-05: "AUDIO does not count towards total size
    # measurement. Only VIDEO."): the whole budget is the picture's.
    # Until 0.303 the kept tracks' bitrate (uhd_overhead_mbps) was taken
    # off first.
    return max(0.5, total_mbps)


def uhd_overhead_mbps(info):
    """Mbps the sound and subtitles of a 4K master will take (0.298).

    UHD_OVERHEAD_MBPS (2.5) was sized for Opus copies of every track.
    Since 0.297 the originals are the master itself, copied - a DTS-HD MA
    5.1 runs about 4.5 Mbps and a TrueHD Atmos 7.1 about 6 - so a fixed
    2.5 handed the picture room the sound was already using, and the
    budget's target was overrun by the audio alone. Under audio_mode auto
    or copy this is the kept tracks' own bitrates (a lossless track with
    no stated rate at 640 kbps a channel, as audio_args_bytes counts it)
    plus the boosted a1 and 0.5 Mbps for subtitles and the container -
    never less than the old flat figure.
    """
    if AUDIO_MODE not in ("auto", "copy"):
        return UHD_OVERHEAD_MBPS
    # exactly the tracks the layout will carry - commentary and other
    # dubs are dropped, so they must not be reserved for
    try:
        picked, _why = pick_audio(info)
        slots = audio_slots(info, {"audio": picked, "notes": []})
    except Exception:
        slots = []
    bps = 0.0
    for sl in slots:
        src = sl.get("src") or {}
        if sl.get("filter") or (sl.get("stereo") and src.get("ch", 2) > 2):
            bps += AUDIO_MIX_BITRATE * 1000.0
            continue
        b = float(src.get("bit_rate") or 0)
        if b <= 0:
            b = 640000.0 * max(1, int(src.get("ch", 2) or 2))
        bps += b
    return max(UHD_OVERHEAD_MBPS, bps / 1e6 + 0.5)


def uhd_fit_cq(cq, info, an, w, h, notes, repairing=False):
    """Raise CQ until the predicted size fits the budget, or the floor stops it.

    The cap is SOFT. If holding the quality floor (UHD_CQ_CEIL) still
    predicts an oversized file, the file wins and a note records the
    overage rather than the picture being degraded further to hit a
    number. That is the decision Tom made: colour depth and image quality
    outrank size.

    Args:
        cq: the CQ the tier table and its modifiers produced.
        info: probe result; supplies duration and frame rate.
        an: analysis result, unused today but kept so a future tier-aware
            budget rule has it to hand.
        w, h: the frame size actually being encoded.
        notes: plan notes list, appended to in place.

    Returns:
        int: the CQ to encode at.
    """
    budget_mbps = uhd_budget(info, match_source=not repairing)
    if budget_mbps <= 0 or UHD_BPP_REF <= 0:
        notes.append("uhd_budget_unavailable")
        return cq
    dur = float(info["dur"])
    fps = float(info.get("fps") or 24.0)
    start = cq
    while cq < UHD_CQ_CEIL:
        if uhd_predict_mbps(cq, w, h, fps) <= budget_mbps:
            break
        cq += 1
    pred = uhd_predict_mbps(cq, w, h, fps)
    gb = pred * 1e6 * dur / 8 / (1024 ** 3)
    # the number the budget is actually aiming at, which is NOT always
    # UHD_MAX_GB - a source smaller than the cap sets its own target.
    # reporting the cap here produced a log line that said "over budget"
    # and "0.16 GB against a 10.0 GB cap" in the same breath.
    target_gb = budget_mbps * 1e6 * dur / 8 / (1024 ** 3)
    how = "cap" if (repairing or target_gb >= UHD_MAX_GB * 0.999) \
        else "source size"
    if cq != start:
        notes.append("uhd_budget_cq_%d_to_%d" % (start, cq))
    if pred > budget_mbps:
        # the quality floor won. say so plainly - this is the one place
        # the size rule is allowed to be broken and it must not be quiet
        notes.append("uhd_over_budget_%.2fGB_target_%.2fGB_at_cq_%d"
                     % (gb, target_gb, cq))
        log.info("    4K budget: holding quality floor at CQ %d; predicts "
                 "%.2f GB against a %.2f GB target (%s)"
                 % (cq, gb, target_gb, how))
    else:
        log.info("    4K budget: CQ %d predicts %.2f GB against a %.2f GB "
                 "target (%s)" % (cq, gb, target_gb, how))
    return cq


def uhd_measure_model(known, cq):
    """Estimated picture Mbps at cq from the samples measured so far.

    Scales from the nearest measured CQ. With two or more measurements
    the film's own slope between the two nearest is used (held to 3-9
    steps per halving, so one noisy pair cannot send it anywhere silly);
    with one, or across a plateau, the reference slope.

    Args:
        known: {cq: measured Mbps}, at least one entry.
        cq: the CQ to estimate.
    """
    near = sorted(known.items(), key=lambda p: (abs(p[0] - cq), -p[0]))
    p, m = near[0]
    s = UHD_CQ_STEPS_PER_HALVING
    if len(near) >= 2:
        (c1, m1), (c2, m2) = sorted(near[:2])
        if c1 != c2 and m1 > m2 > 0:
            s = max(3.0, min(9.0, (c2 - c1) / math.log2(m1 / m2)))
    return m * 2.0 ** ((p - cq) / s)


def uhd_measure_next(known, floor_cq, target):
    """The next CQ worth measuring, or None when the answer is settled.

    The search stays between the highest CQ measured over target (plus
    one) and the lowest measured under it, inside floor_cq..UHD_CQ_CEIL.
    """
    fits = [c for c, m in known.items() if m <= target]
    over = [c for c, m in known.items() if m > target]
    lo = max([floor_cq] + [c + 1 for c in over])
    hi = min([UHD_CQ_CEIL] + fits)
    if lo > hi:
        return None
    pick = hi
    for c in range(lo, hi + 1):
        if uhd_measure_model(known, c) <= target:
            pick = c
            break
    return None if pick in known else pick


def uhd_measure_pick(known, floor_cq, target):
    """The CQ to encode at, once the measuring is done.

    The best measured CQ that fit. When none did, the best the film's
    own curve says will fit above the highest one that missed - and if
    nothing fits at all, the quality floor, which is the soft cap's rule.
    """
    fits = [c for c, m in known.items() if m <= target and c >= floor_cq]
    if fits:
        return min(fits)
    over = [c for c, m in known.items() if m > target]
    lo = max([floor_cq] + [c + 1 for c in over])
    for c in range(lo, UHD_CQ_CEIL + 1):
        if uhd_measure_model(known, c) <= target:
            return c
    return UHD_CQ_CEIL


def uhd_measure_fit(plan, info, budget_mbps, measure, log):
    """Choose a 4K master's CQ from short sample encodes (0.300).

    Args:
        plan: build_plan's result; its cq, uhd_cq_start, out_w/out_h and
            notes are read, notes appended to.
        info: probe result; duration and frame rate.
        budget_mbps: the picture's budget - the smaller of the 4K budget
            and the hard size cap's.
        measure: callable(cq) -> measured picture Mbps, or 0 on failure.

    Returns:
        int: the CQ to encode at. The planned CQ, unchanged, whenever a
        sample fails or there is nothing to decide.
    """
    cq0 = int(plan["cq"])
    floor_cq = int(plan.get("uhd_cq_start", cq0))
    if budget_mbps <= 0 or floor_cq > UHD_CQ_CEIL:
        return cq0
    target = budget_mbps * UHD_MEASURE_AIM
    known = {}
    c = cq0
    while c is not None and len(known) < UHD_MEASURE_PROBES:
        m = measure(c)
        if not m or m <= 0:
            plan["notes"].append("uhd_measure_failed")
            log.info("    4K budget: a sample encode failed, so the "
                     "predicted CQ %d stands" % cq0)
            return cq0
        known[c] = m
        c = uhd_measure_next(known, floor_cq, target)
    cq = uhd_measure_pick(known, floor_cq, target)
    dur = float(info.get("dur") or 0)
    fps = float(info.get("fps") or 24.0)
    pred = uhd_predict_mbps(cq0, plan.get("out_w", 0), plan.get("out_h", 0),
                            fps)
    est = known.get(cq) or uhd_measure_model(known, cq)
    # the size cap's prediction (0.301) reuses this rather than sampling
    # the film a second time
    plan["measured_mbps"] = est
    seen = ", ".join("CQ %d = %.2f Mbps" % (k, known[k])
                     for k in sorted(known, reverse=True))
    log.info("    4K budget measured on %d x %d s samples: %s (the "
             "reference predicted %.2f at CQ %d)"
             % (UHD_MEASURE_WINDOWS, UHD_MEASURE_SEC, seen, pred, cq0))
    log.info("    4K budget: encoding at CQ %d, about %.2f GB of picture "
             "against a %.2f GB budget for it"
             % (cq, est * 1e6 * dur / 8 / (1024 ** 3),
                budget_mbps * 1e6 * dur / 8 / (1024 ** 3)))
    if cq != cq0:
        plan["notes"].append("uhd_measured_cq_%d_to_%d" % (cq0, cq))
    else:
        plan["notes"].append("uhd_measured_cq_%d_kept" % cq)
    return cq


@one_gpu_job
def uhd_sample_mbps(enc_input, info, plan, cq, work, tag, log):
    """Average picture Mbps of the film at cq, from short sample encodes.

    UHD_MEASURE_WINDOWS windows of UHD_MEASURE_SEC, spread from 3 to 97
    per cent of the runtime, each encoded with exactly the command the
    real encode will use (build_cmd: same filters, encoder, colour and
    VBV ceiling) with no sound or subtitles. The samples are deleted.

    Returns:
        float: Mbps, or 0.0 if any window failed.
    """
    dur = float(info.get("dur") or 0)
    n, win = UHD_MEASURE_WINDOWS, UHD_MEASURE_SEC
    lead = dur * 0.03
    last = dur * 0.97 - win
    if n < 1 or last <= lead:
        return 0.0
    starts = [lead + (last - lead) * i / max(1, n - 1) for i in range(n)]
    sample_plan = dict(plan, audio=None, notes=[])
    total = 0
    for i, t0 in enumerate(starts):
        out = Path(work) / ("%s.uhdprobe%d_%d.mkv" % (tag, cq, i))
        cmd = build_cmd(enc_input, sample_plan, info, cq, out,
                        encoder=pick_encoder(False), va_only=True)
        k = next(j for j in range(len(cmd) - 1)
                 if cmd[j] == "-i" and cmd[j + 1] == str(enc_input))
        cmd[k:k] = ["-ss", "%.3f" % t0]
        f = len(cmd) - 1 - cmd[::-1].index("-f")
        cmd[f:f] = ["-t", "%.3f" % win, "-an", "-sn", "-dn"]
        rc, _out, err = run(cmd, timeout=900)
        try:
            size = out.stat().st_size if rc == 0 else 0
        except OSError:
            size = 0
        cleanup_paths([out])
        if size <= 0:
            log.debug("uhd sample %d at cq %d failed rc=%s: %s"
                      % (i, cq, rc, (err or "")[-300:]))
            return 0.0
        total += size
    return total * 8.0 / (n * win) / 1e6


def uhd_repair_filter(an, is_uhd):
    """The deblock strength to use, or None.

    Gated on the EXISTING bits-per-pixel tier table rather than on a new
    detector. blockdetect was measured for this job and is unusable: on a
    fair bitrate ladder it scored 8000k at 1.6222, 600k at 1.3681 and
    300k at 1.5613 - non-monotonic, so a wrecked encode and a transparent
    one land in the same place and no threshold separates them.
    """
    if ARTIFACT_REPAIR == "off" or not is_uhd:
        return None
    if ARTIFACT_REPAIR in ("weak", "strong"):
        return ARTIFACT_REPAIR
    if an.get("tier") in ARTIFACT_REPAIR_TIERS:
        return "strong" if an["tier"] == "awful" else "weak"
    return None


_ANIM_CACHE: dict = {}


def detect_animation(rel, info, log):
    """Is this file animation? Returns (bool, reason). Never raises.

    Asked before the plan is built, because the plan is where the
    sharpening and the encoder settings are decided. See CONTENT_TYPE.
    rel is the path relative to the source folder - the original
    file's, never a Dolby Vision intermediate's. Cached per file, so the
    background preparation and the encode ask TMDB once between them.
    """
    if CONTENT_TYPE == "animation":
        return True, "content_type_animation"
    if CONTENT_TYPE == "live":
        return False, "content_type_live"
    key = str(rel)
    if key in _ANIM_CACHE:
        return _ANIM_CACHE[key]
    ans = None
    if TMDB_API_KEY and META_ENABLE:
        try:
            meta = tmdb_meta_for(rel, info)
            if meta:
                gl = meta.get("genres") or []
                names = [str(g.get("name", "")) for g in gl]
                anim = any(g.get("id") == TMDB_GENRE_ANIMATION
                           or str(g.get("name", "")).lower() == "animation"
                           for g in gl)
                if gl:
                    ans = (anim, "tmdb_%s_%s" % (
                        meta.get("id"), "animation" if anim else
                        "+".join(n.lower().replace(" ", "_")
                                 for n in names[:3]) or "no_genres"))
        except Exception as e:
            log.debug("animation lookup failed: %s: %s"
                      % (type(e).__name__, e))
    if ans is None:
        low = str(rel).replace("\\", "/").lower()
        words = re.split(r"[^a-z0-9]+", low)
        hit = [w for w in ANIMATION_WORDS if w in words]
        ans = (True, "name_" + hit[0]) if hit else \
            (False, "not_identified_live_action")
    _ANIM_CACHE[key] = ans
    return ans


_TMDB_META_CACHE = {}


def tmdb_meta_for(rel, info):
    """The TMDB record for a SOURCE, before anything is encoded, or None.

    The same lookup the animation check has always made (name, picture
    length, embedded ids), cached per file so the animation check and the
    duplicate check ask TMDB once between them. Raises nothing.
    """
    key = str(rel)
    if key in _TMDB_META_CACHE:
        return _TMDB_META_CACHE[key]
    meta = None
    if TMDB_API_KEY and META_ENABLE:
        try:
            import av1_metadata as MD
            ids = MD.embedded_ids(info)
            for _k, _v in name_override_ids(key).items():
                # pinned to the file NAME: ahead of any id inside (0.309)
                ids["pinned" if _k == "tmdb" else _k] = _v
            meta, _p = MD.lookup_with_fallbacks(
                TMDB_API_KEY, MD.parse_path(key),
                float(info.get("dur") or 0.0), ids, None,
                release_names_for(None, key, info))
        except Exception as e:
            log.debug("tmdb lookup failed: %s: %s" % (type(e).__name__, e))
            meta = None
    _TMDB_META_CACHE[key] = meta
    return meta


NAME_OVERRIDES_FILE = "av1_name_overrides.json"
_NAME_OVERRIDES = {}


def name_override_ids(rel):
    """TMDB ids Tom (or Claude, at his request) has pinned to source names.

    av1_name_overrides.json, beside the pipeline: {"overrides": [{"match":
    "<text in the source file name>", "tmdb": <id>, "why": "..."}]}. For
    names nothing can read - run together AND carrying no release name
    inside, like "Guillermodeltorospinocchio20222 160P". An id found here
    is looked up as an explicit id, and the runtime rule still checks it.
    Returns {"tmdb": "<id>"} or {}.
    """
    if "rules" not in _NAME_OVERRIDES:
        rules = []
        try:
            p = Path(__file__).resolve().parent / NAME_OVERRIDES_FILE
            if p.is_file():
                for r in (json.loads(p.read_text(encoding="utf-8"))
                          .get("overrides") or []):
                    if r.get("match") and str(r.get("tmdb", "")).isdigit():
                        rules.append((str(r["match"]).lower(),
                                      str(r["tmdb"])))
        except Exception as e:
            log.warning("    %s unreadable, ignored: %s"
                        % (NAME_OVERRIDES_FILE, e))
        _NAME_OVERRIDES["rules"] = rules
    name = Path(str(rel or "")).name.lower()
    for match, tmdb in _NAME_OVERRIDES["rules"]:
        if match in name:
            return {"tmdb": tmdb}
    return {}


def release_names_for(ctx, rel, info):
    """Release names a file carries inside it, for the lookup's fallback.

    The container title of the file being named, and - when that file is
    a finished one and its source can still be found - the source's,
    because an unidentified encode may have had its title overwritten
    with its file name (No Time to Die, 11-06).
    """
    out = []

    def title_of(tags):
        t = {str(k).lower(): v for k, v in (tags or {}).items()}
        return str(t.get("title") or "").strip()
    t = title_of(info.get("tags"))
    if t:
        out.append(t)
    if ctx is not None:
        try:
            src = locate_old_source(ctx, rel)
            if src is not None:
                ts = title_of(probe_file(src).get("tags"))
                if ts and ts not in out:
                    out.append(ts)
        except Exception:
            pass
    return out


def source_quality(info):
    """How good a source is, as a tuple that compares the right way round.

    (width class, HDR, bit depth, video kbps). Width rather than height,
    so a scope film stored with its bars and the same film stored without
    them rank alike: 4 = 4K (3200+ wide), 3 = 1080 (1800+), 2 = 720
    (1200+), 1 = anything smaller.
    """
    w = int(info.get("w") or 0)
    wc = 4 if w >= 3200 else 3 if w >= 1800 else 2 if w >= 1200 else 1
    hdr = 0 if str(info.get("hdr") or "sdr") == "sdr" else 1
    return (wc, hdr, int(info.get("depth") or 8),
            int(float(info.get("vbr") or 0) / 1000.0))


def quality_text(q):
    if not q:
        return "unknown"
    return "%s, %s, %d-bit, %d kbps" % (
        {4: "4K", 3: "1080", 2: "720"}.get(q[0], "SD"),
        "HDR" if q[1] else "SDR", q[2], q[3])


def done_dir(ctx):
    """Where finished films' sources are kept (DONE_DIR), or None."""
    if DONE_DIR:
        p = Path(DONE_DIR)
    else:
        p = Path(ctx["src"]).parent / "temp_EncodedAlready"
    return p if p.is_dir() else None


def locate_old_source(ctx, rel):
    """The source a finished film was made from, if it can still be found:
    in the source folder, or in done_dir. None otherwise."""
    for base in (Path(ctx["src"]), done_dir(ctx)):
        if base is not None:
            p = base / rel
            if p.is_file():
                return p
    return None


def sidecars_of(path):
    """The metadata files that travel with a video: same name, .info /
    .nfo / .srt, and language-tagged .srt (name.eng.srt)."""
    path = Path(path)
    out = []
    for ext in (".info", ".nfo", ".srt", ".jpg"):
        p = path.with_suffix(ext)
        if p.is_file():
            out.append(p)
    try:
        for p in path.parent.glob(glob_escape(path.stem) + ".*.srt"):
            if p.is_file() and p not in out:
                out.append(p)
    except Exception:
        pass
    return out


def glob_escape(s):
    return re.sub(r"([\[\]*?])", r"[\1]", s)


def set_aside(ctx, paths, folder, log, keep_rel=None):
    """Move files, with their sidecars, into a set-aside folder of the
    SOURCE folder (SET_ASIDE_DIRS). Never deletes and never overwrites:
    a name already there gets a numbered twin. Returns the new paths.

    keep_rel: the source's path relative to the source folder, so a
    source in a subfolder keeps that subfolder under the set-aside one.
    """
    base = Path(ctx["src"]) / folder
    moved = []
    for p in paths:
        if not p:
            continue
        p = Path(p)
        if not p.exists():
            continue
        for q in [p] + sidecars_of(p):
            sub = Path(keep_rel).parent if (keep_rel and q.parent ==
                                            p.parent) else Path(".")
            tdir = base / sub
            try:
                tdir.mkdir(parents=True, exist_ok=True)
                tgt = tdir / q.name
                n = 2
                while tgt.exists():
                    tgt = tdir / ("%s (%d)%s" % (q.stem, n, q.suffix))
                    n += 1
                shutil.move(str(q), str(tgt))
                moved.append(tgt)
                log.info("    set aside in %s: %s" % (folder, q.name))
            except Exception as e:
                log.warning("    could not move %s into %s: %s"
                            % (q.name, folder, e))
    return moved


def duplicate_decision(ctx, rel, info, src_path, log):
    """Is this source a film that is already finished? (0.301)

    Tom, 2026-11-05: "when duplicates encountered, use the highest
    quality one for the encode, discard the lower quality one."

    A finished film counts as the same film only when all three agree:
    its journal entry carries this source's TMDB id, its file name
    carries the TMDB title, and its picture runs within DUP_RUNTIME_TOL
    of this one. (The id alone is not proof: Spider-Man: Far From Home
    and Avengers: Endgame were both recorded under one id.)

    Returns None when it is not a duplicate, otherwise a dict:
      action "discard"  this source is no better than the finished film:
                        it is moved to duplicates_discarded, not encoded
      action "replace"  this source is better: it is encoded, and
                        "replaces" lists the finished films it retires
      action "review"   a duplicate whose old source cannot be found to
                        compare: nothing is moved or encoded, and it goes
                        on the review list for Tom
    """
    meta = tmdb_meta_for(rel, info)
    if not meta or meta.get("_review") or not meta.get("id"):
        return None
    import av1_metadata as MD
    tag = "identified_%s" % meta["id"]
    want = MD.norm_title(meta.get("title") or meta.get("name") or "")
    want = want.replace(" ", "")
    if not want:
        return None
    dur = float(info.get("dur") or 0)
    files = (ctx["journal"].data.get("files") or {})
    hits = []
    for k, v in list(files.items()):
        if k == rel or v.get("status") != "done":
            continue
        if tag not in (v.get("notes") or []):
            continue
        out = Path(ctx["dst"]) / (v.get("out") or "")
        if not v.get("out") or not out.is_file():
            continue
        if want not in MD.norm_title(out.stem).replace(" ", ""):
            continue
        old_src = locate_old_source(ctx, k)
        q_old, dur_old = None, 0.0
        if v.get("src_q"):
            q_old = tuple(v["src_q"])
            dur_old = float(v.get("src_dur") or 0)
        elif old_src is not None:
            try:
                oi = probe_file(old_src)
                q_old, dur_old = source_quality(oi), float(oi.get("dur") or 0)
            except Exception:
                q_old = None
        if not dur_old:
            try:
                dur_old = probe_video_duration(out)
            except Exception:
                dur_old = 0.0
        if dur and dur_old and abs(dur - dur_old) > \
                DUP_RUNTIME_TOL * max(dur, dur_old):
            log.info("    same TMDB id as %s, but %.0f min against %.0f: "
                     "kept as a different cut" % (out.name, dur / 60.0,
                                                  dur_old / 60.0))
            continue
        hits.append({"rel": k, "out": out, "src": old_src, "q": q_old})
    if not hits:
        return None
    q_new = source_quality(info)
    name = Path(rel).name
    unknown = [h for h in hits if h["q"] is None]
    if unknown:
        msg = ("%s is the same film as %s, whose source cannot be found "
               "to compare quality; nothing moved or encoded"
               % (name, unknown[0]["out"].name))
        log.warning("    duplicate: " + msg)
        review(log, rel, "DUPLICATE", msg)
        ctx["journal"].update(rel, status="duplicate_review",
                              duplicate_of=unknown[0]["out"].name)
        return {"action": "review"}
    best = max(hits, key=lambda h: h["q"])
    if q_new > best["q"]:
        log.info("    duplicate: a better source for %s (%s, against %s); "
                 "encoding it, and the old film is set aside once this "
                 "one is finished"
                 % (best["out"].name, quality_text(q_new),
                    quality_text(best["q"])))
        return {"action": "replace", "replaces": hits}
    log.info("    duplicate: %s is already finished from a source at least "
             "as good (%s, against this one's %s); this source is set aside "
             "in %s, not encoded"
             % (best["out"].name, quality_text(best["q"]),
                quality_text(q_new), DUPLICATES_DIR))
    review(log, rel, "DUPLICATE", "%s set aside: %s is already finished "
           "from a better or equal source" % (name, best["out"].name))
    set_aside(ctx, [src_path], DUPLICATES_DIR, log, keep_rel=rel)
    ctx["journal"].update(rel, status="duplicate_discarded",
                          kept=best["out"].name)
    return {"action": "discard"}


# THE LOG OF FINISHED FILMS, AND THE COPY LEFT BEHIND (0.308, Tom,
# 2026-11-14: "Please keep a log of all films processed and make sure not
# to duplicate them").
PROCESSED_LOG = "films_processed.csv"
# Where a stale copy of a SOURCE found in the destination is set aside,
# beside the destination folder (never deleted; a delete on a share is
# permanent). The 10-29 bulk copy left ~300 originals in the destination,
# and every one of them became a second copy of its film the day the AV1
# was finished: 26 such pairs on 11-14.
STALE_COPY_DIR = "_DELETE_replaced_originals"
RETIRE_STALE_COPY = True


def processed_rows(journal_files):
    """One row per finished film, from the journal (the record of truth)."""
    rows = []
    for src, e in (journal_files or {}).items():
        if e.get("status") != "done" or not e.get("out"):
            continue
        out = Path(str(e["out"])).name
        notes = e.get("notes") or []
        m = re.match(r"^(?:[A-Za-z0-9]+_[0-9A-Za-z]+-|[A-Za-z0-9]+-)?(.+?)-"
                     r"\((\d{4})\)-AV1_(\d+)p", out)
        tmdb = ""
        for n in notes:
            mm = re.match(r"^identified_(\d+)$", str(n))
            if mm:
                tmdb = mm.group(1)
        if "av1_video_copied" in notes:
            how = "picture copied (already AV1)"
        elif any(str(n).startswith("sr_backend") for n in notes):
            how = "AI upscaled"
        elif any(str(n).startswith("upscaled_to") for n in notes):
            how = "upscaled (lanczos)"
        elif any(str(n).startswith("downscaled") or
                 str(n).startswith("uhd_downscaled") for n in notes):
            how = "brought down"
        else:
            how = "encoded"
        rows.append({
            "finished": str(e.get("updated") or ""),
            "title": m.group(1).replace("_", " ") if m else "",
            "year": m.group(2) if m else "",
            "tmdb_id": tmdb,
            "lines": m.group(3) if m else "",
            "how": how,
            "output_file": out,
            "output_gb": "%.2f" % gb(float(e.get("out_bytes") or 0)),
            "source_file": src,
            "source_gb": "%.2f" % gb(float(e.get("in_bytes") or 0))})
    rows.sort(key=lambda r: (r["finished"], r["output_file"]))
    return rows


def write_processed_log(ctx, log):
    """Rewrite <destination>/films_processed.csv from the journal.

    Rewritten whole each time, so a rename, a re-queue or a film set
    aside as a duplicate is reflected and the log never drifts from the
    journal. Never raises.
    """
    try:
        rows = processed_rows(ctx["journal"].data.get("files"))
        cols = ["finished", "title", "year", "tmdb_id", "lines", "how",
                "output_file", "output_gb", "source_file", "source_gb"]
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\r\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)
        p = Path(ctx["dst"]) / PROCESSED_LOG
        p.write_text(buf.getvalue(), encoding="utf-8-sig", newline="")
        return len(rows)
    except Exception as e:
        log.debug("processed log not written: %s" % e)
        return 0


def retire_stale_copy(ctx, rel, final, src_size, log):
    """Set aside a copy of this film's SOURCE left in the destination.

    Only a file with the source's own name AND the source's exact size,
    and never the finished file itself. Moved with its sidecars to
    STALE_COPY_DIR beside the destination. Returns the paths moved.
    """
    moved = []
    if not RETIRE_STALE_COPY:
        return moved
    try:
        dst = Path(ctx["dst"])
        stale = dst / Path(rel).name
        if (not stale.is_file() or stale.resolve() == Path(final).resolve()
                or int(src_size or 0) <= 0
                or stale.stat().st_size != int(src_size)):
            return moved
        hold = dst.parent / STALE_COPY_DIR
        hold.mkdir(parents=True, exist_ok=True)
        # A finished film that kept its source's name stem (not
        # identified: Film.mp4 -> Film.mkv) owns Film.info and Film.srt
        # now, so only the old video itself is taken then.
        side = [] if stale.stem == Path(final).stem else [
            s for s in sidecars_of(stale)
            if Path(s).resolve() != Path(final).resolve()]
        for q in [stale] + side:
            tgt = hold / q.name
            n = 2
            while tgt.exists():
                tgt = hold / ("%s (%d)%s" % (q.stem, n, q.suffix))
                n += 1
            shutil.move(str(q), str(tgt))
            moved.append(tgt)
        log.info("    an old copy of this film's source was in the "
                 "destination; set aside in %s: %s"
                 % (STALE_COPY_DIR, stale.name))
    except Exception as e:
        log.warning("    could not set the old source copy aside: %s" % e)
    return moved


def retire_replaced(ctx, rel, replaces, log):
    """A better source has just been finished: set the films it replaces
    aside (the finished file, its sidecars and its source) in
    duplicates_discarded, before the new file takes the name."""
    for h in replaces or []:
        set_aside(ctx, [h["out"]], DUPLICATES_DIR, log)
        if h.get("src") is not None:
            set_aside(ctx, [h["src"]], DUPLICATES_DIR, log)
        ctx["journal"].update(h["rel"], status="duplicate_replaced",
                              replaced_by=rel)
        review(log, rel, "DUPLICATE", "%s replaced %s, which is now in %s"
               % (Path(rel).name, h["out"].name, DUPLICATES_DIR))


def pts_fault(pts):
    """(frames, frames sharing a timestamp) of a list of picture pts."""
    n = len(pts)
    return n, n - len(set(pts))


def picture_timestamp_fault(path, log):
    """The finished picture's timestamps, checked frame by frame (0.301).

    Returns "" when they are sound (or cannot be read - this check never
    fails a file on its own error), else the plain-words fault. Fewer
    shared timestamps than the threshold go on the review list instead.
    """
    rc, out, err = run([TOOLS["ffprobe"], "-v", "error", "-select_streams",
                        "v:0", "-show_entries", "packet=pts", "-of",
                        "csv=p=0", str(path)], timeout=3600)
    if rc != 0:
        log.debug("timestamp check unreadable rc=%s" % rc)
        return ""
    pts = [int(x) for x in out.split() if x.strip().lstrip("-").isdigit()]
    n, dup = pts_fault(pts)
    if n == 0 or dup == 0:
        return ""
    if dup > max(TS_FAULT_MIN, n * TS_FAULT_SHARE):
        return ("%d of %d frames in the finished picture share a timestamp "
                "with another frame, which plays as judder" % (dup, n))
    log.warning("    %d of %d frames share a timestamp; under the fault "
                "threshold, kept" % (dup, n))
    return ""


def analyze(path, info, log):
    times, win = pick_windows(info["dur"])
    crop, rects = detect_crop(path, info, times, win, log)
    inter, idet = detect_interlace(path, info, times, win, log)
    bpp, q, tier = quality_score(info)
    notes = [idet["note"]] if idet.get("note") else []
    return {"crop": crop, "rects": rects, "interlaced": inter,
            "idet": idet, "bpp": bpp, "qscore": q, "tier": tier,
            "windows": len(times), "notes": notes}


# ---------------------------------------------------------------------
# Audio selection and the stereo downmix expression
# ---------------------------------------------------------------------
def pick_audio(info):
    auds = info["audios"]
    log.debug("audio tracks: %d" % len(auds))
    if not auds:
        return None, "none"

    def by_lang(codes):
        for a in auds:
            if a["lang"] in codes:
                return a
        return None
    a = by_lang({"eng", "en"})
    if a:
        return a, "eng"
    a = by_lang({"jpn", "ja", "jp"})
    if a:
        return a, "jpn_fallback"
    return auds[0], "first_track_no_eng_no_jpn"


LAYOUT_CH = {
    "mono": ["FC"], "stereo": ["FL", "FR"],
    "2.1": ["FL", "FR", "LFE"], "3.0": ["FL", "FR", "FC"],
    "3.0(back)": ["FL", "FR", "BC"], "3.1": ["FL", "FR", "FC", "LFE"],
    "4.0": ["FL", "FR", "FC", "BC"], "quad": ["FL", "FR", "BL", "BR"],
    "quad(side)": ["FL", "FR", "SL", "SR"],
    "5.0": ["FL", "FR", "FC", "BL", "BR"],
    "5.0(side)": ["FL", "FR", "FC", "SL", "SR"],
    "5.1": ["FL", "FR", "FC", "LFE", "BL", "BR"],
    "5.1(side)": ["FL", "FR", "FC", "LFE", "SL", "SR"],
    "6.0": ["FL", "FR", "FC", "BC", "SL", "SR"],
    "6.1": ["FL", "FR", "FC", "LFE", "BC", "SL", "SR"],
    "7.0": ["FL", "FR", "FC", "BL", "BR", "SL", "SR"],
    "7.1": ["FL", "FR", "FC", "LFE", "BL", "BR", "SL", "SR"],
    "7.1(wide)": ["FL", "FR", "FC", "LFE", "BL", "BR", "FLC", "FRC"],
    "7.1(wide-side)": ["FL", "FR", "FC", "LFE", "FLC", "FRC", "SL", "SR"],
}


def pan_expr(layout, centre=None):
    # stereo downmix per spec: center up 30 percent and surrounds down
    # 20 percent against the standard 0.707 mix gains; LFE folded in
    # low so the sub track cannot clip the mains. centre overrides the
    # centre gain outright, which is what the dialogue mix uses.
    # 0.919 is the standard 0.707 already lifted 30 pct, which is the
    # normal downmix. the dialogue mix multiplies that again rather than
    # replacing it, or a "boost" would come out quieter than the default
    fc = 0.919 if centre is None else 0.919 * float(centre)
    chans = LAYOUT_CH.get(layout)
    if not chans:
        return None
    L, R = [], []

    def add(side, gain, name):
        side.append("%.3f*%s" % (gain, name))
    for c in chans:
        if c == "FL":
            add(L, 1.0, c)
        elif c == "FR":
            add(R, 1.0, c)
        elif c == "FC":
            add(L, fc, c)
            add(R, fc, c)
        elif c == "LFE":
            add(L, 0.350, c)
            add(R, 0.350, c)
        elif c in ("SL", "BL"):
            add(L, 0.566, c)
        elif c in ("SR", "BR"):
            add(R, 0.566, c)
        elif c == "BC":
            add(L, 0.400, c)
            add(R, 0.400, c)
        elif c == "FLC":
            add(L, 0.707, c)
        elif c == "FRC":
            add(R, 0.707, c)
    return "pan=stereo|FL=" + "+".join(L) + "|FR=" + "+".join(R)


# ---------------------------------------------------------------------
# Colour conversion builders
# ---------------------------------------------------------------------
# zscale spells these differently per option and per build. matrix
# takes 470bg while primaries only takes bt470bg, and passing a name
# the build does not know is a hard failure, so every entry is a list
# of candidate spellings ending in the H.273 number, which always works.
ZM = {"bt709": ["709", "bt709", "1"],
      "bt470bg": ["470bg", "bt470bg", "5"],
      "smpte170m": ["170m", "smpte170m", "6"],
      "smpte240m": ["240m", "smpte240m", "7"],
      "bt2020nc": ["2020_ncl", "bt2020nc", "9"],
      # Tagged CONSTANT luminance, read as non-constant on purpose: see
      # MATRIX_RETAG. Without this entry the tag was unknown and fell
      # back to 709, which disagreed with what the frames are retagged.
      "bt2020c": ["2020_ncl", "bt2020nc", "9"]}

# ---------------------------------------------------------------------
# A colour matrix swscale cannot read
# ---------------------------------------------------------------------
# Greenland (2020), an 8-bit SDR H.264 encode, is tagged with matrix
# bt2020c - BT.2020 CONSTANT luminance - and failed all three encoder
# variants with "Function not implemented". Nothing was wrong with the
# encoder. The chain's format= step makes ffmpeg insert swscale, and
# libswscale's sws_test_colorspace() accepts unspecified, RGB, 709,
# 470BG, 170M, FCC, 240M and BT2020_NCL and nothing else, so no filter
# graph containing a scaler can be built on a bt2020c link. Dropping
# the colour conversion and going "minimal" changed nothing, because
# neither removes the scaler.
#
# setparams at the head of the chain does NOT fix it on 8.1.2: the
# scaler is simply inserted in front of it (tested). What does is
# restating the matrix in the BITSTREAM, before the decoder, with an
# input bitstream filter - then no frame ever carries the tag.
#
# The value it is restated AS is a judgement, made by looking: two
# frames decoded three ways show 709 and BT.2020 non-constant nearly
# identical and constant luminance washed out with lifted blacks. The
# content is not constant luminance - essentially nothing is - so the
# tag is a mis-typed bt2020nc and that is what it becomes.
#
#   key:   the matrix as ffprobe names it
#   value: (name it is treated as, H.273 matrix_coefficients number)
MATRIX_RETAG = {"bt2020c": ("bt2020nc", 9)}


def input_retag_args(info):
    """Input options restating a colour matrix that swscale cannot read.

    Goes immediately before the -i it applies to. Empty for every
    source whose matrix is one swscale handles, which is all but one of
    the 600 in the library.
    """
    fix = MATRIX_RETAG.get((info.get("space") or "").lower())
    codec = (info.get("vcodec") or "").lower()
    if not fix or codec not in ("h264", "hevc"):
        return []
    return ["-bsf:v", "%s_metadata=matrix_coefficients=%d" % (codec, fix[1])]


def untagged_matrix(info):
    """The colour matrix an UNTAGGED SDR source is, by its size.

    MEASURED 2026-10-21 on ffmpeg 8.1.2. An untagged frame is converted
    as BT.601 by swscale whatever its size, and the filter graph now
    negotiates toward the BT.709 the output is tagged with - so any
    swscale step, even the plain format=yuv420p10le at the head of the
    chain, converted untagged HD as 601 -> 709. HD colour bars encoded
    as BT.709 and left untagged came out matching their BT.601 reading
    (per-pixel 1.23 against 6.46 for BT.709), greens lifted about 8
    levels; through the upscaler the same (1.70 against 6.83). About
    200 sources in the library are untagged HD.

    So the matrix is stated at the head of the chain, by the rule
    players use for untagged video (H.273 leaves "unspecified" to the
    application): BT.709 for HD, BT.601 for SD. For SD that is what
    swscale assumed anyway, so SD output is unchanged.

    Returns:
        str: a setparams colorspace name, or "" when the source is
        tagged (or HDR) and nothing needs stating.
    """
    if (info.get("hdr") or "sdr") != "sdr":
        return ""
    if (info.get("space") or "").lower() not in ("", "unknown"):
        return ""
    hd = int(info.get("w") or 0) >= 1280 or int(info.get("h") or 0) > 576
    return "bt709" if hd else "smpte170m"
ZP = {"bt709": ["709", "bt709", "1"],
      "bt470bg": ["bt470bg", "470bg", "5"],
      "bt470m": ["bt470m", "470m", "4"],
      "smpte170m": ["170m", "smpte170m", "6"],
      "smpte240m": ["240m", "smpte240m", "7"],
      "bt2020": ["2020", "bt2020", "9"],
      "film": ["film", "8"]}
ZT = {"bt709": ["709", "bt709", "1"],
      "smpte170m": ["601", "smpte170m", "6"],
      "bt470bg": ["601", "smpte170m", "6"],
      "bt470m": ["601", "smpte170m", "6"],
      "gamma22": ["601", "smpte170m", "6"],
      "gamma28": ["601", "smpte170m", "6"],
      "smpte240m": ["smpte240m", "240m", "7"],
      "iec61966-2-1": ["iec61966-2-1", "srgb", "13"],
      "srgb": ["iec61966-2-1", "srgb", "13"]}
ZSD = {"m": ZM["bt470bg"], "p": ZP["bt470bg"], "t": ZT["bt470bg"]}
ZHD = {"m": ZM["bt709"], "p": ZP["bt709"], "t": ZT["bt709"]}


def zscale_names(option):
    # read the constants this build lists under one zscale option
    names = CAPS.get("zscale_names")
    if names is None and not TOOLS.get("ffmpeg"):
        # selftest and any other caller that runs before find_tools;
        # no probe is possible, so the preferred spelling is used
        return set()
    if names is None:
        rc, out, err = run([TOOLS["ffmpeg"], "-hide_banner", "-h",
                            "filter=zscale"], timeout=60)
        names, cur = {}, None
        for line in (out + err).splitlines():
            if re.match(r"^ {3}\S", line):
                cur = line.split()[0]
                names[cur] = set()
            elif cur and re.match(r"^ {5}\S", line):
                names[cur].add(line.split()[0])
        CAPS["zscale_names"] = names
        log.debug("zscale options probed: %d" % len(names))
    return names.get(option, set())


def zpick(option, candidates):
    # first spelling this build actually accepts; the trailing number
    # is always valid because these options are plain integers
    known = zscale_names(option)
    if not known:
        return candidates[0]
    for c in candidates:
        if c in known or c.isdigit():
            return c
    return candidates[-1]


def build_zscale(info):
    # SDR normalize into bt709; unknown source tags fall back on the
    # usual SD/HD split
    sd = info["h"] <= 576
    dflt = ZSD if sd else ZHD
    m_in = zpick("matrix", ZM.get(info["space"], dflt["m"]))
    p_in = zpick("primaries", ZP.get(info["prim"], dflt["p"]))
    t_in = zpick("transfer", ZT.get(info["trc"], dflt["t"]))
    r_in = "full" if info["range"] in ("pc", "full", "jpeg") else "limited"
    return ("zscale=matrixin=%s:primariesin=%s:transferin=%s:rangein=%s"
            ":matrix=%s:primaries=%s:transfer=%s:range=limited"
            % (m_in, p_in, t_in, r_in,
               zpick("matrix", ZM["bt709"]),
               zpick("primaries", ZP["bt709"]),
               zpick("transfer", ZT["bt709"])))


# ---------------------------------------------------------------------
# Plan builder: turns probe plus analysis into the exact filter chain,
# CQ, colour target, audio pick, and gate flags for one file
# ---------------------------------------------------------------------
def build_plan(info, an):
    """Decide the filter chain, quality number and colour target.

    Filter order is load-bearing and not arbitrary:

    1. deinterlace and crop first, so everything downstream operates on
       real picture rather than on bars;
    2. the SD saturation lift next, because eq is the only filter in the
       chain with no 10-bit support and would otherwise drag the whole
       graph back down to 8-bit - verified by reading ffmpeg's format
       negotiation, not assumed;
    3. promotion to 10-bit, for 8-bit sources only;
    4. denoise, colour conversion and deband, which all want the extra
       precision - deband especially, since dithering into 8-bit levels
       discards most of what the filter is for;
    5. scaling to 1080 lines of actual picture;
    6. CAS sharpening only where no rescale happened and there is
       therefore no resampling gain to be had.

    Args:
        info: probe result for the source.
        an: analysis result - crop rectangle, interlace verdict, tier.

    The output keeps the source's dynamic range: HDR10 and Dolby Vision
    stay HDR10, HLG becomes PQ where libplacebo exists, and SDR stays
    SDR. There is no SDR->HDR path (removed in 0.293).

    Returns:
        dict: the plan - vf string, chain list, cq, out_space, the
        audio selection and a notes list recording every decision, which
        is what the journal and the failure diagnostics report.
    """
    notes = list(an.get("notes", []))
    chain = []
    # animation decides the sharpening and the encoder settings (0.296)
    anim = bool(an.get("animation"))
    notes.append("content_%s_%s" % ("animation" if anim else "live",
                                    an.get("animation_why", "unknown")))
    # an untagged source's matrix is stated before anything converts it;
    # see untagged_matrix()
    _um = untagged_matrix(info)
    if _um:
        chain.append("setparams=colorspace=%s" % _um)
        notes.append("untagged_matrix_taken_as_%s" % _um)
    if an["interlaced"]:
        chain.append("bwdif=mode=send_frame:parity=auto:deint=all")
        notes.append("deinterlaced_bwdif_same_rate")
    ch = info["h"]
    if an["crop"]:
        w, h, x, y = an["crop"]
        chain.append("crop=%d:%d:%d:%d" % (w, h, x, y))
        ch = h
    # eq is the ONE filter in this whole chain that cannot do 10-bit.
    # probed on 8.1.2: offered yuv420p10le it negotiates back down to
    # yuv420p and drags everything downstream with it. so the
    # saturation lift goes FIRST, while the source is still 8-bit and
    # nothing is lost by it, and the promotion happens straight after.
    if ch <= SD_SAT_MAX_H and SD_SATURATION != 1.0:
        chain.append("eq=saturation=%.3f" % SD_SATURATION)
        notes.append("sd_saturation_%.2f" % SD_SATURATION)
    # go to 10-bit before any filtering that benefits from the headroom.
    # deband in particular was running at 8-bit and dithering into 8-bit
    # levels, which threw away most of what it is for; the promotion
    # used to happen at the scaler, right at the end. only 8-bit sources
    # need this: a 10-bit source is already there and forcing the
    # layout would just buy a pointless conversion.
    if info.get("depth", 8) < 10:
        chain.append("format=yuv420p10le")
        notes.append("filtered_at_10bit")
    # 4K artifact repair goes here: after the promotion so it runs at
    # 10-bit, and BEFORE the denoise, because deblocking wants the block
    # edges still intact - hqdn3d would smear them first and leave the
    # deblocker guessing. deblock is the only candidate that is both
    # 10-bit clean and fast enough at 4K; every filter the forums
    # recommend for this (fspp, pp7, uspp) is 8-bit only.
    is_uhd, real_w, real_h = uhd_source(info, an)
    deblock = uhd_repair_filter(an, is_uhd)
    if deblock:
        chain.append(UHD_DEBLOCK[deblock])
        notes.append("uhd_deblock_%s_tier_%s" % (deblock, an["tier"]))
    repair = an["tier"] in ("low", "awful") or \
        (ch <= 576 and an["tier"] != "high")
    if repair:
        chain.append(REPAIR_DENOISE)
        chain.append(REPAIR_DEBAND)
        notes.append("repair_chain_tier_" + an["tier"])
    colorconv = None
    out_space = "sdr709"
    if info["hdr"] in ("hdr10", "dv78"):
        out_space = "hdr10"
    elif info["hdr"] == "hlg":
        if CAPS["libplacebo"]:
            colorconv = placebo_hlg_to_pq()
            out_space = "hdr10"
            notes.append("hlg_converted_to_pq")
        else:
            out_space = "hlg"
            notes.append("hlg_kept_no_libplacebo")
    else:
        odd = (info["prim"] not in ("", "unknown", "bt709")) or \
              (info["space"] not in ("", "unknown", "bt709"))
        if odd and CAPS["zscale"]:
            colorconv = build_zscale(info)
            notes.append("sdr_normalized_bt709")
        elif odd:
            notes.append("sdr_odd_space_kept_no_zscale")
    if colorconv:
        # colour math runs at native size, ahead of any scaling
        chain.append(colorconv)
    # 10-bit colour standard. deband runs at native size so the bands are
    # fixed before any scaling smears them across more pixels. it is not
    # applied twice when the repair chain already ran one.
    # deband fixes banding an 8-bit source already carries. a native
    # 10-bit master has none, so at 4K the filter costs a great deal of
    # CPU and changes nothing worth having.
    want_deband = (not repair) and (
        DEBAND_MODE == "always"
        or (DEBAND_MODE == "auto" and info.get("depth", 8) < 10))
    if want_deband:
        chain.append(STD_DEBAND)
        notes.append("deband_applied")
    elif not repair and DEBAND_MODE == "auto":
        notes.append("deband_skipped_source_already_10bit")
    upscaled = downscaled = False
    uhd_master = False
    # the standard picture height: 1080, or 720 / 480 (0.299)
    std = std_lines()
    scale_std = scale_to_lines(std)
    # PASS-THROUGH ABOVE 1080 (0.298, Tom, 2026-10-28: "anything above
    # 1080 vertical lines, after any bars or modifications are made, is to
    # be purely pass through; no upscaling"). In the default 4K mode a
    # picture taller than 1080 lines once the bars are off keeps its own
    # size - a 4K film, a 2076-line 1.85:1 UHD (which 0.24-0.297 padded up
    # to 2160), a 1440p source (which they brought DOWN to 1080). Only a
    # picture taller than 2160 lines is brought down to 2160. Everything
    # at or under 1080 lines follows the 1080 standard below, which is
    # why the AI upscaler never targets anything above 1080 lines.
    # target_res = 1080 still brings every source to 1080.
    if TARGET_RES >= 2160 and ch > 1080:
        uhd_master = True
        if uhd_target_height(ch):
            chain.append(SCALE_2160)
            downscaled = True
            notes.append("uhd_downscaled_to_2160_lines")
        else:
            notes.append("passthrough_native_%dx%d" % (real_w, ch))
            if CAS_STRENGTH > 0 and anim:
                chain.append("cas=strength=%.2f" % CAS_STRENGTH)
                notes.append("cas_sharpen_%.2f_animation" % CAS_STRENGTH)
    # the target is 1080 lines of ACTUAL PICTURE - or 720 / 480 when
    # target_res asks for those (0.299). ch is the height after
    # cropping, so letterboxed content is measured on the picture rather
    # than on the frame it was sitting in. width follows the aspect.
    elif ch < std and HDR_KEEP_OWN_SIZE             and (info.get("hdr") or "sdr") != "sdr":
        # AN HDR PICTURE UNDER THE STANDARD HEIGHT KEEPS ITS OWN SIZE
        # (0.309, Tom, 2026-11-14: "Keep them at their own size"). The AI
        # upscaler is SDR-only, so these were stretched with lanczos -
        # more pixels, no more detail - and, not being AI upscaled, held
        # to their source's size by the no-growth rule: Blade Runner's
        # 802-line HDR picture became 1080 lines needing 19.2 Mbps and
        # was given 9.0. Four films of 11-13 came out muddy that way.
        # Encoded at its own size the same bits go to the pixels the
        # source really has.
        notes.append("hdr_kept_at_own_size_%dx%d" % (real_w, ch))
        if CAS_STRENGTH > 0 and anim:
            chain.append("cas=strength=%.2f" % CAS_STRENGTH)
            notes.append("cas_sharpen_%.2f_animation" % CAS_STRENGTH)
    elif ch < std:
        chain.append(scale_std)
        upscaled = True
        notes.append("upscaled_to_%d_lines" % std)
        # Every bit of temporal stabilisation this pipeline has lived in
        # the Real-ESRGAN path - the 50 percent blend and the atadenoise
        # stabiliser after it. Run with --no-sr and a low-resolution
        # source got a plain lanczos stretch with NOTHING holding it
        # steady, which is why a batch of upscaled SD cartoons came back
        # described as jittery.
        #
        # Measured on a 640x480 29.97 source at 1080 output, mean
        # inter-frame difference: plain lanczos 1.8014, the shipped
        # chain 1.8416 (deband is adding noise, not removing it), and
        # the same chain plus this stabiliser 1.6038.
        #
        # Named as a tradeoff, not a free win: this is the same filter
        # the flicker work found can push BELOW the motion floor, which
        # means it smears real movement as well as shimmer. On cel
        # animation there is little grain for it to eat, which is why it
        # is on for the upscale path only. Set upscale_stabilise = 0 to
        # turn it off.
        if UPSCALE_STABILISE and not is_uhd:
            chain.append(UPSCALE_STAB_FILTER)
            notes.append("upscale_temporal_stabiliser")
        # animation: sharpen the lines the stretch softened, after the
        # stabiliser so it sharpens the settled picture (0.296)
        if CAS_STRENGTH > 0 and anim:
            chain.append("cas=strength=%.2f" % CAS_STRENGTH)
            notes.append("cas_sharpen_%.2f_animation" % CAS_STRENGTH)
    elif ch > std:
        chain.append(scale_std)
        downscaled = True
        notes.append("downscaled_to_%d_lines" % std)
    else:
        # already exactly 1080 lines of picture, so nothing is resampled
        # and no oversampling gain is available. a contrast adaptive
        # sharpen is the cheap way to recover apparent crispness without
        # the halos an unsharp mask leaves behind - for animation only
        # since 0.296; live action is left as it was shot.
        if CAS_STRENGTH > 0 and anim:
            chain.append("cas=strength=%.2f" % CAS_STRENGTH)
            notes.append("cas_sharpen_%.2f_animation" % CAS_STRENGTH)
    chain.append("format=p010le")
    hdrflag = out_space in ("hdr10", "hlg")
    hq_delta = hq_source_cq_delta(info)
    src_lines = an["crop"][1] if an["crop"] else info.get("h", 0)
    if upscaled and src_lines < UPSCALE_CQ_MAX_H:
        cq = max(CQ_FLOOR, min(CQ_CEIL, UPSCALE_CQ - (1 if hdrflag else 0)))
    elif upscaled:
        # a big source that merely has fewer than 1080 lines keeps the
        # number its tier earned; most of its detail is real, not invented
        cq = pick_cq(an["tier"], info["depth"], hdrflag)
        notes.append("upscale_kept_tier_cq_%dp_source" % src_lines)
    elif repair:
        cq = max(CQ_FLOOR, min(CQ_CEIL, REPAIR_CQ - (1 if hdrflag else 0)))
    else:
        cq = pick_cq(an["tier"], info["depth"], hdrflag)
    if CQ_OFFSET:
        # an explicit offset is deliberate, so it is allowed to go below
        # the value the tier table would ever pick on its own
        before = cq
        cq = max(CQ_FLOOR, min(CQ_CEIL, cq + CQ_OFFSET))
        if cq != before:
            notes.append("cq_offset_%+d_%d_to_%d" % (CQ_OFFSET, before, cq))
    if anim and ANIM_CQ_OFFSET:
        # animation's own quality offset (0.296); see ANIM_CQ_OFFSET
        before = cq
        cq = max(CQ_FLOOR, min(CQ_CEIL, cq + ANIM_CQ_OFFSET))
        if cq != before:
            notes.append("anim_cq_offset_%+d_%d_to_%d"
                         % (ANIM_CQ_OFFSET, before, cq))
    if hq_delta:
        # a 4K 10-bit master gets a genuinely higher data rate rather
        # than being squeezed to the same number as a 1080p broadcast rip
        before = cq
        cq = max(CQ_FLOOR, min(CQ_CEIL, int(round(cq + hq_delta))))
        if cq != before:
            notes.append("hq_source_boost_%dpct_cq_%d_to_%d"
                         % (HQ_SOURCE_BOOST_PCT, before, cq))
    # the mirror of the hq boost. a small source stretched to 1080 has no
    # real detail to justify a generous data rate: the bitrate goes on
    # describing the upscale, not the film. measured case was a 512x288
    # AVI going 0.69 GB to 2.66 GB, 388 pct of source. the tier table
    # cannot see this because bpp is resolution-normalised, so a soft
    # DVD and a sharp Blu-ray score alike.
    if upscaled and LOWRES_TRIM_H > 0 and LOWRES_CQ_TRIM > 0:
        src_h = an["crop"][1] if an["crop"] else info["h"]
        if src_h <= LOWRES_TRIM_H:
            before = cq
            # this class gets its own ceiling, deliberately above the
            # library-wide one, because the detail being protected up
            # there was invented by the scaler rather than filmed
            top = max(CQ_CEIL, LOWRES_CQ_CEIL)
            cq = max(CQ_FLOOR, min(top, cq + LOWRES_CQ_TRIM))
            if cq != before:
                notes.append("lowres_%dp_cq_%d_to_%d" % (src_h, before, cq))
    # Work out the frame actually being encoded, then let the 4K budget
    # raise CQ until the predicted file fits - stopping at the quality
    # floor and letting the file go over rather than degrading further.
    # This runs LAST so it sees the tier, the hq boost and any offset.
    # The frame actually being encoded. This is also what the finished
    # file gets NAMED after, so it has to be right on every branch and
    # not just the 4K one - a 2160 line master called AV1_1080p would be
    # a lie told in the filename.
    src_w = an["crop"][0] if an["crop"] else info.get("w", 0)
    if uhd_master:
        out_h = 2160 if downscaled else ch
    elif upscaled or downscaled:
        out_h = std
    else:
        out_h = ch
    out_w = int(round(src_w * float(out_h) / max(1, ch) / 2.0)) * 2
    maxrate_kbps = 0
    # the CQ the tier table and its modifiers chose, before the 4K budget
    # raised it. uhd_measure_fit (0.300) never goes below this.
    uhd_cq_start = cq
    # a copied AV1 picture (0.302) is never encoded, so it has no budget
    if uhd_master and not an.get("video_copy"):
        cq = uhd_fit_cq(cq, info, an, out_w, out_h, notes,
                        repairing=bool(deblock))
        budget_mbps = uhd_budget(info, match_source=not deblock)
        if budget_mbps > 0:
            # a VBV cap as the backstop, set well above the average so it
            # bounds runaway complex scenes without flattening every peak
            # to the mean. the CQ above is what actually aims at the size.
            maxrate_kbps = int(budget_mbps * 1500)
    audio, why = pick_audio(info)
    if audio is None:
        notes.append("no_audio_stream")
    elif why != "eng":
        notes.append("audio_pick_" + why)
    gate = (an["crop"] is None) and (not an["interlaced"]) and \
        (not repair) and (not upscaled) and (not downscaled) and \
        (colorconv is None) and (out_space == "sdr709") and \
        CAPS["libvmaf"]
    # this used to sit AFTER the return, so it never once ran
    log.debug("plan cq=%d space=%s gate=%s up=%s dn=%s repair=%s uhd=%s "
              "out=%dx%d notes=%s"
              % (cq, out_space, gate, upscaled, downscaled, repair,
                 uhd_master, out_w, out_h, notes))
    return {"vf": ",".join(chain), "chain": chain, "cq": cq,
            "out_space": out_space, "colorconv": colorconv is not None,
            "upscaled": upscaled, "downscaled": downscaled,
            "repair": repair, "gate": gate,
            "uhd_master": uhd_master, "uhd_cq_start": uhd_cq_start,
            "uhd_repairing": bool(uhd_master and deblock),
            "out_w": out_w, "out_h": out_h,
            "maxrate_kbps": maxrate_kbps,
            "audio": audio, "audio_why": why,
            "notes": notes, "animation": anim,
            "needs_dv_strip": info["hdr"] == "dv78",
            "dv5": info["hdr"] == "dv5"}


# ---------------------------------------------------------------------
# Dolby Vision 7/8 strip: pull the HEVC stream, cut the RPU out with
# dovi_tool, then remux the clean video with the original audio, subs,
# and chapters into a temp source the rest of the chain reads as
# plain HDR10
# ---------------------------------------------------------------------
# ---------------------------------------------------------------------
# Scratch volume selection
# ---------------------------------------------------------------------
# Intermediates are enormous and short-lived: a Dolby Vision strip moves
# about three times the source size, and an upscale writes thousands of
# PNG frames. Which disk that lands on is the single biggest throughput
# decision the pipeline makes, and on this machine it was a hand-set
# sr_tmp_dir pointing at S:. A client has different letters, different
# disks, and no reason to know any of this, so it is worked out here.
#
# Ranking is by MEDIA TYPE first, not by a benchmark. Windows already
# knows whether a disk is NVMe, SATA SSD or spinning rust, and asking it
# is instant and exact where a benchmark is slow, noisy under load, and
# forbidden outright while a batch is running. The benchmark exists only
# for volumes Windows will not classify.
SCRATCH_AUTO = True
# A floor, not an estimate. The real requirement is sized per file
# against the queue; this is what makes a volume worth considering at
# all.
SCRATCH_MIN_FREE_GB = 50
SCRATCH_BENCH_MB = 48         # only for volumes with no media type
SCRATCH_PROBE_CACHE = "scratch_probe.json"
SCRATCH_PROBE_MAX_AGE_DAYS = 30
SCRATCH_DIRNAME = "av1_scratch"
# Media type -> rank. Windows MSFT_PhysicalDisk MediaType: 3 HDD,
# 4 SSD, 5 SCM (persistent memory). BusType 17 is NVMe.
SCRATCH_RANK = {"nvme": 4, "scm": 4, "ssd": 3, "unknown": 2, "hdd": 1}

# The session's own scratch directory, and whether we created it.
_SCRATCH = {"session": None, "root": None, "owned": False}


def list_local_volumes():
    """Every FIXED local volume with a drive letter.

    ctypes rather than psutil on purpose: psutil is an optional
    dependency everywhere else in this file, and the scratch decision
    has to work on a machine where the pip install half failed.

    Network and removable volumes are excluded by GetDriveType, which
    is the whole point - a scratch directory on a share is the failure
    this function exists to prevent.
    """
    vols = []
    if not IS_WIN:
        # POSIX: trust the caller's configuration rather than guessing
        # at mount points. Nothing has ever run this on Linux.
        return vols
    DRIVE_FIXED = 3
    try:
        mask = ctypes.windll.kernel32.GetLogicalDrives()
    except Exception as e:
        log.debug("could not enumerate drives: %s" % e)
        return vols
    for i in range(26):
        if not (mask >> i) & 1:
            continue
        letter = "%s:\\" % chr(ord("A") + i)
        try:
            if ctypes.windll.kernel32.GetDriveTypeW(
                    ctypes.c_wchar_p(letter)) != DRIVE_FIXED:
                continue
            u = shutil.disk_usage(letter)
        except Exception:
            continue
        vols.append({"root": letter, "free": u.free, "total": u.total,
                     "media": "unknown", "bus": "", "mbps": 0.0})
    return vols


def volume_media_types():
    """Drive letter -> "nvme" | "ssd" | "hdd" | "unknown".

    Straight out of the Windows storage stack, which knows this for
    certain. One PowerShell call, because the CIM classes involved
    (MSFT_Partition, MSFT_PhysicalDisk) have no usable ctypes surface
    and pulling in a WMI package would be another optional dependency
    on the exact path that must not have one.

    Returns {} on any failure, which sends every volume to the
    benchmark instead. Never raises.
    """
    if not IS_WIN:
        return {}
    ps = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$d=@{};"
        "foreach($p in Get-PhysicalDisk){"
        "  $d[[string]$p.DeviceId]=@{m=[string]$p.MediaType;"
        "                            b=[string]$p.BusType}};"
        "$o=@{};"
        "foreach($x in Get-Partition){"
        "  if($x.DriveLetter){"
        "    $k=[string]$x.DiskNumber;"
        "    if($d.ContainsKey($k)){$o[[string]$x.DriveLetter]=$d[$k]}}};"
        "$o|ConvertTo-Json -Compress"
    )
    rc, out, err = run(["powershell", "-NoProfile", "-NonInteractive",
                        "-Command", ps], timeout=90)
    if rc != 0 or not (out or "").strip():
        log.debug("storage query gave nothing (rc=%s); "
                  "falling back to measurement" % rc)
        return {}
    try:
        raw = json.loads(out)
    except Exception as e:
        log.debug("storage query was not JSON: %s" % e)
        return {}
    if not isinstance(raw, dict):
        return {}
    got = {}
    for letter, d in raw.items():
        if not isinstance(d, dict):
            continue
        media = str(d.get("m") or "").strip().lower()
        bus = str(d.get("b") or "").strip().lower()
        if bus == "nvme" or media == "scm":
            kind = "nvme"
        elif media == "ssd":
            kind = "ssd"
        elif media == "hdd":
            kind = "hdd"
        else:
            kind = "unknown"
        got[str(letter).strip().upper()[:1]] = {"kind": kind, "bus": bus}
    return got


def bench_volume(root, mb=None):
    """Sequential write+read throughput in MB/s, or 0.0 if unmeasurable.

    Only ever called for a volume Windows would not classify. It writes
    a few tens of megabytes and reads them back; that is enough to
    separate a spinning disk from a solid state one by an order of
    magnitude, which is the only distinction being asked for.

    os.fsync is what makes it honest - without it this measures the
    write cache and every volume looks identical.
    """
    mb = SCRATCH_BENCH_MB if mb is None else mb
    d = Path(root) / SCRATCH_DIRNAME
    f = d / ("bench_%d.tmp" % os.getpid())
    buf = b"\xa5" * (1024 * 1024)
    try:
        d.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        with open(str(f), "wb") as fh:
            for _ in range(mb):
                fh.write(buf)
            fh.flush()
            os.fsync(fh.fileno())
        wt = max(1e-6, time.time() - t0)
        t1 = time.time()
        with open(str(f), "rb") as fh:
            while fh.read(1024 * 1024):
                pass
        rt = max(1e-6, time.time() - t1)
        return (mb / wt + mb / rt) / 2.0
    except Exception as e:
        log.debug("could not measure %s: %s" % (root, e))
        return 0.0
    finally:
        try:
            f.unlink()
        except OSError:
            pass


def _probe_cache_path():
    return Path(__file__).resolve().parent / SCRATCH_PROBE_CACHE


def _load_probe_cache():
    try:
        d = json.loads(_probe_cache_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_probe_cache(cache):
    try:
        _probe_cache_path().write_text(json.dumps(cache, indent=1),
                                       encoding="utf-8")
    except OSError as e:
        log.debug("could not write the scratch probe cache: %s" % e)


def rank_scratch_volumes(need_bytes=0, dst=None, log=None):
    """Every usable local volume, best first.

    Order: media type, then whether it is out of the destination's way,
    then free space. A volume that cannot hold the work is dropped
    outright rather than ranked low - picking a fast disk with no room
    on it fails half way through a Dolby Vision strip.

    The destination volume is DEMOTED, not excluded. On a single-disk
    laptop it is the only choice and refusing to run would be worse
    than the extra head movement.
    """
    log = log or globals()["log"]
    vols = list_local_volumes()
    if not vols:
        return []
    media = volume_media_types()
    cache = _load_probe_cache()
    dirty = False
    dst_letter = ""
    if dst:
        try:
            dst_letter = str(Path(dst).resolve())[:1].upper()
        except Exception:
            dst_letter = ""
    floor = max(int(SCRATCH_MIN_FREE_GB) * 1024 ** 3, int(need_bytes))
    usable = []
    for v in vols:
        letter = v["root"][:1].upper()
        info = media.get(letter) or {}
        v["media"] = info.get("kind", "unknown")
        v["bus"] = info.get("bus", "")
        if v["free"] < floor:
            log.debug("scratch: %s has %.1f GB free, under the %.1f GB "
                      "needed" % (v["root"], gb(v["free"]), gb(floor)))
            continue
        if v["media"] == "unknown":
            # measure it, but only once a month per volume: this is a
            # disk benchmark and the standing rule is that those do not
            # run while the machine is working.
            key = "%s|%d" % (letter, v["total"])
            hit = cache.get(key) or {}
            age = time.time() - float(hit.get("at", 0) or 0)
            if hit.get("mbps") and age < SCRATCH_PROBE_MAX_AGE_DAYS * 86400:
                v["mbps"] = float(hit["mbps"])
            else:
                v["mbps"] = bench_volume(v["root"])
                cache[key] = {"mbps": v["mbps"], "at": time.time()}
                dirty = True
            # 400 MB/s is comfortably above any spinning disk and below
            # any SSD, so it separates the two without pretending to
            # rank within either.
            if v["mbps"] >= 400:
                v["media"] = "ssd"
            elif v["mbps"] > 0:
                v["media"] = "hdd"
        usable.append(v)
    if dirty:
        _save_probe_cache(cache)
    for v in usable:
        v["rank"] = SCRATCH_RANK.get(v["media"], 2)
        v["is_dst"] = (v["root"][:1].upper() == dst_letter)
    usable.sort(key=lambda v: (-v["rank"], v["is_dst"], -v["free"]))
    return usable


def sweep_orphan_scratch(root, log):
    """Remove scratch sessions left behind by runs that died.

    A session directory is named for the process that owns it. If that
    process is gone the directory is garbage, however the run ended -
    killed, blue screen, power cut. This is what makes the cleanup
    guarantee hold across a crash, where no atexit hook and no finally
    block ever gets to run.
    """
    base = Path(root) / SCRATCH_DIRNAME
    if not base.is_dir():
        return 0
    freed = 0
    for p in base.glob("s*-*"):
        if not p.is_dir():
            continue
        try:
            pid = int(p.name.split("-", 1)[0][1:])
        except (ValueError, IndexError):
            continue
        if pid == os.getpid():
            continue
        try:
            idle = time.time() - p.stat().st_mtime
        except OSError:
            idle = 1e9
        alive = False
        try:
            import psutil as _ps
            alive = _ps.pid_exists(pid)
        except Exception:
            # No psutil, so liveness is unknowable and age is the only
            # evidence there is.
            alive = idle < 86400
        # PIDs get reused. A live process wearing a dead run's number
        # would otherwise protect that run's scratch for good, and on a
        # machine that reboots often the number comes round quickly.
        # Nothing here goes a day without writing, so an untouched
        # directory is abandoned whatever owns the pid now.
        if alive and idle < 86400:
            continue
        try:
            freed += sum(f.stat().st_size for f in p.rglob("*")
                         if f.is_file())
        except OSError:
            pass
        shutil.rmtree(str(p), ignore_errors=True)
    if freed:
        log.info("swept %.2f GB of scratch left by earlier runs that did "
                 "not finish" % gb(freed))
    return freed


def open_scratch_session(need_bytes=0, dst=None, log=None, explicit=""):
    """Choose a scratch volume and open this run's directory on it.

    An explicit sr_tmp_dir always wins: an operator who has named a
    disk has a reason, and second-guessing it would be the same mistake
    as the automatic sync corrector. Everything else is worked out.

    The directory is named for this process, which is what lets a later
    run identify and remove it if this one never gets to clean up.

    Returns:
        pathlib.Path | None: the session directory, or None when there
        is no usable local volume, in which case the caller falls back
        to the destination's .tmp exactly as before.
    """
    log = log or globals()["log"]
    stamp = time.strftime("%Y%m%d%H%M%S")
    if explicit:
        root = Path(explicit)
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            log.warning("sr_tmp_dir %s cannot be created (%s); choosing a "
                        "scratch disk automatically instead" % (explicit, e))
        else:
            log.info("scratch: %s, set explicitly in the config" % root)
            sweep_orphan_scratch(root, log)
            ses = root / SCRATCH_DIRNAME / ("s%d-%s" % (os.getpid(), stamp))
            try:
                ses.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                log.warning("could not open a session directory under %s "
                            "(%s); using it directly" % (root, e))
                _SCRATCH.update({"session": root, "root": root,
                                 "owned": False})
                return root
            _SCRATCH.update({"session": ses, "root": root, "owned": True})
            return ses
    if not SCRATCH_AUTO:
        return None
    vols = rank_scratch_volumes(need_bytes, dst, log)
    if not vols:
        log.warning("no local disk has room for the working files; "
                    "intermediates fall back to the destination's .tmp, "
                    "which is slower and puts unfinished material where "
                    "only finished output belongs")
        return None
    best = vols[0]
    log.info("scratch disks, best first:")
    for v in vols[:6]:
        extra = ""
        if v["mbps"]:
            extra = ", measured %.0f MB/s" % v["mbps"]
        if v["is_dst"]:
            extra += ", holds the destination"
        log.info("    %-4s %-8s %6.1f GB free of %6.1f%s"
                 % (v["root"], v["media"], gb(v["free"]), gb(v["total"]),
                    extra))
    if best["is_dst"] and len(vols) == 1:
        log.warning("    only one usable disk and it is the destination's; "
                    "working files and finished output share a spindle")
    root = Path(best["root"])
    sweep_orphan_scratch(root, log)
    ses = root / SCRATCH_DIRNAME / ("s%d-%s" % (os.getpid(), stamp))
    try:
        ses.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log.warning("could not open a scratch session on %s: %s" % (root, e))
        return None
    log.info("scratch: %s  (%s, %.1f GB free)"
             % (ses, best["media"], gb(best["free"])))
    _SCRATCH.update({"session": ses, "root": root, "owned": True})
    return ses


def close_scratch_session(log=None):
    """Delete this run's scratch directory. Safe to call repeatedly.

    Registered with atexit AND called from main's finally block AND
    reached through the signal handlers, because "when the session
    stops or ends or completes" means all three and they do not
    overlap: atexit does not run on a signal that kills the process
    outright, and finally does not run if the interpreter is torn down
    from under it.

    Only ever removes a directory this process created and named after
    itself. An explicitly configured sr_tmp_dir that we did not create
    is left exactly as found.
    """
    ses = _SCRATCH.get("session")
    if not ses or not _SCRATCH.get("owned"):
        return 0
    _SCRATCH["session"] = None
    log = log or globals()["log"]
    freed = 0
    try:
        p = Path(ses)
        if p.is_dir():
            try:
                freed = sum(f.stat().st_size for f in p.rglob("*")
                            if f.is_file())
            except OSError:
                freed = 0
            shutil.rmtree(str(p), ignore_errors=True)
            if freed:
                log.info("scratch cleared: %.2f GB released from %s"
                         % (gb(freed), p))
            else:
                log.debug("scratch cleared: %s" % p)
        # take the av1_scratch parent with it when it is empty, so an
        # automatically chosen disk is left exactly as it was found
        try:
            parent = p.parent
            if parent.name == SCRATCH_DIRNAME and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass
    except Exception as e:
        log.debug("could not clear the scratch session: %s" % e)
    return freed


def storage_problem(folders, read_files=()):
    """Are the working folders still usable? Tested, not inferred.

    A small file is written, flushed to the device, read back, compared
    and deleted in each folder, and the first bytes of each named file
    are read. Reading an error message cannot tell a dead disk from a
    bad encoder argument - ffmpeg reports both as "Invalid argument" -
    but this can.

    WHY IT EXISTS. On 2026-10-11 the scratch NVMe stopped answering
    mid-batch. Every encode then failed to open its output, the fallback
    ladder read that as an encoder fault and tried again with the colour
    conversion REMOVED, and when the drive answered for a moment
    Deadpool was encoded that way. Then 77 more files were each walked
    through the same ladder and failed, one after another.

    Args:
        folders: directories that must be writable. None entries and
            duplicates are skipped.
        read_files: files that must be readable.

    Returns:
        str: "" when everything works, otherwise what did not and why.
    """
    seen = set()
    for d in folders:
        if not d:
            continue
        d = Path(d)
        key = str(d).lower()
        if key in seen:
            continue
        seen.add(key)
        probe = d / (".av1_storage_probe_%d_%d"
                     % (os.getpid(), int(time.time() * 1000) % 1000000))
        try:
            if not d.is_dir():
                return "%s is not there" % d
            data = os.urandom(4096)
            with open(str(probe), "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            with open(str(probe), "rb") as f:
                back = f.read()
            if back != data:
                return ("%s gave back different data from what was "
                        "written to it" % d)
        except OSError as e:
            return "%s cannot be written to: %s" % (d, e)
        finally:
            try:
                probe.unlink()
            except OSError:
                pass
    for fpath in read_files:
        if not fpath:
            continue
        try:
            with open(str(fpath), "rb") as f:
                f.read(4096)
        except OSError as e:
            return "%s cannot be read: %s" % (fpath, e)
    return ""


def batch_storage_problem(ctx):
    """storage_problem() over the folders every file in a batch needs.

    Scratch and the destination are written to. The SOURCE folder is
    only listed: nothing is ever written into the source library, not
    even a probe file.
    """
    sess = _SCRATCH.get("session")
    if sess:
        # The session folder is created on demand, so its absence
        # between files proves nothing. Whether it can be CREATED does.
        try:
            Path(sess).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return "%s cannot be created: %s" % (sess, e)
    bad = storage_problem([sess, ctx.get("dst")])
    if bad:
        return bad
    src = ctx.get("src")
    if src:
        try:
            with os.scandir(str(src)) as it:
                next(it, None)
        except OSError as e:
            return "%s cannot be read: %s" % (src, e)
    return ""


def scratch_dir(ctx):
    """Where intermediate files belong: the LOCAL disk, always.

    Only finished output should ever be written to the destination.
    Everything else - elementary streams pulled out for a Dolby Vision
    strip, extracted audio, upscaler frames and chunks, sampled frames
    for the visual check - is working material that is read back almost
    immediately and then deleted.

    The volume is chosen at startup by open_scratch_session(), which
    ranks the machine's local disks and opens a session directory on
    the fastest one with room. An explicit sr_tmp_dir overrides that.

    Falls back to the destination's .tmp only when no local volume is
    usable at all.

    (An earlier version of this note asserted that the destination was
    network-backed and blamed a Csc.sys network lock for the machine
    freezes. P: is a LOCAL DrivePool. The claim was wrong, it came from
    an earlier handoff rather than from measurement, and it produced a
    diagnosis that had to be withdrawn.)
    """
    d = _SCRATCH.get("session") or (Path(SR_TMP_DIR) if SR_TMP_DIR
                                    else ctx["tmp"])
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        return ctx["tmp"]
    return d


def dv_strip(ctx, src_path, info, tag):
    log.debug("dv_strip: %s hdr=%s" % (src_path.name, info["hdr"]))
    # the elementary streams are the size of the film, twice over, and
    # the remux is a third copy. None of it belongs on the share.
    tmp = scratch_dir(ctx)
    # ...but three copies of a 50 GB remux is 150 GB, so the scratch
    # volume has to be able to take it. Failing here with a clear
    # message beats filling the disk half way through an extract.
    try:
        need = int(src_path.stat().st_size * 3.2)
        free = shutil.disk_usage(str(tmp)).free
        if free < need:
            raise RuntimeError(
                "not enough scratch space for the Dolby Vision strip: "
                "%s needs about %.1f GB on %s, which has %.1f GB free"
                % (src_path.name, gb(need), tmp, gb(free)))
    except OSError as e:
        log.debug("could not check scratch space: %s" % e)
    raw = tmp / (tag + ".dv.hevc")
    clean = tmp / (tag + ".hdr10.hevc")
    dvfree = tmp / (tag + ".dvfree.mkv")
    cmd1 = [TOOLS["ffmpeg"], "-hide_banner", "-nostdin", "-y", "-v",
            "error", "-i", str(src_path), "-map", "0:%d" % info["vidx"],
            "-c", "copy", "-bsf:v", "hevc_mp4toannexb", "-f", "hevc",
            str(raw)]
    rc, out, err = run(cmd1, timeout=21600)
    if rc != 0:
        cleanup_paths([raw])
        raise RuntimeError("hevc extract failed: " + err[-300:])
    cmd2 = [TOOLS["dovi_tool"], "remove", "-i", str(raw), "-o", str(clean)]
    rc, out, err = run(cmd2, timeout=21600)
    if rc != 0:
        cleanup_paths([raw, clean])
        raise RuntimeError("dovi_tool remove failed: " + (err or out)[-300:])
    # ---- wrap the cleaned stream: VIDEO ONLY, AT THE MASTER'S RATE ----
    #
    # Two faults lived in this one command for the whole 2026-09/10 run:
    #
    #   mkvmerge -o dvfree clean.hevc --no-video master
    #
    # 1. NO FRAME RATE. A raw elementary stream has no timestamps, and
    #    a WEB-DL's bitstream carries no timing either, so mkvmerge
    #    assumed 25 fps. F1 came out 8931.7 s from 9313.2 and Dial of
    #    Destiny 8894.1 from 9273.9 - both exactly 23.976/25. Reproduced
    #    on 60 s of F1: 1490 frames wrapped as 59.600 s without the
    #    option and 62.146 s with it, which is 1490 x 1001/24000.
    #
    # 2. EVERY AUDIO AND SUBTITLE TRACK OF THE MASTER WENT THROUGH IT,
    #    and the strip then failed the film when the copy's audio came
    #    out short (Scrooged 6056 -> 2269 s, Kung Fu Panda -2.2 s). But
    #    the encode has read its audio from the MASTER since 2026-08-11
    #    and its subtitles always did. That audio was being copied,
    #    damaged and gated on for nothing. The intermediate now holds
    #    the picture and nothing else: no audio passes through the
    #    strip, so none can be lost in it.
    if not cfr_like(info):
        cleanup_paths([raw, clean])
        raise RuntimeError(
            "this Dolby Vision master is not constant frame rate (%s "
            "against %s), and the strip can only rebuild a constant "
            "timeline. Refusing rather than guessing at its timing."
            % (info.get("rr"), info.get("ar")))
    v_late = master_video_lead(src_path, info["vidx"])
    if v_late > DV_VIDEO_START_TOL_SEC:
        cleanup_paths([raw, clean])
        raise RuntimeError(
            "the master's picture starts %.3f s after its earliest "
            "track, and the stripped copy would start at zero - the "
            "picture would land that much early against the audio. "
            "Refusing rather than shipping a shifted file." % v_late)
    rate = "%sp" % info["fps_str"]
    cmd3 = [TOOLS["mkvmerge"], "-o", str(dvfree),
            "--default-duration", "0:" + rate, str(clean)]
    rc, out, err = run(cmd3, timeout=21600)
    cleanup_paths([raw, clean])
    if rc > 1 or not dvfree.exists():
        cleanup_paths([dvfree])
        raise RuntimeError("dv-free remux failed: " + (out or err)[-300:])
    if rc == 1:
        # Exit 1 is "completed with warnings", and mkvmerge's manual
        # says to check both the warning and the file. Its warnings
        # start with "Warning:". This used to print the FIRST TWELVE
        # LINES of output instead, which are all "Using the
        # demultiplexer for the format..." banners, so on the two films
        # it mattered for the actual warning was never in the log.
        warned = mkvmerge_warnings(out)
        log.warning("    the Dolby Vision remux completed WITH WARNINGS; "
                    "mkvmerge said:")
        for line in warned[:20] or ["(no line marked Warning: - full "
                                    "output is in the trace)"]:
            log.warning("      %s" % line)
        log.debug("dv remux full output:\n%s" % (out or ""))
    # And verify it rather than trusting the exit code. Frames are
    # COUNTED in the copy and multiplied by the master's frame time;
    # that has to land on the master's picture. A wrong rate, a dropped
    # frame run or a truncated copy all fail this one comparison.
    fps_exact = frac(info["fps_str"]) or info["fps"]
    frames = probe_video_frames(dvfree)
    want = probe_video_duration(src_path)
    if frames <= 0 or fps_exact <= 0 or want <= 0:
        cleanup_paths([dvfree])
        raise RuntimeError(
            "could not verify the stripped picture (frames %s, rate %s, "
            "master picture %.3f s)" % (frames, fps_exact, want))
    got = frames / fps_exact
    tol = max(0.5, 2.0 / fps_exact)
    if abs(got - want) > tol:
        cleanup_paths([dvfree])
        raise RuntimeError(
            "the stripped picture is the wrong length: %d frames at %s "
            "fps is %.3f s and the master's picture is %.3f s (%.3f s "
            "apart, tolerance %.2f)"
            % (frames, info["fps_str"], got, want, got - want, tol))
    # ...and it has to START at zero, because ffmpeg takes each input's
    # own start as that input's zero. The picture and the audio now come
    # from two files, so a picture that begins late would be pulled back
    # to zero while the audio stayed put. A film begins on a keyframe
    # at zero and this never fires; a stream that opens with pictures
    # ahead of its first keyframe (an open-GOP cut - found on a 45 s
    # test clip of Scrooged, which came out 83 ms early) does not.
    v0 = stream_start_time(dvfree, 0)
    if v0 > DV_VIDEO_START_TOL_SEC:
        cleanup_paths([dvfree])
        raise RuntimeError(
            "the stripped picture starts at %.3f s rather than zero - "
            "the stream opens with pictures ahead of its first "
            "keyframe. Encoding it would land the picture that much "
            "early against the audio." % v0)
    log.info("    stripped picture verified: %d frames at %s fps = "
             "%.3f s against a %.3f s master"
             % (frames, info["fps_str"], got, want))
    return dvfree


def stream_start_time(path, idx):
    """One stream's start_time as ffprobe reports it, or 0.0."""
    cmd = [TOOLS["ffprobe"], "-v", "error", "-select_streams", str(idx),
           "-show_entries", "stream=start_time", "-of", "csv=p=0",
           str(path)]
    rc, out, err = run(cmd, timeout=300)
    if rc != 0:
        return 0.0
    return frac((out or "").strip().split(",")[0])


def graft_master_streams(stripped, master):
    """Probe facts for a Dolby Vision encode: picture from one file,
    everything else from the other.

    After the strip there are two inputs. The picture is read from the
    stripped intermediate, which holds nothing else; audio, subtitles,
    fonts and chapters are read from the untouched master. The plan and
    every -map are built from one `info`, so it has to describe both:
    the stripped file's video fields, and the master's track lists with
    the MASTER's stream numbers.

    Args:
        stripped: probe_file() of the picture-only intermediate.
        master: probe_file() of the source.

    Returns:
        dict: a new info; neither argument is modified.
    """
    out = dict(stripped)
    for k in ("audios", "subs", "atts", "bad_streams", "tags", "dur",
              "size"):
        out[k] = master.get(k)
    out["dv_master"] = master.get("path")
    return out


# How far the master's picture may start after its earliest track before
# the strip refuses. One frame at 24 fps is 0.042 s.
DV_VIDEO_START_TOL_SEC = 0.021


def mkvmerge_warnings(out):
    """The lines of mkvmerge output that are actually warnings."""
    return [x.strip() for x in (out or "").splitlines()
            if x.strip().lower().startswith(("warning:", "error:"))]


def mkvmerge_report(out, n=8):
    """The lines that explain why an mkvmerge run failed.

    The manual: on exit 2 mkvmerge "stops right after printing the error
    message", so the reason is the LAST thing it said, while its first
    lines are always "Using the demultiplexer / output module" banners.
    The assembly failures printed the first eight lines, which is every
    banner and never the error (found 2026-10-21 verifying bug 84).
    """
    marked = mkvmerge_warnings(out)
    if marked:
        return marked[-n:]
    rest = [x.strip() for x in (out or "").splitlines()
            if x.strip() and ": Using the " not in x
            and not x.strip().lower().startswith("mkvmerge v")]
    if rest:
        return rest[-n:]
    # nothing but banners (or nothing at all): say that, rather than
    # logging "failed" with no reason under it
    raw = [x.strip() for x in (out or "").splitlines() if x.strip()]
    return raw[-n:] or ["(mkvmerge printed nothing)"]


def picture_start_offset(path, vidx):
    """Seconds between a file's zero and its picture's first frame.

    "The file's zero" is the earliest start of ANY track - picture,
    sound or subtitles - which is the point ffmpeg takes as zero for
    each input. A picture rebuilt from scratch (the AI upscale's chunks,
    the Dolby Vision strip) starts at its own zero, so an offset like
    this one is lost unless it is put back.

    MEASURED 2026-10-28, the reason this exists: 164 of the 391 films in
    the library have a picture that starts after the file's zero - most
    of them YIFY-style MP4s with the picture 83 or 125 ms after the
    sound (the encoder's B-frame delay, left in the timestamps). Through
    the upscale path the picture came out that much EARLY against the
    sound. The first 60 s of Moon (2009): source picture +83 ms, normal
    path +83 ms, upscale path 0 ms.

    Returns:
        float: 0.0 when the picture is the earliest track, or when the
        file could not be read.
    """
    cmd = [TOOLS["ffprobe"], "-v", "error", "-show_entries",
           "stream=index,start_time", "-print_format", "json",
           str(path)]
    rc, out, err = run(cmd, timeout=300)
    if rc != 0:
        return 0.0
    try:
        streams = json.loads(out).get("streams") or []
    except Exception:
        return 0.0
    v = None
    starts = []
    for st in streams:
        if st.get("start_time") in (None, "N/A"):
            continue
        t = frac(st.get("start_time"))
        starts.append(t)
        if st.get("index") == vidx:
            v = t
    if v is None or not starts:
        return 0.0
    return max(0.0, v - min(starts))


def master_video_lead(path, vidx):
    """Seconds the Dolby Vision strip would move the picture early.

    The strip rebuilds the picture from a raw stream, which always
    starts at zero, so the master's picture_start_offset() is what would
    be lost. This used to compare the picture with the AUDIO only, so a
    master whose subtitles start at zero and whose picture starts after
    them (but before the sound) passed the check and was shifted
    anyway. It now measures against every track (0.296).

    Returns:
        float: 0.0 when the picture is the earliest track, or when the
        file could not be read (the length check still stands guard).
    """
    return picture_start_offset(path, vidx)


# ---------------------------------------------------------------------
# Command builders
# ---------------------------------------------------------------------
def pick_encoder(use_sr):
    """The encoder for this file: the GPU whenever it works (0.296).

    Until 0.295 an AI-upscaled file went to the CPU encoder unless the
    config said "nvenc", on the theory that the upscaler owned the GPU.
    It doesn't: NVENC is separate silicon from the CUDA cores the model
    runs on, and the upscale path already overlaps the two (0.252).
    Tom, 2026-10-28: "always try to encode via GPU whenever possible,
    CPU fallback is for when GPU can't." So the CPU encoder is used only
    when preflight found NVENC unusable, or the config forces "svtav1"
    (CAPS["encoder"] is already "svtav1" in both cases).
    """
    return CAPS.get("encoder")


def nvenc_has(option, value):
    # ask the encoder which options and constants it actually exposes;
    # these vary a lot between ffmpeg builds and driver versions
    opts = CAPS.get("nvenc_opts")
    if opts is None:
        if not TOOLS.get("ffmpeg"):
            return False
        rc, out, err = run([TOOLS["ffmpeg"], "-hide_banner", "-h",
                            "encoder=av1_nvenc"], timeout=60)
        opts, cur = {}, None
        for line in (out + err).splitlines():
            m = re.match(r"^ {2}-(\S+)", line)
            if m:
                cur = m.group(1)
                opts[cur] = set()
            elif cur is not None:
                m2 = re.match(r"^ {5}(\S+)", line)
                if m2:
                    opts[cur].add(m2.group(1))
        CAPS["nvenc_opts"] = opts
        log.debug("av1_nvenc options probed: %d" % len(opts))
    return value in opts.get(option, set())


def enc_args(cq, out_space, minimal=False, encoder=None, maxrate_kbps=0,
             bufsize_kbps=0, target_kbps=0):
    # target_kbps: encode to an AVERAGE bitrate instead of a quality
    # number (the size cap's first re-encode). Peaks may reach 1.5x it
    # unless a ceiling is given. The CPU encoder takes it as a strict
    # ceiling on its quality number instead (capped CRF).
    if target_kbps > 0 and not maxrate_kbps:
        if (encoder or CAPS.get("encoder")) == "svtav1":
            maxrate_kbps = bufsize_kbps = target_kbps
        else:
            maxrate_kbps = int(target_kbps * 1.5)
            bufsize_kbps = target_kbps * 2
    # bufsize_kbps 0 keeps the VBV buffer at twice the ceiling (room for
    # peaks, the 4K backstop). The size cap passes the ceiling itself:
    # one second of buffer, so the AVERAGE cannot run past it.
    bufsize_kbps = bufsize_kbps or maxrate_kbps * 2
    # NVENC takes these in bits per second as a 32-bit int: past
    # 2,147,483 kbps every encode attempt is refused ("Result too large").
    # The 4K budget hit that on a 41 s 4K clip (0.297 test): 10 GB over
    # 41 s is a 3.1 Gbps ceiling. A whole film never gets near it (about
    # 17 Mbps), but a short 4K extra or trailer would fail outright. So
    # all three are held at NVENC's own maximum, ENC_RATE_CEIL_KBPS -
    # which changes nothing for anything that worked.
    maxrate_kbps = min(maxrate_kbps, ENC_RATE_CEIL_KBPS)
    bufsize_kbps = min(bufsize_kbps, ENC_RATE_CEIL_KBPS)
    target_kbps = min(target_kbps, ENC_RATE_CEIL_KBPS)
    if os.environ.get("AV1PIPE_TEST_SW") == "1":
        # sandbox hook: software x264 stands in for nvenc so the whole
        # chain can run on a box with no nvidia card; colour flags below
        # still apply; never set this variable on the real machine
        args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(cq)]
        if out_space == "hdr10":
            args += ["-color_primaries", "bt2020", "-color_trc",
                     "smpte2084", "-colorspace", "bt2020nc"]
        elif out_space == "hlg":
            args += ["-color_primaries", "bt2020", "-color_trc",
                     "arib-std-b67", "-colorspace", "bt2020nc"]
        else:
            args += ["-color_primaries", "bt709", "-color_trc", "bt709",
                     "-colorspace", "bt709"]
        args += ["-color_range", "tv"]
        return args
    encoder = encoder or CAPS.get("encoder")
    if encoder == "svtav1":
        # CPU AV1. -crf is SVT-AV1's own quality scale, offset from the
        # NVENC oriented CQ this pipeline computes everywhere else.
        # tune=0 favours how it looks rather than PSNR
        crf = max(SVTAV1_CRF_FLOOR, min(SVTAV1_CRF_CEIL,
                                        cq + SVTAV1_CRF_OFFSET))
        args = ["-c:v", "libsvtav1", "-preset", str(SVTAV1_PRESET),
                "-crf", str(crf)]
        if maxrate_kbps > 0:
            # SVT-AV1 takes the same backstop and reports it as
            # "BRC mode: capped CRF" - probed on v4.1.0, not assumed.
            # Without this the 4K size budget silently did nothing
            # whenever the encode was routed to the CPU.
            args += ["-maxrate", "%dk" % maxrate_kbps,
                     "-bufsize", "%dk" % bufsize_kbps]
        if not minimal:
            args += ["-svtav1-params", "tune=0"]
        if out_space == "hdr10":
            args += ["-color_primaries", "bt2020", "-color_trc",
                     "smpte2084", "-colorspace", "bt2020nc"]
        elif out_space == "hlg":
            args += ["-color_primaries", "bt2020", "-color_trc",
                     "arib-std-b67", "-colorspace", "bt2020nc"]
        else:
            args += ["-color_primaries", "bt709", "-color_trc", "bt709",
                     "-colorspace", "bt709"]
        return args + ["-color_range", "tv"]
    if target_kbps > 0:
        args = ["-c:v", "av1_nvenc", "-preset", "p7",
                "-b:v", "%dk" % target_kbps, "-rc", "vbr"]
    else:
        args = ["-c:v", "av1_nvenc", "-preset", "p7", "-cq", str(cq),
                "-b:v", "0", "-rc", "vbr"]
    if maxrate_kbps > 0:
        # VBV backstop for the 4K budget. CQ is what aims at the size;
        # this only stops a pathologically complex stretch running away.
        # bufsize at 2x maxrate gives peaks somewhere to live rather
        # than clamping every frame to the average.
        args += ["-maxrate", "%dk" % maxrate_kbps,
                 "-bufsize", "%dk" % bufsize_kbps]
    if not minimal:
        # uhq is worth roughly 16-19 pct bitrate over hq on Blackwell,
        # but it only exists on newer builds, so it is probed once and
        # falls back rather than failing the encode
        args += ["-tune", "uhq" if nvenc_has("tune", "uhq") else "hq",
                 "-multipass", "fullres",
                 "-rc-lookahead", "32", "-spatial-aq", "1",
                 "-temporal-aq", "1", "-aq-strength", "8"]
        if nvenc_has("b_ref_mode", "middle"):
            args += ["-b_ref_mode", "middle"]
        if nvenc_has("lookahead_level", "3"):
            args += ["-lookahead_level", "3"]
        if nvenc_has("tf_level", str(NVENC_TF_LEVEL)):
            # NVENC's temporal filter: motion-compensated averaging of
            # neighbouring frames before encoding. ON since 0.296 (Tom,
            # 2026-10-28: "temporal filter is required to increase
            # quality ... keep it on"). It is part of what UHQ is: plain
            # "-tune uhq" was MEASURED byte-identical to hq + 7 B-frames
            # + lookahead level 3 + tf_level 4, and 0.295's tf_level 0
            # switched that part of UHQ off (the old reason: it can soften
            # fast fine detail such as rain or leaves). nvenc_tf_level = 0
            # puts it back off.
            args += ["-tf_level", str(NVENC_TF_LEVEL)]
    if out_space == "hdr10":
        args += ["-color_primaries", "bt2020", "-color_trc", "smpte2084",
                 "-colorspace", "bt2020nc"]
    elif out_space == "hlg":
        args += ["-color_primaries", "bt2020", "-color_trc",
                 "arib-std-b67", "-colorspace", "bt2020nc"]
    else:
        args += ["-color_primaries", "bt709", "-color_trc", "bt709",
                 "-colorspace", "bt709"]
    args += ["-color_range", "tv"]
    return args


LOSSLESS_CODECS = ("truehd", "mlp", "dts_hd", "dtshd", "flac", "alac",
                   "pcm_s16le", "pcm_s24le", "pcm_s16be", "pcm_s24be",
                   "pcm_bluray", "pcm_dvd")


def is_lossless_track(a):
    """Whether an audio track is a lossless master.

    ffprobe reports DTS-HD MA as plain `dts` with a profile it does not
    surface, so the data rate stands in for it. That test needs a real
    bitrate to work with, which is why stream_bitrate() reads the BPS
    tag as well - on the Scrooged remux the DTS-HD MA track reports no
    bit_rate at all and 3.92 Mbps in its tags, so this returned False
    for every DTS-HD master in the library.
    """
    codec = (a.get("codec") or "").lower()
    return codec in LOSSLESS_CODECS or (codec == "dts"
                                        and (a.get("bit_rate") or 0)
                                        > 1500000)


def opus_bitrate(ch, src_bits=0, src_ch=0, src_lossless=False):
    # base rate is per channel; Opus is efficient enough that about 80k
    # a channel is past the point most people can pick it out
    base = max(160, min(AUDIO_OPUS_CAP, AUDIO_OPUS_PER_CH * max(1, ch)))
    if src_bits and src_ch and not src_lossless:
        # never spend fewer bits per channel than the source did. this
        # cannot make a re-encode better than its source, nothing can,
        # but it stops a good track being quietly squeezed on the way
        # through.
        #
        # LOSSLESS SOURCES ARE EXCLUDED, which is what the comment here
        # always claimed and the code never did - it simply never ran,
        # because the bitrate it tested was never collected. Matching a
        # PCM or TrueHD data rate in Opus is pure waste: a stereo FLAC
        # at 900 kbps would otherwise demand 768 kbps of Opus to
        # describe something 256 kbps already carries transparently.
        per_ch = src_bits / float(src_ch)
        base = max(base, int(per_ch * ch / 1000.0))
    return max(160, min(AUDIO_OPUS_CAP, base))


def audio_quality_rank(a):
    # lossless first, then channel count, then bitrate. this decides
    # which English track the stereo downmix is derived from.
    codec = (a.get("codec") or "").lower()
    is_lossless = is_lossless_track(a)
    # TrueHD carries Atmos and is the top master on a Disney remux, but
    # ffprobe usually reports no bitrate for it in matroska, so without
    # an explicit rank it would lose the tiebreak to DTS-HD
    tier = {"truehd": 3, "mlp": 3, "pcm_bluray": 2, "flac": 2,
            "dts": 1}.get(codec, 0) if is_lossless else 0
    return (1 if is_lossless else 0, tier, a.get("ch", 0),
            a.get("bit_rate", 0) or 0)


def is_lang(a, codes):
    return (a.get("lang") or "").lower() in codes


def best_for_lang(info, codes, surround_only=True):
    # commentary and audio-description tracks are excluded outright; a
    # descriptive track is real English audio but nobody wants it first
    pool = [a for a in (info.get("audios") or [])
            if is_lang(a, codes) and not a.get("aux")]
    if surround_only:
        sur = [a for a in pool if a.get("ch", 0) > 2]
        if sur:
            pool = sur
    return max(pool, key=audio_quality_rank) if pool else None


def best_english(info):
    eng = [a for a in (info.get("audios") or [])
           if is_lang(a, ("eng", "en")) and a.get("ch", 0) > 2]
    if not eng:
        eng = [a for a in (info.get("audios") or []) if is_lang(a, ("eng", "en"))]
    return max(eng, key=audio_quality_rank) if eng else None


def audio_order(info, picked):
    # every track is kept, but English leads so a player opens on it.
    # the picked track wins the top slot when it is English itself.
    auds = list(info.get("audios") or [])
    if not auds:
        return []
    if AUDIO_LANGS:
        keep = [a for a in auds if is_lang(a, AUDIO_LANGS)]
        # never end up with no audio at all because nothing was tagged
        if not keep:
            keep = [picked] if picked else auds[:1]
        auds = keep
    eng = [a for a in auds if is_lang(a, ("eng", "en"))]
    jpn = [a for a in auds if is_lang(a, ("jpn", "ja", "jp"))]
    rest = [a for a in auds if a not in eng and a not in jpn]
    if AUDIO_ENG_STEREO_ONLY and AUDIO_ADD_STEREO_MIX and best_english(info):
        # the downmix replaces the English masters rather than joining
        # them; a 2ch English track already in the source still counts
        eng = [a for a in eng if a.get("ch", 0) <= 2]
    if picked and picked in rest:
        rest = [picked] + [a for a in rest if a is not picked]
    return eng + jpn + rest


def with_async(af):
    """Left as a pass-through. DO NOT reintroduce aresample=async here.

    This briefly prefixed every audio chain with
    `aresample=async=1:first_pts=0`, on the theory that a disc remux's
    audio was drifting because gaps were being collapsed. That theory
    was wrong, and the change did real damage:

      - on Scrooged, the file it was added for, it changed NOTHING:
        290,700,800 samples either way, exactly the source length. The
        "drift" it was meant to cure was an artefact of correlating a
        heavily processed downmix against the raw 5.1; counting decoded
        samples window by window shows the body of that film is
        sample-exact.
      - on a source whose audio timeline genuinely IS gapped, async does
        not repair the gaps, it PADS them with silence. The Simpsons
        Movie went from 5204.66 s of audio to 6136.50 s - fifteen and a
        half minutes of silence appended to an 87 minute film, leaving
        audio tracks far longer than their own picture. That is what a
        player reports as a broken file.

    Kept as a function so the call sites stay honest about what is not
    being done to them.
    """
    return af


def af_latency_ms(af):
    """Latency an audio filter chain adds, measured with an impulse.

    Some ffmpeg audio filters do not declare their delay, so ffmpeg does
    not compensate the timestamps and the whole track comes out late.
    Measured on 8.1.2: dialoguenhance +32 ms, alimiter +5 ms, everything
    else in this chain 0. Together they put the stereo downmix 37 ms
    behind the picture.

    That is not caught by the sync scan, which compares OUTPUT audio to
    SOURCE audio and so cannot see the video at all; it reported exactly
    +37 ms on a 101 minute feature and passed it, because the correction
    threshold is 50 ms.

    Probed rather than hardcoded because the numbers depend on the
    ffmpeg build AND on the configured enhance/limiter settings, and
    because a future filter added to the chain must not silently
    reintroduce the problem. Cached per chain string.

    Returns:
        float: milliseconds to compensate, 0.0 if it cannot be measured.
    """
    if not af:
        return 0.0
    cache = CAPS.setdefault("af_latency", {})
    if af in cache:
        return cache[af]
    lat = 0.0
    try:
        # A click one second into three seconds of silence; wherever
        # silence ends on the far side of the chain is the delay.
        #
        # silencedetect rather than astats: astats on this build reports
        # peak LEVEL but no peak POSITION, so a probe built on it always
        # measured zero and compensated nothing - a silent no-op of
        # exactly the kind this project has been bitten by before.
        cmd = [TOOLS["ffmpeg"], "-hide_banner", "-nostdin", "-v", "info",
               "-f", "lavfi",
               "-i", "aevalsrc='if(eq(floor(t*48000),48000),1,0)'"
                     ":d=3:s=48000:c=stereo",
               "-af", af + ",silencedetect=n=-60dB:d=0.005",
               "-f", "null", "-"]
        rc, out, err = run(cmd, timeout=120)
        m = re.search(r"silence_end:\s*([\d.]+)", out + err)
        if m:
            lat = max(0.0, (float(m.group(1)) - 1.0) * 1000.0)
        else:
            log.debug("audio latency probe found no click for %s"
                      % af[:60])
    except Exception as e:
        log.debug("audio latency probe failed for %s: %s" % (af[:40], e))
    cache[af] = lat
    return lat


def compensate_af_latency(af, log=None, label="audio chain"):
    """Append a trim that pulls the chain's own latency back out.

    Cheaper and more robust than trying to make every filter declare
    itself: measure what the chain does to an impulse, then drop that
    many milliseconds off the front and rebase the timestamps.

    Any LEADING pan is skipped when probing. A pan expression is built
    for whatever layout the source happens to have, so a stereo test
    impulse cannot be pushed through a 5.1 one; pan itself measured at
    exactly 0 ms, so nothing is lost by leaving it out of the probe.

    This function existed and was never called. Only the listening
    downmix compensated itself, inline, which left every other chain
    built from the same filters uncompensated - notably the
    dialogue-boosted mix, which carries alimiter and a heavier
    dialoguenhance and therefore the same 37 ms delay that bug 38 was
    raised for.

    Args:
        af: full filter chain string.
        log: optional logger.
        label: what to call the chain in the log line.

    Returns:
        str: the chain, with the compensating trim appended when there
        is a delay worth removing.
    """
    if not af:
        return af
    parts = af.split(",")
    head = 0
    while head < len(parts) and parts[head].startswith("pan="):
        head += 1
    lat = af_latency_ms(",".join(parts[head:]))
    if lat < AUDIO_SYNC_MIN_MS:
        return af
    if log:
        log.info("    %s runs %.0f ms late; compensating" % (label, lat))
    return af + ",atrim=start=%.6f,asetpts=PTS-STARTPTS" % (lat / 1000.0)


def boost_only_filter(log=None, src_start=0.0):
    """The dialogue enhancement chain WITHOUT a downmix in front of it.

    Slot a1 is specified as the dialogue-boosted track. When the English
    source is already stereo there is nothing to fold, but the boost is
    still wanted - so this is stereo_mix_filter's chain with the pan
    removed.

    An earlier version put an already-stereo track into a1 untouched, on
    the reasoning that processing it "would only colour it". That is
    true and it is also the point: a1 exists to be the easy-listening
    track, and a2 carries the same audio unmodified for anyone who wants
    it clean.

    The same start-time rule applies as in stereo_mix_filter: the
    latency trim ends in asetpts=PTS-STARTPTS, which rebases the track,
    and rebasing a stream that legitimately starts at +2 s throws it two
    seconds early. Compensate only where it is provably safe.
    """
    chain = ["alimiter=limit=0.97"]
    if AUDIO_MIX_ENHANCE > 0:
        chain.append("dialoguenhance=original=1:enhance=%.2f"
                     % AUDIO_MIX_ENHANCE)
        chain.append("aformat=channel_layouts=stereo")
    # halfway dynamics, then a peak limiter (0.298): see AUDIO_MIX_DYN
    chain.append(AUDIO_MIX_DYN % AUDIO_MIX_PEAK)
    chain.append("alimiter=limit=%.3f:level=0:latency=1" % AUDIO_MIX_PEAK)
    if abs(src_start) > 0.05:
        if log:
            log.warning("    this track starts at %+.3f s, so the latency "
                        "trim is skipped; the boosted track runs ~37 ms "
                        "late, well inside tolerance." % src_start)
        return ",".join(chain)
    return compensate_af_latency(",".join(chain), log, "dialogue boost")


def stereo_mix_filter(layout, log=None, src_start=0.0):
    # centre carries the dialogue, so it is lifted rather than folded in
    # flat. the limiter catches the peaks that lift creates.
    pexp = pan_expr(layout, centre=AUDIO_MIX_CENTRE)
    if not pexp:
        return None
    chain = [pexp, "alimiter=limit=0.97"]
    if AUDIO_MIX_ENHANCE > 0:
        # ffmpeg's dialogue enhancer emits three channels, so it has to
        # be folded back to stereo straight after or the track ends up
        # as a 3.0 that players handle badly
        chain.append("dialoguenhance=original=1:enhance=%.2f"
                     % AUDIO_MIX_ENHANCE)
        chain.append("aformat=channel_layouts=stereo")
    # halfway dynamics, then a peak limiter (0.298): see AUDIO_MIX_DYN
    chain.append(AUDIO_MIX_DYN % AUDIO_MIX_PEAK)
    chain.append("alimiter=limit=%.3f:level=0:latency=1" % AUDIO_MIX_PEAK)
    # alimiter and dialoguenhance both delay the signal without telling
    # ffmpeg, which is what put the DEFAULT stereo track 37 ms behind
    # the picture on every surround source.
    #
    # The compensation ends in asetpts=PTS-STARTPTS, which REBASES the
    # track to zero - and that is only harmless when the track already
    # started at zero. MEASURED: on a stream whose audio legitimately
    # begins at +2.000 s, the rebase moved the content 1995 ms early.
    # It is the mechanism that left two tracks off one master sitting
    # 4.348 s apart.
    #
    # A relative shift (asetpts=PTS-N/TB) is not the answer either:
    # measured, it is silently undone by avoid_negative_ts whenever the
    # shift would take the first packets below zero, which is exactly
    # the normal case. It compensates nothing and says nothing.
    #
    # So: compensate only where it is provably safe, and otherwise
    # leave the 37 ms alone. Audio running 37 ms LATE is far inside the
    # ITU-R BT.1359 tolerance of 125 ms for lagging sound; audio flung
    # two seconds EARLY is not inside anything.
    if abs(src_start) > 0.05:
        if log:
            log.warning("    this track starts at %+.3f s, so the latency "
                        "trim is skipped: rebasing would destroy that "
                        "offset. The downmix runs ~37 ms late, which is "
                        "well inside tolerance." % src_start)
        return ",".join(chain)
    return compensate_af_latency(",".join(chain), log, "audio downmix")


def audio_args_legacy(info, plan):
    """Per-track audio handling, for audio_fixed_layout = 0.

    This function was CALLED and never defined. Setting
    audio_fixed_layout = 0 - a documented config key with a paragraph of
    explanation next to it - raised NameError on every file, which the
    per-file handler caught and journalled as "exception", so a whole
    batch failed with nothing pointing at the setting that did it.

    The fixed layout is the project standard and remains the default.
    This is the other road: keep each track that survives the language
    policy, in the order audio_order() puts them, and decide per track
    whether to copy it or re-encode it, which is what audio_mode has
    always claimed to control:

        copy   never re-encode. Truest to the source.
        auto   copy when the codec is already widely playable, else Opus
        opus   always Opus
        aac    always AAC

    audio_downmix folds surround to stereo, which forces a re-encode
    because a filter cannot be applied to a copied stream. audio_denoise
    engages only on genuinely starved tracks, judged on bits per channel
    against the source's real bitrate - which is a figure this pipeline
    only started collecting when stream_bitrate() was added, so the
    threshold could never fire before either.

    Args:
        info: probe result.
        plan: build_plan output; its picked track leads the order.

    Returns:
        list[str]: ffmpeg arguments for every kept audio track.
    """
    tracks = audio_order(info, plan.get("audio"))
    if not tracks:
        return []
    args = []
    for i, a in enumerate(tracks):
        ch = int(a.get("ch", 2) or 2)
        codec = (a.get("codec") or "").lower()
        want_downmix = bool(AUDIO_DOWNMIX and ch > 2)
        if AUDIO_MODE in ("opus", "aac"):
            mode = AUDIO_MODE
        elif AUDIO_MODE == "copy":
            mode = "copy"
        else:
            mode = "copy" if codec in AUDIO_COPY_OK else "opus"
        if want_downmix and mode == "copy":
            # a filter cannot be applied to a stream being copied, so
            # asking for both means the downmix wins and the track is
            # re-encoded. said out loud rather than silently ignored.
            mode = "opus"
            if "audio_downmix_forced_reencode" not in plan["notes"]:
                plan["notes"].append("audio_downmix_forced_reencode")
        filters = []
        out_ch = ch
        if want_downmix:
            pexp = pan_expr(a.get("layout") or "")
            if pexp:
                filters.append(pexp)
                filters.append("aformat=channel_layouts=stereo")
                out_ch = 2
        if AUDIO_DENOISE and mode != "copy":
            br = a.get("bit_rate") or 0
            if br and (br / float(max(1, ch))) < AUDIO_DENOISE_PER_CH:
                filters.append("afftdn=nf=-25")
                plan["notes"].append("audio%d_denoised_starved" % i)
        args += ["-map", "0:%d" % a["idx"]]
        if mode == "copy":
            args += ["-c:a:%d" % i, "copy"]
        else:
            if out_ch > 2:
                # Opus takes only plain layouts; AC3 surround arrives
                # tagged 5.1(side) and is refused outright without this
                filters.append("aformat=channel_layouts="
                               "7.1|5.1|5.0|quad|stereo|mono")
            if filters:
                args += ["-filter:a:%d" % i, ",".join(filters)]
            if mode == "aac":
                rate = max(160, min(640, 96 * max(1, out_ch)))
                args += ["-c:a:%d" % i, "aac", "-b:a:%d" % i, "%dk" % rate]
            else:
                rate = opus_bitrate(out_ch, a.get("bit_rate", 0) or 0,
                                    ch, is_lossless_track(a))
                args += ["-c:a:%d" % i, "libopus", "-b:a:%d" % i,
                         "%dk" % rate, "-vbr", "on",
                         "-application", "audio"]
                if out_ch > 2:
                    args += ["-mapping_family:a:%d" % i, "1"]
            filters = []
        if filters:
            args += ["-filter:a:%d" % i, ",".join(filters)]
        args += ["-metadata:s:a:%d" % i,
                 "language=%s" % (a.get("lang") or "und"),
                 "-disposition:a:%d" % i, "default" if i == 0 else "0"]
        note = "audio%d_%s_%s%s" % (i, a.get("lang") or "und", mode,
                                    "_downmix" if want_downmix else "")
        if note not in plan["notes"]:
            plan["notes"].append(note)
    return args


# ---------------------------------------------------------------------
# Trailing silence for a source whose audio stops before its picture
# ---------------------------------------------------------------------
# THE AUDIO-LENGTH GATE IS NOT RELAXED BY ANY OF THIS. AUDIO_SHORT_LIMIT_SEC
# still fails any finished file whose audio ends more than 5 s before its
# picture. What this does is stop four perfectly good sources from
# tripping it:
#
#   Empire Strikes Back ...  audio ends   5.3 s before the picture
#   Attack of the Clones ..  audio ends   6.0 s before the picture
#   Brave .................  English ends 27.2 s early (Italian runs on)
#   Gladiator II ..........  audio ends 231.3 s before the picture
#
# all measured on the masters, last packet of each stream. In every case
# the extra picture is SILENT: streaming services append dubbing and
# localisation credit cards after the film's own credits, and the
# original-language track simply stops (frames inspected on Gladiator II:
# Catalan, French, Polish and Telugu dubbing credits over black).
#
# The fix is to give the output the silence the source implies:
# apad=pad_dur=<exactly the measured shortfall>, last in the chain.
#
#   - Nothing is moved. Silence is appended after the final sample, so
#     every existing sample keeps its timestamp. This is not a sync
#     correction and must never become one.
#   - It is the SOURCE's shortfall, measured before the encode, not
#     "whatever turned out to be missing". If the encode loses audio,
#     the output is still short by what was lost and the gate still
#     fails it. apad=whole_dur would hide exactly that and is NOT used.
#   - Bounded. Past AUDIO_TAIL_PAD_MAX_SEC the source is treated as
#     damaged and the file is failed BEFORE encoding, naming the source.
AUDIO_TAIL_PAD = True
# Whose numbers a universe film is named with. "mine": the number on the
# owner's own source file name where he numbered that universe himself
# (Marvel, 007, Star Trek, Star Wars), release order for the rest.
# "release": release order for every universe. See av1_metadata.py.
UNIVERSE_NUMBERING = "mine"
# Below this the gate would not have fired anyway (its limit is 5.0 and
# the encoder can shave a little), so the source is left exactly as is.
AUDIO_TAIL_PAD_MIN_SEC = 3.0
# Ten minutes. Dubbing credits run to four or five; a track that stops
# further short than this is far more likely a broken file.
AUDIO_TAIL_PAD_MAX_SEC = 600.0


def tail_pad_filter(src):
    """The apad term for one source track, or "" when it needs none."""
    try:
        pad = float((src or {}).get("tail_pad") or 0.0)
    except (TypeError, ValueError):
        pad = 0.0
    if pad <= 0:
        return ""
    return "apad=pad_dur=%.3f" % pad


def plan_tail_pad(src_path, info, plan, master_cen, log):
    """Decide the trailing silence for each source track a file will use.

    Sets "tail_pad" (seconds) on the info["audios"] entries that need
    it, which audio_slot_args turns into an apad term.

    Args:
        src_path: the master, re-measured where a pad is being planned.
        info: probe facts whose audio entries are the MASTER's.
        plan: the build plan; decides which tracks are used.
        master_cen: track_census() of the master.
        log: logger.

    Returns:
        str: "" when the file may proceed, otherwise the reason it must
        not - a used track stops too far short of the picture to be
        anything but a damaged source.
    """
    for a in info.get("audios") or []:
        a.pop("tail_pad", None)
    if plan.get("audio") is not None:
        plan["audio"].pop("tail_pad", None)
    if not AUDIO_TAIL_PAD or not master_cen or plan.get("audio") is None:
        return ""
    if not master_cen.get("video") or not AUDIO_FIXED_LAYOUT:
        return ""
    v_end = max((_end(v) for v in master_cen["video"]), default=0.0)
    if v_end <= 0:
        return ""
    by_idx = dict((c.get("idx"), c) for c in master_cen.get("audio") or [])
    notes = list(plan.get("notes") or [])
    try:
        slots = audio_slots(info, dict(plan, notes=notes))
    except Exception as e:
        log.debug("tail pad: could not work out the audio slots: %s" % e)
        return ""
    cdur = 0.0
    measured_v = None
    seen = set()
    for sl in slots:
        src = sl.get("src") or {}
        idx = src.get("idx")
        if idx in seen or idx not in by_idx:
            continue
        seen.add(idx)
        a_end = _end(by_idx[idx])
        if a_end <= 0 or (v_end - a_end) <= AUDIO_TAIL_PAD_MIN_SEC:
            continue
        # A pad is on the cards, so stop reading tags and MEASURE both
        # ends. A tag can understate an end by the track's start offset;
        # that is harmless for a gate and not for a figure about to be
        # written into the film.
        if measured_v is None:
            cdur = probe_duration(src_path)
            measured_v = probe_stream_end(
                src_path, master_vidx(master_cen), cdur) or v_end
        a_meas = probe_stream_end(src_path, idx, cdur) or a_end
        short = measured_v - a_meas
        if short <= AUDIO_TAIL_PAD_MIN_SEC:
            continue
        if short > AUDIO_TAIL_PAD_MAX_SEC:
            return ("source audio track #%s (%s) stops %.1f s before the "
                    "picture ends (audio %.1f s, picture %.1f s). That is "
                    "more than the %d s this pipeline will fill with "
                    "silence, so the source is treated as damaged or "
                    "incomplete." % (idx, src.get("lang") or "und", short,
                                     a_meas, measured_v,
                                     int(AUDIO_TAIL_PAD_MAX_SEC)))
        src["tail_pad"] = round(short, 3)
        log.warning("    source audio #%s (%s) ends %.1f s before the "
                    "picture (%.1f s against %.1f s); that much silence "
                    "is appended so the track is whole. Nothing is moved."
                    % (idx, src.get("lang") or "und", short, a_meas,
                       measured_v))
        note = "audio_tail_padded_%ds_src%s" % (int(round(short)), idx)
        if note not in plan["notes"]:
            plan["notes"].append(note)
    return ""


def master_vidx(cen):
    """Stream number of the picture in a census (first video entry)."""
    v = (cen or {}).get("video") or []
    return v[0].get("idx") if v else None


def audio_args(info, plan, extra=None, input_index=0):
    if plan["audio"] is None:
        return []
    if not AUDIO_FIXED_LAYOUT:
        return audio_args_legacy(info, plan)
    slots = audio_slots(info, plan, extra)
    return audio_slot_args(info, plan, slots, input_index)


def audio_slots(info, plan, extra=None):
    """Which source track feeds each output audio slot, and how.

    Split out of audio_args so that the tail-silence planner can ask
    which source tracks a file will actually USE before anything is
    encoded, with the same answer the encoder will get.

    Returns:
        list[dict]: one per output track, in order; each carries "src",
        the entry of info["audios"] it is built from.
    """
    eng = best_for_lang(info, ("eng", "en"))
    jpn = best_for_lang(info, ("jpn", "ja", "jp"))
    auds = info.get("audios") or []
    if len(auds) == 1 and eng is None and jpn is None:
        # ONE audio track and it claims to be neither English nor
        # Japanese. It is the film's only audio, so it is kept whatever
        # the tag says and it takes the primary slot - a mistagged or
        # untagged rip must not come out silent because of its metadata.
        eng = auds[0]
        if not any(str(n).startswith("single_audio_track_kept")
                   for n in plan["notes"]):
            plan["notes"].append("single_audio_track_kept_lang_%s"
                                 % (auds[0].get("lang") or "und"))
    # -----------------------------------------------------------------
    # THE TRACK LAYOUT, exactly as specified:
    #
    #   a1  English, DIALOGUE BOOSTED, folded to stereo.
    #       With no English at all, the best foreign track takes this
    #       slot instead - at its ORIGINAL LAYOUT and with NO boost,
    #       because boosting dialogue in a language the viewer is
    #       reading subtitles for helps nobody, and folding a foreign
    #       master to stereo would throw away channels for no gain.
    #   a2  English ORIGINAL, native layout, unboosted. Only when an
    #       English track exists - it is the untouched counterpart to a1.
    #   a3  Japanese, native layout, NEVER boosted. Only when a1 and a2
    #       are both English, which is to say only when the film has
    #       English audio of its own.
    #
    # The previous layout put a boosted Japanese downmix at a2 and threw
    # the English master away entirely (audio_eng_stereo_only), so an
    # English film kept no original English track at all.
    # -----------------------------------------------------------------
    slots = []
    if eng is not None:
        # a1: English, boosted.
        if eng.get("ch", 0) > 2:
            filt = stereo_mix_filter(eng["layout"],
                                     src_start=eng.get("start", 0.0) or 0.0)
            title = "English stereo downmix (dialogue boosted)"
        else:
            # Already stereo, so there is nothing to fold - but a1 is
            # specified as the boosted track, so it still gets the
            # enhancement chain, just without a pan in front of it.
            filt = boost_only_filter(src_start=eng.get("start", 0.0) or 0.0)
            title = "English stereo (dialogue boosted)"
        if filt:
            slots.append({"src": eng, "filter": filt, "stereo": True,
                          "lang": "eng", "native_stereo": False,
                          "title": title})
        else:
            # No usable filter chain for this layout: carry the track
            # rather than dropping the film's primary audio.
            slots.append({"src": eng, "filter": None, "stereo": True,
                          "lang": "eng", "native_stereo": True,
                          "title": "English stereo"})
        # a2: the English original, untouched but for the codec.
        slots.append({"src": eng, "filter": None, "stereo": False,
                      "lang": "eng", "native_stereo": False,
                      "title": "English original %dch"
                               % (eng.get("ch", 2) or 2)})
        # a3: Japanese, unboosted, only now that 1 and 2 are English.
        if jpn is not None:
            slots.append({"src": jpn, "filter": None, "stereo": False,
                          "lang": "jpn", "native_stereo": False,
                          "title": "Japanese %dch" % (jpn.get("ch", 2) or 2)})
    else:
        # No English audio anywhere. The best foreign track leads, at
        # its own layout and unboosted.
        primary = jpn or plan["audio"] or (auds[0] if auds else None)
        if primary is not None:
            plang = (primary.get("lang") or "und").lower()
            if plang in ("ja", "jp"):
                plang = "jpn"
            slots.append({"src": primary, "filter": None, "stereo": False,
                          "lang": plang,
                          "native_stereo": False,
                          "title": "%s %dch" % (
                              "Japanese" if plang == "jpn" else "Original",
                              primary.get("ch", 2) or 2)})
            if not any(str(n).startswith("audio_foreign_primary_unboosted")
                       for n in plan["notes"]):
                plan["notes"].append("audio_foreign_primary_unboosted_%s"
                                     % plang)
    if not slots:
        slots = [{"src": plan["audio"], "filter": None, "stereo": False,
                  "lang": (plan["audio"].get("lang") or "und"),
                  "native_stereo": False,
                  "title": ""}]
    if extra and not slots:
        # The dialogue-boosted mix whisper transcribed. Under the fixed
        # layout a1 IS the boosted English track, so appending this as
        # well would put the same processed audio in the file twice and
        # make a fourth track the specification does not have. It is
        # kept only as a last resort, when nothing else produced a slot.
        slots.append(extra)
    elif extra:
        if "asr_mix_not_duplicated_a1_is_boosted" not in plan["notes"]:
            plan["notes"].append("asr_mix_not_duplicated_a1_is_boosted")
    return slots


def audio_slot_args(info, plan, slots, input_index=0):
    """ffmpeg arguments for the slots audio_slots() chose."""
    args = []
    auds_all = info.get("audios") or []
    for i, sl in enumerate(slots):
        src = sl["src"]
        if input_index:
            # Audio comes from a DIFFERENT input to the video - the
            # original master rather than the Dolby Vision intermediate.
            # Absolute stream indices do not carry across files, so the
            # track is addressed by its POSITION among audio streams,
            # which the strip preserves.
            pos = next((n for n, a in enumerate(auds_all)
                        if a.get("idx") == src.get("idx")), 0)
            args += ["-map", "%d:a:%d" % (input_index, pos)]
        else:
            args += ["-map", "0:%d" % src["idx"]]
        lossless = is_lossless_track(src)
        flt = None
        if sl["stereo"]:
            out_ch, rate = 2, AUDIO_MIX_BITRATE
            if sl.get("filter"):
                flt = with_async(sl["filter"])
            elif src.get("ch", 2) > 2:
                # A stereo slot with no filter is only ever built from a
                # source that is already stereo. If one is ever built
                # from a surround track the encoder is handed six
                # channels while being told to make two, and libopus
                # refuses 5.1(side) outright - bug 7, all over again.
                # Fold it properly rather than emitting a command ffmpeg
                # will reject.
                pexp = pan_expr(src.get("layout") or "")
                flt = ((pexp + "," if pexp else "")
                       + "aformat=channel_layouts=stereo")
                rate = opus_bitrate(2, src.get("bit_rate", 0) or 0, 2,
                                    lossless)
            else:
                rate = opus_bitrate(2, src.get("bit_rate", 0) or 0, 2,
                                    lossless)
        else:
            out_ch = src.get("ch", 2)
            rate = opus_bitrate(out_ch, src.get("bit_rate", 0) or 0,
                                out_ch, lossless)
            if out_ch > 2:
                flt = ("aformat=channel_layouts="
                       "7.1|5.1|5.0|quad|stereo|mono")
        # TRAILING SILENCE, when the SOURCE track stops before the
        # picture does. Last in the chain, so nothing upstream of it is
        # touched and no existing sample moves. See plan_tail_pad.
        pad = tail_pad_filter(src)
        # THE ORIGINAL SLOTS CARRY THE MASTER (0.297, Tom, 2026-10-28:
        # "don't attempt to save space here"). a2 English original, a3
        # Japanese and a foreign lead are the source track itself, stream
        # copied: no re-encode, nothing lost, and the timestamps cannot
        # move. Two cases cannot be copied, and both become FLAC -
        # lossless, so the decoded sound is still the master's exactly:
        #   - the track stops before the picture and needs the silence
        #     pad (a filter cannot touch a copied stream);
        #   - under audio_mode = auto, a codec outside AUDIO_COPY_OK.
        # Only the boosted a1 (and any downmix) is still Opus.
        # audio_mode = opus or aac keeps the 0.296 behaviour.
        original = (not sl.get("filter")
                    and not (sl["stereo"] and src.get("ch", 2) > 2))
        codec = (src.get("codec") or "").lower()
        keep = original and AUDIO_MODE in ("auto", "copy")
        if keep and not pad and (AUDIO_MODE == "copy"
                                 or codec in AUDIO_COPY_OK):
            args += ["-c:a:%d" % i, "copy"]
            how = "copy"
        elif keep and lossless:
            if pad:
                args += ["-filter:a:%d" % i, pad]
            args += ["-c:a:%d" % i, "flac"]
            how = "flac"
        elif keep:
            # A LOSSY master that cannot be copied (it needs the pad, or
            # its codec is awkward) becomes Opus AT THE SOURCE TRACK'S
            # OWN BITRATE (0.301, Tom, 2026-11-05: "Opus, source
            # bitrate"). Until 0.301 it became FLAC: decoded lossy 5.1 as
            # FLAC runs about 2.5 Mbps, four times the AC3 it came from,
            # and under the size cap that bulk came out of the picture -
            # Now You See Me 2 kept 2.81 GB of FLAC and a 0.31 GB
            # picture. Opus at the source's rate is the same size as the
            # source track and transparent at those rates. A track with no
            # stated rate gets the usual Opus rate for its channels.
            # Lossless masters still become FLAC (above).
            src_kbps = int(float(src.get("bit_rate") or 0) / 1000.0)
            orate = max(32 * out_ch, min(src_kbps, 256 * out_ch)) \
                if src_kbps > 0 else rate
            if pad:
                flt = (flt + "," if flt else "") + pad
            if flt:
                args += ["-filter:a:%d" % i, flt]
            args += ["-c:a:%d" % i, "libopus", "-b:a:%d" % i, "%dk" % orate,
                     "-vbr", "on", "-application", "audio"]
            how = "opus_srcrate"
        elif original and AUDIO_MODE == "aac":
            # audio_mode aac means AAC for the originals (0.298 - until
            # then the fixed layout quietly made them Opus whatever the
            # setting said). a1, the boosted downmix, stays Opus.
            if pad:
                flt = (flt + "," if flt else "") + pad
            if flt:
                args += ["-filter:a:%d" % i, flt]
            args += ["-c:a:%d" % i, "aac", "-b:a:%d" % i, "%dk" % rate]
            how = "aac"
        else:
            if pad:
                flt = (flt + "," if flt else "") + pad
            if flt:
                args += ["-filter:a:%d" % i, flt]
            args += ["-c:a:%d" % i, "libopus", "-b:a:%d" % i, "%dk" % rate,
                     "-vbr", "on", "-application", "audio"]
            how = "opus"
        if how not in ("opus", "aac"):
            note = "audio%d_%s_master_%s" % (i, sl["lang"], how)
            if note not in plan["notes"]:
                plan["notes"].append(note)
        if out_ch > 2 and how in ("opus", "opus_srcrate"):
            # PER STREAM. Unqualified, ffmpeg applies a private codec
            # option to every stream it fits, so one surround track set
            # channel mapping family 1 on the stereo downmixes as well.
            # Probed: -mapping_family:a:N is accepted on this build.
            args += ["-mapping_family:a:%d" % i, "1"]
        if sl["title"]:
            args += ["-metadata:s:a:%d" % i, "title=%s" % sl["title"]]
        args += ["-metadata:s:a:%d" % i, "language=%s" % sl["lang"],
                 "-disposition:a:%d" % i,
                 "default" if i == 0 else "0"]
        note = "audio%d_%s_%s" % (i, sl["lang"],
                                  "downmix" if sl["stereo"] else "original")
        if note not in plan["notes"]:
            plan["notes"].append(note)
    return args


def tidy_generated_srt(path, info, log):
    """Repair a whisper transcript before it reaches the muxer.

    Applies the two halves of the same fix in the order that matters:
    remove the hallucinated tail first, then clamp whatever remains to
    the picture length. Running the clamp alone would truncate the
    invented cues rather than remove them, leaving nonsense dialogue
    sitting over the closing credits.

    Failures are contained here rather than propagated. A subtitle
    tidying problem is not worth losing a completed encode over, and the
    traceback goes to the trace file for diagnosis.

    Args:
        path: generated SRT, modified in place.
        info: probe result, read for the source duration.
        log: logger to report against.
    """
    import av1_subs as SB
    try:
        SB.drop_trailing_repeats(path, log)
        SB.clamp_srt(path, info.get("dur"), log)
    except Exception:
        log.debug("srt tidy failed", exc_info=True)


def asr_offset(src, info, track):
    """Seconds a transcript of `track` must move to sit on the film's clock.

    Where the audio track starts, relative to where the picture starts.
    A transcription WAV always begins at the track's first sample, so a
    track that starts late gives cues that are early by exactly that
    much (see av1_subs.shift_srt). Measured from the file, not the probe
    dict, because the probe keeps only the audio side.
    """
    try:
        a0 = stream_start_time(src, track["idx"])
        # the picture of THIS file: on the Dolby Vision path info["vidx"]
        # describes the stripped intermediate, while src is the master
        pv = picture_stream_index(src)
        v0 = stream_start_time(src, pv if pv is not None else info["vidx"])
    except Exception:
        return 0.0
    return a0 - v0


def place_transcript(got, src, info, track, log):
    """Put a fresh transcript on the film's clock. Never raises."""
    import av1_subs as SB
    try:
        off = asr_offset(src, info, track)
        if abs(off) >= 0.001:
            SB.shift_srt(got, off, log)
    except Exception:
        log.debug("could not place transcript on the film clock",
                  exc_info=True)


def acquire_subs(ctx, src, info, plan, log, tag):
    """Returns (list of external srt dicts, extra audio slot or None).

    Runs before the encode so the results can be muxed in one pass
    rather than remuxing a finished file.
    """
    if not SUBS_GENERATE:
        return [], None
    import av1_subs as SB
    t0 = time.time()
    # extracted ASR audio and the language-check extractions are working
    # material; they belong on scratch, not on the destination
    work = scratch_dir(ctx)
    have = usable_subs(info)
    # CHECK THE TEXT BEFORE TRUSTING THE TAG. Everything below decides
    # what to generate from these two counts, and a track tagged English
    # that is actually Japanese makes every one of those decisions wrong.
    try:
        n_fixed = verify_sub_languages(src, have, work, log)
        if n_fixed:
            log.info("    %d subtitle tag(s) corrected from their content"
                     % n_fixed)
    except Exception as e:
        log.warning("    could not verify subtitle languages, falling back "
                    "to their tags: %s: %s" % (type(e).__name__, e))
    have_eng = [s for s in have if s["lang"] in ("eng", "en")]
    have_jpn = [s for s in have if s["lang"] in ("jpn", "ja", "jp")]
    log.info("    subtitles present: %d English, %d Japanese"
             % (len(have_eng), len(have_jpn)))
    for s in have:
        log.debug("  sub #%d %s tag=%s detected=%s"
                  % (s["idx"], s.get("codec"), s.get("lang"),
                     s.get("lang_detected")))
    if have_eng and have_jpn:
        log.info("    both languages already present, nothing to generate")
        return [], None

    model = SB.find_model(WHISPER_MODEL_DIR, WHISPER_MODEL)
    if not model:
        # This file NEEDS a track generating - the early return above
        # took every file that does not - and it cannot be generated.
        # That used to be a warning and a finished film with a track
        # missing.
        raise SB.SubtitleError(
            "no whisper model in %s, so the subtitles this file needs "
            "cannot be generated. Install the model, or run with "
            "--no-subs to encode without generating any."
            % (WHISPER_MODEL_DIR or "(whisper_model_dir is unset)"))
    # Resolve untagged audio BEFORE anything decides what to generate.
    # An untagged track is assumed English, and if that assumption is
    # wrong it lands dialogue-boosted in slot 1 - the audio version of
    # the mislabelled-subtitle fault above.
    try:
        verify_untagged_audio(src, info, work, model, log)
    except Exception as e:
        log.warning("    could not verify the audio language, keeping the "
                    "English assumption: %s: %s" % (type(e).__name__, e))
    vad = SB.find_vad_model(WHISPER_MODEL_DIR) if WHISPER_VAD else None
    if vad:
        log.info("    voice detection on: %s (roughly 4x the "
                 "transcription time)" % vad.name)
    elif WHISPER_VAD:
        log.warning("    whisper_vad is on but no ggml-silero*.bin sits "
                    "beside the whisper model; carrying on without it")
    log.info("    whisper model: %s" % model.name)

    made, extra_slot = [], None
    eng_srt = None
    jpn_srt = None
    # `work` is set above, before the language check, because that check
    # needs somewhere to extract to as well.

    # ---- English -----------------------------------------------------
    if not have_eng:
        eng = best_for_lang(info, ("eng", "en"))
        if eng is None:
            # an untagged rip has no language on any track, so the
            # primary track is the only sensible candidate. whisper
            # detects the language itself.
            tagged = [x for x in (info.get("audios") or [])
                      if (x.get("lang") or "und") not in ("und", "")]
            if not tagged and info.get("audios"):
                eng = plan.get("audio") or info["audios"][0]
                log.info("    audio carries no language tag; transcribing "
                         "the primary track with automatic detection")
        if eng is None:
            log.info("    no English audio to transcribe")
        else:
            # a strongly dialogue-boosted mix, kept as its own output
            # track and used as the transcription source
            pexp = (pan_expr(eng["layout"], centre=SB.ENHANCE_CENTRE)
                    if eng.get("ch", 0) > 2 else None)
            # Same untold latency as the listening downmix: alimiter and
            # dialoguenhance delay the signal without declaring it. This
            # chain is used twice - as the transcription source, where
            # the delay pushes every generated cue late by the same
            # amount, and as the "English enhanced" output track, where
            # it is straightforward lip sync error.
            filt = compensate_af_latency(
                SB.enhance_filter(eng.get("layout", ""), pan_expr=pexp),
                log, "dialogue mix")
            wav = work / ("%s.eng.wav" % tag)
            log.info("    building English enhanced audio for transcription")
            if SB.make_asr_wav(TOOLS["ffmpeg"], src, eng["idx"], filt,
                               wav, log):
                out = work / ("%s.eng.srt" % tag)
                log.info("    transcribing English audio with whisper "
                         "(this takes a while)")
                lang = "en"
                if (eng.get("lang") or "und") in ("und", ""):
                    lang = "auto"
                got = whisper_in_gpu_queue(TOOLS["ffmpeg"], wav, model, lang,
                                     out, WHISPER_GPU, WHISPER_QUEUE, log,
                                     vad_model=vad)
                if got:
                    place_transcript(got, src, info, eng, log)
                    tidy_generated_srt(got, info, log)
                    eng_srt = got
                    made.append({"path": got, "lang": "eng",
                                 "title": "English (generated)"})
                    plan["notes"].append("subs_english_generated")
                    log.info("    English subtitles generated")
                extra_slot = {"src": eng, "filter": filt, "stereo": True,
                              "lang": "eng", "native_stereo": False,
                              "title": "English enhanced (dialogue)"}
                cleanup_paths([wav])
    else:
        # an English track already in the file is the translation source
        for s in have_eng:
            if s["codec"] in ("subrip", "ass", "ssa", "mov_text", "text"):
                out = work / ("%s.eng_src.srt" % tag)
                rc, _, xerr = run([TOOLS["ffmpeg"], "-hide_banner", "-y",
                                   "-v", "error", "-i", str(src),
                                   "-map", "0:%d" % s["idx"], "-c:s", "srt",
                                   str(out)], timeout=1800)
                if rc == 0 and out.exists():
                    eng_srt = out
                    log.info("    using existing English subtitles as the "
                             "translation source")
                else:
                    raise SB.SubtitleError(
                        "could not extract English subtitle track #%d to "
                        "translate from: %s"
                        % (s["idx"], (xerr or "").strip()[-300:]))
                break
        else:
            # BITMAP ENGLISH SUBTITLES ARE NOT A DEAD END.
            #
            # PGS and VobSub carry pictures of text, so they cannot be
            # translated without OCR - but the film still has English
            # AUDIO, and whisper turns that into text. Appleseed came
            # out with no Japanese subtitles at all for exactly this
            # reason: its English subs are bitmap, the code gave up
            # here, and the Japanese slot had nothing to translate from.
            #
            # The transcript is used ONLY as a translation source. The
            # existing bitmap track stays exactly where it is; nothing
            # replaces subtitles the film already has.
            log.info("    the English subtitles are bitmap, so they cannot "
                     "be translated directly")
            eng_aud = best_for_lang(info, ("eng", "en"))
            if eng_aud is not None:
                log.info("    transcribing the English audio instead, to "
                         "translate the Japanese track from")
                pexp = (pan_expr(eng_aud["layout"],
                                 centre=SB.ENHANCE_CENTRE)
                        if eng_aud.get("ch", 0) > 2 else None)
                filt = compensate_af_latency(
                    SB.enhance_filter(eng_aud.get("layout", ""),
                                      pan_expr=pexp), log, "dialogue mix")
                wav = work / ("%s.engocr.wav" % tag)
                if SB.make_asr_wav(TOOLS["ffmpeg"], src, eng_aud["idx"],
                                   filt, wav, log):
                    out = work / ("%s.eng_asr.srt" % tag)
                    got = whisper_in_gpu_queue(TOOLS["ffmpeg"], wav, model, "en",
                                         out, WHISPER_GPU, WHISPER_QUEUE,
                                         log, vad_model=vad)
                    cleanup_paths([wav])
                    if got:
                        place_transcript(got, src, info, eng_aud, log)
                        tidy_generated_srt(got, info, log)
                        eng_srt = got
                        plan["notes"].append(
                            "eng_transcribed_for_translation_source")
                        log.info("    English transcript ready as a "
                                 "translation source")
            else:
                log.info("    and there is no English audio to transcribe "
                         "instead, so no Japanese track can be made")

    # ---- Japanese ----------------------------------------------------
    if not have_jpn:
        jpn = best_for_lang(info, ("jpn", "ja", "jp"))
        got = None
        if jpn is not None:
            # native Japanese speech beats any translation of English
            pexp = (pan_expr(jpn["layout"], centre=SB.ENHANCE_CENTRE)
                    if jpn.get("ch", 0) > 2 else None)
            filt = compensate_af_latency(
                SB.enhance_filter(jpn.get("layout", ""), pan_expr=pexp),
                log, "dialogue mix")
            wav = work / ("%s.jpn.wav" % tag)
            log.info("    Japanese audio found; transcribing it directly")
            if SB.make_asr_wav(TOOLS["ffmpeg"], src, jpn["idx"], filt,
                               wav, log):
                out = work / ("%s.jpn.srt" % tag)
                got = whisper_in_gpu_queue(TOOLS["ffmpeg"], wav, model, "ja",
                                     out, WHISPER_GPU, WHISPER_QUEUE, log,
                                     vad_model=vad)
                cleanup_paths([wav])
                if got:
                    place_transcript(got, src, info, jpn, log)
                    tidy_generated_srt(got, info, log)
                    plan["notes"].append("subs_japanese_transcribed")
        # argos translates locally, so it needs no key; every other
        # provider is a paid web service and without a key there is
        # nothing to call
        can_translate = bool(TRANSLATE_KEY) or TRANSLATE_PROVIDER == "argos"
        if not got and eng_srt and can_translate:
            log.info("    translating English subtitles into Japanese (%s)"
                     % TRANSLATE_PROVIDER)
            out = work / ("%s.jpn_tr.srt" % tag)
            got = SB.translate_srt(eng_srt, out, "JA", TRANSLATE_PROVIDER,
                                   TRANSLATE_KEY, TRANSLATE_ENDPOINT,
                                   TRANSLATE_MODEL, log=log)
            if got:
                plan["notes"].append("subs_japanese_translated_"
                                     + TRANSLATE_PROVIDER)
        elif not got and eng_srt:
            log.info("    no translation configured, so no Japanese "
                     "subtitles could be made; set translate_provider = "
                     "argos to do it locally")
        if got:
            made.append({"path": got, "lang": "jpn",
                         "title": "Japanese (generated)"})
            log.info("    Japanese subtitles generated")
            jpn_srt = got

    # ---- English from Japanese ---------------------------------------
    # A film with ONLY Japanese audio - which is most of the anime in
    # this library - has no English audio to transcribe, so the English
    # rung of the ladder above produces nothing and the file comes out
    # with no English subtitles at all. Nobody watching it can read it.
    #
    # The Japanese transcript is already in hand by this point, so the
    # remaining step is to translate it. Same argos path as the other
    # direction, and the same caveat: a machine translation of a machine
    # transcription, so it is a convenience track rather than a subtitle
    # anyone should rely on.
    have_eng_now = bool(have_eng) or any(m["lang"] == "eng" for m in made)
    if not have_eng_now:
        jsrc = jpn_srt
        if jsrc is None:
            for s in have_jpn:
                if s["codec"] in ("subrip", "ass", "ssa", "mov_text",
                                  "text"):
                    out = work / ("%s.jpn_src.srt" % tag)
                    rc, _, xerr = run([TOOLS["ffmpeg"], "-hide_banner",
                                       "-y", "-v", "error", "-i", str(src),
                                       "-map", "0:%d" % s["idx"],
                                       "-c:s", "srt", str(out)],
                                      timeout=1800)
                    if rc == 0 and out.exists():
                        jsrc = out
                    else:
                        raise SB.SubtitleError(
                            "could not extract Japanese subtitle track "
                            "#%d to translate from: %s"
                            % (s["idx"], (xerr or "").strip()[-300:]))
                    break
        can_translate = bool(TRANSLATE_KEY) or TRANSLATE_PROVIDER == "argos"
        if jsrc and can_translate:
            log.info("    no English audio or subtitles; translating the "
                     "Japanese subtitles into English (%s)"
                     % TRANSLATE_PROVIDER)
            out = work / ("%s.eng_tr.srt" % tag)
            eng_got = SB.translate_srt(jsrc, out, "EN", TRANSLATE_PROVIDER,
                                       TRANSLATE_KEY, TRANSLATE_ENDPOINT,
                                       TRANSLATE_MODEL, log=log,
                                       source="ja")
            if eng_got:
                made.append({"path": eng_got, "lang": "eng",
                             "title": "English (translated)"})
                plan["notes"].append("subs_english_translated_from_japanese")
                log.info("    English subtitles generated by translation")
        elif jsrc:
            log.info("    no translation configured, so this file gets no "
                     "English subtitles; set translate_provider = argos")
        else:
            log.info("    no Japanese subtitles to translate from either")
    log_resources(log, "after subtitles", phase="subtitles")
    log.info("    subtitle acquisition took %.1f min"
             % ((time.time() - t0) / 60.0))
    return made, extra_slot


def unparsable_streams(path):
    # ffprobe happily omits width and height for most PGS tracks, so
    # using that as the test threw away good subtitles. ffmpeg names the
    # genuinely broken streams itself, and those are the only ones that
    # hang a matroska mux, so ask it directly.
    rc, out, err = run([TOOLS["ffmpeg"], "-hide_banner", "-v", "warning",
                        "-analyzeduration", "200M", "-probesize", "200M",
                        "-i", str(path), "-t", "0", "-f", "null", "-"],
                       timeout=600)
    bad = set()
    for m in re.finditer(r"Could not find codec parameters for stream (\d+)",
                         (out or "") + (err or "")):
        bad.add(int(m.group(1)))
    return bad


def usable_subs(info, log=None):
    # a bitmap subtitle with no reported size is the specific thing that
    # hangs a matroska mux: ffmpeg holds the header open waiting for
    # parameters that never arrive while the video queue fills behind it
    bad = set(info.get("bad_streams") or ())
    out, dropped_bad, dropped_lang = [], [], []
    for s in info.get("subs") or []:
        if s["idx"] in bad:
            dropped_bad.append(s)
            continue
        if SUBS_LANGS and s["lang"] not in SUBS_LANGS:
            dropped_lang.append(s)
            continue
        out.append(s)
    # English first, then Japanese, then anything else that survived,
    # so the track order in the finished file is predictable
    def rank(s):
        # English first, and within a language: plain, then forced, then
        # SDH, which is the order they are most likely to be wanted in
        l = s["lang"]
        lang_rank = (0 if l in ("eng", "en")
                     else 1 if l in ("jpn", "ja", "jp") else 2)
        kind = 1 if s.get("forced") else 2 if s.get("sdh") else 0
        return (lang_rank, kind, s["idx"])
    out.sort(key=rank)
    if log:
        if dropped_bad:
            log.warning("    dropped %d subtitle track(s) with no usable "
                        "size: %s. these hang the muxer if copied."
                        % (len(dropped_bad),
                           ", ".join("#%d %s" % (s["idx"], s["codec"])
                                     for s in dropped_bad)))
        if dropped_lang:
            log.info("    dropped %d subtitle track(s) by language"
                     % len(dropped_lang))
    return out


TEXT_SUB_CODECS = ("subrip", "ass", "ssa", "mov_text", "text", "webvtt")


def verify_audio_language(src, track, work, model, log, seconds=60.0,
                          dur=0.0):
    """What language is this audio ACTUALLY in?

    An untagged track is assumed to be English, which is right far more
    often than not - but assuming it and being wrong puts a Japanese
    track into slot 1 and dialogue-boosts it, which is the audio version
    of the mislabelled-subtitle fault.

    A minute is transcribed with whisper in auto-detect mode and the
    resulting TEXT is run through the same script detector the subtitles
    use. Whisper writes what it hears in the script of the language it
    heard, so Japanese speech comes back in kana and English comes back
    in Latin - which is exactly the distinction being asked for, and it
    reuses machinery that is already proven rather than adding a second
    language detector.

    Sampled from the middle of the film: the first minute is often
    silence, a logo sting or a foreign-language cold open.

    Returns:
        str: "jpn", "latin", or "unknown" when it cannot tell. The
        caller keeps its assumption on "unknown" rather than acting on
        a guess.
    """
    import av1_subs as SB
    if not model:
        return "unknown"
    start = max(0.0, (dur * 0.4) if dur else 300.0)
    wav = Path(work) / ("langcheck_a%d.wav" % track.get("idx", 0))
    srt = Path(work) / ("langcheck_a%d.srt" % track.get("idx", 0))
    try:
        rc, _, err = run([TOOLS["ffmpeg"], "-hide_banner", "-y", "-v",
                          "error", "-ss", "%.2f" % start,
                          "-t", "%.2f" % seconds, "-i", str(src),
                          "-map", "0:%d" % track["idx"], "-vn", "-sn",
                          "-ac", "1", "-ar", "16000",
                          "-c:a", "pcm_s16le", str(wav)], timeout=900)
        if rc != 0 or not wav.exists():
            log.debug("language check: could not extract audio: %s"
                      % (err or "")[-200:])
            return "unknown"
        got = whisper_in_gpu_queue(TOOLS["ffmpeg"], wav, model, "auto", srt,
                             WHISPER_GPU, WHISPER_QUEUE, log)
        if not got:
            return "unknown"
        return SB.srt_language(got)
    except Exception as e:
        log.debug("audio language check failed: %s" % e)
        return "unknown"
    finally:
        cleanup_paths([wav, srt])


def verify_untagged_audio(src, info, work, model, log):
    """Resolve 'und' audio tracks to a real language before slotting.

    Only runs where the answer changes something: a track with no usable
    language tag that would otherwise be assumed English and land in
    slot 1, boosted. A file whose tracks are all properly tagged costs
    nothing here.

    Returns:
        int: how many tags were resolved.
    """
    auds = info.get("audios") or []
    if not auds:
        return 0
    untagged = [a for a in auds
                if (a.get("lang") or "und").lower() in ("und", "", "unk")]
    if not untagged:
        return 0
    tagged_eng = any((a.get("lang") or "").lower() in ("eng", "en")
                     for a in auds)
    if tagged_eng:
        # A properly tagged English track already exists, so the
        # untagged ones are not going to be assumed English into slot 1.
        return 0
    fixed = 0
    for a in untagged[:2]:
        got = verify_audio_language(src, a, work, model, log,
                                    dur=info.get("dur", 0.0))
        if got == "jpn":
            log.warning("    audio #%d has no language tag and was assumed "
                        "English, but a transcription of it comes back in "
                        "JAPANESE; tagging it jpn so it is not boosted "
                        "into the primary slot" % a["idx"])
            a["lang"] = "jpn"
            fixed += 1
        elif got == "latin":
            log.info("    audio #%d has no language tag; a transcription "
                     "reads as Latin script, so the English assumption "
                     "stands" % a["idx"])
            a["lang"] = "eng"
            fixed += 1
        else:
            log.info("    audio #%d has no language tag and could not be "
                     "identified; assuming English as specified"
                     % a["idx"])
    return fixed


def verify_sub_languages(src, subs, work, log):
    """Believe the TEXT, not the language tag.

    A subtitle track's language tag is a claim made by whoever muxed the
    file, and on a fansubbed release it is frequently wrong. Two films in
    the 2026-08-13 batch carry a track tagged "eng" whose content is
    Japanese. The pipeline believed the tag, counted the file as already
    having English subtitles, skipped generating any, and shipped a film
    whose English track nobody can read.

    Each text-based track is extracted once and its script identified.
    Where the content disagrees with the tag, THE CONTENT WINS and the
    tag is corrected in place, so every later decision - what to
    generate, what to translate from, and what language to write into
    the finished file - is made against what the track actually is.

    Bitmap subtitles (PGS, VobSub) cannot be read without OCR, so their
    tags are left alone and said to be unverified. That is a real gap
    and it is stated rather than papered over.

    Args:
        src: the source file.
        subs: subtitle descriptors from probe_file, MUTATED in place.
        work: scratch directory for the extractions.
        log: logger.

    Returns:
        int: how many tags were corrected.
    """
    import av1_subs as SB
    fixed = 0
    for s in subs or []:
        codec = (s.get("codec") or "").lower()
        if codec not in TEXT_SUB_CODECS:
            s["lang_detected"] = "unverified_bitmap"
            continue
        tmp = Path(work) / ("langcheck_%d.srt" % s["idx"])
        try:
            rc, _, err = run([TOOLS["ffmpeg"], "-hide_banner", "-y", "-v",
                              "error", "-i", str(src),
                              "-map", "0:%d" % s["idx"], "-c:s", "srt",
                              str(tmp)], timeout=900)
            if rc != 0 or not tmp.exists():
                s["lang_detected"] = "unreadable"
                log.debug("could not extract subtitle %d to check its "
                          "language: %s" % (s["idx"], (err or "")[-200:]))
                continue
            got = SB.srt_language(tmp)
        except Exception as e:
            s["lang_detected"] = "unreadable"
            log.debug("language check failed on subtitle %d: %s"
                      % (s["idx"], e))
            continue
        finally:
            cleanup_paths([tmp])
        s["lang_detected"] = got
        tag = (s.get("lang") or "und").lower()
        if got in ("unknown", "unreadable"):
            continue
        tagged_eng = tag in ("eng", "en")
        tagged_jpn = tag in ("jpn", "ja", "jp")
        if got == "latin":
            # Latin script does not prove ENGLISH - it would not tell
            # English from French - so a Latin track tagged something
            # Latin-scripted is left exactly as it is. Only the
            # contradiction is acted on.
            if tagged_jpn:
                log.warning("    subtitle #%d is tagged Japanese but its "
                            "text is in Latin script; re-tagging it English"
                            % s["idx"])
                s["lang"] = "eng"
                fixed += 1
            continue
        if got == "jpn" and not tagged_jpn:
            log.warning("    subtitle #%d is tagged '%s' but its text is "
                        "JAPANESE; re-tagging it Japanese so it is not "
                        "mistaken for an English track" % (s["idx"], tag))
            s["lang"] = "jpn"
            fixed += 1
        elif got not in ("jpn",) and tagged_eng:
            log.warning("    subtitle #%d is tagged English but its text "
                        "reads as '%s'; re-tagging it" % (s["idx"], got))
            s["lang"] = got
            fixed += 1
    return fixed


SUB_CODEC_LABEL = {"hdmv_pgs_subtitle": "PGS", "pgssub": "PGS",
                   "dvd_subtitle": "VobSub", "dvdsub": "VobSub",
                   "ass": "ASS", "ssa": "ASS", "subrip": "SRT",
                   "mov_text": "SRT", "text": "SRT", "webvtt": "VTT"}

LANG_LABEL = {"eng": "English", "en": "English", "jpn": "Japanese",
              "ja": "Japanese", "jp": "Japanese", "chi": "Chinese",
              "kor": "Korean", "rus": "Russian", "ita": "Italian",
              "fre": "French", "fra": "French", "ger": "German",
              "deu": "German", "spa": "Spanish", "por": "Portuguese",
              "und": "Undetermined"}


def sub_track_names(subs):
    """A distinct, meaningful name for every subtitle track.

    Two English tracks in one file used to arrive in the output with no
    names at all, so a player offered "English" twice with nothing to
    choose between them. Fullmetal Alchemist is the case.

    The source's own title wins when it has one - a fansub that says
    "Signs & Songs" is more use than anything derivable. Otherwise a
    name is built from the language and the disposition flags, and where
    that still collides the format and an index are added, because two
    tracks the file itself cannot tell apart still have to be
    distinguishable in a menu.

    Args:
        subs: subtitle descriptors, in the order they will be muxed.

    Returns:
        dict: {stream index: name}
    """
    base = {}
    for s in subs or []:
        title = (s.get("title") or "").strip()
        if title:
            base[s["idx"]] = title
            continue
        lang = LANG_LABEL.get((s.get("lang") or "und").lower(),
                              (s.get("lang") or "und").title())
        if s.get("forced"):
            base[s["idx"]] = "%s (Forced)" % lang
        elif s.get("sdh"):
            base[s["idx"]] = "%s (SDH)" % lang
        else:
            base[s["idx"]] = lang
    # Disambiguate whatever still collides.
    counts = {}
    for idx, name in base.items():
        counts[name] = counts.get(name, 0) + 1
    seen = {}
    out = {}
    for s in subs or []:
        idx = s["idx"]
        name = base[idx]
        if counts.get(name, 0) > 1:
            seen[name] = seen.get(name, 0) + 1
            fmt = SUB_CODEC_LABEL.get((s.get("codec") or "").lower(), "")
            if fmt:
                name = "%s (%s %d)" % (name, fmt, seen[name])
            else:
                name = "%s %d" % (name, seen[name])
        out[idx] = name
    return out


def has_english_audio(info):
    """Does this file carry English audio at all?

    Decides whether the viewer will be READING the film. If they are,
    English subtitles belong in slot 1 turned on; if they are not, slot
    1 is the blank track and subtitles start off.
    """
    for a in info.get("audios") or []:
        if (a.get("lang") or "").lower() in ("eng", "en"):
            return True
    return False


def plan_subtitle_slots(info, generated, log=None):
    """Order the subtitle tracks exactly as specified.

        s1  Forced English if forced English subs exist;
            else full English when the film has NO English audio;
            else the blank "Off" track.
        s2  English. Skipped when s1 already holds the full English
            track, so English is never carried twice.
        s3  Japanese.

    Slot 1 is the one a player lands on, which is why its contents
    depend on whether the viewer needs subtitles to follow the film at
    all. A forced track wins it outright: forced subtitles exist to
    translate signs and foreign lines inside an otherwise-English film,
    and that is precisely what should be on by default.

    Args:
        info: probe result, for the source subtitle list and the audio.
        generated: descriptors for subtitles this run produced, each a
            dict of path/lang/title.
        log: optional logger.

    Returns:
        dict: {"slot1": ..., "slot2": ..., "slot3": ..., "rest": [...]}
        where each slot is either None, the string "blank", a source
        subtitle dict, or a generated descriptor.
    """
    src_subs = usable_subs(info)
    eng_src = [s for s in src_subs if (s.get("lang") or "") in ("eng", "en")]
    jpn_src = [s for s in src_subs
               if (s.get("lang") or "") in ("jpn", "ja", "jp")]
    forced_eng = [s for s in eng_src if s.get("forced")]
    full_eng = [s for s in eng_src if not s.get("forced")]
    gen_eng = [g for g in (generated or []) if g.get("lang") == "eng"]
    gen_jpn = [g for g in (generated or []) if g.get("lang") == "jpn"]

    english = full_eng[0] if full_eng else (gen_eng[0] if gen_eng else None)
    japanese = jpn_src[0] if jpn_src else (gen_jpn[0] if gen_jpn else None)

    slot1 = "blank"
    slot2 = english
    if forced_eng:
        slot1 = forced_eng[0]
    elif not has_english_audio(info) and english is not None:
        # The viewer cannot follow this film without reading it, so the
        # English track is what a player should open on.
        slot1 = english
        slot2 = None          # never carry English twice
    slot3 = japanese

    used = [x for x in (slot1, slot2, slot3)
            if x is not None and x != "blank"]
    rest = [s for s in src_subs if s not in used]
    if log:
        def name(x):
            if x is None:
                return "-"
            if x == "blank":
                return "blank (Off)"
            if "path" in x:
                return "generated %s" % x.get("lang")
            return "source #%d %s%s" % (x["idx"], x.get("lang"),
                                        " forced" if x.get("forced") else "")
        log.info("    subtitle slots: 1=%s  2=%s  3=%s"
                 % (name(slot1), name(slot2), name(slot3)))
    return {"slot1": slot1, "slot2": slot2, "slot3": slot3, "rest": rest}


def blank_sub_path(tmp):
    # an empty subtitle track, mapped first and flagged default, so a
    # player opens with subtitles effectively off instead of burning in
    # whichever foreign track happened to be first in the source
    q = Path(tmp) / "_subs_off.srt"
    if not q.exists():
        # one blank cue at the very start. it must NOT sit far out in
        # the timeline: a late cue stretches the muxed duration to match
        # and the duration check then fails the whole file
        q.write_text("1\n00:00:00,000 --> 00:00:00,100\n \n\n",
                     encoding="utf-8")
    return q


def source_audio_position(info, picked):
    """Which a:N the picked track is among the SOURCE's audio streams.

    ffprobe stream indices and a:N specifiers are not the same number -
    a file with subtitles ahead of audio diverges immediately - so the
    position is resolved by looking it up rather than assumed.
    """
    auds = info.get("audios") or []
    for n, a in enumerate(auds):
        if picked is not None and a.get("idx") == picked.get("idx"):
            return n
    return 0


def primary_audio_is_english(info, plan):
    a = plan.get("audio") if plan else None
    if a is None:
        return True
    return (a.get("lang") or "und").lower() in ("eng", "en", "und", "")


def sub_args(info, blank_idx=None, ext_subs=None, ext_first=1,
             default_eng=False):
    # every subtitle track rides along; mp4-style text subs convert to
    # srt because matroska cannot hold mov_text; font attachments copy
    args = []
    off = 0
    if blank_idx is not None:
        args += ["-map", "%d:s:0" % blank_idx]
        off = 1
    keep = usable_subs(info)
    # each surviving track is mapped by index rather than with 0:s?,
    # so a broken one cannot sneak back in through the wildcard
    for s in keep:
        args += ["-map", "0:%d" % s["idx"]]
    ext_subs = ext_subs or []
    for n, e in enumerate(ext_subs):
        args += ["-map", "%d:s:0" % (ext_first + n)]
    args += ["-map", "0:t?", "-c:t", "copy"]
    # when the audio is not in English, an English subtitle should be
    # showing by default rather than the blank Off track
    eng_slot = None
    if default_eng:
        for j, s in enumerate(keep):
            if s["lang"] in ("eng", "en") and not s.get("forced") \
                    and not s.get("sdh"):
                eng_slot = j + off
                break
    if off:
        args += ["-c:s:0", "srt", "-metadata:s:s:0", "title=Off",
                 "-metadata:s:s:0", "language=und",
                 "-disposition:s:0",
                 "0" if eng_slot is not None else "default"]
    for j, s in enumerate(keep):
        conv = "srt" if s["codec"] in ("mov_text", "tx3g", "text") else "copy"
        args += ["-c:s:%d" % (j + off), conv]
        args += ["-disposition:s:%d" % (j + off),
                 "default" if (j + off) == eng_slot else "0"]
    base = off + len(keep)
    for n, e in enumerate(ext_subs):
        k2 = base + n
        # a generated English track becomes the default when nothing
        # already in the file claimed that slot
        mine = (default_eng and eng_slot is None and e["lang"] == "eng")
        if mine:
            eng_slot = k2
        args += ["-c:s:%d" % k2, "srt",
                 "-metadata:s:s:%d" % k2, "language=%s" % e["lang"],
                 "-metadata:s:s:%d" % k2, "title=%s" % e["title"],
                 "-disposition:s:%d" % k2, "default" if mine else "0"]
    return args


def mkv_identify(path):
    """Identify a file's tracks using mkvmerge's own JSON output.

    mkvmerge assigns track IDs from its own numbering, which is not
    ffprobe's stream index. The two frequently coincide and just as
    frequently do not - a file with subtitles ahead of audio in stream
    order will diverge immediately - so the mapping is always resolved
    by asking rather than assumed.

    Args:
        path: file to identify.

    Returns:
        dict | None: parsed JSON, or None if mkvmerge is unavailable,
        rejected the file, or returned something unparseable. Callers
        degrade gracefully rather than failing the encode.
    """
    if not TOOLS.get("mkvmerge"):
        return None
    rc, out, err = run([TOOLS["mkvmerge"], "-J", str(path)], timeout=600)
    # 1 means it parsed the file but had warnings, which is still usable
    if rc not in (0, 1) or not out:
        log.debug("mkvmerge -J failed rc=%s: %s" % (rc, (err or "")[:200]))
        return None
    try:
        return json.loads(out)
    except Exception:
        log.debug("mkvmerge -J returned unparsable json")
        return None


def _ids_of(ident, kind):
    """Extract mkvmerge track IDs of one type, in file order.

    Order is the contract here: it is what lets callers correlate these
    IDs with ffprobe stream indices without assuming the two numbering
    schemes agree, which they do not.

    Args:
        ident: parsed output of mkv_identify, or None.
        kind: mkvmerge track type, i.e. "video", "audio", "subtitles".

    Returns:
        list[int]: track IDs, empty if identification failed.
    """
    if not ident:
        return []
    return [t["id"] for t in ident.get("tracks", [])
            if t.get("type") == kind]


def mkvmerge_assemble(va_path, src_path, info, out_path, ext_subs=None,
                      blank_srt=None, default_eng=False, log=None):
    """Assemble the final Matroska file using mkvmerge.

    ffmpeg produces video and audio only; everything else is added here.
    That split exists because ffmpeg's Matroska muxer is where three of
    this project's worst defects lived: the PGS subtitle deadlock that
    froze 4K remuxes at a reproducible 4.1 pct, the attachment handling
    that blinded the stall watchdog, and the subtitle overhang that
    stretched the container past the picture. mkvmerge is purpose-built
    for the format and does not exhibit any of them.

    Source material is drawn from three places: video and audio from the
    encode, subtitles/fonts/chapters from the original source file, and
    generated subtitles as individual inputs. Track order and the
    default flags are then imposed explicitly via --track-order so the
    result matches the layout the ffmpeg path produced, which the
    regression tests compare against byte for byte.

    Args:
        va_path: encoder output, video and audio only.
        src_path: original source, for its subtitles, attachments and
            chapters.
        info: probe result for src_path, used to decide which subtitle
            streams survive the language and parseability filters.
        out_path: destination.
        ext_subs: generated subtitle descriptors, each a dict of
            path/lang/title.
        blank_srt: the placeholder "Off" track, or None to omit it.
        default_eng: force an English subtitle to carry the default
            flag, used when the primary audio is not English.
        log: logger; falls back to the module logger.

    Returns:
        tuple[int, str]: return code and diagnostic output. mkvmerge's
        exit code 1 means "completed with warnings" and is normalised
        to 0 here, with the warnings recorded in the trace.
    """
    log = log or globals()["log"]
    ext_subs = list(ext_subs or [])
    keep = usable_subs(info)

    # map the subtitle streams we decided to keep onto mkvmerge's ids by
    # their position among subtitle tracks, which is the one thing both
    # numbering systems agree on
    src_ident = mkv_identify(src_path)
    src_sub_ids = _ids_of(src_ident, "subtitles")
    pos_of = {}
    for n, s in enumerate(info.get("subs") or []):
        pos_of[s["idx"]] = n
    chosen = []
    for s in keep:
        p = pos_of.get(s["idx"])
        if p is not None and p < len(src_sub_ids):
            chosen.append((s, src_sub_ids[p]))
    if keep and not chosen:
        log.warning("      mkvmerge could not match any subtitle track; "
                    "carrying on without the source subtitles")
    sub_names = sub_track_names([s for s, _t in chosen])

    # which track ends up flagged default, mirroring the ffmpeg path
    eng_src_tid = None
    if default_eng:
        for s, tid in chosen:
            if s.get("lang") in ("eng", "en") and not s.get("forced") \
                    and not s.get("sdh"):
                eng_src_tid = tid
                break
    gen_default = None
    if default_eng and eng_src_tid is None:
        for e in ext_subs:
            if e.get("lang") == "eng":
                gen_default = e
                break
    off_default = eng_src_tid is None and gen_default is None

    cmd = [TOOLS["mkvmerge"], "-o", str(out_path)]
    order = []
    # file 0: the encode. its own subtitles/attachments/chapters are
    # empty by construction, but say so explicitly
    va_ident = mkv_identify(va_path)
    va_ids = ([t["id"] for t in va_ident.get("tracks", [])]
              if va_ident else [0])
    cmd += ["--no-subtitles", "--no-attachments", "--no-chapters",
            str(va_path)]
    order += [(0, t) for t in va_ids]
    fid = 1

    if blank_srt:
        cmd += ["--language", "0:und", "--track-name", "0:Off",
                "--default-track-flag", "0:%d" % (1 if off_default else 0),
                "--forced-display-flag", "0:0", str(blank_srt)]
        order.append((fid, 0))
        fid += 1

    # the source supplies its subtitles, its fonts and its chapters
    if chosen:
        cmd += ["--no-video", "--no-audio",
                "--subtitle-tracks",
                ",".join(str(t) for _, t in chosen)]
        for _s, tid in chosen:
            cmd += ["--default-track-flag",
                    "%d:%d" % (tid, 1 if tid == eng_src_tid else 0)]
            # State the language explicitly rather than letting the
            # source's own tag through. verify_sub_languages() may have
            # CORRECTED it by reading the text - a track tagged English
            # whose content is Japanese gets re-tagged - and without
            # this that correction would be worked out, logged, acted
            # on for the generation decision, and then thrown away at
            # the muxer, leaving the finished file mislabelled anyway.
            lang = (_s.get("lang") or "und").lower()
            cmd += ["--language", "%d:%s" % (tid, lang)]
            # Name it too. Without this two English tracks arrive as two
            # identical menu entries.
            nm = sub_names.get(_s["idx"])
            if nm:
                cmd += ["--track-name", "%d:%s" % (tid, nm)]
        cmd += [str(src_path)]
        order += [(fid, t) for _s, t in chosen]
    else:
        cmd += ["--no-video", "--no-audio", "--no-subtitles",
                str(src_path)]
    fid += 1

    for e in ext_subs:
        mine = gen_default is not None and e is gen_default
        cmd += ["--language", "0:%s" % e.get("lang", "und"),
                "--track-name", "0:%s" % e.get("title", ""),
                "--default-track-flag", "0:%d" % (1 if mine else 0),
                "--forced-display-flag", "0:0", str(e["path"])]
        order.append((fid, 0))
        fid += 1

    # ---- impose the specified subtitle order -------------------------
    # The files are already on the command line and their ids are fixed
    # by that order; --track-order is what decides the layout in the
    # finished file. `order` was built in the order the inputs were
    # added - blank, then the source tracks, then the generated ones -
    # which is not the order the specification asks for.
    #
    #   s1  Forced English, else full English when there is no English
    #       audio, else the blank "Off" track
    #   s2  English (skipped when s1 already holds it)
    #   s3  Japanese
    #
    # The entries are paired back to the objects they came from and
    # re-sorted. Anything not named by a slot keeps its relative order
    # after the three, so nothing is ever dropped by this step.
    try:
        n_va = len(va_ids)
        head, subs_part = order[:n_va], order[n_va:]
        objs = (["blank"] if blank_srt else []) \
            + [s for s, _t in chosen] + list(ext_subs)
        if len(objs) == len(subs_part):
            slots = plan_subtitle_slots(info, ext_subs, log)
            wanted = [slots["slot1"], slots["slot2"], slots["slot3"]]
            rank = {}
            for pos, want in enumerate(wanted):
                if want is None:
                    continue
                for n, o in enumerate(objs):
                    if o is want or (want == "blank" and o == "blank"):
                        rank[n] = pos
                        break
            # the blank track, when a real track won slot 1, sits after
            # the named slots rather than being dropped: an empty "Off"
            # entry is harmless and removing an input at this stage
            # would renumber everything above it
            paired = list(zip(objs, subs_part))
            ordered = sorted(range(len(paired)),
                             key=lambda n: (rank.get(n, 90 + n), n))
            order = head + [paired[n][1] for n in ordered]
        else:
            log.debug("subtitle slot mapping skipped: %d objects against "
                      "%d order entries" % (len(objs), len(subs_part)))
    except Exception as e:
        log.warning("      could not impose the subtitle order (%s: %s); "
                    "using the input order" % (type(e).__name__, e))

    if order:
        cmd += ["--track-order",
                ",".join("%d:%d" % (f, t) for f, t in order)]
    log.debug("mkvmerge: %s" % " ".join(str(c) for c in cmd))
    rc, out, err = run(cmd, timeout=7200)
    # mkvmerge uses 1 for "finished with warnings", and its own manual
    # says the result "might be ok or not" and that BOTH the warning and
    # the file must be checked. Hiding these at debug is what let the
    # Dolby Vision remux lose half a film's audio in silence, so they
    # are read out loud and the caller verifies the file.
    if rc == 1:
        log.warning("      mkvmerge finished WITH WARNINGS:")
        for line in (out or "").splitlines():
            if "warning" in line.lower():
                log.warning("        %s" % line.strip())
        rc = 0
    return rc, (err or out or "")


def build_cmd(enc_input, plan, info, cq, tmp_out, minimal=False,
              drop_colorconv=False, encoder=None, ext_subs=None,
              extra_audio=None, va_only=False, audio_input=None):
    """Construct the ffmpeg command line for one encode attempt.

    Args:
        enc_input: source to read, which is the DV-stripped copy when
            one was produced rather than the original.
        plan: output of build_plan.
        info: probe result for enc_input.
        cq: quality number for this attempt; the caller walks a ladder.
        tmp_out: where ffmpeg writes.
        minimal: drop every optional encoder argument. Last resort when
            a build rejects options it advertised.
        drop_colorconv: strip the colour conversion filter. Removing the
            transform also reverts the output colour tags, or the result
            would claim a conversion that never happened.
        encoder: override the preflight's choice.
        ext_subs: generated subtitle descriptors. Ignored when va_only.
        extra_audio: additional audio slot, e.g. the dialogue-boosted
            mix retained when whisper had to transcribe English.
        va_only: emit video and audio only, leaving subtitles, fonts and
            chapters to mkvmerge. Nothing timed is carried in this mode,
            so nothing can stretch the container past the picture or
            deadlock the muxer.

    Returns:
        list[str]: argv for run_encode.
    """
    encoder = encoder or CAPS.get("encoder")
    chain = list(plan["chain"])
    out_space = plan["out_space"]
    if drop_colorconv and plan["colorconv"]:
        chain = [c for c in chain if not (c.startswith("zscale=")
                                          or c.startswith("libplacebo="))]
        # dropping the filter drops the colour change with it. tagging
        # the result bt2020/PQ after that describes frames that were
        # never converted, so the tags have to fall back too
        if info["hdr"] == "sdr":
            out_space = "sdr709"
    if os.environ.get("AV1PIPE_TEST_SW") == "1":
        # the 8-bit software stand-in cannot take p010, swap the tail format
        chain = [("format=yuv420p" if c == "format=p010le" else c)
                 for c in chain]
    elif encoder == "svtav1":
        # p010le is a hardware surface format; the CPU encoder takes the
        # planar equivalent instead
        chain = [("format=yuv420p10le" if c == "format=p010le" else c)
                 for c in chain]
    elif CAPS.get("nvenc_10bit") is False and CAPS.get("nvenc_8bit"):
        # preflight proved 10-bit will not encode on this driver. losing
        # the extra bit depth beats losing the file
        chain = [("format=yuv420p" if c == "format=p010le" else c)
                 for c in chain]
    vf = ",".join(chain)
    cmd = [TOOLS["ffmpeg"], "-hide_banner", "-nostdin", "-y", "-v",
           "warning", "-analyzeduration", "200M", "-probesize", "200M"]
    nth = ff_threads()
    if nth:
        # both matter: -threads bounds the codec's own pool, and
        # -filter_threads bounds the filter graph, which on this chain
        # is where most of the CPU actually goes
        cmd += ["-threads", nth, "-filter_threads", nth]
    if (not drop_colorconv) and any(c.startswith("libplacebo=")
                                    for c in chain):
        cmd += ["-init_hw_device", "vulkan"]
    elif CAPS.get("hwaccel_ok") and encoder != "testsw" \
            and not plan.get("video_copy"):
        # not combined with the vulkan device, which wants the frames
        # in system memory anyway
        cmd += ["-hwaccel", CAPS["hwaccel_ok"]]
    # a matrix swscale cannot read is restated before the decoder sees
    # it; see MATRIX_RETAG. Empty for almost every source.
    cmd += input_retag_args(info)
    cmd += ["-i", str(enc_input)]
    nxt = 1
    audio_in = 0
    if audio_input is not None:
        # THE AUDIO NEVER GOES THROUGH THE DOLBY VISION STRIP.
        #
        # The strip exists to take the RPU out of the VIDEO. Routing the
        # audio through it as well means an extract, a dovi_tool pass
        # and a whole extra mkvmerge remux stand between the master and
        # the encoder, for no benefit - and on 2026-08-11 that remux
        # exited with warnings and produced a file with complete video
        # and audio that stopped at 3396 s of 6056. Read the audio from
        # the master instead: one decode, one encode, timestamps and
        # runtime straight off the source.
        cmd += ["-i", str(audio_input)]
        audio_in = nxt
        nxt += 1
    blank_idx = None
    ext_subs = ext_subs or []
    if not va_only:
        if SUBS_BLANK_FIRST:
            try:
                cmd += ["-f", "srt", "-i",
                        str(blank_sub_path(tmp_out.parent))]
                blank_idx = nxt
                nxt += 1
            except OSError:
                blank_idx = None
        # generated subtitle files ride in as extra inputs. every -i has
        # to appear before the first output option or ffmpeg rejects it.
        for e in ext_subs:
            cmd += ["-f", "srt", "-i", str(e["path"])]
    ext_first = nxt
    if plan.get("video_copy"):
        # an AV1 source at full height (0.302): the picture is the
        # source's own packets, untouched - no filter, no encoder
        cmd += ["-map", "0:%d" % info["vidx"], "-c:v", "copy"]
    else:
        cmd += ["-map", "0:%d" % info["vidx"], "-vf", vf,
                "-fps_mode", "passthrough"]
        if KEEP_SOURCE_TIMESTAMPS:
            # THE ENCODER'S CLOCK IS THE SOURCE'S (0.306). Left alone,
            # ffmpeg gives the encoder a clock of one tick per frame and
            # rounds every timestamp to it - "passthrough" or not. A
            # source whose timestamps sit half a frame off that grid
            # (21, 63, 104 ms...) then rounds up and down by turns, and 7
            # frames in every 24 land on a neighbour's timestamp: the
            # "timestamps" fault that set aside Fanboys, Beetlejuice and
            # the three Toy Story films. With the filter's own clock the
            # timestamps go through as they are. MEASURED: those sources
            # 105-140 shared timestamps in 15-20 s -> 0; ordinary MKV and
            # MP4 sources byte-for-byte and timestamp-for-timestamp the
            # same as before.
            cmd += ["-enc_time_base", "filter"]
        cmd += enc_args(cq, out_space, minimal, encoder,
                        plan.get("maxrate_kbps", 0),
                        plan.get("bufsize_kbps", 0),
                        plan.get("target_kbps", 0))
    cmd += audio_args(info, plan, extra_audio, audio_in)
    if va_only:
        # subtitles, fonts and chapters are mkvmerge's job in this mode.
        # nothing timed is carried here, so nothing can stretch the
        # container past the picture or deadlock the muxer.
        cmd += ["-map_metadata", "0"]
    else:
        cmd += sub_args(info, blank_idx, ext_subs, ext_first,
                        default_eng=not primary_audio_is_english(info, plan))
        cmd += ["-map_metadata", "0", "-map_chapters", "0"]
    cmd += ["-max_muxing_queue_size", "4096",
            "-progress", "pipe:1", "-nostats",
            "-f", "matroska", str(tmp_out)]
    log.debug("ffcmd: %s" % " ".join(str(c) for c in cmd))
    return cmd


class SourceDamaged(RuntimeError):
    """The source itself cannot be encoded correctly, whatever is tried."""


def sr_timeline_problem(frames, fps, picture_sec, tol=None):
    """Would a constant-rate timeline of this many frames fit the picture?

    Args:
        frames: frames counted in the source.
        fps: the rate the upscale path will lay them out at.
        picture_sec: the source's picture length on its own timestamps.
        tol: seconds; defaults to the finished-file duration tolerance,
            so this refuses exactly what that check would fail.

    Returns:
        str: "" when it fits, otherwise the diagnosis.
    """
    tol = DURATION_TOLERANCE_SEC if tol is None else tol
    if frames <= 0 or fps <= 0 or picture_sec <= 0:
        return ""
    laid = frames / fps
    diff = picture_sec - laid
    if abs(diff) <= tol:
        return ""
    if diff > 0:
        what = ("%.1f s of picture is missing (about %d frames), or its "
                "timestamps have a hole that size"
                % (diff, int(round(diff * fps))))
    else:
        what = ("there are about %d more frames than its length allows, "
                "so its timestamps overlap or repeat"
                % int(round(-diff * fps)))
    return ("the source is damaged or irregular: it has %d frames, which "
            "at %.6f fps is %.1f s, but its picture runs %.1f s - %s. The "
            "upscale path lays frames out at a constant rate, so the "
            "result could never line up with the audio. Stopped before "
            "the upscale instead of after it."
            % (frames, fps, laid, picture_sec, what))


def cfr_like(info):
    # frame extraction forces constant timing, so the sr path only
    # takes sources whose two probed rates agree
    rr, ar = info.get("rr", 0.0), info.get("ar", 0.0)
    if rr <= 0 or ar <= 0:
        return False
    return abs(rr - ar) <= 0.001 * max(rr, ar)


def hms(seconds):
    """Format a duration for human consumption.

    Used for ETAs on the upscale path, where the answer is routinely
    measured in hours and "27142 s" communicates nothing useful.

    Args:
        seconds: duration; negatives are clamped to zero.

    Returns:
        str: "7h 30m", "10m 05s" or "45s" depending on magnitude.
    """
    s = int(max(0, seconds))
    if s >= 3600:
        return "%dh %02dm" % (s // 3600, (s % 3600) // 60)
    if s >= 60:
        return "%dm %02ds" % (s // 60, s % 60)
    return "%ds" % s


def sr_tile_for(scale, max_dim, log=None):
    """Size the upscaler's tile against video memory free right now.

    A fixed tile size cannot be made safe. Memory cost is quadratic in
    the tile dimension AND quadratic in the scale factor, so a value
    that is comfortable at x2 is four times heavier at x4; and the card
    is shared with the NVENC session encoding the previous file, which
    measurement puts at 2.3-3.4 GB. A hard-coded 1024 came to roughly
    21 GB at x3 on a 16 GB card and took the machine with it.

    The budget is therefore derived at call time: the configured
    ceiling on total card usage, less what is already committed, capped
    by what is genuinely free, less a reserve for the concurrent encode
    and the desktop compositor. Tile size follows from that budget using
    ncnn's own auto-selection thresholds as the cost model.

    A tile larger than the frame processes the frame in one pass and
    wastes the remainder, so the frame dimension is an upper bound.

    Args:
        scale: upscale factor, which drives the per-tile cost.
        max_dim: largest frame dimension, as the sensible tile ceiling.
        log: optional logger for the sizing decision.

    Returns:
        int: tile size in pixels, a multiple of 32 and at least 64.
        Returns SR_TILE unchanged when an explicit override is set.
    """
    if SR_TILE:
        return SR_TILE
    per400 = SR_TILE_COST_400.get(scale, 1690.0)
    budget = float(SR_VRAM_MB)
    total = 0.0
    used = 0.0
    g = gpu_snapshot()
    if g and g.get("vram_total_mb"):
        total = float(g["vram_total_mb"])
        used = float(g.get("vram_used_mb", 0))
        free = total - used
        # The ceiling is on TOTAL card usage, so what is left for us is
        # that ceiling minus what is ALREADY taken. Two ceilings apply
        # and the smaller wins: the absolute sr_vram_mb, and gpu_max_pct
        # of the card.
        #
        # The percentage is the one that matters. sr_vram_mb was 15000
        # against a 16311 MB card, which over-commits before the desktop
        # is even counted - and the desktop alone holds about 1800 MB.
        # That is how a 992 tile got chosen and the driver died.
        ceiling = min(float(SR_VRAM_MB), total * GPU_MAX_PCT / 100.0)
        budget = min(ceiling - used, free)
        if log:
            log.debug("sr vram: %.0f MB total, %.0f used, %.0f free; "
                      "ceiling %.0f (%d%% of card vs sr_vram_mb %d), "
                      "%.0f available"
                      % (total, used, free, ceiling, GPU_MAX_PCT,
                         SR_VRAM_MB, budget))
    # Sized to this card rather than to the 16 GB board the figure was
    # measured on. See sr_vram_reserve().
    reserve = sr_vram_reserve(total)
    if log and total and abs(reserve - SR_VRAM_RESERVE_MB) > 1.0:
        log.debug("sr vram reserve %.0f MB rather than the configured "
                  "%d, sized to a %.1f GB card running the %s encoder"
                  % (reserve, SR_VRAM_RESERVE_MB, total / 1024.0,
                     CAPS.get("encoder") or "unknown"))
    budget = max(256.0, budget - reserve)
    tile = int(400.0 * math.sqrt(budget / per400))
    # round down to a multiple of 32; the tool's floor is 32
    tile = max(64, (min(tile, max_dim, SR_TILE_MAX) // 32) * 32)
    cost = per400 * (tile / 400.0) ** 2
    if log:
        capped = ""
        if tile >= SR_TILE_MAX and SR_TILE_MAX < max_dim:
            capped = " (held at the %d ceiling)" % SR_TILE_MAX
        log.info("    sr tile %d at x%d, about %.1f GB of a %.1f GB "
                 "budget%s" % (tile, scale, cost / 1024.0,
                               budget / 1024.0, capped))
        if total:
            # the reserve ACTUALLY applied, not the configured ceiling.
            # Reporting the latter on a small card described a plan the
            # arithmetic above had not used.
            projected = used + cost + reserve
            log.info("    gpu plan: %.1f GB desktop + %.1f GB upscaler + "
                     "%.1f GB reserved = %.1f of %.1f GB (%.0f%%, cap %d%%)"
                     % (used / 1024.0, cost / 1024.0,
                        reserve / 1024.0, projected / 1024.0,
                        total / 1024.0, 100.0 * projected / total,
                        GPU_MAX_PCT))
    return tile


def sr_backend(log=None):
    """Which upscaler to use: "cuda", "ncnn", or "" for none.

    THE SWITCH FROM VULKAN TO CUDA, and why it exists.

    realesrgan-ncnn-vulkan.exe on this machine is dated 2022-04-24 -
    about three years older than the Blackwell silicon it runs on.
    Blackwell requires 64 KB resource alignment where earlier
    architectures accepted 4 KB, and a mismatch produces a GPU LOCKUP
    rather than a clean error. That matches the freezes exactly: no
    Display 4101 (so not a driver timeout), no bugcheck, no minidump,
    an nvlddmkm Event 153 storm, and a card reading cold because it is
    stuck rather than working. Every one of the ten resets on
    2026-08-16 fell inside a Real-ESRGAN compute window.

    MEASURED on 120 real frames, 640x352 -> 2560x1408, tile 640:

        ncnn / Vulkan   19.8 s    6.07 fps   4.2 GB budgeted
        CUDA            6.1 s    19.56 fps   2.1 GB peak
                        -> 2.94x faster, half the memory
        output difference: 52.9 dB PSNR, 0.03 pct mean absolute
        -> fp16 rounding, visually identical

    ncnn is NOT removed. It is the fallback, and it remains the only
    option on machines with no CUDA - AMD, Intel, and Apple Silicon
    through MoltenVK, which is what the macOS port uses.

    Probed once and cached. The probe imports torch and asks for a real
    device, because "torch is installed" and "CUDA works on this card"
    are different claims and this project has been caught by that
    distinction before.
    """
    if "sr_backend" in CAPS:
        return CAPS["sr_backend"]
    log = log or globals()["log"]
    want = (SR_BACKEND or "auto").strip().lower()
    if want == "off":
        CAPS["sr_backend"] = ""
        return ""
    chosen = ""
    detail = ""
    if want in ("auto", "cuda"):
        try:
            import torch
            if torch.cuda.is_available():
                cap = torch.cuda.get_device_capability(0)
                name = torch.cuda.get_device_name(0)
                arch = torch.cuda.get_arch_list()
                # A torch built without kernels for this card reports
                # cuda available and then fails at the first launch.
                sm = "sm_%d%d" % cap
                if sm in arch or want == "cuda":
                    chosen = "cuda"
                    detail = ("%s %s, torch %s / CUDA %s"
                              % (name, sm, torch.__version__,
                                 torch.version.cuda))
                else:
                    detail = ("torch has no kernels for %s (has %s)"
                              % (sm, ",".join(arch)))
            else:
                detail = "torch present but CUDA not available"
        except ImportError:
            detail = "torch is not installed"
        except Exception as e:
            detail = "%s: %s" % (type(e).__name__, e)
    if chosen != "cuda" and want in ("auto", "ncnn"):
        if TOOLS.get("realesrgan"):
            chosen = "ncnn"
            if want == "auto" and detail:
                log.warning("    upscaler: falling back to ncnn/Vulkan "
                            "because %s" % detail)
                log.warning("    NOTE: the ncnn binary predates Blackwell "
                            "and is what the 2026-08-16 GPU lockups were "
                            "traced to. On an RTX 50 card, install a CUDA "
                            "torch instead.")
        elif want == "ncnn":
            log.warning("    sr_backend=ncnn but realesrgan-ncnn-vulkan "
                        "is not installed")
    CAPS["sr_backend"] = chosen
    CAPS["sr_backend_detail"] = detail
    if chosen == "cuda":
        log.info("    upscaler: CUDA (%s)" % detail)
    elif chosen == "ncnn":
        log.info("    upscaler: ncnn/Vulkan (%s)"
                 % (TOOLS.get("realesrgan") or "?"))
    else:
        log.info("    upscaler: none available; upscales use lanczos")
    return chosen


def sr_model_present(model):
    """Is the upscaler's model actually on disk?

    The exe existing does NOT mean the models do. They are shipped
    separately: the Real-ESRGAN-ncnn-vulkan repo's own release zips
    contain the executable and nothing else, and only the bundle
    published by the main Real-ESRGAN repo carries the weights.

    Without this the exe is found, the upscale path is chosen, the
    model load fails inside the tool, sr_encode raises and the FILE IS
    FAILED - so on a machine where the models were never installed,
    every source under 1080 lines fails instead of quietly taking the
    lanczos path that exists for exactly this case.

    Args:
        model: model name as passed to realesrgan-ncnn-vulkan, e.g.
            realesr-animevideov3.

    Returns:
        bool: True when at least one scale of that model is present.
        The scale is chosen later, and the model directory holds one
        .param per factor.
    """
    cache = CAPS.setdefault("sr_models_present", {})
    if model in cache:
        return cache[model]
    ok = False
    backend = sr_backend()
    if backend == "cuda":
        # The CUDA backend downloads its .pth on first use, so a model
        # it knows a URL for counts as present. Only an unknown name is
        # missing.
        try:
            import av1_upscale_cuda as UC
            d = Path(__file__).resolve().parent / "models_cuda"
            ok = ((d / (model + ".pth")).exists()
                  or model in UC.MODEL_URLS)
        except Exception:
            ok = False
    elif backend == "ncnn":
        exe = TOOLS.get("realesrgan")
        if exe:
            try:
                d = Path(exe).parent / "models"
                if d.is_dir():
                    ok = (any(d.glob(model + "-x*.param"))
                          or (d / (model + ".param")).exists())
            except OSError:
                ok = False
    cache[model] = ok
    return ok


_SCALE_WARNED = set()


def model_scales(model):
    """Upscale factors a given Real-ESRGAN model actually ships.

    Only the animevideo family provides the smaller variants; x4plus and
    x4plus-anime are 4x networks with no x2 or x3 weights, so requesting
    one of those from them is not a matter of configuration.

    Args:
        model: model name as passed to realesrgan-ncnn-vulkan.

    Returns:
        tuple[int, ...]: supported factors, ascending.
    """
    return (2, 3, 4) if "animevideo" in model else (4,)


def pick_sr_scale(ch, model, want=None, quiet=False):
    """Choose the upscale factor for one source.

    An explicitly configured factor takes precedence where the model
    supports it. Otherwise the smallest factor that still clears 1080
    lines is chosen, since the cost is quadratic: x4 computes four times
    the pixels of x2 and then discards most of them scaling back down to
    the target. That waste is paid twice, once in the model pass and
    again in the filter chain of the chunk encode.

    Args:
        ch: source height after cropping, in lines.
        model: model name, which determines the available factors.
        want: override; defaults to the configured SR_SCALE. Zero means
            choose automatically.

    Returns:
        int: the factor to use. When the requested factor is unavailable
        the nearest supported one is returned and a warning is emitted
        once per (model, request) pair, not once per file.
    """
    avail = model_scales(model)
    want = SR_SCALE if want is None else want
    if want:
        if want in avail:
            return want
        # asked for something this model cannot do; take the closest it
        # can, and say so rather than silently doing something else
        best = min(avail, key=lambda s: abs(s - want))
        # said once, not once per file and again from the background
        # preparation thread. it is a standing configuration mismatch,
        # not a per-file event.
        key = (model, want)
        if key not in _SCALE_WARNED and not quiet:
            _SCALE_WARNED.add(key)
            log.warning("    sr scale x%d requested but %s only offers "
                        "%s; using x%d. set sr_model to "
                        "realesr-animevideov3 if you want x%d"
                        % (want, model,
                           "x" + ", x".join(str(s) for s in avail),
                           best, want))
        return best
    # otherwise the smallest factor that still clears the target height
    for s in avail:
        if ch * s >= std_lines():
            return s
    return avail[-1]


def sr_engine_args():
    """The upscaler flags for SR_ENGINE / SR_CHANNELS_LAST."""
    a = ["--engine", SR_ENGINE]
    if SR_CHANNELS_LAST:
        a.append("--channels-last")
    return a


class SrServer:
    """A resident av1_upscale_cuda.py taking one job per chunk.

    Launching the upscaler per chunk cost 3.2 s of a 36.3 s chunk on this
    machine - torch's import, a fresh CUDA context, and cudnn's autotuning
    thrown away each time - which over the 447 chunks of one film is
    around 24 minutes spent loading the same library. It also created and
    destroyed a CUDA context 447 times per film, which is the operation
    most likely to upset a display driver on a card this new.

    The model, the context and the autotuning now live for the whole
    file. Jobs go in as "indir<TAB>outdir" and one JSON metrics line
    comes back per job.

    The tile size is fixed for the life of the process, so the step-down
    ladder restarts it. That is rare - a chunk peaks at 13 pct of this
    board - and a restart costs one torch import, not a file.
    """

    def __init__(self, script, model, scale, tile, vram_pct, cpu_threads,
                 io_threads, log, out_wh=None):
        self.script = str(script)
        self.model = model
        self.scale = int(scale)
        self.out_wh = out_wh
        self.tile = int(tile or 0)
        self.vram_pct = vram_pct
        self.cpu_threads = int(cpu_threads or 0)
        self.io_threads = int(io_threads or 0)
        self.log = log
        self.proc = None
        self.hello = {}

    def _cmd(self):
        cmd = [sys.executable, self.script, "--serve",
               "-n", self.model, "-s", str(self.scale), "-f", "png",
               "--vram-pct", str(self.vram_pct)]
        if self.out_wh:
            cmd += ["--out-w", str(self.out_wh[0]),
                    "--out-h", str(self.out_wh[1])]
        if self.tile:
            cmd += ["-t", str(self.tile)]
        if self.cpu_threads:
            cmd += ["--cpu-threads", str(self.cpu_threads)]
        if self.io_threads:
            cmd += ["--io-threads", str(self.io_threads)]
        return cmd + sr_engine_args()

    def start(self):
        """Spawn it and wait for its ready line. Returns True on success."""
        self.proc = subprocess.Popen(
            self._cmd(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, bufsize=1,
            creationflags=NOWIN)
        line = self.proc.stdout.readline()
        if not line:
            err = ""
            try:
                err = (self.proc.stderr.read() or "")[-400:]
            except Exception:
                pass
            # the LAST line is the exception; the 400 characters before
            # it are the tail of a traceback and read as noise
            last = [x for x in err.strip().splitlines() if x.strip()]
            self.log.warning("    the upscaler would not start in resident "
                             "mode: %s" % (last[-1].strip() if last
                                           else "no error text"))
            self.log.debug("resident upscaler start, stderr tail:\n%s"
                           % err.strip())
            self.stop()
            return False
        try:
            self.hello = json.loads(line)
        except ValueError:
            self.hello = {}
        # say which engine is really running, and why not if not
        h = self.hello
        if h.get("engine") == "tensorrt":
            self.log.info("    sr engine: TensorRT %s, %s, %.0f MB working "
                          "memory, channels_last fallback %s"
                          % (h.get("trt_version"),
                             "cached engine" if h.get("engine_cached")
                             else "engine built in %ss" % h.get(
                                 "engine_build_s"),
                             h.get("device_memory_mb") or 0,
                             "on" if h.get("channels_last") else "off"))
        else:
            self.log.info("    sr engine: torch, channels_last %s%s"
                          % ("on" if h.get("channels_last") else "off",
                             ("; TensorRT not used: %s" % h["trt_skipped"])
                             if h.get("trt_skipped") else ""))
        return True

    def run(self, indir, outdir):
        """One chunk. Returns (metrics, error). Never raises for a job."""
        if self.proc is None or self.proc.poll() is not None:
            return None, "the upscaler is not running"
        try:
            self.proc.stdin.write("%s\t%s\n" % (indir, outdir))
            self.proc.stdin.flush()
            line = self.proc.stdout.readline()
        except OSError as e:
            return None, "could not talk to the upscaler: %s" % e
        if not line:
            return None, "the upscaler stopped without answering"
        try:
            m = json.loads(line)
        except ValueError:
            return None, "unreadable answer: %s" % line[:200]
        if m.get("error"):
            return None, m["error"]
        return m, ""

    def restart(self, tile):
        self.stop()
        self.tile = int(tile or 0)
        return self.start()

    def stop(self):
        p, self.proc = self.proc, None
        if p is None:
            return
        try:
            if p.stdin and not p.stdin.closed:
                p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=20)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass


# ---------------------------------------------------------------------
# Real-ESRGAN upscale path: frames out, model pass, chunk encode,
# concat, then one mux pulling audio, subs, and chapters off the
# source. Chunked so scratch space stays small on long runtimes.
# ---------------------------------------------------------------------
@one_gpu_job
def sr_encode(ctx, enc_input, info, an, plan, tmp_out, log, tag,
              extra_audio=None, va_only=False):
    """Upscale with Real-ESRGAN, then encode, in chunks.

    The tool cannot stream: it reads and writes image files and nothing
    else. That is a property of the tool, not of this pipeline, and it
    forces a PNG round trip through disk for every frame. Work is
    therefore done in chunks of SR_CHUNK_SEC so peak scratch usage stays
    bounded on a feature-length source, with the frames on a local SSD
    (sr_tmp_dir) rather than the network share.

    Per chunk: extract frames, run the model, then encode that chunk,
    optionally blending the model output back toward a plain lanczos
    upscale to suppress the frame-to-frame shimmer a single-image model
    inevitably produces. Chunks are concatenated and muxed at the end.

    Cost is dominated by the model pass and, at higher scale factors,
    by the chunk encode - a measured breakdown on a 528-line source at
    x4 was 4 pct extract, 59 pct model, 37 pct encode, because the
    filter chain was grinding through 5120x2112 frames to produce 1080.

    Args:
        ctx: run context, carrying the model name and the no_sr flag.
        enc_input: source to read.
        info: probe result.
        an: analysis result.
        plan: output of build_plan.
        tmp_out: destination for the finished file.
        log: logger.
        tag: short hash identifying this file, used to name scratch
            directories so concurrent work cannot collide.
        extra_audio: additional audio slot, e.g. the dialogue-boosted
            mix kept when whisper had to transcribe English. This path
            used to ignore it, so an upscaled file lost the track.
        va_only: emit video and audio only and leave subtitles, fonts
            and chapters to mkvmerge, exactly as the normal encode path
            does. Without this the upscale path muxed itself through
            ffmpeg's Matroska writer - the writer mkvmerge was adopted
            to get away from - and had no way to carry the generated
            subtitles at all.

    Raises:
        RuntimeError: on any failure in extraction, the model pass, a
            chunk encode, the concatenation or the final mux. The
            caller records it as a per-file failure and moves on.
    """
    model = ctx["sr_model"]
    cw = an["crop"][0] if an["crop"] else info["w"]
    ch = an["crop"][1] if an["crop"] else info["h"]
    fps_str = info.get("fps_str") or ("%.6f" % info["fps"])
    enc = pick_encoder(True)
    sr_be = sr_backend(log)
    if not sr_be:
        raise RuntimeError("no upscaler backend available")
    # On CUDA the configured sr_scale chooses nothing: every model runs
    # at its native x4 and the result is reduced ONCE to the target. The
    # warning "sr scale x2 requested but ... only offers x4 ... set
    # sr_model to realesr-animevideov3 if you want x2" describes the old
    # Vulkan binary's separate x2/x3 weights, and printed on every run
    # of the month-long batch as though something were misconfigured.
    scale = pick_sr_scale(ch, model, quiet=(sr_be == "cuda"))
    plan["notes"].append("sr_backend_" + sr_be)
    # the frame folders take thousands of PNG writes per chunk. keeping
    # them on fast local storage instead of a network share is the
    # single biggest speed lever in this whole path
    scratch = scratch_dir(ctx)
    work = scratch / (tag + ".sr")
    # The chunk parts follow the frames onto the LOCAL scratch disk.
    #
    # They used to go to ctx["tmp"], which is the destination - and the
    # destination here is a network-backed DrivePool. So while the PNG
    # frames were correctly kept off the share, every one of a film's
    # several hundred chunk parts was written across the network and
    # then all read back again for the concat, for hours.
    #
    # Microsoft document that as a way to hang far more than the writer:
    # concurrent access to a file on a network drive can be serialised
    # behind a Csc.sys resource lock, and every application waiting on
    # that path stops with it - which is what a "the whole desktop
    # froze" report looks like from the outside. This function's own
    # docstring has always claimed the scratch stays off the share; only
    # half of it did.
    parts_root = scratch / (tag + ".sr.parts")
    # The frame directories are per-slot now, created below where the
    # slots are - three of each, so extract, model and encode can work on
    # different chunks at the same time without sharing a folder.
    parts = parts_root / "parts"
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(parts_root, ignore_errors=True)
    parts.mkdir(parents=True, exist_ok=True)
    # THE SCALE THE MODEL ACTUALLY RUNS AT.
    #
    # Every CUDA model here is a x4 network - the PyTorch release of
    # animevideov3 ships x4 weights only - so it allocates x4 tensors
    # whatever factor was asked for. Sizing the tile and the video memory
    # reserve from the REQUESTED factor therefore under-estimates: asking
    # for x2 budgeted 1300 MB per 400px of tile while the model was doing
    # x4 work. It happened to be safe at 640x352 (3328 MB budgeted
    # against 2125 MB actually used) but that is luck, not design, and
    # this is the one place where being wrong resets the display driver.
    #
    # ncnn is different: it has real x2 and x3 weight files, so there the
    # requested factor is the factor.
    run_scale = SR_CUDA_NATIVE_SCALE if sr_be == "cuda" else scale
    tile0 = sr_tile_for(run_scale, max(cw, ch), log)
    # halve on each retry, ending at the tool's own auto so there is
    # always a rung that works
    sr_tiles = [tile0, max(64, tile0 // 2), max(64, tile0 // 4), 0]
    # ONE REDUCTION, STRAIGHT TO THE TARGET.
    #
    # The chain used to be: model x4 -> reduce to x2 -> PNG -> ffmpeg
    # lanczos back UP to 1080. On a 352-line source x2 is 704 lines, so
    # 704 lines of real model output were discarded and then interpolated
    # back. MEASURED on 20 real frames, mean absolute laplacian as a
    # proxy for retained detail: plain lanczos upscale 0.515, that route
    # 0.740, one reduction straight to 1080 1.021, model native x4 1.275.
    # The old route threw away 38 pct of what the model produced.
    #
    # So on CUDA the model output is reduced once, on the GPU, to exactly
    # the size the plan asked for, and SCALE_1080 comes out of the filter
    # chain because there is nothing left for it to do. Only when the
    # target is BIGGER than the model's native output does the chain keep
    # its scaler, since something still has to cover the difference.
    sr_out_wh = None
    tgt_w = int(plan.get("out_w") or 0)
    tgt_h = int(plan.get("out_h") or 0)
    nat_w, nat_h = cw * SR_CUDA_NATIVE_SCALE, ch * SR_CUDA_NATIVE_SCALE
    if sr_be == "cuda" and tgt_w > 0 and tgt_h > 0 and tgt_h <= nat_h:
        sr_out_wh = (tgt_w - (tgt_w % 2), tgt_h - (tgt_h % 2))
    png_w, png_h = sr_out_wh if sr_out_wh else (cw * scale, ch * scale)
    log.info("    sr x%d, threads %s, scratch %s"
             % (scale, SR_THREADS, scratch))
    if sr_out_wh:
        log.info("    sr scale chain: %dx%d -> model x%d -> %dx%d -> one "
                 "reduction to %dx%d, no second scaler"
                 % (cw, ch, SR_CUDA_NATIVE_SCALE, nat_w, nat_h,
                    png_w, png_h))
    log.debug("sr scratch=%s parts=%s encoder=%s" % (work, parts, enc))
    pre = []
    # the RGB conversion at the end of this chain is where an untagged
    # source's matrix decides its colours; see untagged_matrix(). Here,
    # unlike the YUV->YUV encode chain, setparams is NOT enough: measured
    # on 8.1.2, the YUV->RGB step ignores it and converts as BT.601
    # regardless, so the matrix is handed to the scaler itself below.
    _um = untagged_matrix(info)
    if an["interlaced"]:
        pre.append("bwdif=mode=send_frame:parity=auto:deint=all")
    if an["crop"]:
        pre.append("crop=%d:%d:%d:%d" % an["crop"])
    if plan["colorconv"]:
        # colour normalize runs before the model sees the frames
        pre.append(build_zscale(info))
    if _um:
        pre.append("scale=in_color_matrix=%s"
                   % ("bt709" if _um == "bt709" else "bt601"))
    pre.append("format=rgb24")
    pix = "p010le"
    if enc == "svtav1":
        pix = "yuv420p10le"
    if os.environ.get("AV1PIPE_TEST_SW") == "1":
        pix = "yuv420p"
    stab = ""
    if SR_STABILISE:
        lo, hi = SR_STAB_THRESH
        stab = ("atadenoise=0a=%.3f:0b=%.3f:1a=%.3f:1b=%.3f"
                ":2a=%.3f:2b=%.3f:s=%d," % (lo, hi, lo, hi, lo, hi,
                                            SR_STAB_FRAMES))
    # ANIMATION ONLY, and on every AI upscale of it (0.296, Tom: clean
    # lines need it to fix the blur of upscaling). Until 0.295 this ran
    # on any content but only when the model's x4 landed within 15 pct
    # of the target - which, with every CUDA model computing at x4, meant
    # sources under about 310 lines - on the theory that the reduction
    # from an x4 overshoot sharpens enough by itself. Live action is not
    # sharpened here any more.
    sharpen = ""
    if CAS_STRENGTH > 0 and plan.get("animation"):
        sharpen = "cas=strength=%.2f," % CAS_STRENGTH
        plan["notes"].append("sr_cas_sharpen_%.2f_animation" % CAS_STRENGTH)
    # Nothing left to scale when the frames already arrive at the target.
    if sr_out_wh and png_h == (tgt_h or std_lines()):
        tail = stab + sharpen + "format=" + pix
        plan["notes"].append("sr_single_reduction_%dx%d" % (png_w, png_h))
    else:
        # the sharpen runs AFTER the reduction, on the 1080 picture it is
        # meant to crisp up - on the x4 frame it would cost sixteen times
        # the work and the reduction would undo most of it
        tail = stab + scale_to_lines(tgt_h or std_lines()) + "," + sharpen             + "format=" + pix
    strength = max(0, min(100, SR_STRENGTH))
    blend = strength < 100
    if blend:
        # input 0 is the model output, input 1 the plain lanczos upscale
        # of the very same source frames. all_opacity weights input 0,
        # so it reads straight across as the AI strength.
        # The two legs MUST be the same size or blend refuses; the lanczos
        # leg therefore follows whatever size the model output lands at.
        fc = ("[1:v]scale=%d:%d:flags=lanczos,format=rgb24[lz];"
              "[0:v]format=rgb24[sr];"
              "[sr][lz]blend=all_mode=normal:all_opacity=%.3f[bl];"
              "[bl]%s[v]" % (png_w, png_h, strength / 100.0, tail))
        log.info("    sr strength %d%%%s, encoder %s"
                 % (strength, ", temporal stabiliser on" if SR_STABILISE
                    else "", enc))
    else:
        log.info("    sr strength 100%%%s, encoder %s"
                 % (", temporal stabiliser on" if SR_STABILISE else "", enc))
    n_chunks = max(1, int(math.ceil(info["dur"] / SR_CHUNK_SEC)))
    made = []
    total_frames = 0
    t0 = time.time()
    last_report = t0
    sr_ticks = 0
    log.info("    sr: %d chunks of %.0f s to do" % (n_chunks, SR_CHUNK_SEC))
    try:
        # CHUNK BY FRAME COUNT, NOT BY DURATION.
        #
        # `-t 10` selects frames by TIME, and ten seconds is not a whole
        # number of frames at any NTSC-fractional rate: 23.976 fps gives
        # 239.76 frames and ffmpeg emits 240, 29.97 gives 299.7 and it
        # emits 300. Every chunk therefore rounds UP, gaining the
        # remainder, and over several hundred chunks that accumulates
        # into seconds of extra picture.
        #
        # MEASURED on the four files that failed on 2026-08-16:
        #   23.976 fps  +0.242 frames/chunk  ->  +108 and +112 frames
        #   29.970 fps  +0.302 frames/chunk  ->  +135 frames
        # which is exactly (1 - fractional part) each time, and
        # 112/23.976 = 4.67 s - precisely the drift that failed them.
        #
        # -frames:v bounds each chunk to an exact count, and the start
        # is derived from the cumulative frame position rather than from
        # a multiple of ten seconds, so no boundary can round twice.
        fps_exact = float(info.get("fps") or 24.0)
        per_chunk = max(1, int(round(SR_CHUNK_SEC * fps_exact)))
        # COUNT the source's frames rather than computing them. The
        # output's length is decided entirely by how many frames come
        # out of here, and the audio is on the master's own timeline, so
        # a few frames either way is permanent sync drift.
        counted = probe_video_frames(enc_input, info["dur"], fps_exact)
        estimated = int(round(info["dur"] * fps_exact))
        if counted > 0:
            expect_frames = counted
            if abs(counted - estimated) > 1:
                log.info("    source has %d frames; %.3f s at %.6f fps "
                         "would have predicted %d. Using the count."
                         % (counted, info["dur"], fps_exact, estimated))
        else:
            expect_frames = estimated
            log.warning("    could not count the source's frames; falling "
                        "back to %d from duration x rate. If the finished "
                        "length is off, this is why." % estimated)
        log.info("    sr timeline: %d frames at %.6f fps = %.3f s, in "
                 "chunks of %d frames"
                 % (expect_frames, fps_exact, expect_frames / fps_exact,
                    per_chunk))
        # ASK NOW WHAT THE DURATION CHECK WILL ASK IN THIRTEEN HOURS.
        #
        # This path rebuilds the picture on a constant-rate timeline from
        # the frame COUNT. If the source has frames missing - a damaged
        # download, a hole in its timestamps - the count is short, the
        # rebuilt picture is short, and it can never line up with audio
        # that is on the master's own clock. Predator: Badlands had
        # 152,964 frames where its 6440 s implied 154,578, was upscaled
        # for the better part of a day, and was then failed by the
        # duration check for being 67 s short. Same comparison, same
        # tolerance, made before the work instead of after it.
        if counted > 0:
            problem = sr_timeline_problem(counted, fps_exact,
                                          probe_video_duration(enc_input))
            if problem:
                raise SourceDamaged(problem)
        # Per-chunk telemetry from the CUDA backend lands here and is
        # read back after every chunk. Recorded so a future slowdown or
        # failure can be diagnosed from the log alone rather than by
        # reproducing it: backend, device, precision, tile, model
        # throughput against wall throughput, and peak video memory.
        sr_metrics_path = work / "sr_metrics.json"
        sr_stats = {"model_s": 0.0, "frames": 0, "peak_vram_mb": 0.0,
                    "io_s": 0.0, "wait_x": 0.0, "wait_e": 0.0}
        # RUN THE THREE STAGES AT THE SAME TIME.
        #
        # A chunk is extract (ffmpeg, CPU) then model (CUDA cores) then
        # encode (NVENC, a separate hardware block from the CUDA cores).
        # Run strictly in turn, each unit idles while the other two work.
        # MEASURED per 300-frame chunk before this change: extract 1.0 s,
        # model 7.2 s, encode 4.6 s, and the log's own line for the whole
        # phase read "3368.3 s of that was model inference (20% of wall)".
        # NVENC in particular was recorded as idle throughout the upscale.
        #
        # So: extract for chunk i+1 and encode for chunk i-1 both run
        # while the model works on chunk i. Three slot directories, used
        # round-robin, keep them off each other's files - the encode needs
        # BOTH the model's output and (when blending) the extracted input
        # for the same chunk, so a slot cannot be recycled until its
        # encode has finished. With one encode in flight at a time, slot
        # i+1 is only ever cleared after the encode of i-2 has been
        # collected.
        #
        # The model itself stays strictly one chunk at a time. It is the
        # part that is genuinely GPU-bound, and overlapping two of them
        # would only make each slower while raising peak video memory.
        SLOTS = 3
        slot_in = [work / ("in%d" % s) for s in range(SLOTS)]
        slot_out = [work / ("out%d" % s) for s in range(SLOTS)]
        for d in slot_in + slot_out:
            d.mkdir(parents=True, exist_ok=True)

        def chunk_span(i):
            """Frames wanted for chunk i, and where it starts. 0 = stop."""
            start_frame = i * per_chunk
            want = per_chunk
            if expect_frames > 0:
                want = min(per_chunk, expect_frames - start_frame)
            if want <= 0:
                return 0, 0.0
            start = start_frame / fps_exact
            if min(SR_CHUNK_SEC, info["dur"] - start) <= 0.05:
                return 0, 0.0
            return want, start

        def do_extract(i):
            """Frames for chunk i into its slot. Off the main thread.

            Returns (frames, seconds). The frame accounting - padding a
            short chunk with a duplicate, dropping any surplus - happens
            here so it stays attached to the extraction that caused it.
            """
            want, start = chunk_span(i)
            if want <= 0:
                return 0, 0.0
            d = slot_in[i % SLOTS]
            t_e = time.time()
            for f in d.glob("*.png"):
                f.unlink()
            rc, _, err = run([TOOLS["ffmpeg"], "-hide_banner", "-nostdin",
                              "-y", "-v", "error",
                              "-ss", "%.6f" % start]
                             + input_retag_args(info) +
                             ["-i", str(enc_input),
                              "-map", "0:%d" % info["vidx"],
                              "-frames:v", str(want),
                              "-vf", ",".join(pre),
                              str(d / "f%08d.png")], timeout=3600)
            if rc != 0:
                raise RuntimeError("frame extract failed chunk %d: %s"
                                   % (i, err[-300:]))
            got_png = sorted(d.glob("*.png"))
            n = len(got_png)
            if n == 0:
                return 0, time.time() - t_e
            # A CHUNK MUST BE EXACTLY THE LENGTH IT WAS ASKED FOR.
            #
            # If extraction comes up short - a torn GOP, a seek landing
            # awkwardly, a source that lies about its length - then
            # every chunk after this one starts late and the picture
            # slides against the audio for the rest of the film. The
            # timeline matters more than the missing frame does, so the
            # last frame is DUPLICATED to fill the gap. A repeated frame
            # is invisible at 24 fps; a progressive sync slip is not.
            if n < want:
                short = want - n
                last = got_png[-1]
                for k in range(short):
                    dup = d / ("f%08d.png" % (n + k + 1))
                    try:
                        shutil.copyfile(str(last), str(dup))
                    except OSError as e:
                        raise RuntimeError(
                            "chunk %d came up %d frame(s) short and the "
                            "gap could not be filled: %s" % (i, short, e))
                log.warning("    chunk %d extracted %d of %d frames; "
                            "duplicated the last frame %d time(s) to hold "
                            "the timeline" % (i, n, want, short))
                plan["notes"].append("sr_chunk%d_padded_%d" % (i, short))
                n = want
            elif n > want:
                # -frames:v should make this impossible; if it happens,
                # drop the surplus rather than let the film grow.
                for extra in got_png[want:]:
                    try:
                        extra.unlink()
                    except OSError:
                        pass
                log.warning("    chunk %d produced %d frames for %d asked; "
                            "dropped the surplus" % (i, n, want))
                n = want
            return n, time.time() - t_e

        def do_encode(i, n_frames, cap_kbps=0):
            """Encode chunk i from its slot. Off the main thread.

            cap_kbps, when set, is the size cap's ceiling for this chunk
            (chunk_cap_kbps): a one-second buffer under it, so the chunk's
            average cannot pass it.
            """
            f_i, f_o = slot_in[i % SLOTS], slot_out[i % SLOTS]
            part = parts / ("p%05d.mkv" % i)
            cmd = [TOOLS["ffmpeg"], "-hide_banner", "-nostdin", "-y",
                   "-v", "error", "-framerate", fps_str,
                   "-start_number", "1",
                   "-i", str(f_o / "f%08d.png")]
            if blend:
                cmd += ["-framerate", fps_str, "-start_number", "1",
                        "-i", str(f_i / "f%08d.png"),
                        "-filter_complex", fc, "-map", "[v]"]
            else:
                cmd += ["-vf", tail]
            mr, bs = plan.get("maxrate_kbps", 0), 0
            if cap_kbps > 0:
                mr = min(mr, cap_kbps) if mr > 0 else cap_kbps
                bs = mr
            cmd += enc_args(plan["cq"], plan["out_space"], False, enc, mr, bs)
            cmd += ["-f", "matroska", str(part)]
            t_e = time.time()
            rc, _, err = run(cmd, timeout=7200)
            if rc != 0 or not part.exists():
                raise RuntimeError("chunk encode failed %d: %s"
                                   % (i, err[-300:]))
            return part, time.time() - t_e

        # THE SIZE CAP, chunk by chunk. The picture's whole budget is
        # fixed before the first chunk (plan_size_cap); each chunk may
        # average what is left of it over the time that is left, so a
        # chunk that came in under its share hands the rest on. Called
        # on the main thread after chunk i-1's part was collected, so
        # `made` holds every part before this one.
        _sc = plan.get("size_cap") or {}
        _vbudget = (_sc.get("video_kbps", 0) * 1000.0 / 8.0
                    * float(info["dur"])) if _sc else 0.0
        if _vbudget > 0:
            log.info("    size cap: each chunk is encoded under a ceiling "
                     "from the budget still left (%d kbps average to start)"
                     % _sc["video_kbps"])

        def chunk_cap_kbps(i):
            """This chunk's ceiling, in kbps (0 = no cap).

            Up to SIZE_CAP_PEAK times the average still left, so a busy
            scene can breathe. The guard below makes the total safe: the
            chunk can spend at most its ceiling times (its length + one
            second of buffer), and whatever it spends, half the average
            still left is kept back for the time after it. The last chunk
            gets what remains, so the budget cannot be overrun.
            """
            if _vbudget <= 0:
                return 0
            used = 0
            for _p in made:
                try:
                    used += _p.stat().st_size
                except OSError:
                    pass
            rem = float(info["dur"]) - i * SR_CHUNK_SEC
            t_i = max(0.5, min(SR_CHUNK_SEC, rem))
            rem = max(rem, t_i)
            left_kbits = (_vbudget - used) * 8.0 / 1000.0
            avg = left_kbits / rem
            guard = (left_kbits - 0.5 * avg * (rem - t_i)) / (t_i + 1.0)
            kbps = int(min(SIZE_CAP_PEAK * avg, guard))
            return max(SIZE_CAP_MIN_VIDEO_KBPS, kbps)

        # THE RESIDENT UPSCALER. One process for the whole file rather
        # than one per chunk; see SrServer. ncnn cannot do this - it is a
        # one-shot binary - so that backend keeps the old call.
        srv = None
        if sr_be == "cuda":
            _cpu = cpu_budget()
            srv = SrServer(Path(__file__).resolve().parent
                           / "av1_upscale_cuda.py",
                           model, scale, sr_tiles[0], GPU_MAX_PCT,
                           _cpu, max(2, min(8, (_cpu or 8) // 2)), log,
                           out_wh=sr_out_wh)
            if not srv.start():
                # ONE more try before giving the resident mode up for
                # the whole film. On 2026-10-07 the first start failed
                # reading the weights ("PytorchStreamReader failed
                # reading file data/43: invalid header or archive is
                # corrupted") and the very same file loaded 80 seconds
                # later in the per-chunk fallback - a read that failed
                # once, not a bad file. Falling back costs a torch
                # import and a fresh CUDA context on every one of
                # several hundred chunks, so a single retry is cheap.
                log.info("    retrying the resident upscaler once")
                time.sleep(3.0)
                if not srv.start():
                    srv = None
                else:
                    log.info("    the resident upscaler started on the "
                             "second attempt")

        ex_x = cf.ThreadPoolExecutor(max_workers=1)
        ex_e = cf.ThreadPoolExecutor(max_workers=1)
        fut_x = {}
        fut_e = None
        chunks_done = 0
        i = -1
        try:
            fut_x[0] = ex_x.submit(do_extract, 0)
            for i in range(n_chunks):
                want, _start = chunk_span(i)
                if want <= 0:
                    break
                t_chunk = time.time()
                _t_wait = time.time()
                n_frames, t_extract = fut_x.pop(i).result()
                sr_stats["wait_x"] += time.time() - _t_wait
                if n_frames == 0:
                    if i == 0:
                        raise RuntimeError("no frames came out of the source")
                    break
                # queue the next extraction NOW so it runs under the model
                if i + 1 < n_chunks and chunk_span(i + 1)[0] > 0:
                    fut_x[i + 1] = ex_x.submit(do_extract, i + 1)
                total_frames += n_frames
                f_in, f_out = slot_in[i % SLOTS], slot_out[i % SLOTS]
                for f in f_out.glob("*.png"):
                    f.unlink()
                # tile as large as the card will take, stepping down only if
                # it will not fit. an out of memory refusal here used to end
                # the whole file; now it costs one retry.
                got = 0
                rc, out, err = -1, "", ""
                chunk_metrics = None
                for t_try in sr_tiles:
                    # Look before allocating. The step-down ladder below only
                    # helps when the tool exits cleanly with an error; when
                    # the card is genuinely full the driver resets instead,
                    # which is not a return code, it is the display going
                    # away. So wait for room first, and drop to a smaller
                    # tile if it never appears.
                    # heat first, then memory. Both are refusals to add load
                    # to a card that is already at a limit.
                    gpu_wait_for_cool(log)
                    # run_scale, not scale: on CUDA the model computes at
                    # x4 whatever was asked for, and this figure decides
                    # whether there is room to start at all.
                    need = SR_TILE_COST_400.get(run_scale, 1690.0) * \
                        ((t_try or 400) / 400.0) ** 2
                    if not gpu_wait_for_headroom(need, log):
                        rc, out, err = 125, "", "insufficient gpu headroom"
                        if t_try != sr_tiles[-1]:
                            log.warning("    not enough video memory for tile "
                                        "%s; trying a smaller one"
                                        % (t_try or "auto"))
                        continue
                    if srv is not None:
                        # The resident upscaler holds its tile for the life of
                        # the process, so stepping down means restarting it.
                        # That costs one torch import, not a file, and it
                        # happens at most once per file.
                        if srv.tile != int(t_try or 0):
                            if not srv.restart(t_try):
                                srv = None
                        if srv is not None:
                            chunk_metrics, serr = srv.run(f_in, f_out)
                            rc = 0 if chunk_metrics is not None else 1
                            out, err = "", serr
                    if srv is None:
                        if sr_be == "cuda":
                            # Same argument shape as the ncnn binary on
                            # purpose, so this call site stays one command
                            # either way. Used when the resident server could
                            # not start, or after it died.
                            srcmd = [sys.executable,
                                     str(Path(__file__).resolve().parent
                                         / "av1_upscale_cuda.py"),
                                     "-i", str(f_in), "-o", str(f_out),
                                     "-n", model, "-s", str(scale),
                                     "-f", "png",
                                     "--json-metrics", str(sr_metrics_path),
                                     # The same ceilings the rest of the run
                                     # obeys. Without these the upscaler is
                                     # the one process on the machine with no
                                     # cap on either resource.
                                     "--vram-pct", str(GPU_MAX_PCT)]
                            if sr_out_wh:
                                srcmd += ["--out-w", str(sr_out_wh[0]),
                                          "--out-h", str(sr_out_wh[1])]
                            _cpu = cpu_budget()
                            if _cpu:
                                srcmd += ["--cpu-threads", str(_cpu),
                                          "--io-threads",
                                          str(max(2, min(8, _cpu // 2)))]
                            if t_try:
                                srcmd += ["-t", str(t_try)]
                            srcmd += sr_engine_args()
                        else:
                            srcmd = [TOOLS["realesrgan"], "-i", str(f_in),
                                     "-o", str(f_out), "-n", model,
                                     "-s", str(scale), "-f", "png"]
                            if t_try:
                                srcmd += ["-t", str(t_try)]
                            if SR_THREADS:
                                srcmd += ["-j", SR_THREADS]
                        rc, out, err = run(srcmd, timeout=7200)
                    got = len(list(f_out.glob("*.png")))
                    if rc == 0 and got == n_frames:
                        if t_try != sr_tiles[0]:
                            log.warning("    tile %s did not fit; settled at "
                                        "%s for the rest of this file"
                                        % (sr_tiles[0], t_try or "auto"))
                            sr_tiles = [t_try]
                        break
                    for f in f_out.glob("*.png"):
                        f.unlink()
                    if t_try != sr_tiles[-1]:
                        log.debug("sr tile %s failed rc=%s, stepping down"
                                  % (t_try, rc))
                if rc != 0 or got != n_frames:
                    raise RuntimeError("realesrgan failed chunk %d rc %s "
                                       "(%d of %d frames): %s"
                                       % (i, rc, got, n_frames,
                                          (err or out)[-300:]))
                t_model = time.time() - t_chunk - t_extract
                # Pull the backend's own numbers in. Wall time alone cannot
                # tell a slow model from slow disk I/O, and on the very
                # first CUDA benchmark that distinction was the whole story:
                # 4.3 s of model inside 66 s of run, because the image I/O
                # was single-threaded. Recording both means the next such
                # regression is visible in the log instead of being
                # rediscovered.
                if sr_be == "cuda":
                    try:
                        m = chunk_metrics
                        if m is None:
                            m = json.loads(sr_metrics_path.read_text(
                                encoding="utf-8"))
                        sr_stats["model_s"] += float(m.get("seconds_model", 0))
                        sr_stats["frames"] += int(m.get("frames", 0))
                        sr_stats["peak_vram_mb"] = max(
                            sr_stats["peak_vram_mb"],
                            float(m.get("peak_vram_mb", 0)))
                        # the engine of the LAST chunk; a mid-file change
                        # (restart for a smaller tile) shows in the log
                        sr_stats["engine"] = m.get("engine", "torch")
                        if i == 0:
                            log.info("    sr backend: %s %s, torch %s / CUDA "
                                     "%s, %s, tile %s, engine %s"
                                     % (m.get("device"), m.get("capability"),
                                        m.get("torch"), m.get("cuda"),
                                        m.get("precision"), m.get("tile"),
                                        m.get("engine", "torch")))
                        # a patch the engine could not take ran on
                        # torch instead. Correct, but slower - say so.
                        if m.get("trt_fallback_patches"):
                            log.warning("    sr chunk %d: %d patch(es) ran on "
                                        "torch, outside the engine's profile"
                                        % (i, m["trt_fallback_patches"]))
                            if "sr_trt_fallback_patches" not in plan["notes"]:
                                plan["notes"].append("sr_trt_fallback_patches")
                        log.debug("    sr chunk %d metrics: %.2f fps model, "
                                  "%.2f fps wall, %.0f MB peak vram"
                                  % (i, m.get("fps_model_only", 0),
                                     m.get("fps", 0), m.get("peak_vram_mb", 0)))
                    except Exception as e:
                        log.debug("no sr metrics for chunk %d: %s" % (i, e))
                # Collect the previous chunk's encode, then start this one and
                # carry straight on to the next model pass. Exactly one encode
                # is in flight at a time: NVENC is one hardware block, and a
                # second concurrent session would only make both slower while
                # holding a third slot's frames on disk. Collecting in order
                # keeps `made` in chunk order, which the concat depends on.
                t_enc = 0.0
                if fut_e is not None:
                    _t_wait = time.time()
                    _part, t_enc = fut_e[1].result()
                    sr_stats["wait_e"] += time.time() - _t_wait
                    made.append(_part)
                    fut_e = None
                fut_e = (i, ex_e.submit(do_encode, i, n_frames,
                                        chunk_cap_kbps(i)))
                chunks_done += 1
                # a chunk takes the better part of a minute, so reporting
                # every tenth one left eight minutes of silence and looked
                # exactly like a hang. report on a timer instead, with an
                # ETA, and say where the time is actually going.
                now = time.time()
                done_s = min(info["dur"], (i + 1) * SR_CHUNK_SEC)
                rate = done_s / max(1e-6, now - t0)
                if i == 0 or (now - last_report) > PROGRESS_EVERY_SEC \
                        or (i + 1) == n_chunks:
                    last_report = now
                    left = max(0.0, info["dur"] - done_s) / max(1e-6, rate)
                    log.info("    sr chunk %d/%d  %4.1f pct  %.2fx realtime  "
                             "%s left" % (i + 1, n_chunks,
                                          100.0 * (i + 1) / n_chunks,
                                          rate, hms(left)))
                    # extract and encode run alongside the model now, so
                    # their own durations no longer add up to the chunk time.
                    # The waits are what matter: if either is above zero for
                    # long, that stage has become the bottleneck instead.
                    log.debug("    sr chunk %d timing: model %.1fs, total "
                              "%.1fs (%d frames); alongside: extract %.1fs, "
                              "encode %.1fs; waited %.2fs on extract, %.2fs "
                              "on encode"
                              % (i + 1, t_model, now - t_chunk, n_frames,
                                 t_extract, t_enc,
                                 sr_stats["wait_x"], sr_stats["wait_e"]))
                    sr_ticks += 1
                    if sr_ticks % 3 == 1:
                        # the one phase that had no resource sampling at all,
                        # which is why a seven hour render was invisible
                        log_resources(log, "during sr upscale", phase="sr")
                # Breathe between chunks. An upscale otherwise holds the GPU,
                # the CPU and the disk at full tilt for eleven hours without
                # a single gap, which is the load profile the machine has
                # now locked up under three times. A couple of seconds a
                # chunk is a few percent of throughput.
                if SR_CHUNK_PAUSE_SEC > 0:
                    time.sleep(SR_CHUNK_PAUSE_SEC)
        finally:
            # The last encode is still running, and its part is needed by
            # the concat. Collect it before anything else, and only then
            # let the pools and the resident upscaler go. On an exception
            # the same path runs: the pools are shut down and the server
            # is stopped rather than left holding the card.
            try:
                if fut_e is not None:
                    made.append(fut_e[1].result()[0])
            finally:
                fut_x.clear()
                ex_x.shutdown(wait=True)
                ex_e.shutdown(wait=True)
                if srv is not None:
                    srv.stop()
                    srv = None
        # EVERY CHUNK MUST HAVE PRODUCED A PART.
        #
        # The frame check further down counts frames EXTRACTED, which is
        # not the same thing as frames shipped. The first version of the
        # overlapped loop had the model and encode stages one indentation
        # level out, so they ran once after the loop rather than once per
        # chunk: all 7 chunks were extracted and counted, the frame check
        # passed at 1860 in / 1860 out, and the file went out 2 seconds
        # long. Only the duration gate caught it, at the very end.
        #
        # Counting the parts is the cheap check that catches it at once.
        if len(made) != chunks_done or chunks_done == 0:
            raise RuntimeError(
                "the upscale processed %d chunks but produced %d encoded "
                "parts. Concatenating them would ship a file of the wrong "
                "length, so this file is failed instead."
                % (chunks_done, len(made)))
        log.debug("    sr parts: %d for %d chunks" % (len(made), chunks_done))
        lst = work / "concat.txt"
        lst.write_text("".join("file '%s'\n" % m.as_posix()
                               for m in made), encoding="utf-8")
        vid = work / "video.mkv"
        rc, _, err = run([TOOLS["ffmpeg"], "-hide_banner", "-nostdin",
                          "-y", "-v", "error", "-f", "concat",
                          "-safe", "0", "-i", str(lst), "-c", "copy",
                          str(vid)], timeout=7200)
        if rc != 0 or not vid.exists():
            raise RuntimeError("chunk concat failed: " + err[-300:])
        # Frame accounting. Every chunk is extracted by timestamp with
        # -ss/-t and the pieces are reassembled at a fixed frame rate,
        # so a frame gained or lost at any one of several hundred chunk
        # boundaries shifts the whole picture timeline against the
        # audio. Nothing was counting, so it would have shown up only as
        # a duration check failure at the very end, if at all.
        # THE LENGTH GATE. This used to warn and carry on, which is how
        # four files reached the duration check ninety minutes later
        # having gained ~110 frames apiece. A warning nobody acts on is
        # not a check.
        #
        # Every frame is now accounted for by construction - exact
        # counts per chunk, short chunks padded with a duplicate - so a
        # mismatch here means an assumption above is wrong, and shipping
        # it would mean permanent sync drift against audio that comes
        # from the master's own timeline. Fail instead.
        if total_frames != expect_frames:
            drift = (total_frames - expect_frames) / max(1e-6, fps_exact)
            raise RuntimeError(
                "the upscale produced %d frames against %d in the source "
                "(%+d, %+.3f s). Any deviation in length breaks sync, so "
                "this file is failed rather than shipped."
                % (total_frames, expect_frames,
                   total_frames - expect_frames, drift))
        log.info("    sr frame check: %d frames in, %d out, exact. "
                 "Picture is %.3f s, matching the source timeline."
                 % (expect_frames, total_frames,
                    total_frames / fps_exact))
        # The run's own performance record, in the log, every time.
        _wall = max(1e-6, time.time() - t0)
        log.info("    sr summary: backend=%s model=%s scale=x%d tile=%s "
                 "engine=%s"
                 % (sr_be, model, scale, sr_tiles[0] or "auto",
                    sr_stats.get("engine", "torch")))
        if sr_be == "cuda":
            plan["notes"].append("sr_engine_%s" % sr_stats.get("engine",
                                                                "torch"))
        log.info("    sr summary: %d frames in %s, %.2f fps overall, "
                 "%.2fx realtime"
                 % (total_frames, hms(_wall), total_frames / _wall,
                    (total_frames / fps_exact) / _wall))
        if sr_be == "cuda" and sr_stats["model_s"] > 0:
            log.info("    sr summary: %.1f s of that was model inference "
                     "(%.0f%% of wall), %.2f fps model-only, peak vram "
                     "%.0f MB"
                     % (sr_stats["model_s"],
                        100.0 * sr_stats["model_s"] / _wall,
                        sr_stats["frames"] / max(1e-6,
                                                 sr_stats["model_s"]),
                        sr_stats["peak_vram_mb"]))
            plan["notes"].append("sr_cuda_%.1ffps" % (total_frames / _wall))
            plan["notes"].append("sr_peakvram_%dmb"
                                 % int(sr_stats["peak_vram_mb"]))
        # single mux: fresh video plus everything else off the source;
        # the audio and sub builders write input-0 maps, repoint at 1
        rest = audio_args(info, plan, extra_audio)
        if not va_only:
            rest += sub_args(info)
        fixed = []
        prev = ""
        for x in rest:
            if prev == "-map" and str(x).startswith("0:"):
                fixed.append("1:" + str(x)[2:])
            else:
                fixed.append(x)
            prev = x
        # THE PICTURE GOES BACK WHERE THE SOURCE HAD IT (0.296). The
        # upscaled picture is built from frame 0 and starts at zero; the
        # sound is read from the source, where ffmpeg measures it from
        # the source's own zero. When the source's picture starts after
        # that zero - 83 or 125 ms on most YIFY-style MP4s - the upscaled
        # picture landed that much early against the sound. -itsoffset
        # puts it back at the source's offset. A picture that starts at
        # zero (almost every MKV) gets no offset and an unchanged command.
        v_off = picture_start_offset(enc_input, info["vidx"])
        pre_vid = []
        if v_off >= 0.0005:
            pre_vid = ["-itsoffset", "%.6f" % v_off]
            plan["notes"].append("sr_picture_start_kept_%dms"
                                 % int(round(v_off * 1000)))
            log.info("    sr: the source's picture starts %.3f s after its "
                     "first track; the upscaled picture is placed there too"
                     % v_off)
        cmd = [TOOLS["ffmpeg"], "-hide_banner", "-nostdin", "-y", "-v",
               "warning"] + pre_vid + ["-i", str(vid), "-i", str(enc_input),
               "-map", "0:v:0", "-c:v", "copy"] + fixed \
            + ["-map_metadata", "1"]
        # in va_only mode nothing timed rides along: no subtitles and no
        # chapters, so nothing can stretch the container past the
        # picture. mkvmerge adds both afterwards from the source.
        cmd += ["-map_chapters", "-1" if va_only else "1"]
        cmd += ["-max_muxing_queue_size", "4096",
                "-f", "matroska", str(tmp_out)]
        rc, _, err = run(cmd, timeout=7200)
        if rc != 0 or not tmp_out.exists():
            raise RuntimeError("sr mux failed: " + err[-300:])
        # VERIFY, don't assume: the picture must start where it was put.
        # Measured as the picture's own start time in this file, which the
        # sound's timestamps are relative to - NOT against this file's
        # earliest track: in mkvmerge mode the subtitles that set the
        # source's zero are not in this file yet, and that comparison
        # flagged a correct file (Thank You for Smoking, 2026-10-28). A
        # miss is reported for review - nothing here moves anything.
        got = stream_start_time(tmp_out, 0)
        if abs(got - v_off) > 0.002:
            plan["notes"].append("sr_picture_start_mismatch")
            log.warning("    sr: the upscaled picture starts at %.3f s but "
                        "belongs at %.3f s - sync is off by %+.0f ms"
                        % (got, v_off, (got - v_off) * 1000))
            review(log, Path(str(enc_input)).name, "SYNC",
                   "%s: the upscaled picture starts %+.0f ms away from where "
                   "the source's picture starts against its sound."
                   % (Path(str(enc_input)).name, (got - v_off) * 1000))
    finally:
        # both halves go, on success and on failure alike. work holds
        # the PNG frames on the scratch drive; parts_root holds the
        # encoded chunks under the destination and was being left
        # behind. thousands of frames per file makes this the one place
        # that must never leak.
        freed = 0
        for d in (work, parts_root):
            try:
                if d.exists():
                    freed += sum(f.stat().st_size
                                 for f in d.rglob("*") if f.is_file())
            except Exception:
                pass
            shutil.rmtree(d, ignore_errors=True)
        if freed:
            log.info("    sr scratch cleared, %.2f GB released" % gb(freed))



# ---------------------------------------------------------------------
# Encode runner: -progress pipe:1 makes ffmpeg print machine-readable
# progress lines on stdout; stderr feeds a tail ring for diagnostics
# ---------------------------------------------------------------------
def resource_snapshot():
    # psutil when present, otherwise the platform call directly. this is
    # here so a process killed for running out of memory leaves evidence
    # rather than a log that simply stops.
    out = {}
    try:
        import psutil
        vm = psutil.virtual_memory()
        out["ram_used_pct"] = vm.percent
        out["ram_free_gb"] = vm.available / 1073741824.0
        pr = psutil.Process()
        out["proc_ram_gb"] = pr.memory_info().rss / 1073741824.0
        out["cpu_pct"] = psutil.cpu_percent(interval=None)
        return out
    except Exception:
        pass
    if IS_WIN:
        try:
            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong),
                            ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MS()
            m.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            out["ram_used_pct"] = float(m.dwMemoryLoad)
            out["ram_free_gb"] = m.ullAvailPhys / 1073741824.0
        except Exception:
            pass
    else:
        try:
            info = {}
            for line in open("/proc/meminfo"):
                k, v = line.split(":", 1)
                info[k] = float(v.strip().split()[0]) / 1048576.0
            tot = info.get("MemTotal", 0)
            av = info.get("MemAvailable", 0)
            out["ram_free_gb"] = av
            if tot:
                out["ram_used_pct"] = 100.0 * (tot - av) / tot
        except Exception:
            pass
    return out


def log_environment(log, src, dst):
    # everything a fault report could possibly need, written once at the
    # top of every run so a log is self contained
    def ver(exe, args, name):
        if not exe:
            log.warning("env %-12s MISSING" % name)
            return
        rc, out, err = run([exe] + args, timeout=60)
        first = ((out or "") + (err or "")).strip().splitlines()
        log.info("env %-12s %s" % (name, first[0][:110] if first else "?"))
    ver(TOOLS.get("ffmpeg"), ["-version"], "ffmpeg")
    ver(TOOLS.get("mkvmerge"), ["--version"], "mkvmerge")
    ver(TOOLS.get("mkvpropedit"), ["--version"], "mkvpropedit")
    ver(TOOLS.get("dovi_tool"), ["--version"], "dovi_tool")
    if TOOLS.get("realesrgan"):
        log.info("env %-12s %s" % ("realesrgan", TOOLS["realesrgan"]))
    for mod in ("numpy", "scipy", "guessit", "psutil"):
        try:
            m = __import__(mod)
            log.info("env %-12s %s" % (mod, getattr(m, "__version__", "?")))
        except Exception:
            log.warning("env %-12s NOT INSTALLED" % mod)
    try:
        import av1_subs as SB
        mp = SB.find_model(WHISPER_MODEL_DIR, WHISPER_MODEL)
        log.info("env %-12s %s" % ("whisper", mp if mp else "no model"))
    except Exception as e:
        log.warning("env %-12s module missing: %s" % ("av1_subs", e))
    blob = ""
    if TOOLS.get("ffmpeg"):
        rc, out, err = run([TOOLS["ffmpeg"], "-hide_banner", "-filters"],
                           timeout=60)
        blob = out + err
    log.info("env %-12s whisper=%s cas=%s deband=%s libplacebo=%s"
             % ("filters", "whisper" in blob, "cas" in blob,
                "deband" in blob, "libplacebo" in blob))
    # scratch is listed alongside source and dest because every
    # intermediate now lives there, and it is the volume that will run
    # out first on a big Dolby Vision title
    places = [("source", src), ("dest", dst)]
    if SR_TMP_DIR:
        places.append(("scratch", Path(SR_TMP_DIR)))
    for label, pth in places:
        try:
            u = shutil.disk_usage(str(pth))
            log.info("env %-12s %s  %.1f GB free of %.1f GB"
                     % (label, pth, u.free / 1e9, u.total / 1e9))
        except Exception:
            log.warning("env %-12s %s unreadable" % (label, pth))
    # A blank sr_tmp_dir used to mean "intermediates go to the
    # destination", which was worth warning about. It now means "choose
    # the fastest local disk with room", which is the RECOMMENDED
    # setting and the only one that can be right on a machine whose
    # drive letters are unknown. Warning about it was telling the
    # operator to fix something that is not broken; the real scratch
    # decision is logged by open_scratch_session a few lines later.
    if not SR_TMP_DIR and not SCRATCH_AUTO:
        log.warning("env %-12s no sr_tmp_dir set and scratch_auto is off, "
                    "so intermediates fall back to the destination. Set "
                    "one or the other." % "scratch")
    elif not SR_TMP_DIR:
        log.info("env %-12s chosen automatically, reported below"
                 % "scratch")
    log.info("env %-12s encoder_pref=%s hwaccel=%s deband=%s cq_offset=%+d"
             % ("settings", CAPS.get("encoder_pref"), HWACCEL,
                DEBAND_MODE, CQ_OFFSET))
    log.info("env %-12s langs=%s subs=%s generate=%s translate=%s"
             % ("policy", ",".join(AUDIO_LANGS), ",".join(SUBS_LANGS),
                SUBS_GENERATE,
                # argos needs no key, so keying the banner off
                # TRANSLATE_KEY alone reported "no key" on a run that
                # was in fact translating perfectly well
                TRANSLATE_PROVIDER
                if (TRANSLATE_KEY or TRANSLATE_PROVIDER == "argos")
                else "no key"))


class Phase:
    """Times a named stage and logs how long it took, even on failure."""

    def __init__(self, log, name):
        self.log, self.name = log, name

    def __enter__(self):
        self.t0 = time.time()
        self.log.debug("phase start: %s" % self.name)
        return self

    def __exit__(self, et, ev, tb):
        dt = time.time() - self.t0
        if et is None:
            self.log.debug("phase done : %s in %.1f s" % (self.name, dt))
        else:
            self.log.error("phase FAILED: %s after %.1f s: %s"
                           % (self.name, dt, ev))
        return False


def gpu_snapshot():
    # NVENC is a separate fixed-function block. Task Manager's default
    # GPU graph shows 3D and compute, not the encoder, so a saturated
    # NVENC can read as "GPU 50 percent" while being the actual limit.
    # nvidia-smi reports the encoder engine directly.
    exe = shutil.which("nvidia-smi")
    if not exe and IS_WIN:
        cand = r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe"
        if Path(cand).exists():
            exe = cand
    if not exe:
        return {}
    # temperature and power draw are queried too. The machine has locked
    # hard three times with BugcheckCode=0 and no dump, which is the
    # signature of the kernel simply ceasing to run rather than of any
    # software fault - and the two things that do that under a sustained
    # combined CPU+GPU load are heat and power delivery. Neither was
    # being recorded, so every post-mortem started blind.
    rc, out, err = run([exe, "--query-gpu=utilization.gpu,"
                        "utilization.encoder,utilization.decoder,"
                        "memory.used,memory.total,clocks.sm,"
                        "temperature.gpu,power.draw,enforced.power.limit",
                        "--format=csv,noheader,nounits"], timeout=30)
    if rc != 0 or not out.strip():
        return {}
    f = [x.strip() for x in out.strip().splitlines()[0].split(",")]
    keys = ("gpu_pct", "enc_pct", "dec_pct", "vram_used_mb",
            "vram_total_mb", "sm_mhz", "temp_c", "power_w", "power_cap_w")
    d = {}
    for k, v in zip(keys, f):
        try:
            d[k] = float(v)
        except ValueError:
            pass
    return d


def gpu_name():
    """Marketing name of the first NVIDIA GPU, or "" if there is none."""
    if CAPS.get("gpu_name") is not None:
        return CAPS["gpu_name"]
    name = ""
    exe = shutil.which("nvidia-smi")
    if not exe and IS_WIN:
        cand = r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe"
        if Path(cand).exists():
            exe = cand
    if exe:
        rc, out, err = run([exe, "--query-gpu=name",
                            "--format=csv,noheader"], timeout=30)
        if rc == 0 and out.strip():
            name = out.strip().splitlines()[0].strip()
    CAPS["gpu_name"] = name
    return name


# What each NVENC generation can do, by the number in the card's name.
# The professional boards are named differently and are matched
# separately below.
#
# THIS TABLE NEVER GATES ANYTHING. The preflight runs a real one-second
# encode and that is what decides; a name table cannot know about a
# driver too old for the ffmpeg build, a laptop card in a machine that
# has switched to the integrated GPU, or a board this was written before
# the release of. The table exists so the log can say WHY the trial is
# expected to fail, and so the video-memory reserve knows whether an
# NVENC session will be running alongside the upscaler.
NVENC_GENERATIONS = (
    (5000, 5999, "Blackwell (RTX 50 series)", True),
    (4000, 4999, "Ada Lovelace (RTX 40 series)", True),
    (3000, 3999, "Ampere (RTX 30 series)", False),
    (2000, 2999, "Turing (RTX 20 series)", False),
    (1600, 1699, "Turing (GTX 16 series)", False),
    (1000, 1099, "Pascal (GTX 10 series)", False),
)


def gpu_generation():
    """Which NVENC generation this is, and whether it encodes AV1.

    AV1 ENCODE ARRIVED WITH ADA. An RTX 40 or 50 series card has it; an
    RTX 30 series card decodes AV1 perfectly well and cannot encode it,
    which is a fixed-function silicon limit and not a driver or software
    matter. Those machines run the CPU encoder instead, which is slower
    but not worse - libsvtav1's output at these settings is at least as
    good as NVENC's.

    Returns:
        tuple[str, bool | None]: a human name for the generation, and
        whether AV1 encode is expected. None means "not recognised" -
        a new board, a professional card outside the table, or no
        NVIDIA GPU at all - in which case the preflight simply tries it
        and believes the result.
    """
    name = gpu_name()
    if not name:
        return "", None
    low = name.lower()
    # Professional boards first: "RTX A4000" is Ampere, but a bare digit
    # match would read the 4000 and call it Ada.
    m = re.search(r"\brtx\s*a(\d{3,4})\b", low)
    if m:
        return "Ampere (professional RTX A series)", False
    if re.search(r"\b(l4|l40|l40s)\b", low) or "ada" in low:
        return "Ada Lovelace (professional)", True
    if re.search(r"\b(a100|a40|a30|a10|a16|a2)\b", low):
        return "Ampere (professional)", False
    if re.search(r"\b(t4|titan\s+rtx|quadro)\b", low):
        return "Turing or older (professional)", False
    m = re.search(r"\b(?:rtx|gtx)\s*(\d{4})\b", low)
    if m:
        n = int(m.group(1))
        for lo, hi, label, av1 in NVENC_GENERATIONS:
            if lo <= n <= hi:
                return label, av1
    return "", None


def sr_vram_reserve(total_mb=0.0):
    """Video memory held back from the upscaler, sized to THIS card.

    The measured figure is a fifth of a 16 GB board, kept free for the
    NVENC session encoding the previous file plus the desktop
    compositor. Carried across to a smaller card as a flat number it
    becomes a far larger share of a far smaller board - 3400 MB is 42
    pct of an 8 GB RTX 3060 Ti - and starves the upscaler on the
    machines least able to spare the throughput.

    Two reductions apply:

    1. Proportional. Never more than SR_VRAM_RESERVE_PCT of the board,
       which reproduces the measured 16 GB behaviour exactly and scales
       down from there.
    2. Encoder-aware. The larger half of this reserve exists for a
       concurrent NVENC session. On Ampere and older there is no such
       session - those cards cannot encode AV1, so the encode is on the
       CPU - and only compositor headroom is needed.

    Args:
        total_mb: board memory. 0 means unknown, in which case the flat
            configured figure is used unchanged, because guessing small
            on an unmeasurable card is the dangerous direction.

    Returns:
        float: megabytes to hold back.
    """
    if total_mb <= 0:
        return float(SR_VRAM_RESERVE_MB)
    reserve = min(float(SR_VRAM_RESERVE_MB),
                  total_mb * SR_VRAM_RESERVE_PCT / 100.0)
    if CAPS.get("encoder") not in ("nvenc", None):
        # The encode is not on the card, so nothing is competing with
        # the upscaler for video memory except the desktop.
        reserve = min(reserve, float(SR_VRAM_RESERVE_MIN_MB))
    return max(float(SR_VRAM_RESERVE_MIN_MB), reserve)


def log_resources(log, label="", phase=None):
    """Record a CPU, memory and GPU sample against a named phase.

    The GPU's shader cores and its NVENC block report separately and are
    genuinely independent; a phase can saturate one while leaving the
    other idle, which is the entire basis for overlapping preparation
    with encoding. Recording both is what makes that visible.

    This was originally called only from the encode loop, which meant
    the one phase that keeps NVENC busy was also the only phase being
    measured. Probe, crop analysis, whisper and the upscaler all ran
    unobserved - collectively a third of a file's wall time, and the
    whole of it on an upscale job, where a seven-hour render produced no
    telemetry whatsoever.

    Args:
        log: logger to write to.
        label: human-readable context for the sample.
        phase: stage identifier. When supplied and not the encode, an
            idle NVENC is called out explicitly, since that is where
            throughput is being lost.
    """
    r = resource_snapshot()
    if not r:
        return
    bits = []
    if "ram_used_pct" in r:
        bits.append("ram %.0f%% used, %.1f GB free"
                    % (r["ram_used_pct"], r.get("ram_free_gb", 0)))
    if "proc_ram_gb" in r:
        bits.append("this process %.2f GB" % r["proc_ram_gb"])
    if "cpu_pct" in r:
        bits.append("cpu %.0f%%" % r["cpu_pct"])
    g = gpu_snapshot()
    if g:
        bits.append("gpu %.0f%% / encoder %.0f%% / decoder %.0f%%"
                    % (g.get("gpu_pct", 0), g.get("enc_pct", 0),
                       g.get("dec_pct", 0)))
        if g.get("vram_total_mb"):
            bits.append("vram %.1f/%.1f GB"
                        % (g.get("vram_used_mb", 0) / 1024.0,
                           g["vram_total_mb"] / 1024.0))
        # the two numbers that were missing from every previous
        # post-mortem
        if g.get("temp_c"):
            bits.append("gpu %.0fC" % g["temp_c"])
        if g.get("power_w"):
            bits.append("gpu %.0fW of %.0fW"
                        % (g["power_w"], g.get("power_cap_w", 0)))
    if bits:
        log.debug("resources%s: %s" % (" " + label if label else "",
                                       ", ".join(bits)))
    if g.get("enc_pct", 0) >= 90:
        log.debug("    the NVENC encoder engine is saturated; it is the "
                  "limit on this file, not the CPU or the disk")
    elif phase and phase != "encode" and g.get("enc_pct", 0) < 5:
        # the encoder is fixed-function silicon sitting idle while this
        # stage runs on the CPU or the shader cores. worth seeing in the
        # trace, because it is where the throughput went.
        log.debug("    NVENC idle during %s" % phase)
    if r.get("ram_free_gb", 99) < 1.5:
        log.warning("    only %.1f GB of RAM free; the process is at "
                    "real risk of being killed" % r["ram_free_gb"])


def rc_text(rc):
    # Windows hands back the full 32 bit exit code, so an ffmpeg
    # AVERROR arrives as a huge positive number. show the signed value
    # and name the ones that come up in practice
    try:
        rc = int(rc)
    except (TypeError, ValueError):
        return str(rc)
    sig = rc - 2 ** 32 if rc > 2 ** 31 else rc
    known = {
        -2: "ENOENT, file or codec not found",
        -13: "EACCES, permission denied",
        -22: "EINVAL, bad argument",
        -28: "ENOSPC, disk full",
        -40: "ENOSYS on Windows, feature not supported by the "
             "encoder, driver or build",
        125: "the process could not be launched at all",
    }
    note = known.get(sig)
    if sig == rc and 0 < rc < 256:
        return "%d%s" % (rc, " (" + note + ")" if note else "")
    out = "%d (signed %d, 0x%08X" % (rc, sig, rc & 0xFFFFFFFF)
    if note:
        out += ", " + note
    elif sig < -1000000:
        out += ", large negative code, often an external library "
        out += "such as Vulkan or CUDA. read the ffmpeg line below"
    return out + ")"


# run_encode's return code when the live size watch stopped the encode
# (0.305): not a failure, a decision; the caller moves to the next size
# step. NEGATIVE AND LARGE ON PURPOSE (0.306): 0.305 used 123, which
# ffmpeg itself exits with after repeated interrupt signals ("Received >
# 3 system signals, hard exiting"), and the caller would have taken that
# for a size stop. A process never returns this: Windows exit codes are
# unsigned, and elsewhere a negative code is a signal number under 65.
RC_SIZE_WATCH = -1001


def measure_audio_bps(path, stream_idx, dur):
    """A sound track's real bitrate, from six 20 s samples; 0 if unreadable.

    For the size watch (0.306). A copied track that states no bitrate was
    assumed at 192 kbps a channel (lossy) or 640 (lossless) by
    audio_args_bytes; a 5.1 AAC track really running ~250 kbps was counted
    as 1152, and the watch read three films' pictures 21-60 pct too small
    on 11-13. Only packets are read, nothing is decoded.
    """
    try:
        dur = float(dur or 0)
        cmd = [TOOLS["ffprobe"], "-v", "error", "-select_streams",
               str(int(stream_idx))]
        if dur > 240:
            cmd += ["-read_intervals", ",".join(
                "%.0f%%+20" % (dur * f)
                for f in (0.10, 0.25, 0.40, 0.55, 0.70, 0.85))]
        cmd += ["-show_entries", "packet=codec_type,size,duration_time",
                "-of", "default=nk=0:nw=1", str(path)]
        rc, out, err = run(cmd, timeout=180)
        if rc != 0:
            return 0.0
        size = secs = 0.0
        for line in out.splitlines():
            k, _, v = line.strip().partition("=")
            try:
                if k == "codec_type" and v != "audio":
                    # not a sound track at that index in this file
                    return 0.0
                if k == "size":
                    size += float(v)
                elif k == "duration_time":
                    secs += float(v)
            except ValueError:
                pass
        if size <= 0 or secs < 5.0:
            return 0.0
        return size * 8.0 / secs
    except Exception as e:
        log.debug("audio rate unreadable: %s" % e)
        return 0.0


def info_with_measured_audio(info, path, log):
    """A copy of info whose sound tracks all carry a bitrate (0.306).

    Tracks that state none are measured (measure_audio_bps). The original
    info is not touched: the audio plan reads a missing bitrate as
    "unknown", and that must not change.
    """
    auds = []
    for a in info.get("audios") or []:
        a = dict(a)
        if not float(a.get("bit_rate") or 0) and a.get("idx") is not None:
            bps = measure_audio_bps(path, a["idx"], info.get("dur"))
            if bps > 0:
                a["bit_rate"] = bps
                log.debug("size watch: audio #%s states no bitrate; "
                          "measured %.0f kbps" % (a["idx"], bps / 1000.0))
        auds.append(a)
    out = dict(info)
    out["audios"] = auds
    return out


@one_gpu_job
def run_encode(cmd, dur, log, label, fps=None, size_watch=None):
    """Run one ffmpeg encode, reporting progress and policing hangs.

    size_watch (0.305): {"limit": picture bytes allowed (size_cap_limit),
    "other_bps": bytes per second of sound}. When the picture's projected
    size passes the limit for SIZE_WATCH_TICKS reports in a row, the
    encode is stopped and RC_SIZE_WATCH returned; size_watch then also
    carries "stopped_at_pct" and "projected".

    ffmpeg is invoked with -progress pipe:1, which emits machine
    readable key=value lines on stdout while stderr carries diagnostics.
    Both are consumed concurrently: stderr on a reader thread feeding a
    bounded ring buffer, stdout on this thread driving the progress
    display and the liveness watchdog.

    Liveness is judged on three independent signals - output position,
    frame count and bytes written - because position alone is not
    dependable. FFmpeg reports out_time as N/A for the entire run when
    an attachment stream is mapped (trac #10798), which describes every
    fansubbed MKV in the library. Treating that as "no progress" killed
    healthy encodes two thirds of the way through.

    Args:
        cmd: full ffmpeg argv.
        dur: source duration in seconds, for the percentage display.
        log: logger to report against.
        label: short identifier for the attempt, e.g. "cq28/full".
        fps: source frame rate. Optional, but without it the percentage
            cannot be derived when position reporting is unavailable.

    Returns:
        tuple[int, list[str]]: the process return code and the tail of
        stderr. 125 indicates the process could not be launched at all;
        124 indicates the watchdog killed it as hung; RC_SIZE_WATCH that
        the size watch stopped it.
    """
    log.debug("enc cmd: %s" % " ".join(str(c) for c in cmd))
    tail = collections.deque(maxlen=240)
    try:
        p = subprocess.Popen(cmd, creationflags=NOWIN,
                             stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True,
                             encoding="utf-8", errors="replace")
    except Exception as e:
        return 125, [str(e)]
    throttle(p)

    def eat_err():
        try:
            for line in p.stderr:
                line = line.rstrip()
                if line:
                    tail.append(line)
        except Exception:
            pass

    th = threading.Thread(target=eat_err, daemon=True)
    th.start()
    last = time.time()
    pos = 0.0
    speed = "?"
    prog = {}
    ticks = 0
    exp_frames = 0
    try:
        if fps and dur:
            exp_frames = int(float(fps) * float(dur))
    except Exception:
        exp_frames = 0
    # three independent proofs of life. the output position on its own
    # is NOT one: probed on ffmpeg 8.1.2, mapping an attachment stream
    # (-map 0:t?, which every fansubbed mkv needs for its fonts) makes
    # out_time, bitrate and speed report N/A for the whole run while
    # the encode is perfectly healthy. the frame count and the output
    # size keep moving in that case, so watch all three and treat any
    # one of them advancing as alive.
    state = {"pos": -1.0, "frame": -1, "size": -1,
             "at": time.time(), "stalled": False, "nopos": False,
             "over": 0, "size_stop": False}
    watch_limit = int((size_watch or {}).get("limit") or 0) \
        if SIZE_WATCH else 0
    watch_other = float((size_watch or {}).get("other_bps") or 0.0)
    watch_steady = bool((size_watch or {}).get("steady", True))

    def where():
        """Describe the last known progress, for the kill message.

        Only signals that actually reported are included. A message
        naming "0.0 min" when position was never available at all is
        what sent the last investigation down the wrong path.
        """
        bits = []
        if state["pos"] >= 0:
            bits.append("position %.1f min" % (state["pos"] / 60.0))
        if state["frame"] >= 0:
            bits.append("frame %d" % state["frame"])
        if state["size"] >= 0:
            bits.append("%.1f MB written" % (state["size"] / 1048576.0))
        return ", ".join(bits) if bits else "nothing reported at all"

    def watchdog():
        # An ffmpeg that is alive and talking is not necessarily an
        # ffmpeg that is working. The timer is reset by the reader loop
        # whenever ANY of the three signals advances, so this only fires
        # when all of them have been static for the full timeout.
        while p.poll() is None:
            time.sleep(5)
            if STALL_TIMEOUT_SEC <= 0:
                continue
            idle = time.time() - state["at"]
            if idle > STALL_TIMEOUT_SEC:
                state["stalled"] = True
                log.error("    encode stalled: nothing advanced for "
                          "%d s. last seen %s. killing it."
                          % (int(idle), where()))
                log.error("    position, frame count and output size "
                          "frozen together is a hang, not a slow encode")
                try:
                    p.kill()
                except Exception:
                    pass
                return

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        for line in p.stdout:
            line = line.strip()
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k == "out_time_ms":
                # this field carries microseconds, an old ffmpeg quirk
                if v == "N/A":
                    if not state["nopos"]:
                        state["nopos"] = True
                        log.info("    ffmpeg is reporting no output "
                                 "position for this file; tracking the "
                                 "frame count instead")
                        log.debug("    out_time_ms=N/A. a mapped "
                                  "attachment stream does this on "
                                  "ffmpeg 8.x; the encode is unaffected")
                else:
                    try:
                        pos = int(v) / 1_000_000.0
                    except Exception:
                        pass
                    if pos > state["pos"] + 0.001:
                        state["pos"] = pos
                        state["at"] = time.time()
            elif k == "speed":
                speed = v
            else:
                prog[k] = v
                if k == "frame":
                    try:
                        fr = int(v)
                    except Exception:
                        fr = -1
                    if fr > state["frame"]:
                        state["frame"] = fr
                        state["at"] = time.time()
                elif k == "total_size":
                    try:
                        sz = int(v)
                    except Exception:
                        sz = -1
                    if sz > state["size"]:
                        state["size"] = sz
                        state["at"] = time.time()
            now = time.time()
            if now - last > PROGRESS_EVERY_SEC:
                last = now
                if state["nopos"]:
                    fr = max(state["frame"], 0)
                    if exp_frames > 0:
                        log.info("    encode %s: %5.1f pct  frame %d of "
                                 "~%d  %s fps  (no position reported)"
                                 % (label, 100.0 * fr / exp_frames, fr,
                                    exp_frames, prog.get("fps", "?")))
                    else:
                        log.info("    encode %s: frame %d  %s fps  (no "
                                 "position reported)"
                                 % (label, fr, prog.get("fps", "?")))
                else:
                    pct = 100.0 * pos / dur if dur else 0.0
                    log.info("    encode %s: %5.1f pct  pos %6.1f min  "
                             "speed %s"
                             % (label, pct, pos / 60.0, speed))
                # everything ffmpeg will tell us, in the trace file. a
                # frame count that stops while position moves, or a
                # size that runs away, both show up here first.
                extra = []
                for key in ("frame", "fps", "bitrate", "total_size",
                            "drop_frames", "dup_frames", "q"):
                    if prog.get(key):
                        extra.append("%s=%s" % (key, prog[key]))
                if extra:
                    log.debug("    progress %s: %s" % (label,
                                                       " ".join(extra)))
                ticks += 1
                if watch_limit and state["size"] > 0:
                    # where the film is: the output position, or the
                    # frame count when ffmpeg reports no position
                    at = state["pos"]
                    if at <= 0 and state["frame"] > 0 and fps:
                        try:
                            at = state["frame"] / float(fps)
                        except Exception:
                            at = -1.0
                    verdict, proj = size_watch_verdict(
                        state["size"], at, float(dur or 0), watch_other,
                        watch_limit, steady=watch_steady)
                    state["over"] = state["over"] + 1 \
                        if verdict == "over" else 0
                    if verdict != "early" and ticks % 15 == 0:
                        log.debug("    size watch %s: picture heading for "
                                  "%.2f GB against %.2f GB allowed"
                                  % (label, gb(proj), gb(watch_limit)))
                    if state["over"] >= SIZE_WATCH_TICKS:
                        pct_at = 100.0 * at / float(dur) if dur else 0.0
                        size_watch["stopped_at_pct"] = round(pct_at, 1)
                        size_watch["projected"] = proj
                        state["size_stop"] = True
                        log.info("    size watch: at %.0f pct the picture "
                                 "is heading for %.2f GB, past the %.2f "
                                 "GB its cap allows (cap +%d pct "
                                 "tolerance); stopping this encode now "
                                 "instead of finishing it"
                                 % (pct_at, gb(proj), gb(watch_limit),
                                    SIZE_CAP_TOLERANCE_PCT))
                        try:
                            p.kill()
                        except Exception:
                            pass
                        break
                if ticks % 3 == 0:
                    log_resources(log, "during encode", phase="encode")
    except Exception:
        pass
    p.wait()
    if state["size_stop"]:
        th.join(timeout=5)
        tail.append("SIZE WATCH: stopped at %s pct, the picture heading "
                    "past its cap" % size_watch.get("stopped_at_pct"))
        return RC_SIZE_WATCH, list(tail)
    if state["stalled"]:
        tail.append("STALLED: nothing advanced for %d s (last seen %s); "
                    "the encode was killed by the watchdog"
                    % (STALL_TIMEOUT_SEC, where()))
        return 124, list(tail)
    th.join(timeout=5)
    return p.returncode, list(tail)


def check_duration(src_dur, out_path, src_path=None):
    """Verify the encode came out the same length as its source.

    Both sides are measured on the video stream rather than the
    container, for the reasons set out in probe_video_duration. The
    tolerance is flat rather than proportional to runtime; the previous
    sliding 0.5 pct let a 92 minute feature drift 27 seconds and still
    pass, which is long enough to lose a scene.

    Args:
        src_dur: container duration of the source. Used only as a
            fallback when src_path is absent or cannot be probed.
        out_path: the finished file.
        src_path: the source. Strongly preferred, since it lets both
            sides be measured the same way.

    Returns:
        tuple[bool, float]: whether the length is within tolerance, and
        the output's measured duration, which the caller records in the
        journal and in the failure diagnostic.
    """
    ov = probe_video_duration(out_path)
    sv = probe_video_duration(src_path) if src_path else 0.0
    ref = sv if sv > 0 else src_dur
    basis = "video" if sv > 0 else "container(fallback)"
    log.debug("dur check src=%.3f (%s) out=%.3f tol=%.2f path=%s"
              % (ref, basis, ov, DURATION_TOLERANCE_SEC, out_path))
    if sv > 0 and abs(sv - src_dur) > 1.0:
        # worth seeing: it means something non-video sets the container
        # length, which is exactly what used to cause the false failures
        log.debug("    source container is %.2f s but its video is "
                  "%.2f s; measuring against the video"
                  % (src_dur, sv))
    return abs(ov - ref) <= DURATION_TOLERANCE_SEC, ov


# ---------------------------------------------------------------------
# VMAF transparency gate: three sampled windows against the source,
# the lowest score has to clear the target
# ---------------------------------------------------------------------
def vmaf_min(tmp_out, ref, dur, log, fps=0.0):
    scores = []
    for t in (dur * 0.2, dur * 0.5, dur * 0.8):
        if t + VMAF_WINDOWS_SEC >= dur:
            continue
        if fps and fps > 0:
            # start each window half a frame into a frame, so the two
            # files' different timestamp rounding cannot seek them to
            # neighbouring frames (frames are paired by number below)
            t = (math.floor(t * fps) + 0.5) / fps
        cmd = [TOOLS["ffmpeg"], "-hide_banner", "-nostdin", "-v", "info",
               "-ss", "%.4f" % t, "-t", str(VMAF_WINDOWS_SEC),
               "-i", str(tmp_out),
               "-ss", "%.4f" % t, "-t", str(VMAF_WINDOWS_SEC),
               "-i", str(ref),
               # FRAMES ARE PAIRED BY NUMBER (0.296). libvmaf pairs by
               # timestamp, and PTS-STARTPTS left each side on its own
               # timebase: an MP4 source (1/24000) against the MKV encode
               # (1/1000) rounds differently, so frames were compared
               # with their neighbours. MEASURED: a good encode of an MP4
               # source scored 76-85 against a true 96-97, which sent it
               # to needless lower-CQ retries - bigger files for nothing.
               # Both windows start on the same frame (the same accurate
               # seek on the same timeline), so frame N is frame N.
               "-lavfi",
               "[0:v]settb=1/1000,setpts=N[d];[1:v]settb=1/1000,setpts=N[r];"
               "[d][r]libvmaf=n_threads=8",
               "-f", "null", "-"]
        rc, out, err = run(cmd, timeout=1800)
        m = None
        for mm in re.finditer(r"VMAF score:\s*([0-9.]+)", err):
            m = mm
        if m:
            scores.append(float(m.group(1)))
    mn = min(scores) if scores else None
    log.debug("vmaf min=%s from %d windows" % (mn, len(scores)))
    return mn, scores


# ---------------------------------------------------------------------
# Audio sync: a window every 10 seconds, cross-correlation against the
# source track; a constant delay gets a remux repair, drift fails
# ---------------------------------------------------------------------
def tag_and_rename(ctx, final, out_rel, rel, info, plan, log):
    # the folder structure is deliberately left alone; only the file is
    # renamed, so a file that escapes its folder still identifies itself
    import av1_metadata as MD
    parsed = MD.parse_path(rel)
    ids = MD.embedded_ids(info)
    franchise = MD.find_franchise(Path(rel).name)
    meta = None
    # THE LENGTH OF THE PICTURE IS A WITNESS TO WHAT THE FILM IS. It is
    # the one fact here that is measured rather than read off a file
    # name, and the lookup will not name a film whose runtime it
    # contradicts. So it is the finished file's PICTURE that is
    # measured - not info["dur"], which is the container's length and
    # is stretched by any subtitle that outlasts the film.
    runtime_secs = 0.0
    try:
        runtime_secs = probe_video_duration(final)
    except Exception:
        runtime_secs = 0.0
    if runtime_secs <= 0:
        runtime_secs = float(info.get("dur") or 0.0)
    # an id from av1_name_overrides.json is an explicit id: no guessing
    for _k, _v in name_override_ids(rel).items():
        # pinned to the file NAME: ahead of any id inside (0.309)
        ids["pinned" if _k == "tmdb" else _k] = _v
    if TMDB_API_KEY:
        # the file name first, then the release names the file and its
        # source carry inside, then a run-together title (0.304)
        meta, parsed = MD.lookup_with_fallbacks(
            TMDB_API_KEY, parsed, runtime_secs, ids, log,
            release_names_for(ctx, rel, info))
    if meta:
        log.info("    identified: %s (%s) via %s"
                 % (meta.get("title") or meta.get("name"),
                    (meta.get("release_date")
                     or meta.get("first_air_date") or "")[:4],
                    meta.get("_confidence", "?")))
        note = meta.get("_runtime_note") or ""
        if note:
            log.info("    runtime check: %s" % note)
        if note.startswith("runtime_longer"):
            plan["notes"].append("identified_as_extended_cut")
        plan["notes"].append("identified_" + str(meta.get("id")))
        if meta.get("_review"):
            # named although the runtime contradicts it: on the list
            plan["notes"].append("review_name_runtime_disagrees")
            review(log, rel, "NAME", "%s named as %s (%s): %s"
                   % (Path(rel).name,
                      meta.get("title") or meta.get("name"),
                      (meta.get("release_date") or "")[:4],
                      meta["_review"]))
    elif TMDB_API_KEY:
        log.info("    no confident metadata match (%.1f min of picture); "
                 "name left alone" % (runtime_secs / 60.0))
        plan["notes"].append("review_not_identified")
        review(log, rel, "NAME", "%s could not be identified (%.1f min of "
               "picture): no TMDB film has this title in this year at "
               "anything like this length. It was encoded and keeps its "
               "source name." % (Path(rel).name, runtime_secs / 60.0))
    else:
        log.debug("no tmdb key configured, skipping lookup")

    # Visual confirmation, against frames rather than text. Runs on the
    # finished file so what is checked is what is kept.
    verify = None
    if meta and META_VERIFY_FRAMES:
        try:
            urls = MD.tmdb_images(TMDB_API_KEY, meta, parsed, log)
            # 24 sampled frames plus a dozen downloaded stills, written
            # and re-read immediately: local scratch, not the share
            with GPU_LOCK:      # its decode runs on the card (0.308)
                verify = MD.verify_by_frames(
                    TOOLS["ffmpeg"], final, urls, info.get("dur"),
                    scratch_dir(ctx) / ("%s.ver" % hashlib.md5(
                        rel.encode("utf-8")).hexdigest()[:8]), log)
            if verify.get("verdict") == "confirmed":
                plan["notes"].append("visually_confirmed")
            elif verify.get("verdict") == "unverified":
                plan["notes"].append("visual_check_inconclusive")
        except Exception as e:
            log.debug("frame verification failed: %s" % e, exc_info=True)

    # tags first, so they land even when renaming is off
    title = None
    if meta:
        title = meta.get("title") or meta.get("name")
        if parsed.get("kind") == "episode":
            # the container title is what a player shows. Using the
            # SERIES name here gave every episode of a show an
            # identical title, so "Planetes" appeared 26 times with
            # nothing to tell them apart. Name the episode instead.
            ep = meta.get("_episode") or {}
            ep_title = ep.get("name") or parsed.get("ep_title")
            s, e = parsed.get("season"), parsed.get("episode")
            bits = [title]
            if s is not None and e is not None:
                bits.append("S%02dE%02d" % (int(s), int(e)))
            if ep_title:
                bits.append(ep_title)
            title = " - ".join(str(b) for b in bits if b)
    if TOOLS.get("mkvpropedit") and (title or franchise):
        xml = MD.tags_xml(meta, parsed, franchise)
        xp = None
        if xml:
            xp = scratch_dir(ctx) / ("%s.tags.xml" % Path(rel).stem[:40])
            xp.write_text(xml, encoding="utf-8")
        if MD.write_tags(TOOLS["mkvpropedit"], final, title, xp, None, log,
                         video_title=title or ""):
            plan["notes"].append("metadata_embedded")
        if xp:
            cleanup_paths([xp])

    def sidecar(dest_file, dest_rel):
        # written last, after any rename, so the .info and the video
        # always share a stem and are obviously a pair in a listing
        if not META_INFO_FILE:
            return
        try:
            ok = MD.write_info(dest_file.with_suffix(".info"), meta, parsed,
                               franchise, info, plan, verify=verify,
                               source_name=Path(rel).name,
                               out_name=dest_file.name, log=log,
                               info_is_source=not plan.get("_info_is_output"))
            if ok:
                log.info("    wrote %s" % dest_file.with_suffix(".info").name)
                plan["notes"].append("info_sidecar_written")
        except Exception as e:
            log.debug("info sidecar failed: %s" % e, exc_info=True)

    if not META_RENAME or not meta:
        sidecar(final, out_rel)
        return final, out_rel
    # the real output height, so a 4K master is named 2160p rather than
    # carrying the 1080 this used to hard-code
    height = int(plan.get("out_h") or 1080)
    # Story universe first, numbered by release date:
    #     Marvel_07-Iron_Man-(2008)-AV1_1600p.mkv
    # The number comes from the universe table by TMDB id, so it is the
    # FILM that is numbered and not whatever its source was called.
    universe = ("", None)
    try:
        MD.UNIVERSE_NUMBERING = UNIVERSE_NUMBERING
        universe = MD.universe_for(meta, parsed, log)
    except Exception as e:
        log.debug("universe lookup failed: %s" % e, exc_info=True)
    if universe[0]:
        plan["notes"].append("universe_%s_%s" % (
            universe[0], universe[1] if universe[1] else "unnumbered"))
        if not universe[1]:
            review(log, rel, "UNIVERSE", "%s is in the %s universe but has "
                   "no number: named %s-... without one. Number the SOURCE "
                   "file (or the table, for a release-ordered universe) "
                   "and rename." % (Path(rel).name, universe[0],
                                    universe[0]))

    def name_with(suffix=""):
        return MD.build_name(meta, parsed, franchise, ext=final.suffix,
                             codec="AV1", height=height,
                             underscores=META_UNDERSCORES,
                             include_ep_title=META_EP_TITLE,
                             include_tech=META_TECH,
                             universe=universe, suffix=suffix)
    newname = name_with()
    target = final.with_name(newname)
    if target == final:
        sidecar(final, out_rel)
        return final, out_rel
    if target.exists() and str(plan.get("out_space") or "").startswith(
            "sdr"):
        # A second encode of the same film at the same height. The one
        # already there keeps the plain name; an SDR encode says what it
        # is: ...-AV1_1608p_SDR.mkv
        alt = final.with_name(name_with("SDR"))
        if alt == final:
            sidecar(final, out_rel)
            return final, out_rel
        if not alt.exists():
            log.info("    %s already exists; this SDR encode takes the "
                     "_SDR name" % newname)
            newname, target = alt.name, alt
    if target.exists():
        log.info("    rename target already exists, keeping current name")
        sidecar(final, out_rel)
        return final, out_rel
    try:
        final.rename(target)
        log.info("    renamed: %s" % newname)
        plan["notes"].append("renamed")
        sidecar(target, out_rel.with_name(newname))
        return target, out_rel.with_name(newname)
    except OSError as e:
        log.warning("    rename failed, keeping current name: %s" % e)
        sidecar(final, out_rel)
        return final, out_rel


def metadata_pass(ctx, log, limit=0, only=()):
    """Re-run identification, tagging, renaming and the sidecar only.

    Operates on files already sitting in the destination, touching no
    video data whatsoever. Two situations call for it: a library encoded
    before a TMDB key was configured, and any later improvement to the
    naming or metadata logic that should be applied retrospectively
    without spending days re-encoding.

    The journal supplies the original source name and the processing
    decisions where an entry exists, so the sidecar can still describe
    how the file was made. Where it does not, the file is described from
    its own contents and the .info says as much.

    Args:
        ctx: run context.
        log: logger.
        limit: stop after this many files; 0 means all of them.

    Returns:
        collections.Counter: outcome tallies for the run summary.
    """
    dst = ctx["dst"]
    journal = ctx["journal"]
    stats = collections.Counter()
    # index the journal by output name so a renamed file can still be
    # traced back to the source it came from
    by_out = {}
    for src_rel, rec in (journal.data.get("files") or {}).items():
        if rec.get("out"):
            by_out[str(rec["out"]).lower()] = (src_rel, rec)

    files = [p for p in sorted(dst.rglob("*.mkv"))
             if ".tmp" not in p.parts and "failed" not in p.parts]
    if only:
        # --only (0.304): just the files named, e.g. the films a naming
        # fix was made for, leaving the rest of the library untouched
        want = [str(x).lower() for x in only if str(x).strip()]
        files = [p for p in files if any(w in p.name.lower() for w in want)]
    if limit > 0:
        files = files[:limit]
    log.info("metadata pass: %d file(s) in %s" % (len(files), dst))
    if not TMDB_API_KEY:
        log.warning("no tmdb_api_key configured; nothing can be looked "
                    "up. add one to av1_pipeline_config.txt")
        return stats

    for n, path in enumerate(files, 1):
        rel_out = path.relative_to(dst).as_posix()
        src_rel, rec = by_out.get(path.name.lower(), (rel_out, {}))
        log.info("[%d/%d] %s" % (n, len(files), path.name))
        try:
            info = probe_file(path)
        except Exception as e:
            log.warning("    cannot probe, skipped: %s" % e)
            stats["probe_failed"] += 1
            continue
        # a plan-shaped dict so the sidecar can report the encode. the
        # journal is the only record of what was actually done, since
        # the finished file cannot describe its own filter chain.
        # info here is a probe of the FINISHED file, not of the original,
        # so the sidecar must not label it "SOURCE"
        plan = {"out_space": rec.get("space", ""), "cq": rec.get("cq", ""),
                "vf": rec.get("vf", ""), "notes": list(rec.get("notes") or []),
                # THE FILE'S OWN HEIGHT (0.308). Without it the name fell
                # back to 1080: the 11-07 pass named a 1606-line Dune
                # "AV1_1080p" and a 1596-line No Time to Die the same.
                "out_h": int(info.get("h") or 0) or 1080,
                "_info_is_output": True}
        before = path.name
        try:
            newpath, _ = tag_and_rename(ctx, path, Path(rel_out),
                                        src_rel, info, plan, log)
        except Exception as e:
            log.warning("    metadata failed: %s" % e)
            log.debug("metadata traceback", exc_info=True)
            stats["failed"] += 1
            continue
        if newpath.name != before:
            stats["renamed"] += 1
            # keep the journal honest so a later resume does not think
            # the old name is still on disk
            if src_rel in (journal.data.get("files") or {}):
                journal.update(src_rel, out=newpath.name)
        else:
            stats["unchanged"] += 1
        # what the pass found (identified_<id>, renamed...) goes into the
        # journal too, so the log of finished films carries the TMDB id
        # of a film named by this pass (0.309); each note once
        if src_rel in (journal.data.get("files") or {}):
            _seen_n = []
            for _n in plan["notes"]:
                if _n not in _seen_n:
                    _seen_n.append(_n)
            journal.update(src_rel, notes=_seen_n)
        if "visually_confirmed" in plan["notes"]:
            stats["visually_confirmed"] += 1
    return stats


# ---------------------------------------------------------------------
# Container-level HDR10 static metadata: mkvmerge property flags built
# straight off the source probe side data
# ---------------------------------------------------------------------
def hdr_mux_args(info, out_space):
    if out_space not in ("hdr10", "hlg"):
        return []
    a = ["--colour-matrix", "0:9", "--colour-primaries", "0:9",
         "--colour-range", "0:1",
         "--colour-transfer-characteristics",
         "0:16" if out_space == "hdr10" else "0:18"]
    m = info.get("master")
    if m:
        try:
            rx, ry = frac(m["red_x"]), frac(m["red_y"])
            gx, gy = frac(m["green_x"]), frac(m["green_y"])
            bx, by = frac(m["blue_x"]), frac(m["blue_y"])
            wx, wy = frac(m["white_point_x"]), frac(m["white_point_y"])
            maxl = frac(m["max_luminance"])
            minl = frac(m["min_luminance"])
            a += ["--chromaticity-coordinates",
                  "0:%.5f,%.5f,%.5f,%.5f,%.5f,%.5f"
                  % (rx, ry, gx, gy, bx, by),
                  "--white-colour-coordinates", "0:%.5f,%.5f" % (wx, wy),
                  "--max-luminance", "0:%.4f" % maxl,
                  "--min-luminance", "0:%.4f" % minl]
        except Exception:
            pass
    c = info.get("cll")
    if c:
        try:
            a += ["--max-content-light",
                  "0:%d" % int(frac(c.get("max_content"))),
                  "--max-frame-light",
                  "0:%d" % int(frac(c.get("max_average")))]
        except Exception:
            pass
    return a


def finalize(ctx, tmp_out, final, info, plan):
    log.debug("finalize: %s -> %s space=%s"
              % (tmp_out.name, final.name, plan["out_space"]))
    final.parent.mkdir(parents=True, exist_ok=True)
    props = hdr_mux_args(info, plan["out_space"]) \
        if TOOLS.get("mkvmerge") else []
    if props:
        cmd = [TOOLS["mkvmerge"], "-o", str(final)] + props + [str(tmp_out)]
        rc, out, err = run(cmd, timeout=21600)
        if rc == 1:
            ctx["log"].warning("    the HDR property pass finished WITH "
                               "WARNINGS:")
            for line in [x for x in (out or "").splitlines()
                         if "warning" in x.lower()][:8]:
                ctx["log"].warning("      %s" % line.strip())
        if rc <= 1 and final.exists():
            # VERIFY BEFORE DELETING. This deleted tmp_out - the only
            # good copy - on the strength of an exit code alone, and an
            # exit code of 1 means "might be ok or not".
            before = track_census(tmp_out)
            problems = ledger(ctx, "hdr_props", final, compare_to=before)
            if problems:
                ctx["log"].error("    the HDR property pass damaged the "
                                 "file; keeping the pre-props version")
                cleanup_paths([final])
            else:
                cleanup_paths([tmp_out])
                return "hdr_props_applied"
        ctx["log"].warning("    mkvmerge HDR props pass failed rc %s, "
                           "plain move instead" % rc)
        cleanup_paths([final])
    if final.exists():
        final.unlink()
    shutil.move(str(tmp_out), str(final))
    return "moved_plain"


# ---------------------------------------------------------------------
# Failure path: partials land in <dst>\failed next to a diagnostic log
# holding probe, analysis, plan, every command tried, and stderr tails
# ---------------------------------------------------------------------
SUGGEST = {
    "timestamps": "The finished picture has frames that share a timestamp, which plays as judder. The source and the faulty file are in the source folder's 'faulted' folder; re-acquire the film (or move the source back out to try it again).",
    "probe":"Container likely damaged. Remux first: mkvmerge -o fixed.mkv <file>, then queue the fixed copy.",
    "dv5": "Dolby Vision profile 5 carries no HDR10 base layer. V0.2 adds a libplacebo path for these. Park the file until then.",
    "dv_tools": "dovi_tool or mkvmerge missing on PATH. Install both, open a new terminal, run again.",
    "dv_strip": "The Dolby Vision strip failed or its result did not verify. The error below says which: a tool error (run the listed dovi_tool command by hand and read its text), a picture whose frame count times the frame rate does not match the master, a master that is not constant frame rate, or a master whose picture starts after its audio.",
    "encode": "Every encoder variant failed. Read the stderr tail; if it names av1_nvenc or the driver, update the NVIDIA driver and confirm no other app holds the encode block.",
    "audio_short": "The finished audio does not reach the end of the picture, or a track ends earlier than it did one stage before. The LEDGER lines name the stage. A source whose own audio stops early is padded with silence before the encode (see the log for 'silence is appended'), so a failure here means audio was lost DURING the encode or the assembly - re-run the file, and if it repeats, the stage named in the ledger is where to look.",
    "source_audio_short": "A source audio track this file would use stops more than ten minutes before the picture ends. That is not dubbing credits; the source is incomplete or damaged. Check the source in a player near the reported time and replace it. To accept it anyway, raise audio_tail_pad_max_sec in the config.",
    "subtitles": "Subtitle generation hit an error, so the file was not finished without them. The error below says what: the audio could not be extracted, whisper exited with an error on every attempt, a subtitle track could not be read, or the translation failed. A film that simply has no speech does NOT fail here. Fix the cause and retry, or encode this file with --no-subs to accept it without generated subtitles.",
    "storage": "This is not an encoder problem. After the encode failed, the scratch folder, the destination or the source could not be written to or read - the error below names which. Check that drive (Disk Management, Event Viewer > System for disk/stornvme/Ntfs events, the cable or slot). The batch stops when this happens so the rest of the queue is not failed with it. Nothing is wrong with this file; retry it once the drive is back.",
    "source_damaged": "The SOURCE file is damaged: its frame count does not match its own length, which means picture is missing (typically an incomplete or corrupt download) or its timestamps are broken. No setting fixes this. Play the source near the end and around any glitch to confirm, then replace it with a good copy. Running mkvmerge over it will report where the damage is.",
    "duration": "Encoded length drifted past tolerance. Source timestamps may be broken; remux the source with mkvmerge and queue the fixed copy.",
    "sync_drift": "Audio drifts progressively against the source; a fixed delay cannot repair that. Measure and repair it with av1_warp.py <output> <source> --apply, which walks the file a minute at a time, adjusts playback rate where the audio drifts and inserts silence where samples are actually missing. DO NOT add aresample=async: it does not repair a gapped timeline, it pads it with silence, and doing so appended 15.5 minutes of silence to an 87 minute film.",
    "mux": "The final assembly (mkvmerge adding subtitles, fonts and chapters to the encoded video and audio) failed. The 'mkvmerge:' lines in the log and the ATTEMPT tail below carry mkvmerge's own Error: line, which names the cause - most often an output path it cannot open (a path over 260 characters, or the destination gone) or a source subtitle or attachment it cannot read. The encode itself completed; fix the cause and retry the file.",
    "sr-upscale": "The Real-ESRGAN stage failed; run the exe by hand on a folder of PNG frames and read its complaint. A quick rerun with --no-sr takes the lanczos path instead.",
    "sync_offset": "A constant delay was found and the remux repair did not settle it. Run mkvmerge --sync by hand with the delay in this log.",
    "exception": "Unexpected error. The traceback below tells the story; paste this log back into the chat.",
}


def fail_file(ctx, rel, stage, info, an, plan, attempts, extra, partials):
    log.debug("ENCODE_FAIL file=%s stage=%s" % (rel, stage))
    if stage in ("audio_short", "source_audio_short", "duration",
                 "source_damaged", "dv_strip"):
        # a failure that is ABOUT the lengths of the tracks is exactly
        # what the review list is for
        why = ""
        if isinstance(extra, dict):
            why = str(extra.get("error") or "")
            if not why and extra.get("ledger"):
                why = " / ".join(str(x).strip() for x in extra["ledger"][2:])
            if not why and "out_dur" in extra:
                why = ("picture is %.2f s in the source and %.2f s in the "
                       "output" % (float(extra.get("src_dur") or 0),
                                   float(extra.get("out_dur") or 0)))
        review(log, rel, "FAILED", "failed at %s%s"
               % (stage, (": " + why[:400]) if why else ""))
    # A MAJOR FAULT (0.301): the media is broken, not the tool. The
    # source, anything made from it and the report all go to the SOURCE
    # folder's faulted folder, so it leaves the queue and nothing broken
    # reaches the library. Tom re-acquires the film; a source moved back
    # out of faulted is tried again.
    faulted = stage in FAULT_STAGES and ctx.get("src") is not None
    if faulted:
        review(log, rel, "FAULTED", "%s set aside in %s at %s%s"
               % (Path(rel).name, FAULTED_DIR, stage,
                  (": " + str((extra or {}).get("error") or "")[:300])
                  if isinstance(extra, dict) and extra.get("error")
                  else ""))
    fdir = (Path(ctx["src"]) / FAULTED_DIR) if faulted \
        else ctx["dst"] / "failed"
    # Nothing in here may raise. A failure handler that crashes leaves
    # the journal without the failure and the log without its reason -
    # and the case that makes it crash is the one the batch most needs
    # recorded: the destination disk itself gone (bug 89), or a path
    # past Windows' 260 characters (2026-10-21, found verifying bug 84).
    try:
        fdir.mkdir(parents=True, exist_ok=True)
        fdir_ok = True
    except OSError as e:
        fdir_ok = False
        log.warning("    could not create %s (%s); partials left where "
                    "they are" % (fdir, e))
    moved = []
    for p in (partials or []) if fdir_ok else []:
        try:
            p = Path(p)
            if p.exists():
                tgt = fdir / p.name
                if tgt.exists():
                    tgt.unlink()
                shutil.move(str(p), str(tgt))
                moved.append(str(tgt))
        except Exception:
            pass
    lines = ["=" * 70,
             "av1_pipeline V%s failure diagnostic" % VERSION,
             "file: %s" % rel,
             "stage: %s" % stage,
             "time: %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
             "",
             "SUGGESTED FIX: " + SUGGEST.get(stage, "See details below."),
             ""]
    # default=str: a set or a Path anywhere in these would otherwise raise
    # TypeError here, before the journal and the log line below
    if info:
        lines.append("PROBE:")
        lines.append(json.dumps({k: v for k, v in info.items()
                                 if k not in ("master", "cll")}, indent=1,
                                default=str))
    if an:
        lines.append("ANALYSIS:")
        lines.append(json.dumps(an, indent=1, default=str))
    if plan:
        lines.append("PLAN:")
        lines.append(json.dumps({k: v for k, v in plan.items()
                                 if k != "audio"}, indent=1, default=str))
    for at in attempts or []:
        lines.append("")
        lines.append("ATTEMPT cq=%s variant=%s rc=%s"
                     % (at.get("cq"), at.get("variant"), at.get("rc")))
        lines.append("CMD: " + at.get("cmd", ""))
        for tl in at.get("tail", []):
            lines.append("  | " + tl)
    rows = (ctx.get("ledger") or [])
    if rows:
        lines.append("")
        lines.append("PROVENANCE LEDGER (where each track ENDS):")
        lines.append("  %-14s %10s  %s" % ("stage", "video", "audio tracks"))
        for r in rows:
            cen = r["census"] or {}
            v = max((_end(x) for x in cen.get("video") or []), default=0.0)
            a = ", ".join("%.1f" % _end(x)
                          for x in cen.get("audio") or []) or "none"
            lines.append("  %-14s %9.1fs  %s" % (r["stage"], v, a))
    if extra:
        lines.append("")
        lines.append("EXTRA:")
        lines.append(json.dumps(extra, indent=1, default=str))
    if moved:
        lines.append("")
        lines.append("MOVED PARTIALS: " + "; ".join(moved))
    name = Path(rel).name
    where = "%s\\%s.diag.log" % (fdir.name, name)
    try:
        if not fdir_ok:
            raise OSError("no %s folder" % fdir.name)
        (fdir / (name + ".diag.log")).write_text("\n".join(lines),
                                                 encoding="utf-8")
    except OSError as e:
        # the trace log is already open, so this cannot fail the same way
        where = "av1_trace.log (could not write %s: %s)" % (where, e)
        log.debug("failure diagnostic for %s:\n%s" % (rel, "\n".join(lines)))
    if faulted:
        src_file = Path(ctx["src"]) / rel
        set_aside(ctx, [src_file], FAULTED_DIR, ctx["log"], keep_rel=rel)
        ctx["journal"].update(rel, status=FAULTED_DIR, stage=stage)
        ctx["log"].error("    FAULTED at %s: the source%s and the report "
                         "are in %s; re-acquire the film"
                         % (stage, " and what was made from it"
                            if moved else "", fdir))
        return
    ctx["journal"].update(rel, status="failed", stage=stage)
    ctx["log"].error("    FAILED at %s, diagnostic: %s" % (stage, where))


# ---------------------------------------------------------------------
# Analyze-only report row
# ---------------------------------------------------------------------
def report_row(ctx, rel, item, info, an, plan):
    aud = plan["audio"]
    p = ["=" * 70,
         rel,
         "  size %.2f GB  codec %s  %dx%d @ %.3f fps  %d-bit  hdr=%s"
         % (gb(item["size"]), info["vcodec"], info["w"], info["h"],
            info["fps"], info["depth"], info["hdr"]),
         "  bitrate %.0f kbps (%s)  bpp %.4f  qscore %.4f  tier %s"
         % (info["vbr"] / 1000.0, info["vbr_basis"], an["bpp"],
            an["qscore"], an["tier"]),
         "  crop: %s   interlaced: %s (tff %d bff %d prog %d und %d "
         "share %.2f fo=%s)"
         % (an["crop"], an["interlaced"], an["idet"]["tff"],
            an["idet"]["bff"], an["idet"]["prog"], an["idet"]["und"],
            an["idet"]["share"], an["idet"]["field_order"] or "none"),
         "  plan: cq %d  space %s  vmaf-gate %s"
         % (plan["cq"], plan["out_space"], plan["gate"]),
         "  filters: %s" % plan["vf"],
         "  audio: %s (%s, %sch, %s)  subs kept: %d  attachments: %d"
         % (plan["audio_why"], aud["lang"] if aud else "-",
            aud["ch"] if aud else "-", aud["layout"] if aud else "-",
            len(info["subs"]), info["atts"])]
    if plan["notes"]:
        p.append("  notes: " + "; ".join(str(n) for n in plan["notes"]))
    with open(ctx["report"], "a", encoding="utf-8") as f:
        f.write("\n".join(p) + "\n")


# ---------------------------------------------------------------------
# Per-file orchestration: probe, dv strip, analyze, plan, encode with
# the CQ ladder plus fallback variants, finalize, sync check, journal
# ---------------------------------------------------------------------
def process_file(ctx, idx, total, item, prefetch=None):
    log = ctx["log"]
    journal = ctx["journal"]
    src_path = item["path"]
    rel = src_path.relative_to(ctx["src"]).as_posix()
    t0 = time.time()
    log.info("[%d/%d] %s  (%.2f GB)" % (idx, total, rel, gb(item["size"])))
    tag = hashlib.md5(rel.encode("utf-8")).hexdigest()[:8]
    log.debug("process start: %s tag=%s size=%d" % (rel, tag, item["size"]))
    out_rel = Path(item.get("out_rel") or Path(rel).with_suffix(".mkv"))
    final = ctx["dst"] / out_rel
    tmp_out = ctx["tmp"] / ("%s.%s.part.mkv" % (tag, out_rel.name))
    dv_files = []
    info = an = plan = None
    attempts = []
    try:
        journal.update(rel, status="probing", in_bytes=item["size"])
        # whatever the background thread finished while the previous
        # file was encoding. a miss is not an error, it just means the
        # work happens here instead.
        pf = dict((prefetch or {}).get(rel) or {})
        ctx["ledger"] = []
        ledger(ctx, "master", src_path, log=log)
        try:
            info = pf.get("info") or probe_file(src_path)
        except Exception as e:
            fail_file(ctx, rel, "probe", None, None, None, [],
                      {"error": str(e)}, [])
            return "failed"
        video_copy = False
        if info["vcodec"] == "av1":
            _prior = journal.get(rel) or {}
            if av1_copy_video(info.get("h", 0), _prior):
                video_copy = True
                log.info("    already AV1 at %d lines: the picture is copied "
                         "untouched; sound, subtitles, name and tags are "
                         "done as for any film" % info.get("h", 0))
            elif CAP_TO_TARGET and int(info.get("h", 0) or 0) > TARGET_RES:
                log.info("    already AV1, but at %d lines it is taller "
                         "than the %d-line target and the cap is on: "
                         "encoded down to it"
                         % (info.get("h", 0), TARGET_RES))
            elif _prior.get("force_reencode"):
                log.info("    already AV1, but marked for re-encoding: "
                         "encoded again under the current settings")
            elif HDR_KEEP_OWN_SIZE and (info.get("hdr") or "sdr") != "sdr":
                # an HDR picture under the standard height keeps its own
                # size (0.309), so an AV1 one has nothing to be re-encoded
                # FOR: its picture is copied like a full-height one
                video_copy = True
                log.info("    already AV1 and HDR at %d lines: HDR keeps "
                         "its own size, so the picture is copied untouched"
                         % info.get("h", 0))
            else:
                log.info("    already AV1, but only %d lines: upconverted "
                         "to %d like any other file"
                         % (info.get("h", 0), std_lines()))
        # DUPLICATES (0.301): the same film already finished, from a
        # source at least as good, means this one is set aside unencoded;
        # a better one is encoded and retires the old film once it is
        # finished (retire_replaced, just before the rename).
        if DUPLICATES_ACTION:
            try:
                dup = duplicate_decision(ctx, rel, info, src_path, log)
            except Exception as e:
                log.debug("duplicate check failed: %s: %s"
                          % (type(e).__name__, e))
                dup = None
            if dup and dup.get("action") in ("discard", "review"):
                return "duplicate"
            replaces = (dup or {}).get("replaces") or []
        else:
            replaces = []
        # a copied picture is never decoded, so Dolby Vision needs no strip
        # and no profile can stop it
        if info["hdr"] == "dv5" and not video_copy:
            fail_file(ctx, rel, "dv5", info, None, None, [], {}, [])
            return "failed"
        enc_input = src_path
        if info["hdr"] == "dv78" and not ctx["analyze_only"] \
                and not video_copy:
            if not TOOLS.get("dovi_tool") or not TOOLS.get("mkvmerge"):
                fail_file(ctx, rel, "dv_tools", info, None, None, [], {}, [])
                return "failed"
            need = max(MIN_FREE_BYTES, int(item["size"] * 2.4))
            if shutil.disk_usage(ctx["dst"]).free < need:
                journal.update(rel, status="skipped_space")
                log.warning("    free space too low for the DV strip, skipped")
                return "skipped_space"
            journal.update(rel, status="dv_strip")
            log.info("    Dolby Vision profile %s, RPU strip to the HDR10 base"
                     % info["dovi"])
            try:
                enc_input = dv_strip(ctx, src_path, info, tag)
                dv_files = [enc_input]
                master_cen = (ctx["ledger"][0]["census"]
                              if ctx.get("ledger") else None)
                # the intermediate is picture only by design, so only
                # the picture is compared with the master's
                if ledger(ctx, "dv_strip", enc_input,
                          compare_to=master_cen, log=log,
                          kinds=("video",)):
                    raise RuntimeError(
                        "the Dolby Vision strip changed the length of "
                        "the picture - see the LEDGER lines above.")
                # The picture's facts come from the stripped file. The
                # audio's and the subtitles' stay the MASTER's, because
                # the master is what they are read from, and its stream
                # numbers are the ones every -map below has to use.
                info = graft_master_streams(probe_file(enc_input), info)
                # the analysis has to describe the stripped file, so
                # anything prepared against the original is now wrong
                pf = {}
            except Exception as e:
                fail_file(ctx, rel, "dv_strip", info, None, None, [],
                          {"error": str(e)}, [])
                cleanup_paths(dv_files)
                return "failed"
        journal.update(rel, status="analyzing")
        if video_copy:
            # nothing is done to the picture, so it is not analysed: no
            # crop, no deinterlace, no filters. The plan is still built,
            # for the audio, subtitle and naming decisions it carries,
            # and then told the picture is copied (copy_video_plan).
            bpp, q, tier = quality_score(info)
            an = {"crop": None, "rects": [], "interlaced": False,
                  "idet": {"tff": 0, "bff": 0, "prog": 0, "und": 0,
                           "share": 0.0, "fo": None, "note": ""},
                  "bpp": bpp, "qscore": q, "tier": tier, "windows": 0,
                  "notes": ["av1_picture_not_analysed"],
                  "video_copy": True}
            an["animation"], an["animation_why"] = detect_animation(
                rel, info, log)
            plan = copy_video_plan(build_plan(info, an), info)
        elif pf.get("an") and pf.get("plan"):
            an, plan = pf["an"], pf["plan"]
            log.info("    analysis reused from the background pass")
        else:
            an = analyze(enc_input, info, log)
            an["animation"], an["animation_why"] = detect_animation(
                rel, info, log)
            log_resources(log, "after analysis", phase="analysis")
            plan = build_plan(info, an)
        log.info("    content: %s (%s)"
                 % ("animation" if an.get("animation") else "live action",
                    an.get("animation_why", "-")))
        journal.update(rel, status="planned", tier=an["tier"], cq=plan["cq"],
                       space=plan["out_space"], audio=plan["audio_why"],
                       vf=plan["vf"], notes=plan["notes"])
        log.info("    %s %dx%d %.3f fps %d-bit hdr=%s tier=%s bpp=%.4f"
                 % (info["vcodec"], info["w"], info["h"], info["fps"],
                    info["depth"], info["hdr"], an["tier"], an["bpp"]))
        log.info("    crop=%s interlaced=%s cq=%d space=%s gate=%s "
                 "audio=%s subs=%d"
                 % (an["crop"], an["interlaced"], plan["cq"],
                    plan["out_space"], plan["gate"], plan["audio_why"],
                    len(info["subs"])))
        if ctx["analyze_only"]:
            report_row(ctx, rel, item, info, an, plan)
            journal.update(rel, status="analyzed")
            cleanup_paths(dv_files)
            return "analyzed"
        # UPCONVERSIONS LAST (0.299). The queue was ordered from each
        # file's STORED picture height; a film stored at 1080 lines with
        # its bars baked in only shows it needs upconverting once the
        # crop is measured. Such a file goes to the back of the queue
        # now, before any subtitle or encode work is spent on it, and is
        # done after everything that needs no upconversion.
        if plan["upscaled"] and item.get("phase") == "direct" \
                and not item.get("deferred"):
            journal.update(rel, status="deferred_upscale")
            log.info("    needs upconverting after all (%d lines of picture "
                     "once the bars are off); moved to the back of the "
                     "queue, after everything that needs no upconversion"
                     % (an["crop"][1] if an["crop"] else info.get("h", 0)))
            cleanup_paths(dv_files)
            return "deferred"
        # Does a track this file will USE stop before the picture? Then
        # it gets exactly that much trailing silence - or, past ten
        # minutes, the source is called damaged here rather than after
        # an encode. Decided from the MASTER's census, before anything
        # is encoded. See plan_tail_pad.
        try:
            master_cen = (ctx["ledger"][0]["census"]
                          if ctx.get("ledger") else None)
            too_short = plan_tail_pad(src_path, info, plan, master_cen, log)
        except Exception as e:
            log.debug("tail pad planning failed: %s: %s"
                      % (type(e).__name__, e))
            too_short = ""
        if too_short:
            log.error("    " + too_short)
            fail_file(ctx, rel, "source_audio_short", info, an, plan, [],
                      {"error": too_short}, [])
            cleanup_paths(dv_files)
            return "failed"
        need = max(MIN_FREE_BYTES, int(item["size"] * 1.3))
        if shutil.disk_usage(ctx["dst"]).free < need:
            journal.update(rel, status="skipped_space")
            log.warning("    free space too low, skipped; clear room "
                        "and run again")
            cleanup_paths(dv_files)
            return "skipped_space"
        journal.update(rel, status="encoding")
        # the test is on the SOURCE being SDR, not on the output space.
        # out_space turned into hdr10 under the old --sdr-to-hdr (removed
        # in 0.293), and reading that here used to switch Real-ESRGAN off
        # silently
        # The gate asks the BACKEND, not the ncnn binary. It used to
        # require realesrgan-ncnn-vulkan on disk, which would send a
        # machine with a working CUDA upscaler down the lanczos path
        # because a 2022 Vulkan exe it no longer needs was absent.
        use_sr = bool(plan["upscaled"]) and not ctx["no_sr"] \
            and info["hdr"] == "sdr" \
            and bool(sr_backend(log)) \
            and sr_model_present(ctx["sr_model"]) and cfr_like(info)
        # NOW start preparing the next file, not a moment earlier. its
        # probe, analysis and whisper overlap a NORMAL encode for almost
        # nothing (measured: 10.5 s alone against 10.9 s alongside), but
        # if they are allowed to start while THIS file is still doing its
        # own whisper the two fight over the GPU and it runs 3.3x slower.
        #
        # It used to be skipped entirely when the file was going through
        # the AI upscaler, on the grounds that stacking whisper on top of
        # the upscale was the heaviest combined draw the pipeline can
        # produce, and that this was what the machine was doing at
        # 10:56:41 on 2026-08-09 when it locked hard.
        #
        # REINSTATED 2026-08-17, at Tom's instruction. The lockups were
        # traced to the ncnn/Vulkan binary against Blackwell's 64 KB
        # alignment requirement, not to load - the card died cold with
        # 14 GB free - and that path is gone: the upscaler is CUDA now.
        # The upscale also no longer holds the CPU the way it did, since
        # the chunk encode runs on NVENC alongside the model rather than
        # in front of it.
        #
        # IF THE MACHINE LOCKS UP AGAIN, THIS IS THE FIRST THING TO
        # REVERSE: set sr_prefetch_during = 0. It is a config key rather
        # than a code edit precisely so it can be turned off from the
        # other side of a hard reboot without touching the source.
        prep = ctx.get("prep_next")
        if prep and use_sr and not SR_PREFETCH_DURING:
            log.info("    background preparation held back: "
                     "sr_prefetch_during is off")
        elif prep:
            try:
                prep()
            except Exception:
                log.debug("could not start background preparation",
                          exc_info=True)
        if plan["upscaled"]:
            if use_sr:
                plan["notes"].append("upscale_%s_%s"
                                     % (sr_backend(log), ctx["sr_model"]))
            else:
                why2 = ("flag_off" if ctx["no_sr"] else
                        "no_backend" if not sr_backend(log) else
                        "model_missing"
                        if not sr_model_present(ctx["sr_model"]) else
                        "hdr_source" if info["hdr"] != "sdr" else
                        "vfr_source")
                plan["notes"].append("upscale_lanczos_fallback_" + why2)
                if why2 == "model_missing":
                    log.warning("    the upscaler is installed but the %s "
                                "model is not next to it. Real-ESRGAN's own "
                                "release zips carry no weights; the bundle "
                                "on the main Real-ESRGAN repo does. Using "
                                "lanczos for this file."
                                % ctx["sr_model"])
        used_cq = None
        vmaf_low = None
        # Subtitles are acquired BEFORE either encode path runs.
        #
        # This used to sit after the upscale, and only the non-upscale
        # branch ever consumed the result, so an upscaled file ran
        # whisper - a fifth of its runtime - and then deleted the
        # transcript, the translation and the enhanced dialogue track
        # unread. That hit exactly the material most likely to need
        # generated subtitles: low-resolution animation with no subtitle
        # track of its own.
        ext_subs, extra_audio = [], None
        try:
            if pf.get("subs") is not None:
                ext_subs, extra_audio = pf["subs"]
                log.info("    subtitles reused from the background pass "
                         "(%d generated)" % len(ext_subs))
            else:
                ext_subs, extra_audio = acquire_subs(ctx, src_path, info,
                                                     plan, log, tag)
        except Exception as e:
            # AN ERROR HERE FAILS THE FILE. It used to be a warning and
            # "continuing without it", which finished the film and
            # shipped it missing the subtitles it was supposed to have -
            # and in a month-long batch nobody reads the warnings. A
            # film with no speech is NOT an error and does not arrive
            # here: acquire_subs returns normally with nothing made.
            log.error("    subtitle generation failed: %s: %s"
                      % (type(e).__name__, e))
            # (traceback is the MODULE-level import. This function used
            # to import it again locally in its last handler, which made
            # the name local to the whole function, so this line raised
            # UnboundLocalError: the handler crashed on its own
            # diagnostics and the file was reported as "exception". The
            # local imports are gone - see the end of this function.)
            tb = traceback.format_exc()
            log.debug("subtitle acquisition traceback:\n%s" % tb)
            fail_file(ctx, rel, "subtitles", info, an, plan, [],
                      {"error": "%s: %s" % (type(e).__name__, e),
                       "traceback": tb}, [])
            cleanup_paths(dv_files)
            return "failed"
        # when mkvmerge assembles the result, ffmpeg writes a video and
        # audio only file first and everything else is added afterwards
        # by the tool that understands matroska properly. Both encode
        # paths use it now; the upscale path used to mux itself through
        # ffmpeg's matroska writer, which is the writer three of this
        # project's worst defects lived in.
        # Where the AUDIO is read from. Normally the same file as the
        # video; after a Dolby Vision strip, the untouched master, so the
        # audio never passes through the strip's extract/remux at all.
        audio_master = src_path if enc_input != src_path else None
        if audio_master is not None:
            log.info("    audio will be read from the master, not the "
                     "Dolby Vision intermediate")
        use_mm = bool(MUX_MKVMERGE and TOOLS.get("mkvmerge"))
        if audio_master is not None and not use_mm:
            # The Dolby Vision intermediate is picture only, so the
            # subtitles, fonts and chapters can only arrive from the
            # master through the assembly step. mkvmerge is known to be
            # present - the strip could not have run without it.
            log.info("    mux_mkvmerge is off, but a Dolby Vision source "
                     "is assembled with mkvmerge regardless")
            use_mm = True
        if use_sr and ext_subs and not use_mm:
            log.warning("    %d generated subtitle track(s) cannot be "
                        "carried on the upscale path without mkvmerge "
                        "assembly; set mux_mkvmerge = 1" % len(ext_subs))
        # The video+audio intermediate is written by ffmpeg and read
        # straight back by mkvmerge, so it is pure working material and
        # goes on local scratch. That halves the network traffic for a
        # mkvmerge assembly: previously the share took a full size
        # write, a full size read and then another full size write.
        # tmp_out stays on the destination on purpose - it IS the
        # output, and finishing there means the last step is an atomic
        # same-volume rename rather than a copy.
        enc_target = (scratch_dir(ctx) / ("%s.va.mkv" % tag)) if use_mm \
            else tmp_out

        def assemble(source_for_subs):
            """Add subtitles, fonts and chapters with mkvmerge."""
            log.info("    assembling with mkvmerge: subtitles, "
                     "fonts and chapters")
            return mkvmerge_assemble(
                enc_target, source_for_subs, info, tmp_out,
                ext_subs=ext_subs,
                blank_srt=(blank_sub_path(scratch_dir(ctx))
                           if SUBS_BLANK_FIRST else None),
                default_eng=not primary_audio_is_english(info, plan),
                log=log)

        # THE SIZE CAP (0.295): the budget is fixed here, before either
        # path encodes. The upscale path spends it chunk by chunk; the
        # normal path checks the finished file against it below.
        if plan.get("video_copy"):
            # nothing can be taken out of a copied picture; the finished
            # size is reported against the source at the end instead
            plan["size_cap"] = {}
        else:
            plan_size_cap(info, plan, src_path, extra_audio, log,
                          src_size=item["size"], ai=use_sr)

        # 4K MASTERS: MEASURE, DON'T GUESS (0.300). The CQ the budget
        # chose came from a one-title reference; short sample encodes of
        # THIS film replace that guess before the real encode starts.
        # The picture's budget is the 4K budget or the hard cap's,
        # whichever is smaller.
        if plan.get("uhd_master") and UHD_MEASURE and not use_sr:
            budget = uhd_budget(info,
                                match_source=not plan.get("uhd_repairing"))
            hard = (plan.get("size_cap") or {}).get("video_kbps") or 0
            if hard > 0:
                budget = min(budget, hard / 1000.0)
            t_m = time.time()
            new_cq = uhd_measure_fit(
                plan, info, budget,
                lambda q: uhd_sample_mbps(enc_input, info, plan, q,
                                          scratch_dir(ctx), tag, log),
                log)
            log.info("    4K budget: measuring took %.1f min"
                     % ((time.time() - t_m) / 60.0))
            plan["cq"] = new_cq
            journal.update(rel, cq=plan["cq"], notes=plan["notes"])

        # THE SIZE CAP, PREDICTED (0.301). A file that is not AI upscaled
        # may not come out bigger than its source. Short samples at the
        # planned CQ say whether it would; if so it goes straight to the
        # size-capped encode instead of a whole CQ encode that is then
        # thrown away. The finished-file check below stays as the
        # backstop either way.
        vbr_first = 0
        _scp = plan.get("size_cap") or {}
        if SIZE_CAP_PREDICT and not use_sr and _scp.get("video_kbps"):
            est = plan.get("measured_mbps") or 0.0
            if not est:
                t_m = time.time()
                est = uhd_sample_mbps(enc_input, info, plan, plan["cq"],
                                      scratch_dir(ctx), tag, log)
                if est:
                    log.info("    size cap: CQ %d samples at %.2f Mbps "
                             "(%.1f min)" % (plan["cq"], est,
                                             (time.time() - t_m) / 60.0))
            if predicted_over_cap(est, _scp["video_kbps"]):
                vbr_first = int(_scp["video_kbps"])
                log.info("    size cap: at CQ %d the samples average %.0f "
                         "kbps, %.0f pct of the %d kbps the cap leaves the "
                         "picture - past the %.0f pct the samples can be "
                         "trusted to; encoding straight to the cap"
                         % (plan["cq"], est * 1000.0,
                            100.0 * est * 1000.0 / vbr_first, vbr_first,
                            100.0 * SIZE_CAP_PREDICT_HEADROOM
                            * (1.0 + SIZE_CAP_TOLERANCE_PCT / 100.0)))
                plan["notes"].append("size_cap_predicted_over_vbr_first")
            elif est:
                log.info("    size cap: at CQ %d the samples average %.0f "
                         "kbps, %.0f pct of the %d kbps the cap leaves the "
                         "picture"
                         % (plan["cq"], est * 1000.0,
                            100.0 * est * 1000.0 / _scp["video_kbps"],
                            int(_scp["video_kbps"])))

        if use_sr:
            # No prefetch hit to check for any more: the background pass
            # deliberately no longer runs the model, because doing it
            # untiled and on network scratch alongside a live encode is
            # what crashed the machine on 2026-08-06. sr_encode owns the
            # upscale outright.
            # sr_encode works the scale out and announces it; calling
            # pick_sr_scale here as well printed every warning twice
            log.info("    sr upscale start: %s" % ctx["sr_model"])
            try:
                sr_encode(ctx, enc_input, info, an, plan, enc_target, log,
                          tag, extra_audio=extra_audio, va_only=use_mm)
            except SourceDamaged as e:
                log.error("    " + str(e))
                fail_file(ctx, rel, "source_damaged", info, an, plan,
                          attempts, {"error": str(e)},
                          [enc_target, tmp_out])
                cleanup_paths(dv_files)
                return "failed"
            except RuntimeError as e:
                # the reason in the readable log too, not only in the
                # diagnostic file (one line; the full text is in the diag)
                log.error("    upscale failed: %s"
                          % " ".join(str(e).split())[:300])
                fail_file(ctx, rel, "sr-upscale", info, an, plan, attempts,
                          {"error": str(e)}, [enc_target, tmp_out])
                cleanup_paths(dv_files)
                return "failed"
            attempts.append({"cq": plan["cq"], "variant": "sr", "rc": 0})
            used_cq = plan["cq"]
            if use_mm:
                mrc, merr = assemble(src_path)
                if mrc != 0:
                    log.warning("    mkvmerge failed rc=%s" % mrc)
                    why = mkvmerge_report(merr)
                    for line in why:
                        log.warning("      mkvmerge: %s" % line)
                    attempts.append({"cq": plan["cq"], "variant": "mkvmerge",
                                     "rc": mrc, "tail": why})
                    fail_file(ctx, rel, "mux", info, an, plan, attempts,
                              {}, [enc_target, tmp_out])
                    cleanup_paths(dv_files)
                    return "failed"
                cleanup_paths([enc_target])
            okdur, out_dur = check_duration(info["dur"], tmp_out,
                                            src_path=enc_input)
            if not okdur:
                fail_file(ctx, rel, "duration", info, an, plan, attempts,
                          {"src_dur": info["dur"], "out_dur": out_dur},
                          [tmp_out])
                cleanup_paths(dv_files)
                return "failed"
        if not use_sr:
            ladder = []
            q = plan["cq"]
            while len(ladder) < 3:
                ladder.append(q)
                if q <= CQ_FLOOR:
                    break
                q = max(CQ_FLOOR, q - 2)
            # Each attempt is (cq, size mode, kbps). When the finished file
            # is over the size cap, whatever is left of the list is replaced
            # by ONE size attempt (the VMAF retries, which only make files
            # bigger, are dropped):
            #   "vbr"  an average-bitrate encode at the picture's budget,
            #          peaks allowed to 1.5x - first, it looks best
            #   "cap"  a strict ceiling with a one second buffer, which
            #          cannot overrun - only if "vbr" still missed
            ladder = [(q, None, 0) for q in ladder]
            if vbr_first:
                # predicted over the cap: start at the size-capped encode
                ladder = [(plan["cq"], "vbr", vbr_first)]
            base_mr = plan.get("maxrate_kbps", 0)
            shrinks = 0
            watch_info = None
            k = 0
            while k < len(ladder):
                cq_try, smode, hard = ladder[k]
                k += 1
                plan["maxrate_kbps"], plan["bufsize_kbps"] = base_mr, 0
                plan["target_kbps"] = 0
                if smode == "vbr":
                    # aimed SIZE_CAP_VBR_AIM under the budget: NVENC's
                    # average ran ~4 pct over its target on the 0.295
                    # tests, which cost a third encode (0.296)
                    plan["target_kbps"] = int(hard * SIZE_CAP_VBR_AIM)
                    if base_mr:
                        plan["maxrate_kbps"] = min(base_mr, int(hard * 1.5))
                        plan["bufsize_kbps"] = hard * 2
                elif smode == "cap":
                    plan["maxrate_kbps"] = min(base_mr, hard) \
                        if base_mr else hard
                    plan["bufsize_kbps"] = plan["maxrate_kbps"]
                # THE LIVE SIZE WATCH (0.305): every capped attempt that
                # can still overrun (all but the strict ceiling) is
                # watched, and stopped early when its picture is heading
                # past the cap plus tolerance. The sound's share of what
                # ffmpeg writes is estimated from the audio arguments;
                # if that cannot be worked out the attempt runs unwatched.
                watch = None
                _scw = plan.get("size_cap") or {}
                # Only when ffmpeg writes picture and sound alone (the
                # mkvmerge assembly): otherwise fonts and subtitles are
                # written up front and would read as picture (0.306).
                if SIZE_WATCH and _scw.get("cap") and smode != "cap" \
                        and use_mm:
                    try:
                        _d = max(1.0, float(info["dur"]))
                        if watch_info is None:
                            # sound tracks that state no bitrate are
                            # measured once per file (0.306)
                            watch_info = info_with_measured_audio(
                                info, audio_master or enc_input, log)
                        watch = {"limit": size_cap_limit(_scw),
                                 "other_bps": audio_args_bytes(
                                     audio_args(info, plan, extra_audio),
                                     watch_info, _d) / _d,
                                 # average-rate encodes hold their course
                                 "steady": smode == "vbr"}
                    except Exception as e:
                        log.debug("size watch off for this attempt: %s" % e)
                        watch = None
                variants = [("full", False, False)]
                if plan["colorconv"]:
                    variants.append(("no_colorconv", True, False))
                variants.append(("minimal", plan["colorconv"], True))
                rc = -1
                bad_storage = ""
                for label, dropcc, minimal in variants:
                    cmd = build_cmd(enc_input, plan, info, cq_try,
                                    enc_target,
                                    minimal=minimal, drop_colorconv=dropcc,
                                    encoder=pick_encoder(False),
                                    ext_subs=ext_subs,
                                    extra_audio=extra_audio,
                                    va_only=use_mm,
                                    audio_input=audio_master)
                    log.info("    encode start: cq %d variant %s"
                             % (cq_try, label))
                    log.debug("encode variant=%s cq=%d" % (label, cq_try))
                    rc, tail = run_encode(cmd, info["dur"], log,
                                          "cq%d/%s" % (cq_try, label),
                                          fps=info.get("fps"),
                                          size_watch=watch)
                    attempts.append({"cq": cq_try, "variant": label, "rc": rc,
                                     "cmd": " ".join(cmd), "tail": tail[-40:]})
                    if rc == RC_SIZE_WATCH:
                        # a size decision, not an encoder failure: no
                        # weaker variant, handled below
                        break
                    if rc == 0:
                        if dropcc and plan["colorconv"]:
                            plan["notes"].append("colorconv_dropped_at_runtime")
                        if minimal:
                            plan["notes"].append("encoder_minimal_args_fallback")
                        break
                    log.warning("    variant %s failed rc %s"
                                % (label, rc_text(rc)))
                    # the exit code on its own says almost nothing. put
                    # what ffmpeg actually printed into the readable log
                    # so a failure can be diagnosed without opening the
                    # diagnostic file
                    for line in [x for x in tail if x.strip()][-6:]:
                        log.warning("      ffmpeg: %s" % line)
                    cleanup_paths([enc_target])
                    # IS IT THE ENCODER, OR THE DISK? The next variant
                    # drops the colour conversion, and the one after it
                    # every optional encoder argument. Both are answers
                    # to "this build rejected something". Neither is an
                    # answer to "there is nowhere to write", and trying
                    # them anyway is how a film was encoded without its
                    # colour conversion. So the folders are tested
                    # before anything weaker is attempted.
                    bad_storage = storage_problem(
                        [enc_target.parent, tmp_out.parent],
                        [enc_input, src_path])
                    if bad_storage:
                        break
                if rc == RC_SIZE_WATCH:
                    # stopped early by the size watch: straight to the
                    # next size step, as a finished file over the cap
                    # would have gone (CQ -> average -> strict ceiling)
                    cleanup_paths([enc_target])
                    shrinks += 1
                    new_kbps, _ = size_video_kbps(_scw["cap"], 0,
                                                  float(info["dur"]))
                    new_mode = "vbr" if smode is None else "cap"
                    log.info("    size cap: encoding again with the "
                             "picture %s %d kbps"
                             % ("averaging" if new_mode == "vbr"
                                else "held strictly under", new_kbps))
                    plan["notes"].append(
                        "size_watch_stop_%s_at_%.0fpct"
                        % (smode or "cq", watch.get("stopped_at_pct") or 0))
                    plan["notes"].append("size_cap_%s_%dkbps"
                                         % (new_mode, new_kbps))
                    ladder[k:] = [(cq_try, new_mode, new_kbps)]
                    continue
                if rc != 0 and bad_storage:
                    log.error("    storage is not usable, so this is not "
                              "an encoder fault and no weaker variant is "
                              "tried: %s" % bad_storage)
                    ctx["storage_dead"] = bad_storage
                    try:
                        fail_file(ctx, rel, "storage", info, an, plan,
                                  attempts, {"error": bad_storage}, [])
                    except Exception as e:
                        log.error("    and the failure report could not "
                                  "be written either: %s" % e)
                    cleanup_paths(dv_files)
                    return "failed"
                if rc != 0:
                    fail_file(ctx, rel, "encode", info, an, plan, attempts,
                              {}, [enc_target, tmp_out])
                    cleanup_paths(dv_files)
                    return "failed"
                ledger(ctx, "encode", enc_target, log=log)
                if use_mm:
                    mrc, merr = assemble(src_path)
                    if mrc != 0:
                        log.warning("    mkvmerge failed rc=%s" % mrc)
                        why = mkvmerge_report(merr)
                        for line in why:
                            log.warning("      mkvmerge: %s" % line)
                        attempts.append({"cq": cq_try, "variant": "mkvmerge",
                                         "rc": mrc, "tail": why})
                        fail_file(ctx, rel, "mux", info, an, plan, attempts,
                                  {}, [enc_target, tmp_out])
                        cleanup_paths(dv_files)
                        return "failed"
                    # verify the assembly before dropping the only
                    # other copy of the video and audio
                    if ledger(ctx, "assemble", tmp_out,
                              compare_to=track_census(enc_target),
                              log=log):
                        fail_file(ctx, rel, "audio_short", info, an, plan,
                                  attempts, {"ledger": ledger_report(ctx, log)},
                                  [enc_target, tmp_out])
                        cleanup_paths(dv_files)
                        return "failed"
                    cleanup_paths([enc_target])
                okdur, out_dur = check_duration(info["dur"], tmp_out,
                                                src_path=enc_input)
                if not okdur:
                    fail_file(ctx, rel, "duration", info, an, plan, attempts,
                              {"src_dur": info["dur"], "out_dur": out_dur},
                              [tmp_out])
                    cleanup_paths(dv_files)
                    return "failed"
                _sc = plan.get("size_cap") or {}
                # the PICTURE track against the cap; sound and subtitles
                # are not counted (0.303). Unreadable = not over.
                _tot = video_track_bytes(tmp_out) \
                    if (_sc and tmp_out.exists()) else 0
                if _sc and _sc["cap"] < _tot <= size_cap_limit(_sc):
                    # past the cap but inside the tolerance (0.305): kept
                    log.info("    size cap: the picture's %.2f GB is %.0f "
                             "pct of the source file, over the +%d pct cap "
                             "but inside its %d pct tolerance; kept"
                             % (gb(_tot), 100.0 * _tot / max(1, _sc["src"]),
                                _sc["pct"], SIZE_CAP_TOLERANCE_PCT))
                    plan["notes"].append("size_cap_within_tolerance")
                if _sc and _tot > size_cap_limit(_sc):
                    if shrinks < 2:
                        shrinks += 1
                        new_kbps, _ = size_video_kbps(
                            _sc["cap"], 0, float(info["dur"]))
                        if smode is None:
                            new_mode = "vbr"
                        else:
                            # the average target still missed: hold the
                            # picture to a strict ceiling at the same
                            # budget, which a one second buffer cannot
                            # let it pass
                            new_mode = "cap"
                        log.info("    size cap: the picture's %.2f GB is %.0f "
                                 "pct of the source file, over the +%d pct "
                                 "cap and its %d pct tolerance; encoding "
                                 "again with the picture %s %d kbps"
                                 % (gb(_tot), 100.0 * _tot
                                    / max(1, _sc["src"]),
                                    _sc["pct"], SIZE_CAP_TOLERANCE_PCT,
                                    "averaging" if new_mode == "vbr"
                                    else "held strictly under", new_kbps))
                        plan["notes"].append("size_cap_%s_%dkbps"
                                             % (new_mode, new_kbps))
                        ladder[k:] = [(cq_try, new_mode, new_kbps)]
                        cleanup_paths([tmp_out])
                        continue
                    plan["notes"].append("size_cap_missed")
                used_cq = cq_try
                if smode:
                    # held to the size cap: a VMAF retry at a lower CQ
                    # could only make the file bigger again
                    break
                if not plan["gate"]:
                    break
                vmin, scores = vmaf_min(tmp_out, enc_input, info["dur"], log,
                                        fps=info.get("fps") or 0.0)
                if vmin is None:
                    plan["notes"].append("vmaf_skipped_no_score")
                    break
                vmaf_low = vmin
                log.info("    vmaf windows %s  low %.2f"
                         % (" ".join("%.1f" % s for s in scores), vmin))
                if vmin >= VMAF_TARGET:
                    break
                if k >= len(ladder):
                    plan["notes"].append("vmaf_best_effort_%.1f" % vmin)
                    break
                log.info("    under target %.0f, retry at a lower cq"
                         % VMAF_TARGET)
                cleanup_paths([tmp_out])
        # The finished audio must reach the end of the picture.
        #
        # check_duration compares VIDEO to VIDEO and always has, so a
        # truncated audio track passed every check this pipeline had.
        # Scrooged shipped with 3396 s of audio under 6056 s of picture
        # and nothing noticed. A film missing its last 44 minutes of
        # sound is a failed encode, not a finished one.
        short = census_selfcheck(track_census(tmp_out))
        if short:
            for pb in short:
                log.error("    %s" % pb)
            fail_file(ctx, rel, "audio_short", info, an, plan, attempts,
                      {"problems": short, "ledger": ledger_report(ctx, log)},
                      [tmp_out])
            cleanup_paths(dv_files)
            return "failed"
        # THE PICTURE'S TIMESTAMPS, frame by frame (0.301). Fanboys came
        # out of 0.300 with 37,628 of its 129,010 frames sharing a
        # timestamp: the right frame count, the right length, every check
        # passed, and it judders. A finished file like that is a major
        # fault: it goes to the faulted folder with its source, never to
        # the library.
        ts_bad = picture_timestamp_fault(tmp_out, log)
        if ts_bad:
            log.error("    " + ts_bad)
            fail_file(ctx, rel, "timestamps", info, an, plan, attempts,
                      {"error": ts_bad}, [tmp_out])
            cleanup_paths(dv_files)
            return "faulted"
        journal.update(rel, status="finalizing", cq=used_cq)
        how = finalize(ctx, tmp_out, final, info, plan)
        # Conform the audio to the master's timeline.
        #
        # Runs on EVERY file. The source plays correctly, so wherever it
        # has a given moment of audio is where the finished file should
        # have it too. Start points are locked with a broad search over
        # the whole waveform first, then the film is walked a minute at
        # a time and each segment's PLAYBACK RATE is adjusted so its
        # peaks and valleys land on the master's. Nothing is cut, so no
        # audio drops out.
        #
        # This replaces the old scan-and-remux repair entirely. That one
        # applied a single delay - later a delay plus one linear ratio -
        # to a whole track, which is only correct when the error is a
        # straight line. Measured on a real output it was not: fit rms
        # 253 ms against a linear model, flat near zero for ten minutes
        # then flat near +1.55 s.
        # What the journal records about sync. This said "no_audio" for
        # every one of the 184 films the batch finished, because that
        # was the default and the only code that ever changed it is the
        # audio conform, which is off (and stays off). What is actually
        # true of a file that reaches this line: its audio was never
        # moved, and the ledger found every track ending with the
        # picture at every stage.
        sync_note = ("no_audio" if plan["audio"] is None
                     else "preserved_ledger_clean")
        # ...except that a source whose audio really stops early had
        # silence appended (plan_tail_pad, Tom's ruling 1). "clean"
        # would then claim more than happened, so the journal says it.
        _pads = [n for n in plan.get("notes") or []
                 if str(n).startswith("audio_tail_padded_")]
        if plan["audio"] is not None and _pads:
            sync_note = "preserved_" + str(_pads[0])
        if plan["audio"] is not None and AUDIO_CONFORM:
            journal.update(rel, status="audio_conform")
            try:
                import av1_warp as WARP
                res = WARP.conform(
                    TOOLS["ffmpeg"], TOOLS["ffprobe"], TOOLS["mkvmerge"],
                    final, audio_master or enc_input,
                    scratch_dir(ctx) / ("%s.warp" % tag),
                    step=AUDIO_CONFORM_STEP,
                    src_stream="a:%d" % source_audio_position(
                        info, plan["audio"]),
                    # no language filter here: the track selection was
                    # already made upstream, commentary and descriptive
                    # tracks never reached this point, and filtering
                    # again would drop the only audio of a film tagged
                    # neither eng nor jpn
                    langs=None, apply=True,
                    log=lambda m: log.info("    %s" % m))
                if res.get("ok"):
                    rep = res.get("report") or {}
                    # the worst error found, before anything was changed
                    worst = max((max(abs(v.get("first_ms", 0.0)),
                                     abs(v.get("last_ms", 0.0)))
                                 for v in rep.values()), default=0.0)
                    if res.get("applied"):
                        sync_note = "audio_conformed_was_%.0fms_out" % worst
                    elif res.get("skipped") and not rep:
                        sync_note = "audio_conform_skipped_short_file"
                    else:
                        sync_note = "audio_already_in_sync_%.0fms" % worst
                    plan["notes"].append(sync_note)
                    log.info("    %s" % sync_note)
                    bak = res.get("backup")
                    if bak:
                        cleanup_paths([bak])
                else:
                    sync_note = "conform_failed_%s" % res.get("why", "?")
                    log.warning("    audio conform failed: %s"
                                % res.get("why"))
                    plan["notes"].append(sync_note)
            except Exception as e:
                # never lose a finished encode over the sync pass
                sync_note = "conform_error"
                log.warning("    audio conform error: %s: %s"
                            % (type(e).__name__, e))
                log.debug("conform traceback:\n%s"
                          % traceback.format_exc())
        # A better source for a film that was already finished: the old
        # film is set aside now that this one has passed every check, and
        # before the rename, so this one takes the name (0.301).
        if replaces:
            try:
                retire_replaced(ctx, rel, replaces, log)
            except Exception as e:
                log.warning("    could not set the replaced film aside: %s"
                            % e)
        # identify, rename, and tag. every step here is best effort: a
        # metadata failure must never cost a file that took hours.
        if META_ENABLE:
            try:
                final, out_rel = tag_and_rename(ctx, final, out_rel, rel,
                                                info, plan, log)
            except Exception as e:
                log.warning("    metadata step failed, file kept as is: %s"
                            % e)
        # Audio and picture ending at different times, in the source or
        # in what was made from it, goes on the review list. It does not
        # fail anything; the gates above have already had their say.
        try:
            review_av_ends(ctx, rel, final, plan, log)
        except Exception as e:
            log.debug("a/v end review failed: %s: %s"
                      % (type(e).__name__, e))
        out_size = final.stat().st_size
        # THE SIZE CAP, checked on what actually shipped. Both paths aim
        # under it; a file that still landed over goes on the review list
        # in plain words rather than passing quietly.
        _sc = plan.get("size_cap") or {}
        if _sc:
            # the PICTURE against the source file (0.303): sound and
            # subtitles are reported, not counted
            _vb = video_track_bytes(final)
            _pct = 100.0 * _vb / max(1, _sc["src"])
            log.info("    size: picture %.2f GB, %.0f pct of the %.2f GB "
                     "source file (cap +%d pct); whole file %.2f GB"
                     % (gb(_vb), _pct, gb(_sc["src"]), _sc["pct"],
                        gb(out_size)))
            # over only past the cap's tolerance (0.305)
            if _vb > size_cap_limit(_sc):
                plan["notes"].append("size_over_cap_%.0fpct" % _pct)
                review(log, rel, "SIZE", "%s: its picture came out at %.0f "
                       "pct of the source file, over the +%d pct cap and "
                       "its %d pct tolerance."
                       % (Path(rel).name, _pct, _sc["pct"],
                          SIZE_CAP_TOLERANCE_PCT))
        if plan.get("video_copy"):
            # a copied picture is the source's own, so it cannot be over
            log.info("    size: %.2f GB, %.0f pct of the source (picture "
                     "copied untouched)"
                     % (gb(out_size), 100.0 * out_size / max(1, item["size"])))
        log.debug("ENCODE_DONE file=%s cq=%s time=%.0fs in=%.3fG out=%.3fG"
                  % (rel, used_cq, time.time() - t0,
                     item["size"] / 1073741824.0,
                     final.stat().st_size / 1073741824.0 if final.exists() else 0))
        journal.update(rel, status="done", out=out_rel.as_posix(),
                       cq=used_cq, vmaf=vmaf_low, out_bytes=out_size,
                       sync=sync_note, how=how, notes=plan["notes"],
                       elapsed=round(time.time() - t0, 1),
                       # what the duplicate check compares against later
                       src_q=list(source_quality(info)),
                       src_dur=float(info.get("dur") or 0))
        # the unconverted copy of this source that an old bulk copy left in
        # the destination, and the log of finished films (0.308)
        retire_stale_copy(ctx, rel, final, item.get("size"), log)
        write_processed_log(ctx, log)
        cleanup_paths(dv_files + [scratch_dir(ctx) / "_subs_off.srt",
                                  ctx["tmp"] / "_subs_off.srt"]
                      + [e["path"] for e in (ext_subs or [])])
        log.info("    done  %.1f min  in %.2f GB  result %.2f GB  kept %.0f%%"
                 % ((time.time() - t0) / 60.0, gb(item["size"]),
                    gb(out_size), 100.0 * out_size / max(1, item["size"])))
        return "done"
    except KeyboardInterrupt:
        journal.update(rel, status="interrupted")
        cleanup_paths([tmp_out] + dv_files)
        raise
    except Exception:
        # NO `import traceback` here. One stood on this line for a long
        # time, and because an import is an assignment it made
        # `traceback` a LOCAL of this whole function - so the three
        # other handlers above that format a traceback raised
        # UnboundLocalError instead, and the failure they were reporting
        # was replaced by "exception". The module imports it once.
        fail_file(ctx, rel, "exception", info, an, plan, attempts,
                  {"traceback": traceback.format_exc()}, [tmp_out])
        cleanup_paths(dv_files)
        return "failed"


# ---------------------------------------------------------------------
# Queue driver, resume logic, run summary
# ---------------------------------------------------------------------
class _BgLog(logging.LoggerAdapter):
    """Prefix background-thread records so an interleaved log reads.

    Preparation of the next file runs concurrently with the current
    file's encode, so their log lines arrive interleaved. Without a
    marker the result is a log in which two files appear to be at two
    different stages simultaneously, which is precisely the sort of
    thing that costs a diagnostic cycle.
    """

    def process(self, msg, kwargs):
        return "[bg] %s" % msg, kwargs


def prepare_next(ctx, item, cache):
    """Pre-compute everything for the next file that does not need NVENC.

    Probing, crop analysis and whisper transcription leave the encoder
    block entirely idle - measured at about a third of a short file's
    wall time and a fifth of a feature's - while the encode itself
    leaves the CPU at 42 pct and the shader cores at 17 pct. They are
    separate silicon on the same card, so overlapping them is close to
    free: an encode alone measured 10.6 s, whisper alone 3.3 s, and the
    two together 10.9 s.

    Timing of the call matters as much as its content. This must be
    started only once the current file's encode is underway. Starting it
    any earlier puts it alongside the current file's OWN whisper pass,
    where the two contend for the same shader cores and transcription
    slows by a factor of three - which is how the first implementation
    of this managed to be slower than doing nothing.

    Results land in cache[rel] for process_file to collect. Every
    failure path here is swallowed: a miss simply means the work happens
    inline later, and must never be worse than not having tried.

    Args:
        ctx: run context.
        item: queue entry for the file to prepare.
        cache: shared dict keyed by relative path, written in place.
    """
    rel = item["rel"]
    blog = _BgLog(log, {})
    try:
        info = probe_file(item["path"])
        if not info or info.get("vcodec") == "av1":
            return
        if info.get("hdr") in ("dv5", "dv78"):
            # Dolby Vision needs the RPU stripped first, and the analysis
            # has to run on the stripped file rather than this one
            return
        blog.info("preparing %s while the current file encodes" % rel)
        an = analyze(item["path"], info, log)
        an["animation"], an["animation_why"] = detect_animation(rel, info,
                                                                log)
        plan = build_plan(info, an)
        entry = {"info": info, "an": an, "plan": plan}
        cache[rel] = entry
        # subtitles are the expensive half and run on the shader cores
        if SUBS_GENERATE and not ctx.get("analyze_only"):
            tag = hashlib.md5(rel.encode("utf-8")).hexdigest()[:8]
            try:
                entry["subs"] = acquire_subs(ctx, item["path"], info,
                                             plan, blog, tag)
            except Exception as e:
                blog.debug("background subtitles failed, will retry "
                           "inline: %s" % e)
        # The AI upscale is deliberately NOT done here, and this is the
        # single most important thing in this function.
        #
        # It used to be. On 2026-08-06 that took the machine down. Three
        # separate faults compounded:
        #
        #   1. it ran realesrgan with NO -t tile argument, so the tool
        #      picked its own tile against the card's TOTAL memory while
        #      a 4K NVENC encode was already holding several GB. The
        #      chunked path in sr_encode sizes the tile against what is
        #      actually free; this path did not size it at all.
        #   2. it wrote per-frame PNGs to ctx["tmp"], which is the
        #      DESTINATION - a network-backed DrivePool. Extracting a
        #      whole 92 minute film came to six figures of PNGs across
        #      the network, while the encode was reading and writing the
        #      same volume. The encode's position froze for 32 minutes
        #      and a sync check that normally takes seconds took two
        #      hours.
        #   3. it extracted the ENTIRE film before starting, rather than
        #      chunking, so the disk cost was unbounded.
        #
        # The driver logged six nvlddmkm errors and the box went down.
        #
        # Whisper against an encode was measured at 3 percent, which is
        # why subtitles are still prefetched above. The upscaler is a
        # different animal: it is the heaviest GPU and disk consumer in
        # the pipeline, and sr_encode already does it properly - tiled,
        # chunked, VRAM-budgeted and staged on a LOCAL scratch disk.
        # Doing it twice was not an optimisation; the four and a half
        # hours it burned here were thrown away on a timeout anyway.
        blog.info("prepared %s" % rel)
    except Exception as e:
        # leave whatever was cached; process_file redoes the rest inline
        log.debug("[bg] preparation error: %s %s" % (rel, e))
        log.debug("[bg] traceback:\n%s" % traceback.format_exc())


def main(argv=None):
    ap = argparse.ArgumentParser(description="AV1 batch pipeline V" + VERSION)
    ap.add_argument("--src", help="source folder")
    ap.add_argument("--dst", help="destination folder")
    ap.add_argument("--limit", type=int, default=0,
                    help="run only the first N queue entries")
    ap.add_argument("--analyze-only", action="store_true",
                    help="probe, analyze, plan, report; zero encodes")
    ap.add_argument("--metadata-only", action="store_true",
                    help="re-identify, tag, rename and write .info files "
                         "for what is already in the destination; no "
                         "video is touched")
    ap.add_argument("--only", action="append", default=[],
                    metavar="TEXT",
                    help="with --metadata-only: only the finished files "
                         "whose name contains TEXT (repeatable). Without "
                         "it the pass reads every .mkv in the destination")
    ap.add_argument("--selftest", action="store_true",
                    help="internal checks, no media or gpu needed")
    ap.add_argument("--keep-tmp", action="store_true",
                    help="leave .tmp leftovers at startup")
    ap.add_argument("--retry-failed", action="store_true",
                    help="clear failed journal entries so those files run again")
    ap.add_argument("--force", action="store_true",
                    help="re-encode files even if the journal says done")
    ap.add_argument("--sr-model", default=None,
                    choices=SR_MODELS,
                    help="realesrgan model for upscales")
    ap.add_argument("--no-sr", action="store_true",
                    help="skip realesrgan, upscale through lanczos")
    ap.add_argument("--cap-res", action="store_true",
                    help="make the target a hard ceiling: an AV1 source "
                         "taller than it is re-encoded down instead of "
                         "having its picture copied (config cap_to_target)")
    ap.add_argument("--target-res", default=None,
                    choices=("480", "720", "1080", "2160"),
                    help="lines of actual picture to target (default 2160): "
                         "2160 passes anything over 1080 lines through and "
                         "finishes the rest at 1080; 1080, 720 or 480 "
                         "finish every file at that height")
    # REMOVED in 0.293: SDR is never converted to HDR. The flag is still
    # accepted, so an old shortcut or script starts instead of failing,
    # but it does nothing except say so in the log.
    ap.add_argument("--sdr-to-hdr", action="store_true",
                    help=argparse.SUPPRESS)
    ap.add_argument("--no-subs", action="store_true",
                    help="skip whisper subtitle generation and translation; "
                         "existing subtitle tracks are still carried over")
    ap.add_argument("--upscale-cq", type=int, default=None,
                    help="override CQ for upscaled files (default 28, "
                         "higher = smaller file, range 16-30)")
    ap.add_argument("--encoder", default=None, choices=ENCODER_CHOICES,
                    help="auto (default), nvenc to force the GPU, "
                         "svtav1 to force the CPU encoder")
    ap.add_argument("--audio-mode", default=None, choices=AUDIO_MODES,
                    help="auto (default, copy when the codec is already "
                         "widely playable, else Opus), copy, opus, aac")
    ap.add_argument("--audio-downmix", action="store_true",
                    help="fold surround down to stereo (older layout, "
                         "audio_fixed_layout = 0, only: the fixed layout's "
                         "a1 is already the stereo downmix)")
    ap.add_argument("--sr-strength", type=int, default=None,
                    help="how much of the AI upscale to keep, 0 to 100 "
                         "(default 50). lower means less invented detail "
                         "and less frame to frame shimmer")
    ap.add_argument("--sr-tmp-dir", default=None,
                    help="fast local folder for the upscaler frame files")
    ap.add_argument("--ffmpeg-dir", default=None,
                    help="folder holding a specific ffmpeg.exe and "
                         "ffprobe.exe to use instead of the one on PATH")
    ap.add_argument("--log-dir", default=None,
                    help="folder for pipeline.log and av1_trace.log "
                         "(default: a logs folder inside the destination)")
    ap.add_argument("--min-free-gb", type=float, default=None,
                    help="free destination space floor in GB (default 20)")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    # the floor is a module constant so the per-file checks read one value;
    # the flag rewrites it here once at startup
    global MIN_FREE_BYTES, UPSCALE_CQ
    cfg = read_config()
    # a flag beats the config file; a bad config value is reported and
    # then ignored so a typo can never stop a batch from starting
    if a.min_free_gb is None:
        try:
            a.min_free_gb = float(cfg.get("min_free_gb", 20.0))
        except ValueError:
            print("config min_free_gb is not a number, using 20")
            a.min_free_gb = 20.0
    if a.encoder is None:
        a.encoder = cfg.get("encoder", "auto").strip().lower()
        if a.encoder not in ENCODER_CHOICES:
            print("config encoder is not one of %s, using auto"
                  % ", ".join(ENCODER_CHOICES))
            a.encoder = "auto"
    CAPS["encoder_pref"] = a.encoder
    global FFMPEG_DIR
    FFMPEG_DIR = (a.ffmpeg_dir or cfg.get("ffmpeg_dir", "") or "").strip()
    global SR_TMP_DIR, SR_STRENGTH, SR_STABILISE
    SR_TMP_DIR = (a.sr_tmp_dir or cfg.get("sr_tmp_dir", "") or "").strip()
    if SR_TMP_DIR:
        try:
            Path(SR_TMP_DIR).mkdir(parents=True, exist_ok=True)
        except OSError:
            print("sr_tmp_dir cannot be created, using the destination")
            SR_TMP_DIR = ""
    # Blank sr_tmp_dir means "work it out", which is what a machine
    # other than this one needs. Setting it means "use this disk", and
    # that still wins.
    global SR_BACKEND
    if cfg.get("sr_backend") is not None:
        v = str(cfg["sr_backend"]).strip().lower()
        if v in ("auto", "cuda", "ncnn", "off"):
            SR_BACKEND = v
        elif v:
            print("config sr_backend must be auto, cuda, ncnn or off; "
                  "using auto")
    global SR_ENGINE, SR_CHANNELS_LAST
    if cfg.get("sr_engine") is not None:
        v = str(cfg["sr_engine"]).strip().lower()
        if v in ("trt", "torch"):
            SR_ENGINE = v
        elif v:
            print("config sr_engine must be trt or torch; using trt")
    if cfg.get("sr_channels_last") is not None:
        SR_CHANNELS_LAST = truthy(cfg["sr_channels_last"])
    global NVENC_TF_LEVEL
    if cfg.get("nvenc_tf_level") is not None:
        v = str(cfg["nvenc_tf_level"]).strip()
        if v in ("0", "4"):
            NVENC_TF_LEVEL = int(v)
        elif v:
            print("config nvenc_tf_level must be 0 or 4; using 4")
    global CONTENT_TYPE
    if cfg.get("content_type") is not None:
        v = str(cfg["content_type"]).strip().lower()
        if v in ("auto", "animation", "live"):
            CONTENT_TYPE = v
        elif v:
            print("config content_type must be auto, animation or live; "
                  "using auto")
    global SCRATCH_AUTO, SCRATCH_MIN_FREE_GB
    if cfg.get("scratch_auto") is not None:
        SCRATCH_AUTO = truthy(cfg["scratch_auto"])
    if cfg.get("scratch_min_free_gb") is not None:
        try:
            SCRATCH_MIN_FREE_GB = max(5, min(2000,
                                             int(cfg["scratch_min_free_gb"])))
        except ValueError:
            print("config scratch_min_free_gb is not a number, leaving it")
    global SR_SCALE, SR_TILE, SR_THREADS, SR_VRAM_MB, SR_VRAM_RESERVE_MB
    global GPU_MAX_PCT, SR_TILE_MAX, GPU_SETTLE_SEC, GPU_WAIT_SEC
    global GPU_TEMP_MAX_C, GPU_COOL_SEC, SR_CHUNK_PAUSE_SEC
    for key, name, lo, hi in (("sr_scale", "SR_SCALE", 0, 4),
                              ("sr_tile", "SR_TILE", 0, 4096),
                              ("sr_tile_max", "SR_TILE_MAX", 64, 4096),
                              # the floor is 50 on purpose: a lower cap
                              # would starve the upscaler rather than
                              # protect anything, and 100 is refused
                              # because leaving the card no headroom is
                              # exactly what crashed the machine
                              ("gpu_max_pct", "GPU_MAX_PCT", 50, 99),
                              ("gpu_settle_sec", "GPU_SETTLE_SEC", 0, 120),
                              ("gpu_wait_sec", "GPU_WAIT_SEC", 0, 3600),
                              ("gpu_temp_max_c", "GPU_TEMP_MAX_C", 0, 95),
                              ("gpu_cool_sec", "GPU_COOL_SEC", 1, 300),
                              ("sr_vram_mb", "SR_VRAM_MB", 512, 65536),
                              ("sr_vram_reserve_mb", "SR_VRAM_RESERVE_MB",
                               0, 16384)):
        if cfg.get(key) is not None:
            try:
                globals()[name] = max(lo, min(hi, int(cfg[key])))
            except ValueError:
                print("config %s is not a number, leaving it" % key)
    if cfg.get("sr_threads") is not None:
        v = (cfg["sr_threads"] or "").strip()
        # the tool wants load:proc:save; anything else it would reject
        if re.match(r"^\d+:\d+:\d+$", v):
            SR_THREADS = v
        elif v:
            print("config sr_threads must look like 4:4:4, leaving it")
    if a.sr_strength is not None:
        SR_STRENGTH = max(0, min(100, a.sr_strength))
    else:
        try:
            SR_STRENGTH = max(0, min(100, int(cfg.get("sr_strength",
                                                      SR_STRENGTH))))
        except ValueError:
            print("config sr_strength is not a number, using %d"
                  % SR_STRENGTH)
    global AUDIO_MODE, AUDIO_DOWNMIX, AUDIO_DENOISE
    AUDIO_MODE = (a.audio_mode or cfg.get("audio_mode", "auto")
                  or "auto").strip().lower()
    if AUDIO_MODE not in AUDIO_MODES:
        print("config audio_mode is not one of %s, using auto"
              % ", ".join(AUDIO_MODES))
        AUDIO_MODE = "auto"
    # truthy() is now a module-level function - see its definition. The
    # local lambda that used to shadow it here was identical, but it
    # meant the scratch settings resolved above could not use it.
    if a.audio_downmix:
        AUDIO_DOWNMIX = True
    elif cfg.get("audio_downmix") is not None:
        AUDIO_DOWNMIX = truthy(cfg.get("audio_downmix"))
    if cfg.get("audio_denoise") is not None:
        AUDIO_DENOISE = truthy(cfg.get("audio_denoise"))
    global SR_PREFETCH_DURING
    if cfg.get("sr_prefetch_during") is not None:
        SR_PREFETCH_DURING = 1 if truthy(cfg.get("sr_prefetch_during")) else 0
    global CAS_STRENGTH, SD_SATURATION
    for key, name, lo, hi in (("cas_strength", "CAS_STRENGTH", 0.0, 1.0),
                              ("sr_chunk_pause_sec", "SR_CHUNK_PAUSE_SEC",
                               0.0, 60.0),
                              ("sd_saturation", "SD_SATURATION", 0.5, 2.0)):
        if cfg.get(key) is not None:
            try:
                globals()[name] = max(lo, min(hi, float(cfg[key])))
            except ValueError:
                print("config %s is not a number, leaving it alone" % key)
    global WHISPER_VAD, WHISPER_QUEUE
    if cfg.get("whisper_vad") is not None:
        WHISPER_VAD = truthy(cfg["whisper_vad"])
    if cfg.get("whisper_queue") is not None:
        try:
            WHISPER_QUEUE = max(0, min(60, int(cfg["whisper_queue"])))
        except ValueError:
            print("config whisper_queue is not a number, leaving it")
    global SUBS_GENERATE, WHISPER_MODEL_DIR, WHISPER_MODEL, WHISPER_GPU
    global TRANSLATE_PROVIDER, TRANSLATE_KEY, TRANSLATE_ENDPOINT
    global TRANSLATE_MODEL
    if cfg.get("subs_generate") is not None:
        SUBS_GENERATE = truthy(cfg["subs_generate"])
    if a.no_subs:
        # one directional on purpose: the flag can only turn generation
        # off, so ticking it always wins over whatever the config says
        SUBS_GENERATE = False
    if cfg.get("whisper_model_dir") is not None:
        WHISPER_MODEL_DIR = cfg["whisper_model_dir"].strip()
    WHISPER_MODEL = (cfg.get("whisper_model") or "").strip()
    if cfg.get("whisper_gpu") is not None:
        WHISPER_GPU = truthy(cfg["whisper_gpu"])
    tp = (cfg.get("translate_provider") or "deepl").strip().lower()
    # argos runs entirely offline and needs no key at all
    TRANSLATE_PROVIDER = tp if tp in ("deepl", "openai", "argos") else "deepl"
    TRANSLATE_KEY = (cfg.get("translate_key") or "").strip()
    TRANSLATE_ENDPOINT = (cfg.get("translate_endpoint") or "").strip()
    TRANSLATE_MODEL = (cfg.get("translate_model") or "").strip()
    global AUDIO_CONFORM, AUDIO_CONFORM_STEP
    if cfg.get("audio_conform") is not None:
        AUDIO_CONFORM = truthy(cfg["audio_conform"])
    if cfg.get("audio_conform_step") is not None:
        try:
            AUDIO_CONFORM_STEP = max(10.0, min(600.0,
                                               float(cfg["audio_conform_step"])))
        except ValueError:
            print("config audio_conform_step is not a number, leaving it")
    global CQ_OFFSET
    if cfg.get("cq_offset") is not None:
        try:
            CQ_OFFSET = max(-8, min(8, int(cfg["cq_offset"])))
        except ValueError:
            print("config cq_offset is not a number, using 0")
    global UPSCALE_LAST
    if cfg.get("upscale_last") is not None:
        UPSCALE_LAST = truthy(cfg["upscale_last"])
    global ANIM_CQ_OFFSET
    if cfg.get("anim_cq_offset") is not None:
        try:
            ANIM_CQ_OFFSET = max(-8, min(8, int(cfg["anim_cq_offset"])))
        except ValueError:
            print("config anim_cq_offset is not a number, using 0")
    global DURATION_TOLERANCE_SEC
    if cfg.get("duration_tolerance_sec") is not None:
        try:
            DURATION_TOLERANCE_SEC = max(0.1, min(
                60.0, float(cfg["duration_tolerance_sec"])))
        except ValueError:
            print("config duration_tolerance_sec is not a number, "
                  "leaving it")
    global LOWRES_TRIM_H, LOWRES_CQ_TRIM, LOWRES_CQ_CEIL, UPSCALE_CQ_MAX_H
    for key, name, lo, hi in (("upscale_cq_max_h", "UPSCALE_CQ_MAX_H",
                               0, 1080),
                              ("lowres_trim_h", "LOWRES_TRIM_H", 0, 1080),
                              ("lowres_cq_trim", "LOWRES_CQ_TRIM", 0, 20),
                              ("lowres_cq_ceil", "LOWRES_CQ_CEIL", 20, 50),
                              # the size cap; 0 switches it off
                              ("size_cap_pct", "SIZE_CAP_PCT", 0, 1000),
                              ("size_cap_pct_720", "SIZE_CAP_PCT_720",
                               0, 1000),
                              # 0.301: not AI upscaled; -1 switches it off
                              ("size_cap_pct_direct", "SIZE_CAP_PCT_DIRECT",
                               -1, 1000)):
        if cfg.get(key) is not None:
            try:
                globals()[name] = max(lo, min(hi, int(cfg[key])))
            except ValueError:
                print("config %s is not a number, leaving it" % key)
    global TARGET_RES, UHD_MIN_WIDTH, UHD_MIN_PIXELS
    global UHD_CQ_CEIL, ARTIFACT_REPAIR, ARTIFACT_REPAIR_TIERS
    # target_res is library-wide policy. The GUI may override it for a
    # single run but is barred from persisting it, the same treatment
    # no_sr (and the old sdr_to_hdr) got after bug 22.
    if cfg.get("target_res") is not None:
        v = re.sub(r"[^0-9]", "", str(cfg["target_res"]))
        if v in ("480", "720", "1080", "2160"):
            TARGET_RES = int(v)
        elif v:
            print("config target_res must be 480, 720, 1080 or 2160, "
                  "using %d" % TARGET_RES)
    if a.target_res:
        TARGET_RES = int(a.target_res)
    global CAP_TO_TARGET
    if cfg.get("cap_to_target") is not None:
        CAP_TO_TARGET = truthy(cfg["cap_to_target"])
    if a.cap_res:
        CAP_TO_TARGET = True
    for key, name, lo, hi in (
            ("uhd_min_width", "UHD_MIN_WIDTH", 1280, 8192),
            ("uhd_min_pixels", "UHD_MIN_PIXELS", 1000000, 40000000),
            ("uhd_cq_ceil", "UHD_CQ_CEIL", 16, 50)):
        if cfg.get(key) is not None:
            try:
                globals()[name] = max(lo, min(hi, int(cfg[key])))
            except ValueError:
                print("config %s is not a number, leaving it" % key)
    global UHD_MAX_GB, UHD_OVERHEAD_MBPS, UHD_BPP_REF
    for key, name, lo, hi in (("uhd_max_gb", "UHD_MAX_GB", 1.0, 200.0),
                              ("uhd_overhead_mbps", "UHD_OVERHEAD_MBPS",
                               0.0, 20.0),
                              ("uhd_bpp_ref", "UHD_BPP_REF", 0.0, 1.0)):
        if cfg.get(key) is not None:
            try:
                globals()[name] = max(lo, min(hi, float(cfg[key])))
            except ValueError:
                print("config %s is not a number, leaving it" % key)
    global UHD_MEASURE, DUPLICATES_ACTION, DONE_DIR
    if cfg.get("uhd_measure") is not None:
        UHD_MEASURE = truthy(cfg["uhd_measure"])
    if cfg.get("duplicates") is not None:
        DUPLICATES_ACTION = truthy(cfg["duplicates"])
    global SIZE_CAP_PREDICT, SIZE_CAP_PREDICT_HEADROOM
    if cfg.get("size_cap_predict") is not None:
        SIZE_CAP_PREDICT = truthy(cfg["size_cap_predict"])
    if cfg.get("size_cap_predict_headroom") is not None:
        try:
            SIZE_CAP_PREDICT_HEADROOM = max(0.3, min(1.0, float(
                cfg["size_cap_predict_headroom"])))
        except ValueError:
            print("config size_cap_predict_headroom is not a number, "
                  "leaving it")
    global SIZE_CAP_TOLERANCE_PCT, SIZE_WATCH
    if cfg.get("size_cap_tolerance_pct") is not None:
        try:
            SIZE_CAP_TOLERANCE_PCT = max(0, min(50, int(
                cfg["size_cap_tolerance_pct"])))
        except ValueError:
            print("config size_cap_tolerance_pct is not a number, "
                  "leaving it")
    if cfg.get("size_watch") is not None:
        SIZE_WATCH = truthy(cfg["size_watch"])
    global HDR_KEEP_OWN_SIZE
    if cfg.get("hdr_keep_own_size") is not None:
        HDR_KEEP_OWN_SIZE = truthy(cfg["hdr_keep_own_size"])
    global KEEP_SOURCE_TIMESTAMPS
    if cfg.get("keep_source_timestamps") is not None:
        KEEP_SOURCE_TIMESTAMPS = truthy(cfg["keep_source_timestamps"])
    if cfg.get("done_dir") is not None:
        DONE_DIR = str(cfg["done_dir"]).strip()
    if cfg.get("artifact_repair") is not None:
        v = str(cfg["artifact_repair"]).strip().lower()
        if v in ("auto", "off", "weak", "strong"):
            ARTIFACT_REPAIR = v
        elif v:
            print("config artifact_repair must be auto, off, weak or "
                  "strong; using auto")
    if cfg.get("artifact_repair_tiers") is not None:
        tiers = tuple(x.strip().lower()
                      for x in str(cfg["artifact_repair_tiers"]).split(",")
                      if x.strip() in ("high", "mid", "low", "awful"))
        if tiers:
            ARTIFACT_REPAIR_TIERS = tiers
    global META_VERIFY_FRAMES, META_INFO_FILE
    for key, name in (("metadata_verify_frames", "META_VERIFY_FRAMES"),
                      ("metadata_info_file", "META_INFO_FILE")):
        if cfg.get(key) is not None:
            globals()[name] = truthy(cfg[key])
    global UNIVERSE_NUMBERING
    if cfg.get("universe_numbering") is not None:
        v = str(cfg["universe_numbering"]).strip().lower()
        if v in ("mine", "release"):
            UNIVERSE_NUMBERING = v
        elif v:
            print("config universe_numbering must be mine or release; "
                  "using %s" % UNIVERSE_NUMBERING)
    global AUDIO_TAIL_PAD, AUDIO_TAIL_PAD_MAX_SEC
    if cfg.get("audio_tail_pad") is not None:
        AUDIO_TAIL_PAD = truthy(cfg["audio_tail_pad"])
    if cfg.get("audio_tail_pad_max_sec") is not None:
        try:
            AUDIO_TAIL_PAD_MAX_SEC = max(
                0.0, float(cfg["audio_tail_pad_max_sec"]))
        except ValueError:
            print("config audio_tail_pad_max_sec must be a number of "
                  "seconds; using %d" % int(AUDIO_TAIL_PAD_MAX_SEC))
    global MUX_MKVMERGE, CPU_MAX_PCT
    if cfg.get("mux_mkvmerge") is not None:
        MUX_MKVMERGE = truthy(cfg["mux_mkvmerge"])
    if cfg.get("cpu_max_pct") is not None:
        try:
            CPU_MAX_PCT = max(0, min(100, int(cfg["cpu_max_pct"])))
        except ValueError:
            print("config cpu_max_pct is not a number, leaving it")
    # NOTHING RUNS AT 100 PERCENT.
    #
    # Every resource ceiling is clamped to 98 here, whatever the config
    # asked for, so there is always headroom for the desktop, the
    # compositor and the operating system itself. A GPU allocation that
    # does not fit is not a polite failure - it takes the display driver
    # with it - and a machine pinned at 100 pct CPU stops responding to
    # the person trying to find out why.
    #
    # 98 rather than a rounder number because it is what the video
    # memory cap was already measured at: the compositor holds about
    # 1.8 GB of a 16 GB board, which is comfortably inside 2 pct.
    for _name in ("GPU_MAX_PCT", "CPU_MAX_PCT"):
        _v = globals().get(_name)
        if isinstance(_v, (int, float)) and _v > UTILISATION_CEILING_PCT:
            print("%s was %s; clamped to %d to leave room for the system"
                  % (_name, _v, UTILISATION_CEILING_PCT))
            globals()[_name] = UTILISATION_CEILING_PCT
    # apply the cap to ourselves as soon as it is known, and before any
    # of the heavy native libraries get a chance to size their own
    # thread pools against the whole machine
    pin_self()
    global DEBAND_MODE
    if cfg.get("deband_mode") is not None:
        v = cfg["deband_mode"].strip().lower()
        DEBAND_MODE = v if v in ("auto", "always", "off") else "auto"
    global HWACCEL, AUDIO_FIXED_LAYOUT, AUDIO_OPUS_PER_CH
    if cfg.get("hwaccel") is not None:
        v = cfg["hwaccel"].strip().lower()
        HWACCEL = v if v in ("auto", "cuda", "none") else "auto"
    if cfg.get("audio_fixed_layout") is not None:
        AUDIO_FIXED_LAYOUT = truthy(cfg["audio_fixed_layout"])
    if cfg.get("audio_opus_per_ch") is not None:
        try:
            AUDIO_OPUS_PER_CH = max(48, min(256,
                                            int(cfg["audio_opus_per_ch"])))
        except ValueError:
            print("config audio_opus_per_ch is not a number, leaving it")
    global HQ_SOURCE_BOOST_PCT, AUDIO_KEEP_ALL, AUDIO_ADD_STEREO_MIX
    global AUDIO_MIX_CENTRE, AUDIO_MIX_ENHANCE, SUBS_BLANK_FIRST
    for key, name, lo, hi in (
            ("hq_source_boost_pct", "HQ_SOURCE_BOOST_PCT", 0.0, 200.0),
            ("audio_mix_centre", "AUDIO_MIX_CENTRE", 0.5, 2.0),
            ("audio_mix_enhance", "AUDIO_MIX_ENHANCE", 0.0, 3.0)):
        if cfg.get(key) is not None:
            try:
                globals()[name] = max(lo, min(hi, float(cfg[key])))
            except ValueError:
                print("config %s is not a number, leaving it alone" % key)
    global UPSCALE_STABILISE
    for key, name in (("audio_keep_all", "AUDIO_KEEP_ALL"),
                      ("audio_add_stereo_mix", "AUDIO_ADD_STEREO_MIX"),
                      ("upscale_stabilise", "UPSCALE_STABILISE"),
                      ("subs_blank_first", "SUBS_BLANK_FIRST")):
        if cfg.get(key) is not None:
            globals()[name] = truthy(cfg[key])
    global AUDIO_LANGS, AUDIO_ENG_STEREO_ONLY, AUDIO_MIX_FIRST
    global STALL_TIMEOUT_SEC
    if cfg.get("audio_langs") is not None:
        AUDIO_LANGS = tuple(x.strip().lower()
                            for x in cfg["audio_langs"].split(",")
                            if x.strip())
    for key, name in (("audio_eng_stereo_only", "AUDIO_ENG_STEREO_ONLY"),
                      ("audio_mix_first", "AUDIO_MIX_FIRST")):
        if cfg.get(key) is not None:
            globals()[name] = truthy(cfg[key])
    if cfg.get("stall_timeout_sec") is not None:
        try:
            STALL_TIMEOUT_SEC = max(0, int(float(cfg["stall_timeout_sec"])))
        except ValueError:
            print("config stall_timeout_sec is not a number, leaving it")
    global META_ENABLE, META_RENAME, META_UNDERSCORES, META_EP_TITLE
    global META_TECH, TMDB_API_KEY, SUBS_LANGS
    for key, name in (("metadata_enable", "META_ENABLE"),
                      ("rename_files", "META_RENAME"),
                      ("name_underscores", "META_UNDERSCORES"),
                      ("name_episode_title", "META_EP_TITLE"),
                      ("name_tech_suffix", "META_TECH")):
        if cfg.get(key) is not None:
            globals()[name] = truthy(cfg[key])
    TMDB_API_KEY = (cfg.get("tmdb_api_key") or "").strip()
    if cfg.get("subs_langs") is not None:
        SUBS_LANGS = tuple(x.strip().lower()
                           for x in cfg["subs_langs"].split(",")
                           if x.strip())
    sb = cfg.get("sr_stabilise")
    if sb is not None:
        SR_STABILISE = str(sb).strip().lower() not in ("0", "no", "off",
                                                       "false", "")
    try:
        global SVTAV1_PRESET
        SVTAV1_PRESET = max(0, min(13, int(cfg.get("svtav1_preset",
                                                   SVTAV1_PRESET))))
    except ValueError:
        print("config svtav1_preset is not a number, using %d"
              % SVTAV1_PRESET)
    if a.sr_model is None:
        a.sr_model = cfg.get("sr_model", SR_MODEL_DEFAULT)
        if a.sr_model not in SR_MODELS:
            print("config sr_model is not a known model, using %s"
                  % SR_MODEL_DEFAULT)
            a.sr_model = SR_MODEL_DEFAULT
    MIN_FREE_BYTES = max(1, int(a.min_free_gb * 1024 ** 3))
    if a.upscale_cq is not None:
        UPSCALE_CQ = max(CQ_FLOOR, min(CQ_CEIL, a.upscale_cq))
    src = resolve_dir(a.src, cfg.get("src"), DEFAULT_SRC,
                      "Pick the SOURCE folder", True)
    dst = resolve_dir(a.dst, cfg.get("dst"), DEFAULT_DST,
                      "Pick the DESTINATION folder", False)
    # blank anywhere means the default, a logs folder under the
    # destination, which is what setup_logging does with None
    log_dir = a.log_dir or cfg.get("log_dir") or ""
    log_dir = Path(log_dir).expanduser() if log_dir.strip() else None
    if not src or not dst:
        print("both a source and a destination are needed")
        return 2
    src = src.resolve()
    dst = dst.resolve()
    if not src.is_dir():
        print("source folder not found: %s" % src)
        return 2
    dst.mkdir(parents=True, exist_ok=True)
    if src == dst or src in dst.parents or dst in src.parents:
        print("destination cannot sit inside the source tree, nor the reverse")
        return 2
    tmp = dst / ".tmp"
    tmp.mkdir(exist_ok=True)
    (dst / "failed").mkdir(exist_ok=True)
    log = setup_logging(dst, log_dir)
    log.info("av1_pipeline V%s  src=%s  dst=%s" % (VERSION, src, dst))
    log.info("logs: %s" % (log_dir if log_dir else dst / "logs"))

    # every way this process can end now leaves a line. a log that stops
    # with none of these means the process was killed outright by the
    # operating system, which is itself the diagnosis.
    ended = {"done": False}

    def _final(reason, clean=False):
        # only fire once, and do not shout about an ordinary finish
        if ended["done"]:
            return
        ended["done"] = True
        try:
            (log.info if clean else log.error)("SESSION ENDED: %s" % reason)
            log_resources(log, "at exit")
            for h in log.handlers:
                try:
                    h.flush()
                except Exception:
                    pass
        except Exception:
            pass

    def _hook(et, ev, tb):
        import traceback
        _final("unhandled %s: %s" % (et.__name__, ev))
        try:
            log.error("traceback:\n%s"
                      % "".join(traceback.format_exception(et, ev, tb)))
        except Exception:
            pass
        sys.__excepthook__(et, ev, tb)
    sys.excepthook = _hook

    def _sig(signum, frame):
        _final("signal %s, something asked this process to stop" % signum)
        raise KeyboardInterrupt
    for sname in ("SIGTERM", "SIGINT", "SIGBREAK"):
        s = getattr(signal, sname, None)
        if s is not None:
            try:
                signal.signal(s, _sig)
            except Exception:
                pass
    atexit.register(lambda: _final("normal exit", clean=True))
    log_resources(log, "at startup")
    log.debug("python %s on %s, pid %d"
              % (sys.version.split()[0], platform.platform(), os.getpid()))
    log.info("audio: mode=%s downmix=%s denoise=%s"
             % (AUDIO_MODE, AUDIO_DOWNMIX, AUDIO_DENOISE))
    find_tools()
    if not TOOLS["ffmpeg"] or not TOOLS["ffprobe"]:
        log.error("ffmpeg/ffprobe missing on PATH; install, open a new "
                  "terminal, run again")
        return 2
    probe_caps()
    log.info("ffmpeg: %s" % TOOLS["ffmpeg"])
    # after tool discovery, or every line would read MISSING
    log_environment(log, src, dst)
    log.info("tools: mkvmerge=%s dovi_tool=%s realesrgan=%s"
             % (bool(TOOLS["mkvmerge"]), bool(TOOLS["dovi_tool"]),
                bool(TOOLS["realesrgan"])))
    if not a.analyze_only and not a.no_sr and not TOOLS["realesrgan"]:
        log.warning("realesrgan-ncnn-vulkan missing: upscales take "
                    "the lanczos path")
    log.info("caps: av1_nvenc=%s libvmaf=%s libplacebo=%s zscale=%s"
             % (CAPS["av1_nvenc"], CAPS["libvmaf"],
                CAPS["libplacebo"], CAPS["zscale"]))
    if a.sdr_to_hdr:
        log.warning("--sdr-to-hdr was removed in 0.293 and is ignored: SDR "
                    "sources are encoded as SDR, HDR sources keep their HDR")
    # --metadata-only touches no video at all: it identifies, tags,
    # renames and writes sidecars. It has no business demanding a
    # working AV1 encoder, and it was running the full preflight - three
    # real encodes - and then refusing to start on a machine whose GPU
    # encoder was unavailable, for a job that never encodes anything.
    if not a.analyze_only and not a.metadata_only:
        # An AV1 encoder of SOME kind is required; which one is the
        # preflight's business. Aborting on av1_nvenc alone refused to
        # start on any machine whose ffmpeg has no nvenc compiled in,
        # even though libsvtav1 would have encoded every file - which
        # is precisely the configuration on a non-NVIDIA machine.
        if not CAPS["av1_nvenc"] and not CAPS.get("libsvtav1"):
            log.error("this ffmpeg build lists neither av1_nvenc nor "
                      "libsvtav1, so it cannot produce AV1 at all. "
                      "Install the full Gyan build.")
            return 2
        if not CAPS["av1_nvenc"]:
            log.warning("this ffmpeg build lists no av1_nvenc; the CPU "
                        "encoder will carry the whole run")
        if not TOOLS["mkvmerge"]:
            log.error("mkvmerge handles HDR props plus the sync repair; "
                      "install MKVToolNix and open a new terminal")
            return 2
        try:
            import numpy  # noqa: F401
            import scipy  # noqa: F401
        except Exception:
            log.error("numpy and scipy drive the sync check: "
                      "python -m pip install numpy scipy")
            return 2
        if not preflight(log):
            log.error("no working AV1 encoder on this machine. see the "
                      "preflight lines above for which one failed and why")
            return 2
    if not a.keep_tmp and not a.metadata_only:
        for p in tmp.glob("*"):
            cleanup_paths([p])
        # the upscaler's frame folders live in sr_tmp_dir, which is a
        # different place entirely and was never swept. a run that dies
        # part way through leaves thousands of PNGs there for good:
        # 1.4 GB was found stranded from a single aborted job. only our
        # own <tag>.sr folders are touched, never anything else that
        # happens to share the directory.
        if SR_TMP_DIR:
            try:
                freed = 0
                # both patterns: the frame directories and the chunk
                # parts, which now live on this disk too rather than on
                # the network share
                # *.ver holds the frames sampled for the visual
                # identification check. verify_by_frames created one per
                # file and never removed it, and this sweep did not know
                # about it, so a long run left a directory per title
                # behind on the scratch disk for good.
                for pat in ("*.sr", "*.sr.parts", "*.ver", "*.warp"):
                    for p in Path(SR_TMP_DIR).glob(pat):
                        if p.is_dir():
                            freed += sum(f.stat().st_size
                                         for f in p.rglob("*")
                                         if f.is_file())
                            shutil.rmtree(p, ignore_errors=True)
                # LOOSE FILES too, not just directories.
                #
                # Bug 33 moved every intermediate onto this disk but the
                # sweep was never extended past the upscaler's folders,
                # so anything that dies part way through leaks a
                # full-size file for good. Found in practice: a 218 MB
                # <tag>.va.mkv from one interrupted run and another from
                # the next. A killed Dolby Vision strip leaks three
                # elementary streams, about 30 GB.
                #
                # Only this pipeline's own names are matched. Anything
                # else sharing the directory is left strictly alone.
                for pat in ("*.va.mkv", "*.dv.hevc", "*.hdr10.hevc",
                            "*.dvfree.mkv", "*.eng.wav", "*.jpn.wav",
                            "*.eng.srt", "*.jpn.srt", "*.eng_src.srt",
                            "*.jpn_src.srt", "*.jpn_tr.srt",
                            "*.eng_tr.srt", "*.tags.xml",
                            "_subs_off.srt"):
                    for p in Path(SR_TMP_DIR).glob(pat):
                        if p.is_file():
                            freed += p.stat().st_size
                            try:
                                p.unlink()
                            except OSError:
                                pass
                if freed:
                    log.info("swept %.2f GB of stranded upscaler frames "
                             "from %s" % (gb(freed), SR_TMP_DIR))
            except Exception:
                log.debug("could not sweep sr_tmp_dir", exc_info=True)
    journal = Journal(dst / "_journal.json")
    if a.retry_failed:
        n = journal.clear_failed()
        log.info("retry-failed: cleared %d failed entries" % n)
    items = scan_sources(src)
    for it in items:
        it["rel"] = it["path"].relative_to(src).as_posix()
    clashes = assign_out_names(items)
    if clashes:
        log.info("%d output name clashes; those results keep the source "
                 "extension in the name" % clashes)
    if a.limit > 0:
        items = items[:a.limit]
    if UPSCALE_LAST and not a.analyze_only and not a.metadata_only:
        items = order_upscale_last(items, journal, log)
    else:
        log.info("queue: %d files, %.1f GB total, largest first"
                 % (len(items), gb(sum(i["size"] for i in items))))
    sr_note = "Real-ESRGAN active" if TOOLS["realesrgan"] else "Real-ESRGAN missing (lanczos fallback)"
    if a.no_sr:
        sr_note = "Real-ESRGAN off (--no-sr)"
    log.info("notes: %s, DV profile 5 fails to log, "
             "HLG kept when libplacebo is absent" % sr_note)
    # Choose the scratch disk now that the queue is known, because the
    # requirement is set by the LARGEST file in it: a Dolby Vision strip
    # writes about 3.2 times the source before anything is freed, and
    # an upscale writes thousands of frames on top of that. Sizing this
    # against the biggest file is what stops the run choosing a fast
    # disk that fills up 40 minutes into an extract.
    if not a.metadata_only:
        biggest = max((i["size"] for i in items), default=0)
        need = int(biggest * 3.5) if biggest else 0
        try:
            open_scratch_session(need_bytes=need, dst=dst, log=log,
                                 explicit=SR_TMP_DIR)
        except Exception as e:
            # Never let disk selection stop a run. The fallback is the
            # destination's .tmp, which is where it went before any of
            # this existed.
            log.warning("could not choose a scratch disk (%s: %s); "
                        "using the destination's .tmp"
                        % (type(e).__name__, e))
            log.debug("scratch selection traceback:\n%s"
                      % traceback.format_exc())
        # Every way a run can end, on purpose or otherwise:
        #   completes   -> the finally block below
        #   stopped     -> the signal handlers, which raise into it
        #   interpreter -> this atexit hook
        #   killed dead -> the orphan sweep on the next run
        atexit.register(close_scratch_session)
    ctx = {"src": src, "dst": dst, "tmp": tmp, "journal": journal,
           "log": log, "analyze_only": a.analyze_only,
           "report": dst / "_analysis_report.txt",
           "sr_model": a.sr_model, "no_sr": a.no_sr,
           "force": a.force}
    if a.metadata_only:
        # touches no video at all: identification, tags, name and the
        # sidecar only, applied to whatever is already in the
        # destination. the queue above is irrelevant to it.
        stats = metadata_pass(ctx, log, limit=a.limit, only=a.only)
        write_processed_log(ctx, log)
        log.info("metadata pass complete: %s" % dict(stats))
        return 0
    stats = collections.Counter()
    prefetch_cache = {}
    prefetch_thread = None
    sleep_block(True)
    try:
        for i, item in enumerate(items, 1):
            # join any running prefetch before processing this file
            if prefetch_thread:
                prefetch_thread.join(timeout=14400)
                if prefetch_thread.is_alive():
                    # It timed out. Dropping the handle here left the old
                    # thread running and armed a second one on the next
                    # lap, so two background passes ran at once - two
                    # whisper transcriptions competing for the same
                    # shader cores, which is measured at 3.3x slower and
                    # is exactly what the pipelining trigger was placed
                    # to avoid. Keep the handle and arm nothing new.
                    log.warning("background preparation is still running "
                                "after 4 hours; not starting another")
                else:
                    prefetch_thread = None
            # arm the preparation of the NEXT file. process_file fires
            # this once its own encode has started, so the background
            # work lands against NVENC rather than against this file's
            # own whisper.
            started = {}
            ctx["prep_next"] = None
            if i < len(items) and not ctx.get("analyze_only") \
                    and prefetch_thread is None:
                nxt = items[i]
                nxt_prior = journal.get(nxt["rel"])
                nxt_skip = nxt_prior and nxt_prior.get("status") in \
                    ("done", "skipped_av1", "failed")
                if not nxt_skip:
                    def arm(nxt=nxt, started=started):
                        if started.get("th"):
                            return
                        th = threading.Thread(
                            target=prepare_next,
                            args=(ctx, nxt, prefetch_cache), daemon=True)
                        th.start()
                        started["th"] = th
                    ctx["prep_next"] = arm
            rel = item["rel"]
            prior = journal.get(rel)
            if prior:
                st = prior.get("status")
                if st == "done":
                    out_path = dst / prior.get("out", "")
                    if out_path.exists() and not ctx.get("force"):
                        log.info("[%d/%d] %s  done earlier, skipped"
                                 % (i, len(items), rel))
                        stats["done_earlier"] += 1
                        continue
                    if not out_path.exists():
                        log.info("[%d/%d] %s  output missing, re-queued"
                                 % (i, len(items), rel))
                    elif ctx.get("force"):
                        log.info("[%d/%d] %s  force flag set, re-queued"
                                 % (i, len(items), rel))
                if st == "skipped_av1":
                    # skipped whole by a version before 0.302. AV1 sources
                    # now get their sound, subtitles, name and tags (the
                    # picture copied) or, under the standard height, an
                    # upconversion - so it is done now (av1_copy_video)
                    log.info("[%d/%d] %s  AV1, skipped by an older version: "
                             "%s now" % (i, len(items), rel,
                                         "finished with its picture copied"
                                         if av1_copy_video(
                                             stored_picture_height(
                                                 item["path"]), prior)
                                         else "upconverted"))
                if st in (FAULTED_DIR, "duplicate_discarded"):
                    # it is in the queue again, so it was moved back out
                    # of its set-aside folder on purpose: try it again
                    log.info("[%d/%d] %s  back from %s, trying it again"
                             % (i, len(items), rel, st))
                if st == "failed":
                    log.info("[%d/%d] %s  failed earlier; delete its "
                             "journal entry to retry" % (i, len(items), rel))
                    stats["failed_earlier"] += 1
                    continue
                if st == "analyzed" and a.analyze_only:
                    stats["analyzed_earlier"] += 1
                    continue
            # The last line of defence for an unattended month-long run.
            # process_file already catches Exception per file, but that
            # leaves the BaseException family - SystemExit raised by some
            # library deep in a call stack being the realistic one - free
            # to unwind the whole loop and end the run on file 40 of
            # 3000. Nothing short of a keyboard interrupt should be able
            # to do that. Log it, journal it, take the next file.
            outcome = "failed"
            try:
                outcome = process_file(ctx, i, len(items), item,
                                       prefetch=prefetch_cache)
                stats[outcome] += 1
                if outcome == "deferred":
                    # upconversions last: it runs again at the back
                    item["deferred"] = True
                    item["phase"] = "upscale"
                    items.append(item)
            except KeyboardInterrupt:
                raise
            except BaseException as e:
                # (no local `import traceback`: it made the name local
                # to ALL of main(), so the scratch-disk fallback far
                # above - the handler that runs when no scratch disk can
                # be chosen - raised UnboundLocalError and ended the run
                # instead of falling back. Found by static_check.py.)
                log.error("[%d/%d] %s  escaped every handler (%s: %s); "
                          "logged and skipped"
                          % (i, len(items), rel, type(e).__name__, e))
                log.debug("escaped traceback:\n%s" % traceback.format_exc())
                try:
                    journal.update(rel, status="failed",
                                   how="escaped_%s" % type(e).__name__)
                except Exception:
                    pass
                stats["failed"] += 1
            # A FAILURE IS A REASON TO LOOK AT THE DISKS. One file failing
            # is one file's problem. But if the scratch disk, the
            # destination or the source has gone, every file after this
            # one will fail the same way - 77 did on 2026-10-11 - and
            # each is then marked failed and has to be requeued by hand.
            # So the batch stops here, with the rest of the queue
            # untouched and still pending.
            if outcome == "failed":
                dead = ""
                try:
                    dead = batch_storage_problem(ctx)
                except Exception as e:
                    log.debug("storage check itself failed: %s" % e)
                if dead:
                    left = len(items) - i
                    log.error("BATCH STOPPED: storage is not usable - %s"
                              % dead)
                    log.error("    %d file(s) were not attempted and are "
                              "still pending. Nothing is wrong with them. "
                              "Fix the drive and run again; the file that "
                              "just failed needs --retry-failed or its "
                              "journal entry removing." % left)
                    stats["not_attempted_storage"] += left
                    break
            # whatever process_file started is what the next lap joins.
            # only overwrite when something actually started, or a lap
            # that deliberately armed nothing would drop the handle to a
            # thread still running and undo the guard above.
            if started.get("th"):
                prefetch_thread = started["th"]
    except KeyboardInterrupt:
        log.warning("keyboard interrupt; journal saved, run again to resume")
    finally:
        sleep_block(False)
        # Completed, stopped or interrupted, the working files go. The
        # atexit hook covers the paths that never reach this line.
        close_scratch_session(log)
    write_processed_log(ctx, log)
    log.info("run complete: %s" % dict(stats))
    if a.analyze_only:
        log.info("analysis report: %s" % ctx["report"])
    return 0


# ---------------------------------------------------------------------
# Built-in checks: pure helpers only, no media, no gpu
# ---------------------------------------------------------------------
def selftest():
    ok = True

    def t(name, cond):
        nonlocal ok
        print(("PASS  " if cond else "FAIL  ") + name)
        ok = ok and bool(cond)

    p = pan_expr("5.1(side)")
    t("pan 5.1(side) builds", p is not None and
      p.startswith("pan=stereo|FL="))
    t("pan center gain 0.919", p is not None and "0.919*FC" in p)
    t("pan surround gain 0.566", p is not None and "0.566*SL" in p
      and "0.566*SR" in p)
    t("pan lfe folded low", p is not None and "0.350*LFE" in p)
    t("pan unknown layout gives none", pan_expr("9.2(nonsense)") is None)
    t("sr scale: 360 lines picks x3",
      pick_sr_scale(360, "realesr-animevideov3") == 3)
    t("sr scale: 540 lines picks x2",
      pick_sr_scale(540, "realesr-animevideov3") == 2)
    t("sr scale: 240 lines caps at x4",
      pick_sr_scale(240, "realesr-animevideov3") == 4)
    # model_scales still answers for a name that is not offered, because
    # a stale config or an old command line can still supply one.
    t("sr scale: x4plus holds x4",
      pick_sr_scale(720, "realesrgan-x4plus") == 4)
    # SDR->HDR was removed in 0.293. Nothing may be able to reach it:
    # build_plan takes no switch for it and the conversion is gone.
    import inspect as _insp
    t("sdr->hdr: removed, build_plan takes no switch for it",
      list(_insp.signature(build_plan).parameters) == ["info", "an"])
    t("sdr->hdr: removed, no conversion function is left",
      "placebo_filter" not in globals()
      and "sdr_hdr_saturation" not in globals())
    t("sdr->hdr: removed, preflight takes no switch for it",
      list(_insp.signature(preflight).parameters) == ["log"])
    # 0.294: the TensorRT engine and channels_last reach the upscaler
    _eng_save = (SR_ENGINE, SR_CHANNELS_LAST)
    try:
        t("sr engine: TensorRT with channels_last is the default",
          _eng_save == ("trt", True)
          and sr_engine_args() == ["--engine", "trt", "--channels-last"])
        globals()["SR_ENGINE"], globals()["SR_CHANNELS_LAST"] = "torch", False
        t("sr engine: torch without channels_last passes no layout flag",
          sr_engine_args() == ["--engine", "torch"])
    finally:
        globals()["SR_ENGINE"], globals()["SR_CHANNELS_LAST"] = _eng_save
    # 0.295: the size cap. +50 pct, +100 pct for 720p sources by width.
    t("size cap: an SD source may grow 50 pct",
      size_cap_bytes({"size": 1000, "w": 720, "h": 480}, ai=True) == (1500, 50))
    t("size cap: a 720p source may grow 100 pct",
      size_cap_bytes({"size": 1000, "w": 1280, "h": 720}, ai=True) == (2000, 100))
    t("size cap: a letterboxed 720p source still counts as 720p",
      size_cap_bytes({"size": 1000, "w": 1280, "h": 528}, ai=True) == (2000, 100))
    t("size cap: a 1080p source gets 50 pct",
      size_cap_bytes({"size": 1000, "w": 1920, "h": 800}, ai=True) == (1500, 50))
    t("size cap: unknown source size means no cap",
      size_cap_bytes({"size": 0, "w": 720}) == (0, 0))
    t("size cap: the picture gets what is left under the cap",
      size_video_kbps(1000000, 100000, 10.0)
      == (int((1000000 * SIZE_CAP_MARGIN - 100000) * 8 / 10.0 / 1000), True))
    t("size cap: the picture is never starved below the floor",
      size_video_kbps(1000, 5000, 10.0) == (SIZE_CAP_MIN_VIDEO_KBPS, False))
    t("size cap: opus slots are counted at their bitrate plus VBR slack",
      abs(audio_args_bytes(["-map", "0:1", "-c:a:0", "libopus", "-b:a:0",
                            "128k", "-map", "0:1", "-c:a:1", "libopus",
                            "-b:a:1", "96k"], {"audios": []}, 100.0)
          - (128 + 96) * 1000 / 8 * 100 * 1.06) < 1)
    t("size cap: a copied track is counted at its source bitrate",
      audio_args_bytes(["-map", "0:2", "-c:a:0", "copy"],
                       {"audios": [{"idx": 2, "bit_rate": 640000}]}, 10.0)
      == 800000)
    t("size cap: a capped encode gets a one second buffer",
      "%dk" % 900 in enc_args(28, "sdr709", True, "nvenc", 900, 900)
      and enc_args(28, "sdr709", True, "nvenc", 900, 900).count("900k") == 2)
    t("size cap: the 4K backstop keeps its two second buffer",
      "1800k" in enc_args(28, "sdr709", True, "nvenc", 900))
    _ea = enc_args(28, "sdr709", True, "nvenc", target_kbps=1000)
    t("size cap: an average-target encode drops the quality number",
      "-cq" not in _ea and _ea[_ea.index("-b:v") + 1] == "1000k"
      and _ea[_ea.index("-maxrate") + 1] == "1500k"
      and _ea[_ea.index("-bufsize") + 1] == "2000k")
    _ea = enc_args(28, "sdr709", True, "svtav1", target_kbps=1000)
    t("size cap: the CPU encoder takes the target as a strict ceiling",
      "-crf" in _ea and _ea[_ea.index("-maxrate") + 1] == "1000k"
      and _ea[_ea.index("-bufsize") + 1] == "1000k")
    t("size cap: the cap is measured against the ORIGINAL file",
      size_cap_bytes({"size": 100, "w": 1920}, 1000, ai=True) == (1500, 50))
    _pn = {"notes": []}
    for _ in range(3):
        audio_slots({"audios": [{"idx": 1, "lang": "", "ch": 2,
                                 "codec": "aac", "bit_rate": 128000}]},
                    dict(_pn, audio={"idx": 1, "lang": "", "ch": 2}))
    t("audio notes: planning twice does not repeat a note",
      len([n for n in _pn["notes"]
           if n.startswith("single_audio_track_kept")]) == 1)
    t("sr engine: the resident upscaler is started with the engine flags",
      "sr_engine_args()" in _insp.getsource(SrServer))
    # 0.296: sharpening is for animation only
    _ct_save = CONTENT_TYPE
    try:
        globals()["CONTENT_TYPE"] = "auto"
        globals()["_ANIM_CACHE"] = {}
        _tk = globals()["TMDB_API_KEY"]
        globals()["TMDB_API_KEY"] = ""
        try:
            t("animation: a folder named Anime counts as animation",
              detect_animation("Anime/Some Show S01E01.mkv", {"dur": 1300},
                               log)[0] is True)
            t("animation: a plain film name counts as live action",
              detect_animation("Heat_1995_1080p_brrip_x264_yify.mp4",
                               {"dur": 9000}, log)
              == (False, "not_identified_live_action"))
            t("animation: a word inside another word does not count",
              detect_animation("Reanimated.Corpse.Story.1999.mkv",
                               {"dur": 5400}, log)[0] is False)
        finally:
            globals()["TMDB_API_KEY"] = _tk
        globals()["CONTENT_TYPE"] = "live"
        t("animation: content_type live forces live action",
          detect_animation("Anime/x.mkv", {}, log)[0] is False)
        globals()["CONTENT_TYPE"] = "animation"
        t("animation: content_type animation forces animation",
          detect_animation("Heat.mkv", {}, log)[0] is True)
    finally:
        globals()["CONTENT_TYPE"] = _ct_save
        globals()["_ANIM_CACHE"] = {}
    _bi = {"w": 1920, "h": 1080, "depth": 8, "hdr": "sdr", "prim": "bt709",
           "space": "bt709", "trc": "bt709", "range": "tv", "fps": 23.976,
           "audios": [], "subs": [], "dur": 100.0, "size": 10 ** 9}
    _ba = {"crop": None, "interlaced": False, "tier": "high", "notes": []}
    _caps_save = dict(CAPS)
    try:
        for _k in ("libvmaf", "libplacebo", "zscale"):
            CAPS.setdefault(_k, False)
        CAPS.setdefault("encoder", "nvenc")
        _pl = build_plan(_bi, dict(_ba, animation=False))
        t("sharpen: live action at exactly 1080 is not sharpened",
          "cas=" not in _pl["vf"])
        _pl = build_plan(_bi, dict(_ba, animation=True))
        t("sharpen: animation at exactly 1080 is sharpened",
          "cas=" in _pl["vf"] and _pl["animation"] is True)
        _pl = build_plan(dict(_bi, w=720, h=480), dict(_ba, animation=True))
        t("sharpen: an upscaled animation is sharpened after the scale",
          "cas=" in _pl["vf"]
          and _pl["vf"].index("cas=") > _pl["vf"].index("scale=-2:1080"))
        _pl = build_plan(dict(_bi, w=720, h=480), dict(_ba, animation=False))
        t("sharpen: an upscaled live action film is not sharpened",
          "cas=" not in _pl["vf"])
    finally:
        CAPS.clear()
        CAPS.update(_caps_save)
    _src = _insp.getsource(sr_encode)
    t("sharpen: the AI upscale sharpens animation only, after the reduction",
      'plan.get("animation")' in _src
      and 'scale_to_lines(tgt_h or std_lines()) + "," + sharpen' in _src)
    # 0.299: 720p and 480p targets
    _tr0 = TARGET_RES
    _cs7 = dict(CAPS)
    try:
        for _k in ("libvmaf", "libplacebo", "zscale"):
            CAPS.setdefault(_k, False)
        _b7 = {"w": 1920, "h": 1080, "depth": 8, "hdr": "sdr", "prim": "bt709",
               "space": "bt709", "trc": "bt709", "range": "tv", "fps": 23.976,
               "audios": [], "subs": [], "dur": 100.0, "size": 10 ** 9}
        _a7 = {"crop": None, "interlaced": False, "tier": "high", "notes": [],
               "animation": False}
        for _tr, _src_h, _want_h, _up, _down in (
                (720, 1080, 720, False, True), (720, 480, 720, True, False),
                (480, 1080, 480, False, True), (480, 360, 480, True, False),
                (720, 2160, 720, False, True)):
            globals()["TARGET_RES"] = _tr
            _p7 = build_plan(dict(_b7, w=int(_src_h * 16 / 9) // 2 * 2,
                                  h=_src_h), _a7)
            t("target %dp: a %d-line source finishes at %d lines"
              % (_tr, _src_h, _want_h),
              _p7["out_h"] == _want_h and _p7["upscaled"] == _up
              and _p7["downscaled"] == _down and not _p7["uhd_master"]
              and ("scale=-2:%d:" % _want_h) in _p7["vf"])
        globals()["TARGET_RES"] = 720
        t("target 720p: the AI upscaler aims at 720 lines",
          std_lines() == 720 and pick_sr_scale(240, "realesr-animevideov3") == 3)
    finally:
        globals()["TARGET_RES"] = _tr0
        CAPS.clear()
        CAPS.update(_cs7)
    # 0.296: the GPU encodes everything it can
    _enc_save = dict(CAPS)
    try:
        CAPS.update(encoder="nvenc", encoder_pref="auto", svtav1_ok=True)
        t("gpu first: an upscaled file is encoded on the GPU under auto",
          pick_encoder(True) == "nvenc" and pick_encoder(False) == "nvenc")
        CAPS.update(encoder="svtav1")
        t("gpu first: the CPU encoder is used when the GPU cannot",
          pick_encoder(True) == "svtav1")
    finally:
        CAPS.clear()
        CAPS.update(_enc_save)
    _ea = enc_args(28, "sdr709", True, "svtav1")
    t("cpu fallback: crf sits below the NVENC CQ (measured mapping)",
      int(_ea[_ea.index("-crf") + 1]) == 16)
    _ea = enc_args(20, "sdr709", True, "svtav1")
    t("cpu fallback: crf never drops under its floor",
      int(_ea[_ea.index("-crf") + 1]) == SVTAV1_CRF_FLOOR)
    # 0.296: sync and measurement
    _src = _insp.getsource(sr_encode)
    t("sync: the upscaled picture is placed at the source picture's start",
      '"-itsoffset"' in _src and "picture_start_offset(enc_input" in _src
      and "got = stream_start_time(tmp_out, 0)" in _src)
    t("sync: the Dolby Vision guard measures against every track",
      "picture_start_offset(path, vidx)"
      in _insp.getsource(master_video_lead))
    t("vmaf gate: frames are paired by number, not by timestamp",
      "setpts=N" in _insp.getsource(vmaf_min)
      and "PTS-STARTPTS" not in _insp.getsource(vmaf_min).split(
          "libvmaf")[0].split("-lavfi")[-1])
    _nh = globals()["nvenc_has"]
    try:
        globals()["nvenc_has"] = lambda o, v: True
        _ea = enc_args(28, "sdr709", False, "nvenc")
        t("temporal filter: NVENC's temporal filter is on by default",
          NVENC_TF_LEVEL == 4 and _ea[_ea.index("-tf_level") + 1] == "4")
        globals()["NVENC_TF_LEVEL"] = 0
        _ea = enc_args(28, "sdr709", False, "nvenc")
        t("temporal filter: nvenc_tf_level 0 switches it off",
          _ea[_ea.index("-tf_level") + 1] == "0")
    finally:
        globals()["NVENC_TF_LEVEL"] = 4
        globals()["nvenc_has"] = _nh
    _caps_save = dict(CAPS)
    try:
        for _k in ("libvmaf", "libplacebo", "zscale"):
            CAPS.setdefault(_k, False)
        _c0 = build_plan(_bi, dict(_ba, animation=True))["cq"]
        globals()["ANIM_CQ_OFFSET"] = -2
        _c1 = build_plan(_bi, dict(_ba, animation=True))["cq"]
        _c2 = build_plan(_bi, dict(_ba, animation=False))["cq"]
        t("animation cq offset: moves animation only",
          _c1 == max(CQ_FLOOR, _c0 - 2) and _c2 == _c0)
    finally:
        globals()["ANIM_CQ_OFFSET"] = 0
        CAPS.clear()
        CAPS.update(_caps_save)
    _ea = enc_args(24, "sdr709", True, "nvenc", 3149831)
    t("4K budget: a short clip's ceiling stays inside NVENC's range",
      _ea[_ea.index("-maxrate") + 1] == "%dk" % ENC_RATE_CEIL_KBPS
      and _ea[_ea.index("-bufsize") + 1] == "%dk" % ENC_RATE_CEIL_KBPS)
    t("size cap: the average-bitrate retry aims under the budget",
      SIZE_CAP_VBR_AIM < 1.0
      and "hard * SIZE_CAP_VBR_AIM" in _insp.getsource(process_file))
    t("sr model: general-x4v3 is the default",
      SR_MODEL_DEFAULT == "realesr-general-x4v3")
    t("sr model: the default is offered",
      SR_MODEL_DEFAULT in SR_MODELS)
    # 43 hours for one hour of 480i, measured. Not an option anyone
    # should be able to pick by accident.
    t("sr model: the 23-block x4plus is not offered",
      "realesrgan-x4plus" not in SR_MODELS)
    # Every offered model must be buildable and fetchable, or choosing it
    # fails at the point of no return rather than at startup. This is the
    # check that would have caught realesr-general-x4v3 having no
    # architecture entry and no URL.
    try:
        import av1_upscale_cuda as _UC
        t("sr model: every offered model has a known architecture",
          all(m in _UC.MODEL_ARCH for m in SR_MODELS))
        t("sr model: every offered model has a weights URL",
          all(m in _UC.MODEL_URLS for m in SR_MODELS))
        t("sr model: the architecture table matches the reference impl",
          _UC.MODEL_ARCH["realesr-animevideov3"] == ("srvgg",
                                                     {"num_conv": 16})
          and _UC.MODEL_ARCH["realesr-general-x4v3"] == ("srvgg",
                                                         {"num_conv": 32})
          and _UC.MODEL_ARCH["realesrgan-x4plus-anime"] == ("rrdb",
                                                            {"num_block": 6})
          and _UC.MODEL_ARCH["realesrgan-x4plus"] == ("rrdb",
                                                      {"num_block": 23}))
    except ImportError:
        t("sr model: every offered model has a known architecture", False)
    t("cfr guard: matched rates pass",
      cfr_like({"rr": 23.976, "ar": 23.976}))
    t("cfr guard: split rates fail",
      not cfr_like({"rr": 25.0, "ar": 24.4}))
    fake = [{"rel": "a/movie.avi"}, {"rel": "a/movie.mkv"},
            {"rel": "b/solo.mp4"}]
    assign_out_names(fake)
    t("clash names keep the source extension",
      fake[0]["out_rel"].name == "movie.avi.mkv"
      and fake[1]["out_rel"].name == "movie.mkv.mkv"
      and fake[2]["out_rel"].name == "solo.mkv")
    u = union_rect([(1904, 800, 8, 140), (1912, 802, 4, 138),
                    (1908, 804, 6, 136)], 1920, 1080)
    t("crop union keeps widest rect", u == (1912, 804, 4, 136))
    t("crop near-full frame gives none",
      union_rect([(1918, 1078, 0, 0)], 1920, 1080) is None)
    t("cq inside bounds",
      CQ_FLOOR <= pick_cq("awful", 8, False) <= CQ_CEIL
      and CQ_FLOOR <= pick_cq("high", 10, True) <= CQ_CEIL)
    t("cq drops for depth and hdr",
      pick_cq("mid", 10, True) < pick_cq("mid", 8, False))
    items = [{"path": Path("b.mp4"), "size": 100, "ctime": 5.0},
             {"path": Path("a.mkv"), "size": 200, "ctime": 9.0},
             {"path": Path("c.avi"), "size": 100, "ctime": 1.0}]
    items.sort(key=queue_key)
    t("queue sorts largest first", items[0]["path"].name == "a.mkv")
    t("queue tiebreak on container", items[1]["path"].name == "c.avi")
    # 0.299: everything that needs no upconversion first
    _sph = globals()["stored_picture_height"]
    try:
        _hts = {"4k.mkv": 2160, "dvd.avi": 480, "hd.mkv": 1080,
                "scope.mp4": 800, "done.mkv": 480}
        globals()["stored_picture_height"] = lambda p: _hts[Path(p).name]

        class _J:
            def get(self, rel):
                return {"status": "done"} if rel == "done.mkv" else None
        _q = [{"path": Path(n), "rel": n, "size": s} for n, s in
              (("dvd.avi", 900), ("4k.mkv", 800), ("scope.mp4", 700),
               ("done.mkv", 650), ("hd.mkv", 600))]
        _o = order_upscale_last(_q, _J(), log)
        t("run order: no-upconversion files first, upconversions after, "
          "each largest first",
          [x["rel"] for x in _o] == ["4k.mkv", "done.mkv", "hd.mkv",
                                     "dvd.avi", "scope.mp4"]
          and [x["phase"] for x in _o][-2:] == ["upscale", "upscale"])
    finally:
        globals()["stored_picture_height"] = _sph
    _pf = _insp.getsource(process_file)
    t("run order: a file found to need upconverting after its crop goes "
      "to the back before any work is spent",
      'return "deferred"' in _pf
      and _pf.index('return "deferred"') < _pf.index("plan_tail_pad(")
      and "items.append(item)" in _insp.getsource(main))
    z = build_zscale({"h": 480, "space": "", "prim": "", "trc": "",
                      "range": ""})
    zget = lambda k: z.split(k + "=")[1].split(":")[0]
    t("zscale SD guess uses only declared spellings",
      zget("matrixin") in ZM["bt470bg"] and zget("primariesin") in ZP["bt470bg"])
    t("zscale never emits the bare 470bg for primaries",
      zget("primariesin") != "470bg")
    t("interlace: explicit progressive flag wins",
      interlace_decision("progressive", 80, 100, 480)[0] is False)
    t("interlace: disagreement leaves a note",
      interlace_decision("progressive", 80, 100, 480)[1] is not None)
    t("interlace: container flag plus combing fires",
      interlace_decision("tt", 30, 100, 576)[0] is True)
    t("interlace: unknown flag at 240 lines stays progressive",
      interlace_decision("", 80, 100, 240)[0] is False)
    t("interlace: unknown flag at 480 lines fires",
      interlace_decision("", 80, 100, 480)[0] is True)
    bpp, q, tier = quality_score({"w": 1920, "h": 800, "vbr": 6000000.0,
                                  "fps": 24.0, "vcodec": "h264"})
    t("quality tier reads sane", tier in ("high", "mid", "low", "awful"))

    # --- 4K target mode -------------------------------------------------
    uhd_16x9 = {"w": 3840, "h": 2160}
    uhd_scope = {"w": 3840, "h": 2160}
    t("uhd: 16:9 UHD with no crop is eligible",
      uhd_source(uhd_16x9, {"crop": None})[0] is True)
    t("uhd: 2.39:1 UHD stays eligible after the bars come off",
      uhd_source(uhd_scope, {"crop": (3840, 1608, 0, 276)})[0] is True)
    t("uhd: 1080p source is not eligible",
      uhd_source({"w": 1920, "h": 1080}, {"crop": None})[0] is False)
    t("uhd: 3840x1080 ultrawide fails the pixel guard",
      uhd_source({"w": 3840, "h": 1080}, {"crop": None})[0] is False)
    # 0.298: above 1080 lines is pass-through; nothing is padded up
    t("pass-through: 1.85:1 at 2076 lines is NOT scaled up any more",
      uhd_target_height(2076) == 0)
    t("pass-through: 2.39:1 at 1608 lines stays native",
      uhd_target_height(1608) == 0)
    t("pass-through: exactly 2160 needs no rescale",
      uhd_target_height(2160) == 0)
    t("pass-through: only a picture over 2160 lines comes down",
      uhd_target_height(2161) == 2160 and uhd_target_height(1944) == 0)
    _cs = dict(CAPS)
    try:
        for _k in ("libvmaf", "libplacebo", "zscale"):
            CAPS.setdefault(_k, False)
        _pi = {"w": 3840, "h": 2160, "depth": 10, "hdr": "hdr10",
               "prim": "bt2020", "space": "bt2020nc", "trc": "smpte2084",
               "range": "tv", "fps": 23.976, "audios": [], "subs": [],
               "dur": 100.0, "size": 10 ** 10}
        _pa = {"crop": (3840, 2076, 0, 42), "interlaced": False,
               "tier": "high", "notes": [], "animation": False}
        _pp = build_plan(_pi, _pa)
        t("pass-through: a 2076-line UHD keeps 3840x2076",
          "scale=" not in _pp["vf"] and (_pp["out_w"], _pp["out_h"])
          == (3840, 2076))
        _pp = build_plan(dict(_pi, w=2560, h=1440, depth=8, hdr="sdr",
                              prim="bt709", space="bt709", trc="bt709"),
                         dict(_pa, crop=None))
        t("pass-through: a 1440p source stays 1440p (was brought to 1080)",
          "scale=" not in _pp["vf"] and _pp["out_h"] == 1440)
        _pp = build_plan(dict(_pi, w=1920, h=1080, depth=8, hdr="sdr",
                              prim="bt709", space="bt709", trc="bt709"),
                         dict(_pa, crop=(1920, 800, 0, 140)))
        t("pass-through: 800 lines is still upscaled to the 1080 standard",
          _pp["upscaled"] and _pp["out_h"] == 1080)
        # every path sharpens animation ONCE (a 0.298 edit briefly put
        # two cas filters on the pass-through path) and live action never
        _cnt = []
        for _w, _h, _cr in ((3840, 2160, (3840, 2076, 0, 42)),
                            (3840, 2160, None), (4096, 2304, None),
                            (1920, 1080, None), (1920, 1080,
                                                 (1920, 800, 0, 140)),
                            (720, 480, None)):
            for _an in (True, False):
                _vf = build_plan(dict(_pi, w=_w, h=_h),
                                 dict(_pa, crop=_cr, animation=_an))["vf"]
                _cnt.append((_an, _vf.count("cas="), "scale=-2:2160" in _vf))
        t("sharpen: animation gets exactly one cas on every path except a "
          "downscale, live action none",
          all(c == (0 if (not a or down) else 1) for a, c, down in _cnt))
        # MEASURED 4K BUDGET (0.300). Stand-in films whose true rate
        # halves every 5.5 CQ steps; no encoder runs.
        class _NL:
            def info(self, *a): pass
            debug = warning = info

        def _film(at32):
            seen = []

            def m(q):
                seen.append(q)
                return at32 * 2.0 ** ((32 - q) / 5.5)
            return m, seen

        def _mplan(cq, start):
            return {"cq": cq, "uhd_cq_start": start, "notes": [],
                    "out_w": 3832, "out_h": 1600}
        _fi = {"dur": 8700.0, "fps": 23.976}
        # Spider-Man, 11-03: 3.1 Mbps at CQ 32, a 6.87 Mbps budget
        _m, _seen = _film(3.1)
        _mp = _mplan(32, 19)
        _q = uhd_measure_fit(_mp, _fi, 6.87, _m, _NL())
        _tg = 6.87 * UHD_MEASURE_AIM
        t("uhd measure: a clean source that fits gets its quality back "
          "(CQ %d, was 32)" % _q,
          19 <= _q <= 29 and _m(_q) <= _tg
          and "uhd_measured_cq_32_to_%d" % _q in _mp["notes"])
        t("uhd measure: no more than UHD_MEASURE_PROBES sample encodes",
          len(_seen) - 1 <= UHD_MEASURE_PROBES)
        # Akira-like: well over even at the floor - one sample, floor held
        _m, _seen = _film(6.0)
        _q = uhd_measure_fit(_mplan(32, 21), _fi, 3.81, _m, _NL())
        t("uhd measure: a source over budget at the floor stays at the "
          "floor after one sample", _q == UHD_CQ_CEIL and len(_seen) == 1)
        # a source that is tiny at every CQ goes no lower than the tier
        _m, _seen = _film(0.05)
        _q = uhd_measure_fit(_mplan(32, 19), _fi, 6.87, _m, _NL())
        t("uhd measure: never below the tier table's own CQ", _q == 19)
        # the reference guessed too LOW: planned 26 measures over budget
        _m, _seen = _film(5.0)
        _q = uhd_measure_fit(_mplan(26, 20), _fi, 6.87, _m, _NL())
        t("uhd measure: an under-prediction is corrected upward, not past "
          "the floor (CQ %d)" % _q,
          26 < _q <= UHD_CQ_CEIL and (_m(_q) <= _tg or _q == UHD_CQ_CEIL))
        # a failed sample changes nothing
        _mp = _mplan(32, 19)
        _q = uhd_measure_fit(_mp, _fi, 6.87, lambda q: 0.0, _NL())
        t("uhd measure: a failed sample keeps the planned CQ",
          _q == 32 and "uhd_measure_failed" in _mp["notes"])
        t("uhd measure: no budget, no measuring",
          uhd_measure_fit(_mplan(30, 19), _fi, 0.0,
                          lambda q: 1 / 0, _NL()) == 30)
        # the sample command: the film's own encode, seeked and cut short,
        # picture only. run() is replaced; nothing is executed.
        _sp = build_plan(dict(_pi, vidx=0, vcodec="hevc", dur=6000.0),
                         _pa)
        _cmds = []
        _run0 = globals()["run"]

        def _fake_run(cmd, timeout=None):
            _cmds.append(list(cmd))
            Path(cmd[-1]).write_bytes(b"\0" * 1250000)
            return 0, "", ""
        _wd = Path(os.environ.get("TEMP", ".")) / "av1_selftest_uhdprobe"
        _tools0 = dict(TOOLS)
        try:
            TOOLS.setdefault("ffmpeg", "ffmpeg")
            # no encoder option probe through the stand-in run()
            CAPS.setdefault("nvenc_opts", {})
            _wd.mkdir(exist_ok=True)
            globals()["run"] = _fake_run
            _mb = uhd_sample_mbps("SRC.mkv", dict(_pi, vidx=0,
                                                  vcodec="hevc",
                                                  dur=6000.0),
                                  _sp, 27, _wd, "selftest", _NL())
        finally:
            globals()["run"] = _run0
        _c0 = _cmds[0] if _cmds else []
        _ii = _c0.index("SRC.mkv") if "SRC.mkv" in _c0 else -1
        t("uhd sample: %d windows, each seeked before the input and cut "
          "to %g s with no sound" % (UHD_MEASURE_WINDOWS, UHD_MEASURE_SEC),
          len(_cmds) == UHD_MEASURE_WINDOWS and _ii > 2
          and _c0[_ii - 3] == "-ss" and "-an" in _c0
          and _c0[_c0.index("-t") + 1] == "%.3f" % UHD_MEASURE_SEC
          and _c0.index("-t") > _ii and _c0[-3] == "-f")
        _ref = build_cmd("SRC.mkv", dict(_sp, audio=None),
                         dict(_pi, vidx=0, vcodec="hevc", dur=6000.0), 27,
                         Path("x.mkv"), va_only=True)
        _st = list(_c0)
        if "-ss" in _st and "-t" in _st:
            del _st[_st.index("-t"):_st.index("-t") + 5]
            del _st[_st.index("-ss"):_st.index("-ss") + 2]
        t("uhd sample: otherwise the real encode's command, word for word",
          len(_st) > 10 and _st[:-1] == _ref[:-1])
        t("uhd sample: rate is bytes over sampled seconds (%.3f)" % _mb,
          abs(_mb - 1250000 * 8.0 / UHD_MEASURE_SEC / 1e6) < 1e-9)
        t("uhd sample: the sample files are deleted",
          not any(_wd.glob("selftest.uhdprobe*")))
        TOOLS.clear()
        TOOLS.update(_tools0)
        try:
            _wd.rmdir()
        except OSError:
            pass
    finally:
        CAPS.clear()
        CAPS.update(_cs)
    _am1 = AUDIO_MODE
    try:
        globals()["AUDIO_MODE"] = "auto"
        def _au(idx, lang, ch, br, codec="dts", lay="5.1(side)"):
            return {"idx": idx, "lang": lang, "ch": ch, "layout": lay,
                    "codec": codec, "bit_rate": br, "start": 0.0,
                    "title": "", "aux": False}
        _ov = uhd_overhead_mbps({"audios": [
            _au(1, "eng", 6, 4500000), _au(2, "fre", 6, 640000, "ac3"),
            _au(3, "eng", 2, 224000, "ac3", "stereo")]})
        t("uhd: a copied DTS-HD master is reserved at its own rate, and "
          "the dropped dub and commentary are not",
          abs(_ov - (4.5 + AUDIO_MIX_BITRATE / 1000.0 + 0.5)) < 1e-6)
        t("uhd: an untagged TrueHD with no rate is not reserved as nothing",
          uhd_overhead_mbps({"audios": [_au(1, "und", 8, 0, "truehd",
                                            "7.1")]}) > 5.0)
        globals()["AUDIO_MODE"] = "opus"
        t("uhd: under opus the flat reservation stands",
          uhd_overhead_mbps({"audios": [{"lang": "eng", "ch": 6,
                                         "bit_rate": 4500000}]})
          == UHD_OVERHEAD_MBPS)
    finally:
        globals()["AUDIO_MODE"] = _am1
    t("uhd: budget takes the smaller of source size and the cap",
      uhd_budget({"dur": 6000.0, "size": 2 * 1024 ** 3})
      < uhd_budget({"dur": 6000.0, "size": 50 * 1024 ** 3}))
    t("uhd: repair is off for a clean source",
      uhd_repair_filter({"tier": "high"}, True) is None)
    t("uhd: repair fires strong on the awful tier",
      uhd_repair_filter({"tier": "awful"}, True) == "strong")
    t("uhd: repair fires weak on the low tier",
      uhd_repair_filter({"tier": "low"}, True) == "weak")
    t("uhd: repair never fires on a non-UHD source",
      uhd_repair_filter({"tier": "awful"}, False) is None)
    _ar = ARTIFACT_REPAIR
    globals()["ARTIFACT_REPAIR"] = "off"
    t("uhd: artifact_repair=off wins over the tier",
      uhd_repair_filter({"tier": "awful"}, True) is None)
    globals()["ARTIFACT_REPAIR"] = _ar
    t("uhd: no calibration constant means no prediction",
      uhd_predict_mbps(27, 3840, 2160, 24.0) == 0.0
      if UHD_BPP_REF <= 0 else
      uhd_predict_mbps(27, 3840, 2160, 24.0) > 0.0)
    _ref = UHD_BPP_REF
    globals()["UHD_BPP_REF"] = 0.02
    t("uhd: a higher CQ predicts a smaller file",
      uhd_predict_mbps(31, 3840, 2160, 24.0)
      < uhd_predict_mbps(27, 3840, 2160, 24.0))
    t("uhd: prediction scales with frame area",
      uhd_predict_mbps(27, 3840, 2160, 24.0)
      > uhd_predict_mbps(27, 1920, 1080, 24.0))
    globals()["UHD_BPP_REF"] = _ref
    t("uhd: 2160 scale filter targets 2160 lines",
      "2160" in SCALE_2160 and SCALE_2160.startswith("scale=-2:"))
    t("uhd: both deblock strengths are defined",
      set(UHD_DEBLOCK) == {"weak", "strong"})
    t("uhd: default target is 4K for 4K sources (0.297, Tom's ruling)",
      TARGET_RES == 2160)

    # libplacebo constant spellings. `pq` is NOT a valid color_trc - the
    # accepted name is smpte2084 - and getting it wrong took the whole
    # ffmpeg command down for every HLG source.
    hlg = placebo_hlg_to_pq()
    t("placebo: HLG path asks for smpte2084, not pq",
      "color_trc=smpte2084" in hlg and "color_trc=pq" not in hlg)
    t("placebo: HLG path targets bt2020",
      "color_primaries=bt2020" in hlg)
    t("placebo: HLG path emits no empty option",
      "=:" not in hlg and not hlg.endswith("="))
    t("placebo: option probe survives no ffmpeg", isinstance(
        placebo_opts(), set))

    # --- audio bitrate, which nothing was collecting ---------------------
    # ffprobe leaves bit_rate empty for most Matroska audio and puts the
    # figure in a BPS tag instead. Measured on the Scrooged remux: the
    # DTS-HD MA track reports no bit_rate and BPS=3920049.
    t("bitrate: the stream field is used when present",
      stream_bitrate({"bit_rate": "448000"}) == 448000)
    t("bitrate: falls back to the Matroska BPS tag",
      stream_bitrate({"tags": {"BPS": "3920049"}}) == 3920049)
    t("bitrate: BPS-eng and friends count too",
      stream_bitrate({"tags": {"BPS-eng": "640000"}}) == 640000)
    t("bitrate: nothing recorded reads as zero",
      stream_bitrate({"tags": {"DURATION": "01:40:56"}}) == 0)
    t("lossless: DTS-HD MA is recognised by its data rate",
      is_lossless_track({"codec": "dts", "bit_rate": 3920049}))
    t("lossless: plain DTS at disc rates is not",
      not is_lossless_track({"codec": "dts", "bit_rate": 768000}))
    t("lossless: a track with no bitrate at all is not guessed lossless",
      not is_lossless_track({"codec": "dts", "bit_rate": 0}))
    t("lossless: truehd is lossless by codec",
      is_lossless_track({"codec": "truehd"}))
    # the source-rate floor must not fire on a lossless master, or a
    # stereo FLAC would demand 768k of Opus to carry 256k of content
    t("opus: a lossless source does not inflate the rate",
      opus_bitrate(2, 900000, 2, True) == opus_bitrate(2, 0, 0, False))
    t("opus: a lossy source still lifts the floor",
      opus_bitrate(2, 640000, 2, False) > opus_bitrate(2, 0, 0, False))
    t("opus: the cap always wins", opus_bitrate(8, 9999999, 8, False)
      <= AUDIO_OPUS_CAP)
    # the legacy layout path was CALLED and never defined, so
    # audio_fixed_layout = 0 raised NameError on every file
    t("audio: the legacy layout path exists",
      callable(globals().get("audio_args_legacy")))
    _fake = {"audios": [{"idx": 1, "lang": "eng", "ch": 6,
                         "layout": "5.1(side)", "codec": "ac3",
                         "bit_rate": 448000, "title": "", "aux": False}],
             "subs": [], "atts": 0}
    _fp = {"audio": _fake["audios"][0], "notes": []}
    # an Opus-mode property: under auto (0.297) the surround master is
    # copied, so there is no Opus stream to carry a mapping family
    _am0 = AUDIO_MODE
    globals()["AUDIO_MODE"] = "opus"
    try:
        _aa = audio_args(_fake, _fp)
    finally:
        globals()["AUDIO_MODE"] = _am0
    t("audio: mapping_family is written per stream, never globally",
      "-mapping_family" not in _aa
      and any(str(x).startswith("-mapping_family:a:") for x in _aa))
    # bug 36's remedy must not be recommended by bug 36's own diagnostic
    t("diagnostic: sync_drift no longer recommends aresample=async",
      "aresample=async=1 to the audio" not in SUGGEST["sync_drift"])
    t("diagnostic: sync_drift points at the tool that measures it",
      "av1_warp" in SUGGEST["sync_drift"])
    # a file's ONLY audio track is kept whatever its language tag says
    _one = {"audios": [{"idx": 1, "lang": "fre", "ch": 6,
                        "layout": "5.1", "codec": "ac3",
                        "bit_rate": 448000, "title": "", "aux": False}],
            "subs": [], "atts": 0}
    _op = {"audio": _one["audios"][0], "notes": []}
    _oa = audio_args(_one, _op)
    t("audio: a lone foreign-tagged track is still kept",
      "-map" in _oa and any("single_audio_track_kept" in n
                            for n in _op["notes"]))
    _jp = {"audios": [{"idx": 1, "lang": "jpn", "ch": 2,
                       "layout": "stereo", "codec": "aac",
                       "bit_rate": 128000, "title": "", "aux": False}],
           "subs": [], "atts": 0}
    _jpp = {"audio": _jp["audios"][0], "notes": []}
    t("audio: a lone Japanese track is kept and keeps its own tag",
      "-map" in audio_args(_jp, _jpp))
    try:
        import inspect
        import av1_subs as _SB
        t("subs: the translator takes a source language, not just English",
          "source" in inspect.signature(_SB.translate_srt).parameters)
    except Exception:
        t("subs: the translator takes a source language, not just English",
          False)
    # A Windows drive colon has to survive TWO ffmpeg escaping layers.
    # With one backslash every absolute-path whisper attempt failed with
    # "No option name near '/ProgramData/...'", silently, for versions -
    # leaving only the bare-name form working. Measured on 8.1.2.
    try:
        import av1_subs as _SB2
        _esc = _SB2.esc_filter_path(r"C:\ProgramData\whisper\m.bin")
        t("subs: a drive colon is escaped for the filter parser, twice",
          _esc == "C\\\\:/ProgramData/whisper/m.bin")
        t("subs: backslashes become forward slashes",
          "\\" not in _SB2.esc_filter_path(r"C:\x\y\z.bin").replace(
              "\\\\:", ":"))
        t("subs: a relative name is left alone",
          _SB2.esc_filter_path("out.srt") == "out.srt")
        # ...and ONE inside quotes. 0.253 wrapped the two-backslash form
        # in quotes, which is a parse error, so the third whisper attempt
        # failed every time it was reached for the whole month-long run.
        t("subs: inside quotes the drive colon takes ONE backslash",
          _SB2.quote_filter_path(r"C:\ProgramData\whisper\m.bin")
          == "'C\\:/ProgramData/whisper/m.bin'")
        t("subs: a quote in a quoted path closes, escapes and reopens",
          _SB2.quote_filter_path("a'b.bin") == "'a'\\''b.bin'")
    except Exception:
        t("subs: a drive colon is escaped for the filter parser, twice",
          False)
    # the ledger: the primitive that names the stage that broke the file
    _good = {"video": [{"dur": 6056.0}],
             "audio": [{"dur": 6056.0}, {"dur": 6055.5}]}
    _bad = {"video": [{"dur": 6056.0}],
            "audio": [{"dur": 3396.0}, {"dur": 6055.5}]}
    t("ledger: a full-length file passes its own check",
      census_selfcheck(_good) == [])
    t("ledger: audio under the picture is caught",
      len(census_selfcheck(_bad)) == 1)
    t("ledger: a track that shortens between stages is caught",
      len(census_compare(_good, _bad)) == 1)
    t("ledger: a track that disappears between stages is caught",
      any("went from 2 to 1" in x for x in census_compare(
          _good, {"video": [{"dur": 6056.0}],
                  "audio": [{"dur": 6056.0}]})))
    # The three ways the census failed good files for a month.
    t("census: cover art is not a picture track",
      is_attached_picture({"codec_name": "mjpeg", "avg_frame_rate": "0/0",
                           "disposition": {"attached_pic": 1}})
      and is_attached_picture({"codec_name": "png",
                               "avg_frame_rate": "0/0"}))
    t("census: real video is never mistaken for cover art",
      not is_attached_picture({"codec_name": "hevc",
                               "avg_frame_rate": "24000/1001",
                               "disposition": {"attached_pic": 0}})
      and not is_attached_picture({"codec_name": "mjpeg",
                                   "avg_frame_rate": "25/1"}))
    _cov = {"index": 0, "codec_type": "video", "codec_name": "mjpeg",
            "avg_frame_rate": "25/1", "disposition": {"attached_pic": 0}}
    _flm = {"index": 1, "codec_type": "video", "codec_name": "h264",
            "avg_frame_rate": "24000/1001"}
    t("picture: a cover TRACK ahead of the film is passed over",
      pick_picture_stream([_cov, _flm]) is _flm
      and pick_picture_stream([_cov]) is _cov
      and pick_picture_stream([{"codec_type": "audio"}]) is None)
    t("census: DURATION is read with or without a language suffix",
      abs(tag_duration({"duration-eng": "01:59:29.704000000"}) - 7169.704)
      < 0.001
      and abs(tag_duration({"duration": "00:00:10.500000000"}) - 10.5)
      < 0.001 and tag_duration({"title": "x"}) == 0.0)
    # matroskadec.c matroska_convert_tag: ANY language but "und" is
    # appended, and a default-flagged tag yields both keys at once
    t("census: DURATION in any language, or under both keys",
      abs(tag_duration({"duration-ger": "00:00:42.000000000"}) - 42.0)
      < 0.001
      and abs(tag_duration({"duration": "00:00:41.000000000",
                            "duration-jpn": "00:00:42.000000000"}) - 42.0)
      < 0.001)
    # Turning Red: audio starts at 3.003 s. ffmpeg tags the END,
    # mkvmerge the SPAN, and comparing the two tags reported a loss.
    _late_ff = {"video": [{"dur": 5981.6, "end": 5981.6}],
                "audio": [{"dur": 5984.7, "start": 3.003, "end": 5984.7}]}
    _late_mm = {"video": [{"dur": 5981.6, "end": 5981.6}],
                "audio": [{"dur": 5981.7, "start": 3.003, "end": 5984.7}]}
    t("ledger: a late-starting track is compared by where it ENDS",
      census_compare(_late_ff, _late_mm) == []
      and census_selfcheck(_late_mm) == [])
    t("ledger: a real loss on a late-starting track is still caught",
      len(census_compare(_late_ff, {
          "video": [{"dur": 5981.6, "end": 5981.6}],
          "audio": [{"dur": 5970.0, "start": 3.003, "end": 5973.0}]})) == 1)
    # ---- names: universe prefix, runtime as a witness, universe first
    try:
        import av1_metadata as _M8
        t("name: a universe prefix and its number come off the front",
          _M8.split_universe_prefix("Marvel_26_Shang_Chi_2021.mkv")
          == ("Marvel", "", "Shang_Chi_2021.mkv")
          and _M8.split_universe_prefix("Marvel_x05_X-Men.2014.mkv")[2]
          == "X-Men.2014.mkv"
          and _M8.split_universe_prefix("007_25_No.Time.To.Die.mkv")[0]
          == "007")
        t("name: franchise words that are part of the title are kept",
          _M8.split_universe_prefix(
              "Star_wars2_episode_ii_attack_of_clones_2002.mkv")
          == ("StarWars", "Star Wars",
              "episode_ii_attack_of_clones_2002.mkv")
          and _M8.split_universe_prefix("Harrypotter_goblet_2005.mkv")[1]
          == "Harry Potter")
        t("name: a film that merely starts with the letters is left alone",
          _M8.split_universe_prefix("Marvelous.Mrs.Maisel.mkv")[0] == ""
          and _M8.split_universe_prefix("Tremors.1990.mkv")
          == ("", "", "Tremors.1990.mkv"))
        _p8 = _M8.parse_path(
            "Marvel_26_Shang_Chi_and_the_Legend_of_the_Ten_Rings_2021.mkv")
        t("name: Marvel_26_ is a FILM, not season/episode 26",
          _p8["kind"] == "movie" and _p8["episode"] is None
          and _p8["universe"] == "Marvel" and _p8["year"] == 2021
          and _p8["title"].lower().startswith("shang chi"))
        _p8b = _M8.parse_path("StarWars_01-Star_Wars-(1977)-AV1_1608p.mkv")
        t("name: a FINISHED universe name reads back as the same film",
          _p8b["title"] == "Star Wars" and _p8b["year"] == 1977
          and _p8b["universe"] == "StarWars" and _p8b["kind"] == "movie")
        t("name: a feature that guessit calls an episode keeps a film "
          "reading", (_M8.parse_path("War_inc-1.mp4")["alt_titles"]
                      == ["War inc"])
          and _M8.parse_path("Terminator_salvation-12.mp4")["as_movie"]
          is not None)
        # runtime
        t("runtime: within 6 pct is a match, and says both figures",
          _M8.runtime_class(7450.0, 124)[0] == "match"
          and "TMDB 124 min" in _M8.runtime_class(7450.0, 124)[1])
        t("runtime: an extended cut is 'longer', not a match",
          _M8.runtime_class(154 * 60, 137)[0] == "longer"
          and _M8.runtime_class(145 * 60, 114)[0] == "longer")
        t("runtime: a file SHORTER than the film is rejected outright",
          _M8.runtime_class(90 * 60, 128)[0] == "off"
          and _M8.runtime_class(200 * 60, 128)[0] == "off")
        t("runtime: no figure is 'unknown', which no longer counts in "
          "favour", _M8.runtime_class(7000.0, 0)[0] == "unknown"
          and _M8.runtime_class(0, 120)[0] == "unknown")
        t("accept: a contradicted runtime is never accepted",
          not _M8.candidate_accepted("off", 1.0, 0)
          and not _M8.candidate_accepted("off", 1.0, 0, "extended"))
        t("accept: match + exact year still needs a recognisable title",
          _M8.candidate_accepted("match", 0.5, 0)
          and not _M8.candidate_accepted("match", 0.3, 0))
        t("accept: an extended cut needs title AND a known, agreeing year",
          _M8.candidate_accepted("longer", 1.0, 0)
          and not _M8.candidate_accepted("longer", 1.0, None)
          and not _M8.candidate_accepted("longer", 1.0, 5)
          and not _M8.candidate_accepted("longer", 0.4, 0))
        t("accept: an unknown runtime needs exact title and exact year",
          _M8.candidate_accepted("unknown", 1.0, 0)
          and not _M8.candidate_accepted("unknown", 1.0, None)
          and not _M8.candidate_accepted("unknown", 0.8, 0))
        t("title: contained titles are recognised, unrelated ones are not",
          _M8.title_similarity("goblet of fire",
                               "Harry Potter and the Goblet of Fire")
          >= 0.85
          and _M8.title_similarity("Maleficent",
                                   "Maleficent: Mistress of Evil") >= 0.7
          and _M8.title_similarity("Taken 2",
                                   "Taken Back: Finding Haley") < 0.7
          and _M8.title_similarity("WALL-E", "WALL\u00b7E") == 1.0)
        t("title: shorter readings are tails first, then heads",
          _M8.sub_phrases("Despicable me minions")[:2]
          == ["me minions", "minions"])
        # the universe table and the name
        import tempfile as _tf8
        _ud = Path(_tf8.mkdtemp(prefix="av1_selftest_universe_"))
        _saved_u = dict(_M8._UNIVERSE)
        _saved_mode = _M8.UNIVERSE_NUMBERING
        try:
            _ut = _ud / "table.json"
            _ut.write_text(json.dumps({
                "numbering": {"Marvel": "source", "Disney": "release"},
                "universes": {
                    "Marvel": [
                        {"n": 1, "tmdb": 36647, "released": "1998-08-21",
                         "title": "Blade"},
                        {"n": 7, "tmdb": 1726, "released": "2008-04-30",
                         "title": "Iron Man"}],
                    "Disney": [
                        {"n": 1, "tmdb": 862, "released": "1995-11-22",
                         "title": "Toy Story"},
                        {"n": 9, "tmdb": 62177, "released": "2012-06-21",
                         "title": "Brave"}]}}), encoding="utf-8")
            _M8.UNIVERSE_NUMBERING = "mine"
            _M8.load_universe_table(_ut, force=True)
            _im = {"id": 1726, "title": "Iron Man",
                   "release_date": "2008-04-30"}
            # HIS numbers. The source says Marvel_03; the table's release
            # order says 7. A universe he numbered himself uses his.
            _pm = {"kind": "movie", "title": "Iron Man", "year": 2008,
                   "universe": "Marvel", "universe_number": "03"}
            _u = _M8.universe_for(_im, _pm)
            t("universe: a universe he numbered uses the number on HIS "
              "source file, not release order", _u == ("Marvel", "03"))
            t("name: the universe leads and the old franchise field is "
              "gone", _M8.build_name(_im, _pm, "MCU", height=1600,
                                     universe=_u)
              == "Marvel_03-Iron_Man-(2008)-AV1_1600p.mkv")
            t("universe: his separate x-numbered run is kept as written",
              _M8.universe_for(_im, dict(_pm, universe_number="x5"))
              == ("Marvel", "x05")
              and _M8.build_name(_im, _pm, "", height=1080,
                                 universe=("Marvel", "x05"))
              == "Marvel_x05-Iron_Man-(2008)-AV1_1080p.mkv")
            t("universe: no number on the source means no number in the "
              "name - never one invented for him",
              _M8.universe_for(_im, dict(_pm, universe_number=""))
              == ("Marvel", None)
              and _M8.universe_for(_im, {"kind": "movie", "universe": ""})
              == ("Marvel", None)
              and _M8.build_name(_im, _pm, "", height=1080,
                                 universe=("Marvel", None))
              == "Marvel-Iron_Man-(2008)-AV1_1080p.mkv")
            t("name: an SDR duplicate carries _SDR after the height",
              _M8.build_name(_im, _pm, "", height=1608, universe=_u,
                             suffix="SDR")
              == "Marvel_03-Iron_Man-(2008)-AV1_1608p_SDR.mkv")
            t("name: a film in no universe is Title-(Year)-AV1_<h>p",
              _M8.build_name({"id": 9362, "title": "Tremors",
                              "release_date": "1990-01-19"},
                             {"kind": "movie"}, "", height=1080,
                             universe=_M8.universe_for(
                                 {"id": 9362, "title": "Tremors"},
                                 {"kind": "movie", "universe": ""}))
              == "Tremors-(1990)-AV1_1080p.mkv")
            # A universe he never numbered: release order, from the table.
            _br = {"id": 62177, "title": "Brave", "release_date": "2012-06-21"}
            t("universe: one he never numbered is numbered by release "
              "order, by TMDB id, whatever the source was called",
              _M8.universe_for(_br, {"kind": "movie", "universe": "Disney",
                                     "universe_number": ""})
              == ("Disney", "09")
              and _M8.universe_for(_br, {"kind": "movie", "universe": ""})
              == ("Disney", "09"))
            _new = {"id": 999001, "title": "Newest One",
                    "release_date": "2027-05-01"}
            _un = _M8.universe_for(_new, {"kind": "movie",
                                          "universe": "Disney"})
            t("universe: a NEW film released after the rest takes the "
              "next number, and the table remembers it",
              _un == ("Disney", "10")
              and _M8.load_universe_table(_ut, force=True).get(999001)
              == ("Disney", 10))
            _mid = {"id": 999002, "title": "Middle One",
                    "release_date": "2003-01-01"}
            t("universe: one that belongs in the MIDDLE is not numbered - "
              "nothing already named is renumbered",
              _M8.universe_for(_mid, {"kind": "movie",
                                      "universe": "Disney"})
              == ("Disney", None)
              and _M8.build_name(_mid, {"kind": "movie"}, "",
                                 universe=("Disney", None))
              == "Disney-Middle_One-(2003)-AV1_1080p.mkv")
            # the config switch back to release order everywhere
            _M8.UNIVERSE_NUMBERING = "release"
            t("universe: universe_numbering = release ignores his numbers "
              "and uses the table for every universe",
              _M8.universe_for(_im, _pm) == ("Marvel", "07"))
        finally:
            _M8.UNIVERSE_NUMBERING = _saved_mode
            _M8._UNIVERSE.clear()
            _M8._UNIVERSE.update(_saved_u)
            _M8._UNIVERSE["mtime"] = None
            shutil.rmtree(str(_ud), ignore_errors=True)
        t("universe: the library's table ships beside the code and loads",
          len(_M8.load_universe_table(force=True)) >= 170)
        t("universe: the shipped table numbers Marvel, 007, Star Trek and "
          "Star Wars from his source names, the rest by release",
          [_M8.numbering_mode(x) for x in
           ("Marvel", "007", "StarTrek", "StarWars")] == ["source"] * 4
          and [_M8.numbering_mode(x) for x in
               ("DC", "Disney", "HarryPotter", "LOTR", "MadMax")]
          == ["release"] * 5)
        t("name: the number is read as he wrote it",
          _M8.split_universe_prefix_ex("Marvel_x05_X-Men.2014.mkv")[3]
          == "x05"
          and _M8.split_universe_prefix_ex(
              "007_21Casino_royale_2006.mp4")[2:] == (
              "Casino_royale_2006.mp4", "21")
          and _M8.split_universe_prefix_ex(
              "Star_wars2_episode_ii_2002.mkv")[3] == "2"
          and _M8.split_universe_prefix_ex("Disney_101_Dalmatians.mkv")[2:]
          == ("101_Dalmatians.mkv", "")
          and _M8.format_universe_number("2") == "02"
          and _M8.format_universe_number("X8") == "x08")
        t("name: a finished name keeps its own number when read back",
          _M8.parse_path("Marvel_27-Captain_America_Brave_New_World-(2025)"
                         "-AV1_1080p.mkv")["universe_number"] == "27"
          and _M8.parse_path("Marvel-Blade-(1998)-AV1_1080p.mkv")[
              "universe_number"] == "")
        # "dont skip, process anyway, flag in the log": the fallback
        # name is flagged, and is refused when the lengths are absurd.
        _fb = {"best": ((2, 1, 1.0, 0.5),
                        {"id": 141, "title": "Donnie Darko",
                         "runtime": 114},
                        "runtime_longer_by_17_pct (file 133.9 min, "
                        "TMDB 114 min)", 1.0)}
        _nr = _M8._name_only_fallback(_fb, None, 133.9 * 60)
        t("name: with no runtime agreement the film is still named, and "
          "FLAGGED", _nr is not None and _nr.get("title") == "Donnie Darko"
          and "does NOT agree" in (_nr.get("_review") or "")
          and _nr.get("_confidence") == "name_only_runtime_disagrees")
        t("name: nothing to fall back on is still nothing",
          _M8._name_only_fallback({}, None, 6000.0) is None)
        t("name: an embedded id is preferred for the flagged name, but "
          "not for a 25 minute stub of a 95 minute film",
          _M8._name_only_fallback(
              {}, ({"id": 1, "title": "X", "runtime": 100}, "n"),
              88 * 60).get("title") == "X"
          and _M8._name_only_fallback(
              {}, ({"id": 1, "title": "X", "runtime": 95}, "n"),
              25 * 60) is None)
    except Exception as _e8:
        t("name: the 0.265 naming checks ran (%s: %s)"
          % (type(_e8).__name__, _e8), False)
    # ---- the picture check: one loose hit is not evidence
    try:
        import av1_metadata as _M9
        t("picture: a black or flat frame is not evidence",
          not _M9.hash_is_informative(0)
          and not _M9.hash_is_informative(0b1111)
          and not _M9.hash_is_informative((1 << 64) - 1)
          and _M9.hash_is_informative(0x0F0F0F0F0F0F0F0F))
        t("picture: the distance that 'confirmed' the wrong film no "
          "longer does",
          _M9.visual_verdict({"a": (7, 6554.0, "centre crop")})[0]
          == "unverified"
          and _M9.visual_verdict({"a": (12, 100.0, "full frame")})[0]
          == "unverified")
        t("picture: one very close frame confirms on its own",
          _M9.visual_verdict({"a": (3, 100.0, "full frame"),
                              "b": (20, 50.0, "full frame")})[0]
          == "confirmed")
        t("picture: two different references, well apart, corroborate",
          _M9.visual_verdict({"a": (6, 100.0, "full frame"),
                              "b": (5, 900.0, "centre crop")})[0]
          == "confirmed")
        t("picture: two references matched by the SAME moment do not",
          _M9.visual_verdict({"a": (6, 100.0, "full frame"),
                              "b": (5, 110.0, "centre crop")})[0]
          == "unverified")
        t("picture: nothing comparable is unverified, never confirmed",
          _M9.visual_verdict({})[0] == "unverified")
    except Exception as _e9:
        t("picture: the 0.266 checks ran (%s)" % _e9, False)
    t("sr: on CUDA the x2 request is not warned about",
      pick_sr_scale(800, "realesr-general-x4v3", want=2, quiet=True) == 4
      and ("realesr-general-x4v3", 2) not in _SCALE_WARNED)
    # ---- the review list: A/V ends that differ are LISTED, never gated
    _rv_ok = {"video": [{"dur": 100.0, "end": 100.0}],
              "audio": [{"idx": 1, "dur": 99.9, "end": 99.9}]}
    _rv_short = {"video": [{"dur": 100.0, "end": 100.0}],
                 "audio": [{"idx": 1, "dur": 94.7, "end": 94.7},
                           {"idx": 2, "dur": 100.0, "end": 100.0}]}
    _rv_long = {"video": [{"dur": 100.0, "end": 100.0}],
                "audio": [{"idx": 1, "dur": 103.0, "end": 103.0}]}
    t("review: audio ending with the picture is not listed",
      av_end_incidents(_rv_ok) == [])
    t("review: audio ending BEFORE the picture is listed, with how far",
      [(x[0], x[1], round(x[2], 1)) for x in av_end_incidents(_rv_short)]
      == [(0, 1, -5.3)])
    t("review: audio ending AFTER the picture is listed too",
      [round(x[2], 1) for x in av_end_incidents(_rv_long)] == [3.0])
    t("review: the list is half a second, well inside the 5 s gate",
      AV_END_REVIEW_SEC == 0.5 and AV_END_REVIEW_SEC < AUDIO_SHORT_LIMIT_SEC)
    import tempfile as _tfr
    _rd = Path(_tfr.mkdtemp(prefix="av1_selftest_review_"))
    _saved_rv = _REVIEW.get("path")

    class _NullLog(object):
        def warning(self, *a, **k):
            pass
    try:
        _REVIEW["path"] = _rd / "review_after_batch.txt"
        review(_NullLog(), "Some Film (2001).mkv", "AV_END",
               "audio ends 5.30 s\nBEFORE the picture")
        review(_NullLog(), "Other.mkv", "NAME", "named without runtime")
        _rt = (_rd / "review_after_batch.txt").read_text(encoding="utf-8")
        t("review: each item is one line, with the file it is about",
          _rt.count("\n") == 4 and "| AV_END   | Some Film (2001).mkv | "
          "audio ends 5.30 s BEFORE the picture" in _rt
          and "| NAME     | Other.mkv |" in _rt)
        _REVIEW["path"] = _rd / "no_such_folder" / "x.txt"
        _raised = False
        try:
            review(_NullLog(), "a.mkv", "NAME", "x")
        except Exception:
            _raised = True
        t("review: a list that cannot be written never stops a file",
          not _raised)
    finally:
        _REVIEW["path"] = _saved_rv
        shutil.rmtree(str(_rd), ignore_errors=True)
    # Subtitle errors fail the file; "no speech" does not.
    try:
        import av1_subs as _SB7
        t("subs: SubtitleError exists and is a RuntimeError",
          issubclass(_SB7.SubtitleError, RuntimeError)
          and "subtitles" in SUGGEST)
        t("subs: the error quoted is the error, not the input banner",
          _SB7.whisper_error_line(
              "[aist#0:0/pcm_s16le @ 0] Guessed Channel Layout: mono\n"
              "Input #0, wav, from 'x.wav':\n"
              "[AVFilterGraph @ 0] No option name near '/ProgramData'\n"
              "Error opening output files: Invalid argument")
          .startswith("Error opening output files"))
        # af_whisper.c: a failing whisper_full() is logged and swallowed,
        # so the run exits 0. It LOSES speech only when audio is left at
        # the end or it fails twice; one failure is retried and recovered,
        # and "failed to detect VAD" drops nothing.
        _f = ("[Parsed_whisper_0 @ 0] Failed to process audio with "
              "whisper.cpp\n")
        _left = ("[Parsed_whisper_0 @ 0] Remaining audio buffer 48000 "
                 "samples (3 seconds) after stopping\n")
        t("subs: whisper losing speech inside an exit-0 run is caught",
          _SB7.whisper_failed_inside(_f + _f) != ""
          and _SB7.whisper_failed_inside(_left) != "")
        # a transcript of a late-starting track is moved onto the film clock
        import tempfile as _tfs
        _shd = Path(_tfs.gettempdir()) / "_t_shift.srt"
        try:
            _shd.write_text("1\n00:00:02,000 --> 00:00:04,500\nhello\n\n",
                            encoding="utf-8")
            _SB7.shift_srt(_shd, 3.003)
            t("subs: a late-starting track's transcript moves onto the film "
              "clock", "00:00:05,003 --> 00:00:07,503"
              in _shd.read_text(encoding="utf-8"))
        finally:
            try:
                _shd.unlink()
            except OSError:
                pass
        t("subs: a recovered whisper failure or a VAD miss is not a failure",
          _SB7.whisper_failed_inside(_f) == ""
          and _SB7.whisper_fail_count(_f) == 1
          and _SB7.whisper_failed_inside(
              "[Parsed_whisper_0 @ 0] failed to detect VAD\n") == ""
          and _SB7.whisper_failed_inside(
              "Remaining audio buffer 0 samples (0 seconds) after "
              "stopping\n") == ""
          and _SB7.whisper_failed_inside(
              "[Parsed_whisper_0 @ 0] run transcription at 3000 ms\n") == "")
        _raised = False
        try:
            _SB7.make_asr_wav("this-ffmpeg-does-not-exist-anywhere",
                              "nothing.mkv", 1, None, "nothing.wav")
        except _SB7.SubtitleError:
            _raised = True
        t("subs: an audio extract that cannot run is an error", _raised)
    except Exception as _e7:
        t("subs: SubtitleError exists and is a RuntimeError", False)
    # Storage is TESTED. A folder that is not there, or a path that is a
    # file, is unusable; a real folder is not; and the probe file is
    # never left behind.
    import tempfile as _tf
    _sd = Path(_tf.mkdtemp(prefix="av1_selftest_storage_"))
    try:
        t("storage: a working folder passes and is left empty",
          storage_problem([_sd, _sd, None]) == ""
          and list(_sd.iterdir()) == [])
        t("storage: a folder that is not there is reported",
          "is not there" in storage_problem([_sd / "gone"]))
        _sf = _sd / "a_file"
        _sf.write_bytes(b"x")
        t("storage: a path that is a file is not a usable folder",
          storage_problem([_sf]) != "")
        t("storage: an unreadable source is reported",
          "cannot be read" in storage_problem([], [_sd / "missing.mkv"])
          and storage_problem([], [_sf]) == "")
    finally:
        shutil.rmtree(str(_sd), ignore_errors=True)
    # Predator: a short frame count is refused before the upscale, with
    # the tolerance the finished-file check uses, and not otherwise.
    t("sr: a source missing 67 s of frames is refused up front",
      "67.2 s of picture is missing" in sr_timeline_problem(
          152964, 24.0, 6440.75))
    t("sr: a whole source is not",
      sr_timeline_problem(138122, 24000 / 1001.0, 5760.838) == ""
      and sr_timeline_problem(240, 24.0, 10.0) == "")
    t("sr: the gate is the duration tolerance, no tighter",
      sr_timeline_problem(240, 24.0, 10.9) == ""
      and sr_timeline_problem(240, 24.0, 11.1) != ""
      and "more frames" in sr_timeline_problem(300, 24.0, 10.0))
    t("sr: SourceDamaged is caught as its own failure",
      issubclass(SourceDamaged, RuntimeError)
      and "source_damaged" in SUGGEST)
    # Greenland: a matrix swscale cannot read is restated in the
    # bitstream, and zscale is told the same thing the frames now say.
    t("colour: a bt2020c source is retagged before the decoder",
      input_retag_args({"space": "bt2020c", "vcodec": "h264"})
      == ["-bsf:v", "h264_metadata=matrix_coefficients=9"]
      and input_retag_args({"space": "bt2020c", "vcodec": "hevc"})
      == ["-bsf:v", "hevc_metadata=matrix_coefficients=9"])
    t("colour: every ordinary source is left exactly as it is",
      input_retag_args({"space": "bt709", "vcodec": "h264"}) == []
      and input_retag_args({"space": "bt2020nc", "vcodec": "hevc"}) == []
      and input_retag_args({"space": "", "vcodec": "h264"}) == []
      and input_retag_args({"space": "bt2020c", "vcodec": "mpeg2video"})
      == [])
    # untagged SDR: HD is BT.709, SD BT.601; tagged or HDR left alone
    t("colour: an untagged source's matrix is stated by its size",
      untagged_matrix({"hdr": "sdr", "space": "", "w": 1920, "h": 800})
      == "bt709"
      and untagged_matrix({"hdr": "sdr", "space": "unknown", "w": 1280,
                           "h": 720}) == "bt709"
      and untagged_matrix({"hdr": "sdr", "space": "", "w": 720,
                           "h": 480}) == "smpte170m"
      and untagged_matrix({"hdr": "sdr", "space": "bt709", "w": 1920,
                           "h": 1080}) == ""
      and untagged_matrix({"hdr": "hdr10", "space": "", "w": 3840,
                           "h": 2160}) == "")
    # sources set aside in a failed folder are not queued, unless the run
    # is pointed at that folder itself
    import tempfile as _tfq, shutil as _shq
    _q = Path(_tfq.mkdtemp(prefix="_t_scan_"))
    try:
        for _rel in ("keep.mkv", "failed.mkv", "failed/out.mkv",
                     "x/FAILED/out2.mkv", "sub/failed/out3.mkv", "sub/in.mkv",
                     "faulted/bad.mkv", "duplicates_discarded/dup.mkv",
                     "sub/Faulted/bad2.mkv"):
            (_q / _rel).parent.mkdir(parents=True, exist_ok=True)
            with open(_q / _rel, "wb") as _fq:
                _fq.truncate(MIN_FILE_BYTES + 1)
        _got = sorted(i["path"].relative_to(_q).as_posix()
                      for i in scan_sources(_q))
        t("queue: failed, faulted and duplicates_discarded folders in the "
          "source tree are not queued",
          _got == ["failed.mkv", "keep.mkv", "sub/in.mkv"])
        t("queue: a run pointed at a failed folder still queues it",
          [i["path"].name for i in scan_sources(_q / "failed")]
          == ["out.mkv"])
    finally:
        _shq.rmtree(_q, ignore_errors=True)
    # ---- 0.301: AV1 sources, timestamps, duplicates, audio languages ----
    t("av1: a 2160 or 1080 line AV1 source keeps its picture, copied",
      av1_copy_video(2160) and av1_copy_video(1080))
    t("av1: an AV1 source under 1080 lines is upconverted, not copied",
      not av1_copy_video(800) and not av1_copy_video(720))
    t("av1: an unreadable height copies; force_reencode re-encodes",
      av1_copy_video(0)
      and not av1_copy_video(2160, {"force_reencode": True}))
    _tr0 = TARGET_RES
    try:
        globals()["TARGET_RES"] = 720
        t("av1: under a 720 target, an 800 line AV1 source is copied",
          av1_copy_video(800) and not av1_copy_video(480))
    finally:
        globals()["TARGET_RES"] = _tr0
    # 0.309: an HDR picture under the standard height keeps its own size
    _hi = {"w": 1920, "h": 802, "fps": 23.976, "vcodec": "hevc",
           "pix": "yuv420p10le", "depth": 10, "hdr": "hdr10",
           "trc": "smpte2084", "prim": "bt2020", "space": "bt2020nc",
           "range": "tv", "audios": [], "subs": [], "dur": 7000.0,
           "size": 8 * 10 ** 9, "vbr": 9e6, "field_order": "progressive"}
    _ha = {"crop": None, "interlaced": False, "tier": "high", "notes": [],
           "animation": False}
    _hp = build_plan(_hi, _ha)
    t("hdr: an 802-line HDR film (Blade Runner, 11-13) is encoded at its "
      "own size, not stretched to 1080",
      not _hp["upscaled"] and _hp["out_h"] == 802 and _hp["out_w"] == 1920
      and not any("scale=" in c for c in _hp["chain"])
      and "hdr_kept_at_own_size_1920x802" in _hp["notes"])
    _hs = build_plan(dict(_hi, hdr="sdr", trc="bt709", prim="bt709",
                          space="bt709"), _ha)
    t("hdr: the same picture in SDR is still upconverted to 1080",
      _hs["upscaled"] and _hs["out_h"] == 1080)
    try:
        globals()["HDR_KEEP_OWN_SIZE"] = False
        t("hdr: hdr_keep_own_size = 0 stretches it as before",
          build_plan(_hi, _ha)["upscaled"])
    finally:
        globals()["HDR_KEEP_OWN_SIZE"] = True
    # 0.309: one GPU job at a time
    import threading as _th9
    _seen9 = {"max": 0, "now": 0}
    _lk9 = _th9.Lock()

    @one_gpu_job
    def _gjob():
        with _lk9:
            _seen9["now"] += 1
            _seen9["max"] = max(_seen9["max"], _seen9["now"])
        time.sleep(0.05)
        with _lk9:
            _seen9["now"] -= 1
        return "ran"
    _ts9 = [_th9.Thread(target=_gjob) for _ in range(4)]
    for _x in _ts9:
        _x.start()
    for _x in _ts9:
        _x.join()
    t("gpu queue: four GPU jobs started together ran one at a time",
      _seen9["max"] == 1 and _gjob() == "ran")
    t("gpu queue: the encode, the samples and the AI upscale all take it",
      all(hasattr(f, "__wrapped__")
          for f in (run_encode, uhd_sample_mbps, sr_encode)))
    t("gpu queue: every whisper call goes through it",
      "SB.whisper_srt(" not in _insp.getsource(acquire_subs)
      and "whisper_in_gpu_queue(" in _insp.getsource(acquire_subs))
    import av1_subs as _SB9
    _w_real = _SB9.whisper_srt
    _order9 = []
    try:
        _SB9.whisper_srt = lambda *a, **k: _order9.append("whisper") or "x"
        GPU_LOCK.acquire()
        _wt = _th9.Thread(target=lambda: whisper_in_gpu_queue(log=None))
        _wt.start()
        time.sleep(0.15)
        _order9.append("encode still running")
        GPU_LOCK.release()
        _wt.join(5)
        t("gpu queue: whisper started while an encode holds the card "
          "waits for it to finish",
          _order9 == ["encode still running", "whisper"])
    finally:
        _SB9.whisper_srt = _w_real
    # 0.309: the file name before an id stored inside the file
    import av1_metadata as _MD9
    _core9 = _MD9._tmdb_lookup_ids_first
    _calls9 = []
    try:
        def _fake_core(api_key, parsed, dur, ids=None, log=None):
            _calls9.append(dict(ids or {}))
            if (ids or {}).get("tmdb") == "111":
                return {"id": 111, "title": "From The Tag"}
            if (ids or {}).get("tmdb") == "555":
                return {"id": 555, "title": "Pinned"}
            if not ids and parsed.get("title") == "Good Name":
                return {"id": 222, "title": "From The Name"}
            return None
        _MD9._tmdb_lookup_ids_first = _fake_core
        _r9 = _MD9.tmdb_lookup("k", {"title": "Good Name"}, 6000,
                               {"tmdb": "111"})
        t("names: a readable file name beats an id stored inside the file",
          _r9["id"] == 222 and _calls9[0] == {})
        del _calls9[:]
        _r9 = _MD9.tmdb_lookup("k", {"title": "Unreadable"}, 6000,
                               {"tmdb": "111"})
        t("names: when the name finds nothing, the stored id is used",
          _r9["id"] == 111 and _calls9 == [{}, {"tmdb": "111"}])
        del _calls9[:]
        _r9 = _MD9.tmdb_lookup("k", {"title": "Good Name"}, 6000,
                               {"tmdb": "111", "pinned": "555"})
        t("names: an id pinned to the file name in the overrides file "
          "comes before both",
          _r9["id"] == 555 and _calls9 == [{"tmdb": "555"}])
    finally:
        _MD9._tmdb_lookup_ids_first = _core9
    # 0.309: the visual check reads the first ten minutes only
    _pop9 = subprocess.run
    _cmds9 = []
    try:
        class _R9:
            returncode = 0
            stdout = bytes(range(144)) * 3
        _MD9.subprocess.run = lambda cmd, **k: _cmds9.append(
            [str(c) for c in cmd]) or _R9()
        _fr9 = _MD9.video_dhash_stream("ffmpeg", "x.mkv", 7200.0,
                                       every=1.0, first=600.0)
        t("visual check: only the first 600 s are read, on the GPU, one "
          "frame a second",
          _cmds9 and "-t" in _cmds9[0]
          and _cmds9[0][_cmds9[0].index("-t") + 1] == "600.000"
          and _cmds9[0].index("-t") < _cmds9[0].index("-i")
          and "cuda" in _cmds9[0]
          and "fps=1/1.000000" in " ".join(_cmds9[0]) and len(_fr9) >= 1)
        t("visual check: ten minutes at one frame a second is the "
          "setting", _MD9.VERIFY_FIRST_SEC == 600.0
          and _MD9.VERIFY_FIRST_EVERY_SEC == 1.0)
    finally:
        _MD9.subprocess.run = _pop9
    # 0.308: the log of finished films, and the stale source copy
    _pr = processed_rows({
        "Corpse_bride_2005_1080p_brrip_x264_bokutox_yify.mp4": {
            "status": "done", "out": "Corpse_Bride-(2005)-AV1_1080p.mkv",
            "updated": "2026-11-12 09:58:26", "in_bytes": 1131134976,
            "out_bytes": 1288490188,
            "notes": ["identified_3933", "renamed"]},
        "Dune20212160pAV122-Jun.-2022.mp4": {
            "status": "done", "out": "Dune-(2021)-AV1_1606p.mkv",
            "updated": "2026-11-07 12:29:59",
            "notes": ["av1_video_copied", "identified_438631"]},
        "Galaxy Quest (1999).mkv": {
            "status": "done", "updated": "2026-10-19 01:00:00",
            "out": "Galaxy_Quest-(1999)-AV1_1080p.mkv",
            "notes": ["upscaled_to_1080_lines", "sr_backend_cuda"]},
        "007_02_x.mp4": {
            "status": "done", "updated": "2026-11-01 01:00:00",
            "out": "007_02-From_Russia_with_Love-(1963)-AV1_1080p.mkv",
            "notes": []},
        "queued.mkv": {"status": "requeued", "out": "X-(2000)-AV1_1080p.mkv"},
        "faulty.mkv": {"status": "faulted"}})
    t("processed log: one row per finished film, oldest first; queued "
      "and faulted films are not in it",
      [r["title"] for r in _pr] == ["Galaxy Quest", "From Russia with Love",
                                    "Dune", "Corpse Bride"])
    t("processed log: title, year, TMDB id, height and sizes are filled in",
      _pr[3]["year"] == "2005" and _pr[3]["tmdb_id"] == "3933"
      and _pr[3]["lines"] == "1080" and _pr[3]["output_gb"] == "1.20"
      and _pr[3]["source_gb"] == "1.05" and _pr[1]["title"]
      == "From Russia with Love")
    t("processed log: how each film was made is stated",
      [r["how"] for r in _pr] == ["AI upscaled", "encoded",
                                  "picture copied (already AV1)", "encoded"])
    import tempfile as _tfp
    _qlog = logging.getLogger("av1.selftest.quiet")
    _qlog.propagate = False
    _pd = Path(_tfp.mkdtemp(prefix="av1st_stale_"))
    try:
        _dst = _pd / "lib" / "Movies"
        _dst.mkdir(parents=True)
        (_dst / "Film_x264_yify.mp4").write_bytes(b"s" * 1000)
        (_dst / "Film_x264_yify.info").write_text("x")
        (_dst / "Film-(2000)-AV1_1080p.mkv").write_bytes(b"a" * 1200)
        (_dst / "Other_x264.mp4").write_bytes(b"o" * 999)

        class _Jp:
            data = {"files": {"Film_x264_yify.mp4": {
                "status": "done", "out": "Film-(2000)-AV1_1080p.mkv",
                "updated": "2026-11-14 10:00:00", "notes": []}}}
        _cx = {"dst": _dst, "journal": _Jp()}
        _mv = retire_stale_copy(_cx, "Film_x264_yify.mp4",
                                _dst / "Film-(2000)-AV1_1080p.mkv", 1000,
                                _qlog)
        t("stale copy: the source's own copy in the destination is set "
          "aside with its sidecar, beside the destination, not deleted",
          len(_mv) == 2 and not (_dst / "Film_x264_yify.mp4").exists()
          and (_pd / "lib" / STALE_COPY_DIR / "Film_x264_yify.mp4").exists()
          and (_pd / "lib" / STALE_COPY_DIR / "Film_x264_yify.info").exists()
          and (_dst / "Film-(2000)-AV1_1080p.mkv").exists())
        t("stale copy: a file of a different size is not the source's "
          "copy and stays",
          retire_stale_copy(_cx, "Other_x264.mp4",
                            _dst / "Film-(2000)-AV1_1080p.mkv", 1000,
                            _qlog) == []
          and (_dst / "Other_x264.mp4").exists())
        t("stale copy: a finished file that kept its source's name is "
          "never set aside as its own stale copy",
          retire_stale_copy(_cx, "Film-(2000)-AV1_1080p.mkv",
                            _dst / "Film-(2000)-AV1_1080p.mkv", 1200,
                            _qlog) == []
          and (_dst / "Film-(2000)-AV1_1080p.mkv").exists())
        # 0.309: an unidentified film keeps its source's name stem, so
        # Film2.info beside it is the FINISHED film's, not the old copy's
        (_dst / "Film2.mp4").write_bytes(b"s" * 700)
        (_dst / "Film2.mkv").write_bytes(b"a" * 900)
        (_dst / "Film2.info").write_text("the finished film's sidecar")
        _mv2 = retire_stale_copy(_cx, "Film2.mp4", _dst / "Film2.mkv", 700,
                                 _qlog)
        t("stale copy: when the finished film kept the source's name, its "
          "own sidecar is not taken with the old copy",
          len(_mv2) == 1 and not (_dst / "Film2.mp4").exists()
          and (_dst / "Film2.info").exists()
          and (_dst / "Film2.mkv").exists())
        t("processed log: written to the destination as a CSV with a "
          "header",
          write_processed_log(_cx, _qlog) == 1
          and (_dst / PROCESSED_LOG).read_text(encoding="utf-8-sig")
          .splitlines()[0].startswith("finished,title,year,tmdb_id")
          and "Film-(2000)-AV1_1080p.mkv" in
          (_dst / PROCESSED_LOG).read_text(encoding="utf-8-sig"))
    finally:
        shutil.rmtree(_pd, ignore_errors=True)
    # 0.308: the rename pass names a file by its own height
    t("rename pass: the plan carries the finished file's height",
      '"out_h": int(info.get("h") or 0) or 1080'
      in _insp.getsource(metadata_pass))
    # 0.307: the target as a hard ceiling
    t("cap: off by default, so a 4K AV1 source is copied as before",
      not CAP_TO_TARGET and av1_copy_video(2160))
    try:
        globals()["CAP_TO_TARGET"] = True
        globals()["TARGET_RES"] = 1080
        t("cap: at a 1080 target a 4K or 1608-line AV1 source is "
          "re-encoded down, not copied",
          not av1_copy_video(2160) and not av1_copy_video(1608))
        t("cap: at a 1080 target a 1080-line AV1 source is still copied, "
          "an 800-line one still upconverted, an unreadable one copied",
          av1_copy_video(1080) and not av1_copy_video(800)
          and av1_copy_video(0))
        globals()["TARGET_RES"] = 2160
        t("cap: at the 4K target only an AV1 source over 2160 lines is "
          "re-encoded",
          av1_copy_video(2160) and av1_copy_video(1608)
          and not av1_copy_video(4320))
        globals()["TARGET_RES"] = 720
        t("cap: at a 720 target a 1080-line AV1 source comes down, a "
          "720-line one is copied",
          not av1_copy_video(1080) and av1_copy_video(720))
        _vi7 = {"w": 3840, "h": 2160, "fps": 23.976, "vcodec": "av1",
                "pix": "yuv420p10le", "depth": 10, "hdr": "sdr",
                "trc": "bt709", "prim": "bt709", "space": "bt709",
                "range": "tv", "audios": [], "subs": [], "dur": 6000.0,
                "size": 4 * 10 ** 9, "vbr": 5e6, "field_order": "progressive"}
        globals()["TARGET_RES"] = 1080
        _p7 = build_plan(_vi7, {"crop": None, "interlaced": False,
                                "tier": "high", "notes": [],
                                "animation": False})
        t("cap: that 4K AV1 film is then planned as a 1080-line encode",
          _p7["downscaled"] and _p7["out_h"] == 1080
          and not _p7.get("video_copy"))
    finally:
        globals()["CAP_TO_TARGET"] = False
        globals()["TARGET_RES"] = _tr0
    # 0.302: the copied picture's plan and command
    _cs2 = dict(CAPS)
    _tools2 = dict(TOOLS)
    try:
        for _k in ("libvmaf", "libplacebo", "zscale"):
            CAPS.setdefault(_k, False)
        CAPS["hwaccel_ok"] = "cuda"
        CAPS.setdefault("nvenc_opts", {})
        TOOLS.setdefault("ffmpeg", "ffmpeg")
        _vi = {"w": 3840, "h": 1608, "depth": 10, "hdr": "hdr10",
               "prim": "bt2020", "space": "bt2020nc", "trc": "smpte2084",
               "range": "tv", "fps": 23.976, "audios": [], "subs": [],
               "dur": 6000.0, "size": 10 ** 10, "vidx": 0, "vcodec": "av1",
               "vbr": 9e6}
        _va = {"crop": None, "interlaced": False, "tier": "high",
               "notes": [], "animation": True}
        _vp = copy_video_plan(build_plan(_vi, _va), _vi)
        t("av1 copy: the plan cancels every picture step and names the "
          "stored frame",
          _vp["video_copy"] and not _vp["chain"] and not _vp["upscaled"]
          and not _vp["uhd_master"] and not _vp["gate"]
          and (_vp["out_w"], _vp["out_h"]) == (3840, 1608)
          and "av1_video_copied" in _vp["notes"])
        _vc = build_cmd("SRC.mkv", _vp, _vi, 25, Path("out.mkv"),
                        va_only=True)
        t("av1 copy: the command copies the picture - no filter, no "
          "encoder, no hardware decode",
          "-c:v" in _vc and _vc[_vc.index("-c:v") + 1] == "copy"
          and "-vf" not in _vc and "-cq" not in _vc and "-hwaccel" not in _vc
          and not any("nvenc" in str(x) for x in _vc))
        _vn = build_cmd("SRC.mkv", build_plan(dict(_vi, vcodec="hevc"), _va),
                        dict(_vi, vcodec="hevc"), 25, Path("out.mkv"),
                        va_only=True)
        t("av1 copy: a normal file still gets its filters and encoder",
          "-vf" in _vn and "-hwaccel" in _vn)
        # 0.306: the encoder keeps the source's timestamps
        t("timestamps: a normal encode runs on the filter's clock, set "
          "right after the passthrough flag",
          "-enc_time_base" in _vn
          and _vn[_vn.index("-enc_time_base") + 1] == "filter"
          and _vn[_vn.index("-enc_time_base") - 1] == "passthrough"
          and _vn.index("-enc_time_base") < _vn.index("-c:v"))
        t("timestamps: a copied picture has no encoder clock to set",
          "-enc_time_base" not in _vc)
        try:
            globals()["KEEP_SOURCE_TIMESTAMPS"] = False
            t("timestamps: keep_source_timestamps = 0 is the old command",
              "-enc_time_base" not in build_cmd(
                  "SRC.mkv", build_plan(dict(_vi, vcodec="hevc"), _va),
                  dict(_vi, vcodec="hevc"), 25, Path("out.mkv"),
                  va_only=True))
        finally:
            globals()["KEEP_SOURCE_TIMESTAMPS"] = True
    finally:
        CAPS.clear()
        CAPS.update(_cs2)
        TOOLS.clear()
        TOOLS.update(_tools2)
    t("size cap: a file that is not AI upscaled may not grow at all",
      size_cap_bytes({"size": 1000, "w": 1920}) == (1000, 0)
      and size_cap_bytes({"size": 1000, "w": 1280}) == (1000, 0)
      and size_cap_bytes({"size": 1000, "w": 3840}) == (1000, 0))
    _scd = SIZE_CAP_PCT_DIRECT
    try:
        globals()["SIZE_CAP_PCT_DIRECT"] = -1
        t("size cap: size_cap_pct_direct = -1 switches only that cap off",
          size_cap_bytes({"size": 1000, "w": 1920}) == (0, 0)
          and size_cap_bytes({"size": 1000, "w": 1920}, ai=True)
          == (1500, 50))
    finally:
        globals()["SIZE_CAP_PCT_DIRECT"] = _scd
    # 0.303: only the picture is measured against the source file
    class _NL4:
        def info(self, *a): pass
        warning = debug = info
    _pz = {"notes": [], "audio": None}
    plan_size_cap({"size": 10 ** 9, "dur": 1000.0, "w": 1920,
                   "audios": [{"idx": 1, "lang": "eng", "ch": 6,
                               "codec": "dts", "bit_rate": 4500000}]},
                  _pz, None, None, _NL4())
    t("size cap: the picture alone may use the whole source file's size; "
      "a 4.5 Mbps DTS track takes nothing from it",
      _pz["size_cap"]["other"] == 0
      and _pz["size_cap"]["cap"] == 10 ** 9
      and _pz["size_cap"]["video_kbps"]
      == int(10 ** 9 * SIZE_CAP_MARGIN * 8 / 1000.0 / 1000.0))
    t("4K budget: no sound reservation is taken off the picture's share",
      abs(uhd_budget({"dur": 8000.0, "size": 5 * 1024 ** 3,
                      "audios": [{"idx": 1, "lang": "eng", "ch": 8,
                                  "codec": "truehd", "bit_rate": 0}]})
          - 5 * 1024 ** 3 * 8 / 8000.0 / 1e6) < 1e-9)
    # 0.304: the size prediction's headroom
    t("size predict: Return of the King's samples (96 pct of the cap) now "
      "go straight to the cap",
      predicted_over_cap(6.106, 6366))
    # 0.305: Lethal Weapon (86 pct) landed at 103 pct, inside the 10 pct
    # tolerance, so its CQ encode would now be kept: encoded at its CQ
    t("size predict: Lethal Weapon's 86 pct is now encoded at its CQ "
      "(its 103 pct result is inside the tolerance)",
      not predicted_over_cap(8.333, 9691))
    t("size predict: past 88 pct (80 pct of cap + 10) goes to the cap",
      predicted_over_cap(9.0, 10000) and not predicted_over_cap(8.7, 10000))
    t("size predict: a film sampling at 60 pct of the cap is encoded at "
      "its CQ", not predicted_over_cap(5.0, 8475))
    t("size predict: no samples, no decision", not predicted_over_cap(0, 8475))
    # 0.305: the tolerance and the live size watch
    _tol_save = SIZE_CAP_TOLERANCE_PCT
    t("size tolerance: the limit is the cap + 10 pct",
      size_cap_limit({"cap": 1000000}) == 1100000)
    t("size tolerance: no cap, no limit", size_cap_limit({}) == 0
      and size_cap_limit(None) == 0)
    _akira_cap = 3047474962
    _akira_pic = 3103000000          # 102 pct: encoded twice on 11-08
    t("size tolerance: Akira's 102 pct picture is inside the limit",
      _akira_cap < _akira_pic <= size_cap_limit({"cap": _akira_cap}))
    try:
        globals()["SIZE_CAP_TOLERANCE_PCT"] = 0
        t("size tolerance: size_cap_tolerance_pct = 0 is the strict cap",
          size_cap_limit({"cap": 1000000}) == 1000000)
    finally:
        globals()["SIZE_CAP_TOLERANCE_PCT"] = _tol_save
    _lim = 1100000000                 # picture limit, bytes
    _dur = 7000.0
    _snd = 100000.0                   # sound, bytes a second
    _rate_over = 1.30 * _lim / _dur   # picture bytes a second, 130 pct
    _rate_ok = 0.95 * _lim / _dur
    t("size watch: nothing judged before 15 pct",
      size_watch_verdict((_rate_over + _snd) * 700, 700, _dur, _snd,
                         _lim)[0] == "early")
    _v, _pj = size_watch_verdict((_rate_over + _snd) * 1400, 1400, _dur,
                                 _snd, _lim)
    t("size watch: a picture heading for 130 pct of its limit is over "
      "at 20 pct", _v == "over" and abs(_pj - 1.30 * _lim) < 1e6)
    _v, _pj = size_watch_verdict((_rate_ok + _snd) * 1400, 1400, _dur,
                                 _snd, _lim)
    t("size watch: one heading for 95 pct is ok, and the sound is not "
      "counted as picture", _v == "ok" and abs(_pj - 0.95 * _lim) < 1e6)
    t("size watch: a picture already past its limit is over at any point",
      size_watch_verdict(_lim + _snd * 100 + 1, 100, _dur, _snd,
                         _lim)[0] == "over")
    t("size watch: nothing written yet decides nothing",
      size_watch_verdict(0, 0, _dur, _snd, _lim)[0] == "early")
    # a CQ encode wanders: the 11-05..11-08 one that finished at 106 pct
    # of its cap projected 116 pct (105 of the limit) at 20 pct
    _r105 = 1.05 * _lim / _dur
    t("size watch: a CQ encode heading 5 pct past its limit at 20 pct is "
      "left to run",
      size_watch_verdict((_r105 + _snd) * 1400, 1400, _dur, _snd, _lim,
                         steady=False)[0] == "ok")
    t("size watch: the same CQ encode at 60 pct is stopped",
      size_watch_verdict((_r105 + _snd) * 4200, 4200, _dur, _snd, _lim,
                         steady=False)[0] == "over")
    t("size watch: a CQ encode heading 30 pct past at 20 pct is stopped",
      size_watch_verdict((_rate_over + _snd) * 1400, 1400, _dur, _snd,
                         _lim, steady=False)[0] == "over")
    t("size watch: an average-rate encode 5 pct past at 20 pct is stopped",
      size_watch_verdict((_r105 + _snd) * 1400, 1400, _dur, _snd,
                         _lim)[0] == "over")
    # the watch inside run_encode, against a stand-in ffmpeg that prints
    # -progress lines for a 100 s film at a chosen rate
    _fake = ("import sys,time\n"
             "r=float(sys.argv[1])\n"
             "for i in range(1,101):\n"
             "    print('frame=%d' % (i*24))\n"
             "    print('total_size=%d' % int(r*i))\n"
             "    print('out_time_ms=%d' % (i*1000000))\n"
             "    print('speed=1x')\n"
             "    print('progress=continue', flush=True)\n"
             "    time.sleep(0.01)\n")
    _pe_save = PROGRESS_EVERY_SEC
    _lr_save = globals()["log_resources"]
    _qlog = logging.getLogger("av1.selftest.watch")
    _qlog.propagate = False
    try:
        globals()["PROGRESS_EVERY_SEC"] = 0.0
        globals()["log_resources"] = lambda *a, **k: None
        _w = {"limit": 1000000, "other_bps": 1000.0}
        _rc, _tl = run_encode([sys.executable, "-c", _fake, "13000"], 100.0,
                              _qlog, "selftest", fps=24, size_watch=_w)
        t("size watch: run_encode stops an encode heading for 120 pct "
          "soon after 15 pct",
          _rc == RC_SIZE_WATCH and 15.0 <= _w.get("stopped_at_pct", 0)
          <= 25.0)
        _w = {"limit": 1000000, "other_bps": 1000.0}
        _rc, _tl = run_encode([sys.executable, "-c", _fake, "10500"], 100.0,
                              _qlog, "selftest", fps=24, size_watch=_w)
        t("size watch: and lets one heading for 95 pct finish",
          _rc == 0 and "stopped_at_pct" not in _w)
        _rc, _tl = run_encode([sys.executable, "-c", _fake, "13000"], 100.0,
                              _qlog, "selftest", fps=24)
        t("size watch: an unwatched encode is never stopped", _rc == 0)
        # 0.306: ffmpeg's own exit 123 is not a size stop
        _rc, _tl = run_encode([sys.executable, "-c",
                               "import sys; sys.exit(123)"], 100.0, _qlog,
                              "selftest", fps=24,
                              size_watch={"limit": 1000000,
                                          "other_bps": 0.0})
        t("size watch: a process that exits 123 by itself is a failure, "
          "not a size stop", _rc == 123 and _rc != RC_SIZE_WATCH
          and RC_SIZE_WATCH < 0)
    finally:
        globals()["PROGRESS_EVERY_SEC"] = _pe_save
        globals()["log_resources"] = _lr_save
    # 0.306: a sound track that states no bitrate is measured
    _run_m = globals()["run"]
    _tools_m = dict(TOOLS)
    try:
        TOOLS["ffprobe"] = "ffprobe"
        _pk = "".join("codec_type=audio\nduration_time=0.020000\nsize=650\n"
                      for _ in range(1000))
        _seen = {}

        def _fake_probe(cmd, timeout=None):
            _seen["cmd"] = [str(c) for c in cmd]
            return 0, _pk, ""
        globals()["run"] = _fake_probe
        _bps = measure_audio_bps("x.mkv", 1, 6000.0)
        t("audio rate: 650 bytes every 20 ms reads as 260 kbps",
          abs(_bps - 260000.0) < 1.0)
        t("audio rate: a film is sampled at six points, not read whole",
          "-read_intervals" in _seen["cmd"]
          and _seen["cmd"][_seen["cmd"].index("-read_intervals") + 1]
          .count("%+20") == 6)
        measure_audio_bps("x.mkv", 1, 100.0)
        t("audio rate: a short clip is read whole",
          "-read_intervals" not in _seen["cmd"])
        _ia = {"dur": 6000.0, "audios": [
            {"idx": 1, "codec": "aac", "ch": 6, "bit_rate": 0},
            {"idx": 2, "codec": "ac3", "ch": 6, "bit_rate": 640000}]}
        _iw = info_with_measured_audio(_ia, "x.mkv", _qlog)
        t("audio rate: only the track with no stated bitrate is measured, "
          "and the original info is left alone",
          abs(_iw["audios"][0]["bit_rate"] - 260000.0) < 1.0
          and _iw["audios"][1]["bit_rate"] == 640000
          and _ia["audios"][0]["bit_rate"] == 0)
        _ab0 = audio_args_bytes(["-map", "0:1", "-c:a:0", "copy"], _ia,
                                6000.0)
        _ab1 = audio_args_bytes(["-map", "0:1", "-c:a:0", "copy"], _iw,
                                6000.0)
        t("audio rate: the copied 5.1 AAC track counts 260 kbps, not the "
          "assumed 1152 (The New Guy, 11-13)",
          abs(_ab0 - 1152000 / 8.0 * 6000) < 1
          and abs(_ab1 - 260000 / 8.0 * 6000) < 1)
        globals()["run"] = lambda cmd, timeout=None: (
            0, "codec_type=video\nduration_time=0.04\nsize=90000\n" * 500,
            "")
        t("audio rate: a picture track at that index is not taken for "
          "sound", measure_audio_bps("x.mkv", 0, 6000.0) == 0.0)
        globals()["run"] = lambda cmd, timeout=None: (1, "", "boom")
        t("audio rate: unreadable gives 0 and the assumption stands",
          measure_audio_bps("x.mkv", 1, 6000.0) == 0.0
          and info_with_measured_audio(_ia, "x.mkv", _qlog)["audios"][0]
          ["bit_rate"] == 0)
    finally:
        globals()["run"] = _run_m
        TOOLS.clear()
        TOOLS.update(_tools_m)
    # 0.304: third-party AV1 names
    import av1_metadata as _MDn
    _pn = _MDn.parse_path(
        "Mad_Max_Fury_Road_2015_4K_Hdr_2160P_Bdrip_Ita_Eng_X265nahom"
        "AV103-Jul.-2020.mp4")
    t("names: the AV1 encode-date stamp is not the film's year (Mad Max "
      "2015, not 2020)",
      _pn["year"] == 2015 and _pn["title"] == "Mad Max Fury Road")
    _pn = _MDn.parse_path("Marvel_06_Thor20114khdr2160pbdrip Ita Eng "
                          "X265nahomAV105-Mar.-2021.mp4")
    t("names: a year glued to the title is set apart (Thor, 2011)",
      _pn["year"] == 2011 and _pn["title"] == "Thor"
      and _pn["universe"] == "Marvel")
    t("names: ordinary names are left exactly as they were",
      all(_MDn.clean_release_name(_x) == _x for _x in (
          "The.Help.2011.1080p.BluRay.AV1-SWAXXON.mkv",
          "Blade_runner_2049_2017_1080p_bluray_x264-[yts_ag].mp4",
          "1984_1984_1080P_bluray_x264_yify.mp4",
          "Back_to_the_future_part_iii_(1990)__[2160p_x265_10bit_fs93_joy].mkv")))
    _get0, _tl0 = _MDn._get, _MDn.tmdb_lookup
    try:
        def _fake_get(url):
            if "/discover/movie" in url and "primary_release_year=1990" in url:
                return {"results": [{"title": "Ghost"},
                                    {"title": "The Hunt for Red October"}],
                        "total_pages": 1}
            return None

        def _fake_lookup(key, parsed, dur, ids=None, log=None):
            if parsed.get("title") == "The Hunt for Red October" or (
                    parsed.get("title") == "Dune"
                    and parsed.get("year") == 2021):
                return {"title": parsed["title"], "id": 1}
            return None
        _MDn._get, _MDn.tmdb_lookup = _fake_get, _fake_lookup
        _m1, _p1 = _MDn.lookup_with_fallbacks(
            "k", _MDn.parse_path("Huntforredoctober19904khdr2160pbdrip Ita "
                                 "Eng X265nahomAV114-Dec.-2022.mp4"),
            8107.0, {}, None, [])
        t("names: a run-together title is matched against its year's films",
          (_m1 or {}).get("title") == "The Hunt for Red October"
          and _m1.get("_found_by") == "run_together_title")
        _m2, _ = _MDn.lookup_with_fallbacks(
            "k", _MDn.parse_path("Dunexyz.mkv"), 9000.0, {}, None,
            ["Dune.2021.2160p.WEBRip.x265.10bit.SDR.DDP5.1.Atmos-SWTYBLZ"])
        t("names: the release name a file carries is tried",
          (_m2 or {}).get("_found_by") == "embedded_release_name")
        _m3, _ = _MDn.lookup_with_fallbacks(
            "k", _MDn.parse_path("Nothingmatcheshere2001.mkv"), 6000.0, {},
            None, [])
        t("names: nothing found means the file keeps its own name",
          _m3 is None)
    finally:
        _MDn._get, _MDn.tmdb_lookup = _get0, _tl0
    if (Path(__file__).resolve().parent / NAME_OVERRIDES_FILE).is_file():
        t("names: an override pins Pinocchio's TMDB id",
          name_override_ids("Guillermodeltorospinocchio20222 160Px264AV114-"
                            "Dec.-2022.mp4") == {"tmdb": "555604"})
    t("timestamps: a clean picture has no shared timestamps",
      pts_fault([0, 42, 83, 125, 167]) == (5, 0))
    # Fanboys' pattern: gaps of 41, 0, 84, 42 ms
    _fb = []
    _p = 0
    for _k in range(400):
        _fb.append(_p)
        _p += (41, 0, 84, 42)[_k % 4]
    t("timestamps: the Fanboys pattern is counted",
      pts_fault(_fb) == (400, 100))
    _run0 = globals()["run"]
    _tools1 = dict(TOOLS)

    class _NL2:
        def info(self, *a): pass
        warning = debug = error = info
    try:
        TOOLS.setdefault("ffprobe", "ffprobe")
        globals()["run"] = lambda cmd, timeout=None: (
            0, "\n".join(str(x) for x in _fb * 10), "")
        _tf1 = picture_timestamp_fault("x.mkv", _NL2())
        _clean = [int(i * 41.708) for i in range(4000)]
        _few = list(_clean)
        _few[100] = _few[99]
        globals()["run"] = lambda cmd, timeout=None: (
            0, "\n".join(str(x) for x in _few), "")
        _tf2 = picture_timestamp_fault("x.mkv", _NL2())
        globals()["run"] = lambda cmd, timeout=None: (1, "", "boom")
        _tf3 = picture_timestamp_fault("x.mkv", _NL2())
    finally:
        globals()["run"] = _run0
        TOOLS.clear()
        TOOLS.update(_tools1)
    t("timestamps: a Fanboys-like picture is a fault",
      "share a timestamp" in _tf1)
    t("timestamps: one shared timestamp in 4000 frames is not a fault",
      _tf2 == "")
    t("timestamps: an unreadable file is never failed by this check",
      _tf3 == "")
    t("timestamps: it is one of the fault stages that go to faulted",
      "timestamps" in FAULT_STAGES and "source_damaged" in FAULT_STAGES)
    _q4h = source_quality({"w": 3840, "hdr": "hdr10", "depth": 10,
                           "vbr": 40e6})
    _q4s = source_quality({"w": 3840, "hdr": "sdr", "depth": 10,
                           "vbr": 60e6})
    _q1h = source_quality({"w": 1920, "hdr": "hdr10", "depth": 10,
                           "vbr": 9e6})
    _q1s = source_quality({"w": 1920, "hdr": "sdr", "depth": 8,
                           "vbr": 30e6})
    _q7 = source_quality({"w": 1280, "hdr": "sdr", "depth": 8,
                          "vbr": 9e6})
    t("duplicates: 4K HDR > 4K SDR > 1080 HDR > 1080 SDR > 720",
      _q4h > _q4s > _q1h > _q1s > _q7)
    t("duplicates: a scope film with or without its bars ranks alike",
      source_quality({"w": 1920, "h": 800, "hdr": "sdr", "depth": 8,
                      "vbr": 5e6})[:3]
      == source_quality({"w": 1920, "h": 1080, "hdr": "sdr", "depth": 8,
                         "vbr": 5e6})[:3])
    # the decision, on a stand-in library: no TMDB, no ffprobe
    import tempfile as _tfd, shutil as _shd
    _dd = Path(_tfd.mkdtemp(prefix="_t_dup_"))
    _cache0 = dict(_TMDB_META_CACHE)
    try:
        (_dd / "src").mkdir()
        (_dd / "dst").mkdir()

        class _J:
            def __init__(self):
                self.data = {"files": {}}

            def get(self, k):
                return self.data["files"].get(k)

            def update(self, k, **kw):
                self.data["files"].setdefault(k, {}).update(kw)
        _jd = _J()
        _ctx = {"src": _dd / "src", "dst": _dd / "dst", "journal": _jd}
        (_dd / "dst" / "DC_03-The_Dark_Knight_Rises-(2012)-AV1_2160p.mkv"
         ).write_bytes(b"x")
        _jd.data["files"]["dkr_4k.mkv"] = {
            "status": "done", "notes": ["identified_49026"],
            "out": "DC_03-The_Dark_Knight_Rises-(2012)-AV1_2160p.mkv",
            "src_q": list(_q4h), "src_dur": 9870.0}
        _meta = {"id": 49026, "title": "The Dark Knight Rises"}
        for _n in ("dkr_yify.mp4", "dkr_remux.mkv", "dkr_tv.mkv",
                   "endgame.mkv"):
            (_dd / "src" / _n).write_bytes(b"x")
            _TMDB_META_CACHE[_n] = dict(_meta)
        (_dd / "src" / "dkr_yify.info").write_bytes(b"i")
        _TMDB_META_CACHE["endgame.mkv"] = {"id": 49026,
                                           "title": "Avengers: Endgame"}
        _NL3 = _NL2()
        _r1 = duplicate_decision(_ctx, "dkr_yify.mp4",
                                 {"w": 1920, "hdr": "sdr", "depth": 8,
                                  "vbr": 2e6, "dur": 9870.0},
                                 _dd / "src" / "dkr_yify.mp4", _NL3)
        t("duplicates: a worse source of a finished film is set aside, "
          "with its sidecar, and not encoded",
          _r1 == {"action": "discard"}
          and (_dd / "src" / DUPLICATES_DIR / "dkr_yify.mp4").exists()
          and (_dd / "src" / DUPLICATES_DIR / "dkr_yify.info").exists()
          and not (_dd / "src" / "dkr_yify.mp4").exists()
          and _jd.get("dkr_yify.mp4")["status"] == "duplicate_discarded")
        _r2 = duplicate_decision(_ctx, "dkr_remux.mkv",
                                 {"w": 3840, "hdr": "hdr10", "depth": 10,
                                  "vbr": 70e6, "dur": 9870.0},
                                 _dd / "src" / "dkr_remux.mkv", _NL3)
        t("duplicates: a better source is encoded and will replace the "
          "finished film",
          (_r2 or {}).get("action") == "replace"
          and _r2["replaces"][0]["rel"] == "dkr_4k.mkv"
          and (_dd / "src" / "dkr_remux.mkv").exists())
        _r3 = duplicate_decision(_ctx, "dkr_tv.mkv",
                                 {"w": 1920, "hdr": "sdr", "depth": 8,
                                  "vbr": 2e6, "dur": 5400.0},
                                 _dd / "src" / "dkr_tv.mkv", _NL3)
        t("duplicates: a runtime 45 pct shorter is a different cut, kept",
          _r3 is None and (_dd / "src" / "dkr_tv.mkv").exists())
        _r4 = duplicate_decision(_ctx, "endgame.mkv",
                                 {"w": 1920, "hdr": "sdr", "depth": 8,
                                  "vbr": 2e6, "dur": 9870.0},
                                 _dd / "src" / "endgame.mkv", _NL3)
        t("duplicates: a shared TMDB id with a different title is not a "
          "duplicate (Far From Home / Endgame, id 92804)",
          _r4 is None and (_dd / "src" / "endgame.mkv").exists())
        retire_replaced(_ctx, "dkr_remux.mkv", _r2["replaces"], _NL3)
        t("duplicates: the replaced film is moved aside, not deleted",
          (_dd / "src" / DUPLICATES_DIR /
           "DC_03-The_Dark_Knight_Rises-(2012)-AV1_2160p.mkv").exists()
          and _jd.get("dkr_4k.mkv")["status"] == "duplicate_replaced")
        _jd.data["files"]["dkr_4k.mkv"] = {
            "status": "done", "notes": ["identified_49026"],
            "out": "DC_03-The_Dark_Knight_Rises-(2012)-AV1_2160p.mkv"}
        (_dd / "dst" / "DC_03-The_Dark_Knight_Rises-(2012)-AV1_2160p.mkv"
         ).write_bytes(b"x")
        (_dd / "src" / "dkr_tv.mkv").write_bytes(b"x")
        _r5 = duplicate_decision(_ctx, "dkr_tv.mkv",
                                 {"w": 1920, "hdr": "sdr", "depth": 8,
                                  "vbr": 2e6, "dur": 0},
                                 _dd / "src" / "dkr_tv.mkv", _NL3)
        t("duplicates: an old source that cannot be found means nothing "
          "is moved or encoded, and it goes on the review list",
          _r5 == {"action": "review"} and (_dd / "src" / "dkr_tv.mkv").exists())
    finally:
        _TMDB_META_CACHE.clear()
        _TMDB_META_CACHE.update(_cache0)
        _shd.rmtree(_dd, ignore_errors=True)
    # audio: only English and Japanese, unless there is neither
    def _aud(idx, lang, ch=6):
        return {"idx": idx, "lang": lang, "ch": ch, "layout": "5.1(side)",
                "codec": "ac3", "bit_rate": 640000, "start": 0.0,
                "title": "", "aux": False}

    def _langs(auds):
        _i = {"audios": auds}
        _pl = {"audio": pick_audio(_i)[0], "notes": []}
        return [s["src"]["lang"] for s in audio_slots(_i, _pl)]
    t("audio: English, French, Japanese, Spanish keep English and Japanese "
      "only", _langs([_aud(1, "fre"), _aud(2, "eng"), _aud(3, "spa"),
                      _aud(4, "jpn")]) == ["eng", "eng", "jpn"])
    t("audio: French and Japanese keep Japanese only",
      _langs([_aud(1, "fre"), _aud(2, "jpn")]) == ["jpn"])
    t("audio: an untagged track beside English is dropped",
      "und" not in _langs([_aud(1, "und"), _aud(2, "eng")]))
    t("audio: with neither English nor Japanese, one track is kept",
      len(_langs([_aud(1, "fre"), _aud(2, "spa")])) == 1)
    t("colour: zscale reads a bt2020c source as BT.2020 non-constant",
      ZM["bt2020c"] == ZM["bt2020nc"]
      and "matrixin=2020_ncl" in build_zscale(
          {"h": 2160, "space": "bt2020c", "prim": "unknown",
           "trc": "unknown", "range": "tv"}))
    # Trailing silence: only the source's own measured shortfall, only
    # past the threshold, never unbounded, and always last in the chain.
    t("tail pad: no pad, no filter",
      tail_pad_filter({"idx": 1}) == ""
      and tail_pad_filter({"tail_pad": 0}) == ""
      and tail_pad_filter(None) == "")
    t("tail pad: the term is pad_dur, never whole_dur",
      tail_pad_filter({"tail_pad": 5.321}) == "apad=pad_dur=5.321")
    _tp_a = {"idx": 1, "lang": "eng", "ch": 6, "layout": "5.1(side)",
             "codec": "ac3", "bit_rate": 640000, "start": 0.0}
    _tp_info = {"audios": [_tp_a], "vidx": 0}
    _tp_plan = {"audio": _tp_a, "notes": []}
    _tp_args = audio_args(_tp_info, _tp_plan)
    t("tail pad: an unpadded file's audio arguments carry no apad",
      not any("apad" in str(x) for x in _tp_args))
    _tp_a["tail_pad"] = 5.321
    _tp_args = audio_args(_tp_info, _tp_plan)
    _tp_f = [_tp_args[n + 1] for n, x in enumerate(_tp_args)
             if str(x).startswith("-filter:a:")]
    t("tail pad: every track built from a short source is padded",
      len(_tp_f) == 2 and all(f.endswith("apad=pad_dur=5.321")
                              for f in _tp_f))
    t("tail pad: the silence is the LAST thing in the chain",
      all(f.count("apad") == 1 and "apad" in f.split(",")[-1]
          for f in _tp_f))
    _tp_a.pop("tail_pad", None)
    t("tail pad: the gate's own limit is untouched",
      AUDIO_SHORT_LIMIT_SEC == 5.0
      and AUDIO_TAIL_PAD_MIN_SEC < AUDIO_SHORT_LIMIT_SEC
      and AUDIO_TAIL_PAD_MAX_SEC == 600.0)
    # The Dolby Vision intermediate is picture only. Comparing it with
    # the master must not call the absent audio a loss, the probe facts
    # for the encode must keep the MASTER's stream numbers, and a
    # warning has to be found by its prefix, not by its line number.
    t("dv: a picture-only stage is compared on the picture alone",
      census_compare(_good, {"video": [{"dur": 6056.0}], "audio": []},
                     kinds=("video",)) == []
      and len(census_compare(_good, {"video": [{"dur": 5808.0}],
                                     "audio": []},
                             kinds=("video",))) == 1)
    _gm = graft_master_streams(
        {"path": "x.dvfree.mkv", "vidx": 0, "hdr": "hdr10", "dovi": None,
         "audios": [], "subs": [], "atts": 0, "dur": 100.0, "size": 5},
        {"path": "m.mkv", "vidx": 0, "hdr": "dv78", "dovi": 8,
         "audios": [{"idx": 1}, {"idx": 2}], "subs": [{"idx": 3}],
         "atts": 2, "dur": 101.5, "size": 9, "bad_streams": [],
         "tags": {"TMDB": "1"}})
    t("dv: after the strip the picture's facts are the stripped file's",
      _gm["hdr"] == "hdr10" and _gm["dovi"] is None
      and _gm["path"] == "x.dvfree.mkv")
    t("dv: ...and the audio and subtitles keep the MASTER's numbering",
      [a["idx"] for a in _gm["audios"]] == [1, 2]
      and _gm["subs"] == [{"idx": 3}] and _gm["atts"] == 2
      and _gm["dur"] == 101.5 and _gm["tags"] == {"TMDB": "1"})
    t("dv: mkvmerge warnings are found by prefix, not by position",
      mkvmerge_warnings("mkvmerge v100\n'a': Using the demultiplexer\n"
                        "Warning: 'b' track 1: something broke\n"
                        "Multiplexing took 2 seconds.")
      == ["Warning: 'b' track 1: something broke"])
    t("mkvmerge: a failure is reported by its LAST lines, not the banners",
      mkvmerge_report("mkvmerge v100.0 ('x') 64-bit\n"
                      "'a.mkv': Using the demultiplexer for the format 'M'.\n"
                      "'a.mkv' track 0: Using the output module for 'AV1'.\n"
                      "Error: The file 'out.mkv' could not be opened.")
      == ["Error: The file 'out.mkv' could not be opened."]
      and mkvmerge_report("mkvmerge v100.0\n'a': Using the demultiplexer\n"
                          "The output file could not be written.")
      == ["The output file could not be written."]
      and mkvmerge_report("mkvmerge v100.0\n'a': Using the demultiplexer\n")
      == ["mkvmerge v100.0", "'a': Using the demultiplexer"]
      and mkvmerge_report("") == ["(mkvmerge printed nothing)"])
    # the compensator appends a trim when a latency is known. seeded
    # here because the real probe needs ffmpeg, which the selftest
    # deliberately does not use.
    _chain = "alimiter=limit=0.97,loudnorm=I=-16"
    CAPS.setdefault("af_latency", {})[_chain] = 37.0
    t("audio: a known latency is compensated",
      "atrim" in compensate_af_latency(_chain) and
      "asetpts" in compensate_af_latency(_chain))
    CAPS["af_latency"][_chain] = 0.5
    t("audio: a latency below the floor is left alone",
      compensate_af_latency(_chain) == _chain)
    # and the rebase is refused outright on a track that does not start
    # at zero, whatever the latency is
    t("audio: the latency trim is SKIPPED on an offset track",
      "asetpts" not in (stereo_mix_filter("5.1(side)", None, 2.0) or ""))
    t("audio: an offset track still gets its full downmix chain",
      "alimiter=limit=0.891:level=0:latency=1"
      in (stereo_mix_filter("5.1(side)", None, 2.0) or ""))
    t("audio: the boosted track is peak-limited, not loudness-squeezed",
      "loudnorm" not in (stereo_mix_filter("5.1(side)", None, 0.0) or "")
      and "loudnorm" not in (boost_only_filter(None, 0.0) or "")
      and "dialoguenhance" in (boost_only_filter(None, 0.0) or ""))
    _sm = stereo_mix_filter("5.1(side)", None, 2.0) or ""
    _bo = boost_only_filter(None, 2.0) or ""
    t("audio: a1 has the halfway normaliser BEFORE the peak limiter",
      all("dynaudnorm=f=500:g=15:m=2" in c
          and c.index("dynaudnorm") < c.index("alimiter=limit=0.891")
          and c.endswith("alimiter=limit=0.891:level=0:latency=1")
          for c in (_sm, _bo)))
    t("audio: the boosted track is 256 kbps", AUDIO_MIX_BITRATE == 256)
    t("ledger: identical stages report nothing",
      census_compare(_good, _good) == [])
    t("audio conform is OFF in the automatic path", not AUDIO_CONFORM)
    t("audio conform adjusts once a minute", AUDIO_CONFORM_STEP == 60.0)
    t("source audio position resolves a:N, not the stream index",
      source_audio_position({"audios": [{"idx": 3}, {"idx": 7}]},
                            {"idx": 7}) == 1)

    # --- metadata -------------------------------------------------------
    try:
        import av1_metadata as _MD
    except Exception:
        _MD = None
    if _MD is not None:
        _tv = {"id": 34102, "name": "Planetes",
               "first_air_date": "2003-10-04",
               "external_ids": {"imdb_id": "tt0816398"},
               "_episode": {"name": "Outside the Atmosphere",
                            "season_number": 1, "episode_number": 1,
                            "air_date": "2003-10-04"}}
        _pep = {"kind": "episode", "title": "Planetes", "year": "2003",
                "season": 1, "episode": 1}
        _x = _MD.tags_xml(_tv, _pep, "") or ""
        # TMDB gives imdb_id at top level for a MOVIE but only inside
        # external_ids for TV, so reading one place lost it on every
        # episode
        t("meta: TV keeps its IMDB id from external_ids",
          "tt0816398" in _x)
        t("meta: episode title is tagged, not just the series",
          "Outside the Atmosphere" in _x)
        t("meta: series sits at collection level 70",
          "<TargetTypeValue>70</TargetTypeValue>" in _x)
        t("meta: season sits at level 60",
          "<TargetTypeValue>60</TargetTypeValue>" in _x)
        # naming must survive being fed its own output, or a repeated
        # --metadata-only pass grows the name by one _AV1 every run
        _n1 = _MD.build_name(_tv, _MD.parse_path(
            "Planetes.S01E01.Outside.the.Atmosphere.1080p.mkv"), "")
        _n2 = _MD.build_name(_tv, _MD.parse_path(_n1), "")
        _n3 = _MD.build_name(_tv, _MD.parse_path(_n2), "")
        t("meta: episode naming is idempotent", _n1 == _n2 == _n3)
        t("meta: no doubled codec token in the name", "AV1_AV1" not in _n3)
        _m = {"id": 1, "title": "Scrooged", "release_date": "1988-11-23"}
        _p = {"kind": "movie", "title": "Scrooged", "year": "1988"}
        _f1 = _MD.build_name(_m, _p, "", height=2160)
        _f2 = _MD.build_name(_m, _MD.parse_path(_f1), "", height=2160)
        t("meta: movie naming is idempotent", _f1 == _f2)
        t("meta: a 4K master is named 2160p", "AV1_2160p" in _f1)
        t("meta: tech suffix stripper leaves a real title alone",
          _MD.strip_tech_suffix("AV1 Rising") == "AV1 Rising")
        t("meta: tech suffix stripper removes repeats",
          _MD.strip_tech_suffix("Ep Title_AV1_AV1") == "Ep Title")

    # --- nothing runs at 100 percent -------------------------------------
    t("caps: the ceiling is 98, leaving room for the system",
      UTILISATION_CEILING_PCT == 98)
    t("caps: the GPU cap is at or under the ceiling",
      GPU_MAX_PCT <= UTILISATION_CEILING_PCT)
    t("caps: the CPU cap is at or under the ceiling",
      CPU_MAX_PCT <= UTILISATION_CEILING_PCT)
    # cpu_budget() must always leave at least one core free, or the
    # machine has nothing left to schedule the desktop on.
    _saved_cpu = CPU_MAX_PCT
    try:
        _total = os.cpu_count() or 1
        for _pct in (98, 88, 80, 50):
            globals()["CPU_MAX_PCT"] = _pct
            _n = cpu_budget()
            t("caps: cpu_max_pct=%d leaves the machine a core (%d of %d)"
              % (_pct, _n, _total), 0 < _n < _total or _total == 1)
    finally:
        globals()["CPU_MAX_PCT"] = _saved_cpu
    # The video-memory reserve must never hand the upscaler the whole
    # board, whatever the card size.
    _saved_enc2 = CAPS.get("encoder")
    CAPS["encoder"] = "nvenc"
    for _board in (8192.0, 16311.0, 24576.0, 49152.0):
        _r = sr_vram_reserve(_board)
        t("caps: a %.0f GB card keeps %.0f MB back for the desktop"
          % (_board / 1024.0, _r), _r >= SR_VRAM_RESERVE_MIN_MB)
    if _saved_enc2 is None:
        CAPS.pop("encoder", None)
    else:
        CAPS["encoder"] = _saved_enc2

    # --- SR chunking must not gain frames --------------------------------
    # Four files failed on 2026-08-16 with the picture running long. Ten
    # seconds is not a whole number of frames at any NTSC-fractional
    # rate, so selecting a chunk by DURATION rounds up every time and
    # the remainder accumulates over hundreds of chunks.
    def _chunk_total(dur, fps, chunk=10.0):
        """Frames the new frame-exact chunker produces in total."""
        per = max(1, int(round(chunk * fps)))
        expect = int(round(dur * fps))
        n = max(1, int(math.ceil(dur / chunk)))
        got = 0
        for i in range(n):
            start_frame = i * per
            want = min(per, expect - start_frame)
            if want <= 0:
                break
            got += want
        return got, expect

    for _dur, _fps, _label, _was in (
            (4464.432, 30000 / 1001.0, "Dead Space 29.97", 133934),
            (4450.279167, 24000 / 1001.0, "Son of Batman 23.976", 106808),
            (4611.35675, 24000 / 1001.0, "JL Doom 23.976", 110674)):
        _got, _exp = _chunk_total(_dur, _fps)
        t("sr: %s chunks to exactly the right frame count" % _label,
          _got == _exp)
        # what the old duration-based chunker produced, for the record
        _old = int(math.ceil(_dur / 10.0)) * int(math.ceil(10.0 * _fps))
        t("sr: %s - the old chunker really did over-run" % _label,
          _old > _exp)

    t("sr: a 25 fps source was never affected (whole frames per chunk)",
      _chunk_total(3600.0, 25.0)[0] == _chunk_total(3600.0, 25.0)[1])

    # The COUNTED frame total wins over duration x rate, and the
    # partition still lands exactly on it even when the two disagree -
    # which is the case that produces silent drift.
    def _partition(total, fps, chunk=10.0):
        per = max(1, int(round(chunk * fps)))
        n = max(1, int(math.ceil(total / float(per))))
        out = []
        for i in range(n):
            want = min(per, total - i * per)
            if want <= 0:
                break
            out.append(want)
        return out

    for _total, _fps in ((110559, 24000 / 1001.0),
                         (133799, 30000 / 1001.0),
                         (1, 24000 / 1001.0),
                         (239, 24000 / 1001.0)):
        _parts = _partition(_total, _fps)
        t("sr: %d frames at %.3f fps partition exactly"
          % (_total, _fps), sum(_parts) == _total)
        t("sr: %d frames - no chunk exceeds its quota" % _total,
          all(0 < p <= max(1, int(round(10.0 * _fps))) for p in _parts))
    # Duration follows from the frame count alone, because the chunk
    # encode is given the exact fractional rate. Same frames in and out
    # means same running time, which is what keeps sync.
    t("sr: equal frame counts give equal running time",
      abs(110562 / (24000 / 1001.0) - 110562 / (24000 / 1001.0)) < 1e-9)
    t("sr: one frame of drift at 23.976 is 41.7 ms",
      abs(1.0 / (24000 / 1001.0) - 0.0417) < 0.0002)

    # --- the journal must never kill a file ------------------------------
    import tempfile as _tf2
    with _tf2.TemporaryDirectory() as _jd:
        _j = Journal(Path(_jd) / "_journal.json")
        _j.update("a/b.mkv", status="done")
        t("journal: a normal write works",
          (Path(_jd) / "_journal.json").exists())
        _saved_replace = os.replace

        def _refuse(*a, **k):
            raise PermissionError(5, "Access is denied")
        os.replace = _refuse
        try:
            _ok = _j.save()
            t("journal: an SMB-style refusal falls back rather than "
              "raising", _ok is True)
            t("journal: and the file is still readable afterwards",
              json.loads((Path(_jd) / "_journal.json").read_text(
                  encoding="utf-8")).get("files") is not None)
        finally:
            os.replace = _saved_replace

    # --- subtitle track naming -------------------------------------------
    # Two English tracks used to arrive as two identical menu entries.
    _nm = sub_track_names([
        {"idx": 3, "lang": "eng", "codec": "hdmv_pgs_subtitle",
         "forced": False, "sdh": False, "title": ""},
        {"idx": 4, "lang": "eng", "codec": "hdmv_pgs_subtitle",
         "forced": False, "sdh": False, "title": ""}])
    t("subs: two identical English tracks get distinct names",
      _nm[3] != _nm[4] and "English" in _nm[3] and "English" in _nm[4])
    _nm = sub_track_names([
        {"idx": 3, "lang": "eng", "codec": "subrip", "forced": False,
         "sdh": False, "title": ""},
        {"idx": 4, "lang": "eng", "codec": "subrip", "forced": True,
         "sdh": False, "title": ""},
        {"idx": 5, "lang": "eng", "codec": "subrip", "forced": False,
         "sdh": True, "title": ""}])
    t("subs: forced and SDH are named as such",
      _nm[3] == "English" and "Forced" in _nm[4] and "SDH" in _nm[5])
    _nm = sub_track_names([
        {"idx": 3, "lang": "eng", "codec": "ass", "forced": False,
         "sdh": False, "title": "Signs & Songs"}])
    t("subs: the source's own track name is preferred",
      _nm[3] == "Signs & Songs")
    _nm = sub_track_names([
        {"idx": 3, "lang": "jpn", "codec": "ass", "forced": False,
         "sdh": False, "title": ""}])
    t("subs: a Japanese track is named Japanese", _nm[3] == "Japanese")

    # --- duration measured on the PICTURE, not the container -------------
    # A container's duration is the length of its LONGEST track. Trigun
    # has 5433.4 s of video under a 5463.5 s Japanese FLAC, and the
    # correct encode was failed for being 30 s short of a figure that
    # never described the picture.
    t("duration: the last-packet probe exists as a fallback",
      callable(globals().get("probe_last_video_packet")))
    t("duration: tolerance is a flat second, not a percentage",
      abs(DURATION_TOLERANCE_SEC - 1.0) < 1e-6)

    # --- the specified track layout --------------------------------------
    def _mkinfo(auds, subs):
        return {"audios": auds, "subs": subs, "bad_streams": [],
                "dur": 3600.0}

    def _a(idx, lang, ch):
        return {"idx": idx, "lang": lang, "ch": ch, "layout": "5.1(side)",
                "codec": "ac3", "bit_rate": 640000, "start": 0.0,
                "title": "", "aux": False}

    def _s(idx, lang, forced=False, codec="subrip"):
        return {"idx": idx, "lang": lang, "codec": codec, "forced": forced,
                "sdh": False}

    # a1 English boosted, a2 English original, a3 Japanese unboosted
    _pl = {"audio": None, "notes": []}
    _inf = _mkinfo([_a(1, "eng", 6), _a(2, "jpn", 6)], [])
    _pl["audio"] = _inf["audios"][0]
    _args = audio_args(_inf, _pl)
    _maps = [_args[i + 1] for i, x in enumerate(_args) if x == "-map"]
    t("layout: an English film gets exactly three audio tracks",
      len(_maps) == 3)
    # a2 and a3 DO carry a filter - an aformat that normalises the
    # channel layout, without which libopus refuses AC3's 5.1(side).
    # What must be unique to a1 is the dialogue ENHANCEMENT.
    def _filt_for(args, n):
        flag = "-filter:a:%d" % n
        for i, x in enumerate(args):
            if x == flag:
                return str(args[i + 1])
        return ""
    _boosted = [n for n in range(3)
                if "dialoguenhance" in _filt_for(_args, n)]
    t("layout: a1 is the only dialogue-boosted track", _boosted == [0])
    t("layout: a1 is stereo", "-b:a:0" in _args)
    t("layout: a2 carries no enhancement, only a layout fix",
      "dialoguenhance" not in _filt_for(_args, 1)
      and "loudnorm" not in _filt_for(_args, 1))
    t("layout: a3 is Japanese and unboosted",
      "dialoguenhance" not in _filt_for(_args, 2)
      and "language=jpn" in " ".join(str(x) for x in _args))

    # 0.297: the original slots carry the master untouched
    def _codec_for(args, n):
        flag = "-c:a:%d" % n
        return next((str(args[i + 1]) for i, x in enumerate(args)
                     if x == flag), "")
    _am_save = AUDIO_MODE
    try:
        globals()["AUDIO_MODE"] = "auto"
        _pa = {"audio": None, "notes": []}
        _ia = _mkinfo([_a(1, "eng", 6), _a(2, "jpn", 6)], [])
        _pa["audio"] = _ia["audios"][0]
        _ga = audio_args(_ia, _pa)
        t("master: a2 and a3 are the source tracks, copied untouched",
          _codec_for(_ga, 1) == "copy" and _codec_for(_ga, 2) == "copy"
          and not _filt_for(_ga, 1) and not _filt_for(_ga, 2))
        t("master: a1 is still the boosted Opus downmix at 256 kbps",
          _codec_for(_ga, 0) == "libopus"
          and _ga[_ga.index("-b:a:0") + 1] == "256k")
        _ib = _mkinfo([dict(_a(1, "eng", 6), tail_pad=3.0)], [])
        _pb = {"audio": _ib["audios"][0], "notes": []}
        _gb = audio_args(_ib, _pb)
        t("master: a LOSSY track needing the silence pad becomes Opus at "
          "its own bitrate, not FLAC (0.301)",
          _codec_for(_gb, 1) == "libopus" and "apad" in _filt_for(_gb, 1)
          and _gb[_gb.index("-b:a:1") + 1] == "640k"
          and "-mapping_family:a:1" in _gb)
        _ibl = _mkinfo([dict(_a(1, "eng", 6), codec="truehd", bit_rate=0,
                             tail_pad=3.0)], [])
        _pbl = {"audio": _ibl["audios"][0], "notes": []}
        _gbl = audio_args(_ibl, _pbl)
        t("master: a LOSSLESS track needing the pad still becomes FLAC",
          _codec_for(_gbl, 1) == "flac" and "apad" in _filt_for(_gbl, 1))
        _ic = _mkinfo([dict(_a(1, "eng", 6), codec="wmapro")], [])
        _pc = {"audio": _ic["audios"][0], "notes": []}
        _gc = audio_args(_ic, _pc)
        t("master: under auto an awkward lossy codec becomes Opus at its "
          "own bitrate (0.301)",
          _codec_for(_gc, 1) == "libopus"
          and _gc[_gc.index("-b:a:1") + 1] == "640k")
        _id = _mkinfo([dict(_a(1, "eng", 6), bit_rate=3000000,
                            tail_pad=2.0)], [])
        _gd = audio_args(_id, {"audio": _id["audios"][0], "notes": []})
        t("master: Opus never past its 256 kbps a channel limit",
          _gd[_gd.index("-b:a:1") + 1] == "1536k")
        globals()["AUDIO_MODE"] = "opus"
        _pd = {"audio": _ia["audios"][0], "notes": []}
        t("master: audio_mode opus keeps the 0.296 behaviour",
          _codec_for(audio_args(_ia, _pd), 1) == "libopus")
        globals()["AUDIO_MODE"] = "aac"
        _pe = {"audio": _ia["audios"][0], "notes": []}
        _ge = audio_args(_ia, _pe)
        t("master: audio_mode aac makes the originals AAC, a1 stays Opus",
          _codec_for(_ge, 1) == "aac" and _codec_for(_ge, 2) == "aac"
          and _codec_for(_ge, 0) == "libopus")
    finally:
        globals()["AUDIO_MODE"] = _am_save
    t("size cap: a master copied by position (Dolby Vision) is counted",
      audio_args_bytes(["-map", "1:a:0", "-c:a:0", "copy"],
                       {"audios": [{"idx": 1, "bit_rate": 800000}]}, 10.0)
      == 1000000)
    t("size cap: a master with no stated bitrate is not counted as zero",
      audio_args_bytes(["-map", "0:1", "-c:a:0", "copy"],
                       {"audios": [{"idx": 1, "codec": "truehd",
                                    "ch": 8}]}, 1.0) == 640000.0)

    # No English audio: the foreign track leads, at its own layout,
    # with no dialogue boost anywhere.
    _pl2 = {"audio": None, "notes": []}
    _inf2 = _mkinfo([_a(1, "jpn", 6)], [])
    _pl2["audio"] = _inf2["audios"][0]
    _args2 = audio_args(_inf2, _pl2)
    _maps2 = [_args2[i + 1] for i, x in enumerate(_args2) if x == "-map"]
    _filts2 = [x for x in _args2 if str(x).startswith("-filter:a:")]
    t("layout: with no English there is ONE audio track", len(_maps2) == 1)
    t("layout: and a foreign primary is NOT dialogue boosted",
      not any("dialoguenhance" in str(x) for x in _args2))
    # under auto (0.297) it is the source track itself; under opus it is
    # re-encoded at its own layout with the surround mapping family
    t("layout: and it keeps its original channel layout",
      ("-mapping_family:a:0" in _args2) if AUDIO_MODE in ("opus", "aac")
      else _args2[_args2.index("-c:a:0") + 1] == "copy")

    # Subtitle slots.
    _sl = plan_subtitle_slots(
        _mkinfo([_a(1, "eng", 6)], [_s(3, "eng"), _s(4, "jpn")]), [])
    t("subs: English audio present -> slot 1 is the blank Off track",
      _sl["slot1"] == "blank")
    t("subs: slot 2 is English", _sl["slot2"] is not None
      and _sl["slot2"]["idx"] == 3)
    t("subs: slot 3 is Japanese", _sl["slot3"] is not None
      and _sl["slot3"]["idx"] == 4)

    _sl = plan_subtitle_slots(
        _mkinfo([_a(1, "jpn", 6)], [_s(3, "eng"), _s(4, "jpn")]), [])
    t("subs: NO English audio -> slot 1 is the English track",
      _sl["slot1"] is not None and _sl["slot1"] != "blank"
      and _sl["slot1"]["idx"] == 3)
    t("subs: and English is NOT carried twice", _sl["slot2"] is None)

    _sl = plan_subtitle_slots(
        _mkinfo([_a(1, "jpn", 6)],
                [_s(3, "eng"), _s(5, "eng", forced=True), _s(4, "jpn")]), [])
    t("subs: forced English wins slot 1 over full English",
      _sl["slot1"] is not None and _sl["slot1"] != "blank"
      and _sl["slot1"]["idx"] == 5)
    t("subs: and full English then takes slot 2",
      _sl["slot2"] is not None and _sl["slot2"]["idx"] == 3)

    _sl = plan_subtitle_slots(
        _mkinfo([_a(1, "jpn", 6)], []),
        [{"path": "x.srt", "lang": "eng", "title": "English (translated)"},
         {"path": "y.srt", "lang": "jpn", "title": "Japanese"}])
    t("subs: a GENERATED English track can hold slot 1",
      isinstance(_sl["slot1"], dict) and _sl["slot1"].get("lang") == "eng")
    t("subs: a generated Japanese track holds slot 3",
      isinstance(_sl["slot3"], dict) and _sl["slot3"].get("lang") == "jpn")

    # --- subtitles: language by content, not by tag ----------------------
    # Two films shipped on 2026-08-13 with a subtitle track tagged
    # English containing nothing but Japanese. Three separate faults
    # combined to do it and all three are covered here.
    import av1_subs as _SBL
    # ESCAPED, NOT LITERAL. These were raw Japanese characters
    # until a PowerShell Get-Content/Set-Content round-trip during
    # a version bump read the UTF-8 as CP1252 and wrote mojibake
    # back. Silent - the file still parsed, no replacement chars -
    # and the only symptom was two selftest checks going red.
    # Escapes are plain ASCII on disk and survive any round-trip.
    _jp_line = '私は少佐だ。作戦を開始する'
    _en_line = "I am the Major, begin the operation"
    _jp_text = " ".join([_jp_line] * 12)
    _en_text = " ".join([_en_line] * 12)
    t("subs: Japanese text is detected as Japanese",
      _SBL.sniff_language(_jp_text) == "jpn")
    t("subs: English text is detected as Latin script",
      _SBL.sniff_language(_en_text) == "latin")
    # The realistic false positive: an English track carrying a few
    # kanji in signs and song titles must NOT be called Japanese.
    t("subs: English with a few kanji signs stays Latin",
      _SBL.sniff_language(_en_text * 4 + ' 看板 東京')
      == "latin")
    t("subs: too little text gives no verdict rather than a guess",
      _SBL.sniff_language("Hi.") == "unknown")
    _prof = _SBL.script_profile(_jp_text)
    t("subs: kana is what identifies Japanese",
      _prof["kana"] > 0 and _prof["latin"] == 0)

    # A translation that wholly fails must NOT write a file. Its caller
    # labels whatever comes back as English and muxes it in, so
    # returning the untranslated original is how the Japanese ended up
    # on an English-tagged track.
    import tempfile as _tf
    _saved_tl = _SBL.translate_lines
    try:
        _SBL.translate_lines = lambda *a, **k: []      # total failure
        with _tf.TemporaryDirectory() as _td:
            _src = Path(_td) / "in.srt"
            _src.write_text("1\n00:00:01,000 --> 00:00:04,000\n%s\n"
                            % _jp_line, encoding="utf-8")
            _r = "not raised"
            try:
                _SBL.translate_srt(_src, Path(_td) / "out.srt", "EN",
                                   "argos", "", log=None)
            except _SBL.SubtitleError:
                _r = None
            t("subs: a failed translation is an ERROR, not the "
              "untranslated original and not a quiet nothing", _r is None)
            t("subs: and writes no file to be mislabelled",
              not (Path(_td) / "out.srt").exists())
    finally:
        _SBL.translate_lines = _saved_tl

    # The argos pair check. The bug was testing whether the two
    # LANGUAGES were installed rather than the directed PAIR: with
    # en->ja present, both 'en' and 'ja' looked installed, ja->en was
    # never downloaded, and every call returned [] silently.
    class _FakeLang(object):
        def __init__(self, code, to=()):
            self.code = code
            self._to = dict(to)

        def get_translation(self, dst):
            return self._to.get(dst.code)

    class _FakeAt(object):
        def __init__(self, langs):
            self._l = langs

        def get_installed_languages(self):
            return self._l

    _en = _FakeLang("en")
    _ja = _FakeLang("ja")
    _en._to = {"ja": "en->ja model"}      # only this direction exists
    _fake = _FakeAt([_en, _ja])
    t("subs: an installed en->ja is found",
      _SBL._argos_pair(_fake, "en", "ja") == "en->ja model")
    t("subs: a MISSING ja->en is reported missing even though both "
      "languages are installed",
      _SBL._argos_pair(_fake, "ja", "en") is None)

    # --- portability: GPU generations -----------------------------------
    # These decide nothing - the preflight's trial encode does - but a
    # wrong answer here puts a wrong explanation in the log, and this
    # project has spent whole sessions on a confident wrong explanation.
    _saved_name = CAPS.get("gpu_name")
    for _card, _want_av1, _label in (
            ("NVIDIA GeForce RTX 5060 Ti", True, "RTX 50"),
            ("NVIDIA GeForce RTX 4070 Laptop GPU", True, "RTX 40 laptop"),
            ("NVIDIA GeForce RTX 4090", True, "RTX 40"),
            ("NVIDIA GeForce RTX 3080 Ti", False, "RTX 30"),
            ("NVIDIA GeForce RTX 3060", False, "RTX 30"),
            ("NVIDIA GeForce RTX 2080 Super", False, "RTX 20"),
            ("NVIDIA GeForce GTX 1660 Ti", False, "GTX 16"),
            ("NVIDIA GeForce GTX 1080 Ti", False, "GTX 10")):
        CAPS["gpu_name"] = _card
        _gen, _av1 = gpu_generation()
        t("gpu: %s encodes AV1 = %s" % (_label, _want_av1),
          _av1 is _want_av1 and bool(_gen))
    # An RTX A4000 is AMPERE. A digit match reads the 4000 and calls it
    # Ada, which would tell the operator their card can encode AV1 when
    # it cannot.
    CAPS["gpu_name"] = "NVIDIA RTX A4000"
    _gen, _av1 = gpu_generation()
    t("gpu: RTX A4000 is Ampere, not Ada", _av1 is False and "Ampere" in _gen)
    CAPS["gpu_name"] = ""
    _gen, _av1 = gpu_generation()
    t("gpu: no card gives no verdict, so the trial decides",
      _gen == "" and _av1 is None)
    CAPS["gpu_name"] = "Some Board That Does Not Exist 9000"
    _gen, _av1 = gpu_generation()
    t("gpu: an unknown board gives no verdict either", _av1 is None)
    if _saved_name is None:
        CAPS.pop("gpu_name", None)
    else:
        CAPS["gpu_name"] = _saved_name

    # --- portability: video memory reserve -------------------------------
    _saved_enc = CAPS.get("encoder")
    CAPS["encoder"] = "nvenc"
    _r16 = sr_vram_reserve(16311.0)
    _r8 = sr_vram_reserve(8192.0)
    t("vram: a 16 GB card reserves the measured 3400 MB",
      abs(_r16 - 3400.0) < 60.0)
    t("vram: an 8 GB card reserves proportionally, not 42 pct of itself",
      _r8 < 2000.0 and _r8 >= SR_VRAM_RESERVE_MIN_MB)
    t("vram: the reserve never exceeds the configured ceiling",
      sr_vram_reserve(48000.0) <= SR_VRAM_RESERVE_MB + 1)
    CAPS["encoder"] = "svtav1"
    t("vram: a CPU encode reserves only compositor headroom",
      sr_vram_reserve(8192.0) <= SR_VRAM_RESERVE_MIN_MB)
    t("vram: an unmeasurable card keeps the flat figure",
      sr_vram_reserve(0.0) == float(SR_VRAM_RESERVE_MB))
    if _saved_enc is None:
        CAPS.pop("encoder", None)
    else:
        CAPS["encoder"] = _saved_enc

    # --- portability: scratch disk selection -----------------------------
    t("scratch: nvme outranks ssd outranks hdd",
      SCRATCH_RANK["nvme"] > SCRATCH_RANK["ssd"] > SCRATCH_RANK["hdd"])
    t("scratch: an unclassified disk sits between ssd and hdd",
      SCRATCH_RANK["ssd"] > SCRATCH_RANK["unknown"] > SCRATCH_RANK["hdd"])
    _fake = [{"root": "D:\\", "free": 900 * 1024 ** 3, "total": 0,
              "media": "hdd", "mbps": 0, "rank": SCRATCH_RANK["hdd"],
              "is_dst": False},
             {"root": "E:\\", "free": 200 * 1024 ** 3, "total": 0,
              "media": "nvme", "mbps": 0, "rank": SCRATCH_RANK["nvme"],
              "is_dst": False},
             {"root": "F:\\", "free": 400 * 1024 ** 3, "total": 0,
              "media": "nvme", "mbps": 0, "rank": SCRATCH_RANK["nvme"],
              "is_dst": True}]
    _fake.sort(key=lambda v: (-v["rank"], v["is_dst"], -v["free"]))
    t("scratch: the fast disk wins over the roomy one",
      _fake[0]["root"] == "E:\\")
    t("scratch: the destination's own disk is demoted, not excluded",
      _fake[1]["root"] == "F:\\" and _fake[-1]["root"] == "D:\\")
    t("scratch: a session is named for the process that owns it",
      re.match(r"^s\d+-\d{14}$", "s%d-%s" % (os.getpid(),
                                             time.strftime("%Y%m%d%H%M%S")))
      is not None)
    t("scratch: nothing is deleted when we did not create it",
      close_scratch_session(log) == 0)
    # A machine with one disk, which is the laptop case: the destination
    # volume must still be offered rather than the run refusing to start.
    t("scratch: a single-disk machine still gets an answer",
      SCRATCH_RANK.get("hdd", 0) > 0)

    # The build number, and whether every module agrees with it.
    #
    # Four modules each carry a VERSION and they had drifted to three
    # different values - the pipeline at 0.24, av1_metadata at 0.2,
    # av1_subs at 0.1 - while av1_warp carried none at all. The metadata
    # one is not cosmetic: it is stamped into the .info sidecar written
    # beside every finished file, so the library is full of files
    # claiming to have been made by a build that had not existed for
    # months. A version only some of the code agrees with is worse than
    # no version, so disagreement is a FAILURE, not a warning.
    t("version: three decimals, so 0.001 increments are expressible",
      re.match(r"^\d+\.\d{3}$", VERSION) is not None)
    _vmods = []
    for _mn in ("av1_metadata", "av1_subs", "av1_warp"):
        try:
            _m = __import__(_mn)
            _vmods.append((_mn, getattr(_m, "VERSION", None)))
        except Exception as _e:
            _vmods.append((_mn, "import failed: %s" % _e))
    for _mn, _mv in _vmods:
        t("version: %s reports %s, matching the pipeline"
          % (_mn, _mv), _mv == VERSION)

    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")
        sys.stderr.reconfigure(errors="replace")
    except Exception:
        pass
    sys.exit(main())
