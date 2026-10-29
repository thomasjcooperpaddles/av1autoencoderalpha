# AV1 Pipeline on macOS — status, and what is not yet true

Version 0.244 · 2026-08-12

**Read this before running anything.** This folder was written on a
Windows machine. Nothing in it has executed on a Mac. What follows
separates what is verified from what is reasoned, because the two are
not the same and the difference matters.

---

## The one fact that shapes everything

**M3 and M4 cannot encode AV1 in hardware.** They *decode* AV1 in
hardware — that arrived with the M3 — but Apple shipped no AV1 encoder
until the M5 Pro/Max in March 2026. This is silicon, not a driver or a
software gap, and no amount of configuration changes it.

So on an M3 or M4 the AV1 encode runs on the **CPU**, via `libsvtav1`.
That is not a failure or a fallback from something broken; it is the
only thing the hardware offers. SVT-AV1 is well optimised for ARM and
those are fast cores, but expect hours per film rather than minutes.

Everything *else* can still use the GPU, which is the point of the
per-stage design below.

Sources: [Apple AV1 support](https://bitmovin.com/blog/apple-av1-support/) ·
[AV1 hardware encoding and decoding on Apple](https://www.videoconverterfactory.com/multimedia-solution/apple-av1.html) ·
[M3 AV1 hardware decoding](https://www.winxdvd.com/video-transcoder/apple-device-av1-play.htm)

---

## Per-stage GPU use, decided per stage

There is no single "GPU mode". Each stage is probed on its own and
falls back on its own, so a machine ends up with a *mixture* — which on
an M3 is the correct answer and which a single on/off switch could
never express.

| Stage | GPU route | Falls back to |
|---|---|---|
| Video decode | VideoToolbox | software decode |
| **AV1 encode** | `av1_videotoolbox` *(M5 Pro/Max only)* | **`libsvtav1` on the CPU** |
| Scaling | `scale_vt` | `scale` (lanczos, CPU) |
| Deinterlace | `bwdif_videotoolbox` / `yadif_videotoolbox` | `bwdif` (CPU) |
| HDR colour | `tonemap_videotoolbox`, then libplacebo via MoltenVK | `zscale` (CPU) |
| AI upscale | Real-ESRGAN ncnn → MoltenVK → Metal | lanczos (CPU) |
| Speech recognition | whisper `use_gpu=true` (Metal) | `use_gpu=false` |
| VMAF, audio filters | — | CPU only, always |

The prober **asks ffmpeg what it has, then runs it.** Enumeration alone
is not evidence — this project has twice been bitten by a capability
that was advertised and did not work (libplacebo's `color_trc=pq`, and
10-bit NVENC on an older driver). It also means a filter name I got
wrong here is harmless: it simply is not selected, and that stage falls
back exactly as if the hardware had refused it.

Run it on the Mac before trusting anything else:

```bash
python3 av1_accel_macos.py
```

That reports ground truth for that specific machine and needs none of
the rest of the pipeline.

---

## What is verified, and what is not

**Verified on Windows (which is all that was possible):**

- The assembled installer passes `bash -n`, and its shebang and body
  are LF-terminated — CRLF would break it on arrival.
- **The self-extraction works.** Running the script's own marker-find
  and decode logic under bash pulls all eight files out, and every one
  is byte-identical to its source. The extracted pipeline then passes
  its own 118-check selftest.
- Both Python modules byte-compile on 3.14.
- Static analysis: no undefined names, no unreachable code, no unused imports.
- `av1_platform_unix.py` takes its non-Darwin branches without raising.

Note the decoder detection is the one part that is *only* half tested:
the machine this was built on has GNU `base64 -d`, so the BSD `-D` and
`openssl` fallbacks were written but never exercised.

**Not verified — nobody has run any of this on a Mac:**

- Every Homebrew, `diskutil`, `caffeinate`, `sysctl` and
  `system_profiler` call.
- Every VideoToolbox filter and encoder name.
- The whole installer, end to end.
- Whether the Real-ESRGAN macOS bundle contains models. On Windows the
  obvious download turned out to contain **no models at all**, which
  would have failed every upscale; the macOS asset was picked by the
  same rule but has not been opened.

---

## The pipeline itself is not ported yet

The installer and the two modules here are ready to test. **The main
pipeline is not.** `av1_pipeline_v0_1.py` calls Windows directly in
places that have no POSIX equivalent, and until those are routed
through `av1_platform_unix.py` it will not run on a Mac:

| Location | Call | Effect on macOS |
|---|---|---|
| `sleep_block()` | `ctypes.windll.kernel32.SetThreadExecutionState` | guarded by `IS_WIN` — safe, but the Mac will sleep mid-encode |
| `list_local_volumes()` | `GetLogicalDrives` / `GetDriveTypeW` | returns `[]`, so **scratch falls back to the destination** |
| `volume_media_types()` | PowerShell `Get-PhysicalDisk` | returns `{}` |
| `resource_snapshot()` | `GlobalMemoryStatusEx` | guarded by `IS_WIN` |
| `kill_tree_by_image()` | `taskkill /IM /T /F` | silently does nothing; a hung ffmpeg is never cleaned up |
| `find_tools()` | `C:\Program Files\...` fallbacks | harmless; PATH lookup still works |
| `gpu_snapshot()` | `nvidia-smi` | returns `{}`, so the VRAM and temperature gates pass unconditionally — **correct here**, since Apple Silicon has unified memory and no separate pool to exhaust |

Most degrade safely. The two that actually matter are **scratch
selection** (working files would land on the destination volume) and
**tree kill** (a stuck tool would not be cleaned up). Both are small
changes: route those two functions through this folder's module when
`platform.system() != "Windows"`.

I did not make those changes. They touch code that has just passed a
full-scale test on Windows, I cannot test the macOS side at all, and
a blind edit to the working platform to enable an untested one is a
bad trade. Say the word and I will wire them up behind a platform
check so Windows behaviour is bit-identical.

---

## Why a `.command` and not a `.pkg` or `.app`

`pkgbuild`, `productbuild` and `codesign` exist only on macOS. This was
written on Windows, so a `.pkg` could not have been built, let alone
signed or notarised. An unsigned `.pkg` or `.app` is also treated far
more harshly by Gatekeeper than a script the user opened deliberately —
and a script can be read before it is run, which for something that
installs a toolchain is a feature rather than a compromise.

If you want a real signed `.pkg`, that has to be built on a Mac with a
Developer ID certificate. The script can become its payload.

## Gatekeeper

A `.command` that arrived by download is quarantined. Either:

```bash
xattr -d com.apple.quarantine install_av1_pipeline.command
chmod +x install_av1_pipeline.command
```

or right-click → **Open** → **Open** in the dialog.

The installer already strips the quarantine flag from `dovi_tool` and
Real-ESRGAN after downloading them, which otherwise fails with an error
naming the wrong cause.

---

## Install

**Hand over one file: `AV1PipelineSetup-macOS.command`** (258 KB). It
carries the whole pipeline inside itself as an appended tar.gz, finds
that payload in its own text at run time and unpacks it to a temp
folder. Nothing else needs to travel with it.

`install_av1_pipeline.command` is the *template* that gets built into
it, and it only works next to the source tree. Don't send that one.

Rebuild after any change to the pipeline:

```powershell
powershell -ExecutionPolicy Bypass -File build_macos_installer.ps1
```

The build refuses to run if the version in the script disagrees with
`VERSION` in the pipeline.

On the Mac:

```bash
xattr -d com.apple.quarantine AV1PipelineSetup-macOS.command
chmod +x AV1PipelineSetup-macOS.command
./AV1PipelineSetup-macOS.command
```

Twelve steps, each printing what it is doing. It installs the Xcode
command line tools, Homebrew, ffmpeg, mkvtoolnix and Python, creates a
virtualenv (Homebrew's Python refuses `pip install` into its own
site-packages under PEP 668), fetches dovi_tool, Real-ESRGAN and the
whisper model, writes a config pointed at your folders, runs the
118-check selftest, and finishes with the GPU probe.

Paths, override with environment variables:

| | Default |
|---|---|
| Install | `~/Applications/AV1Pipeline` (`AV1_DEST`) |
| Source | `~/Movies/AV1Pipeline/Input` (`AV1_INPUT`) |
| Output | `~/Movies/AV1Pipeline/Output` (`AV1_OUTPUT`) |
| Tools, models, venv | `~/Library/Application Support/av1_pipeline` |

The config is written with `encoder = auto` — the Windows machine's
config says `nvenc`, which **aborts the run** when the GPU encoder will
not start, and on a Mac it never will. The personal TMDB key is blanked.
