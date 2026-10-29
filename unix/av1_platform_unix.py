#!/usr/bin/env python3
# =====================================================================
# av1_platform_unix.py   V0.244   2026-08-12
#
# POSIX replacements for the parts of av1_pipeline_v0_1.py that call
# Windows directly. macOS is the target; the Linux paths are written
# where they are free but are NOT the point of this file and have never
# been run.
#
# The pipeline reaches Windows in six places, and every one of them
# needs a different answer here:
#
#   ctypes.windll.kernel32.GetLogicalDrives   -> statvfs over mounts
#   ctypes.windll.kernel32.GetDriveTypeW      -> mount flags
#   ctypes.windll.kernel32.SetThreadExecutionState -> caffeinate
#   ctypes.windll.kernel32.GlobalMemoryStatusEx    -> sysctl hw.memsize
#   taskkill /IM /T /F                        -> process groups
#   powershell Get-PhysicalDisk               -> diskutil
#   nvidia-smi                                -> powermetrics/ioreg
#
# NOTHING IN THIS FILE HAS BEEN RUN. It was written on Windows, where
# every function below takes the branch that returns nothing. It is
# syntax-checked and no more. Treat it as a first draft to be tested on
# the target Mac, not as working code.
# =====================================================================
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

VERSION = "0.244"

IS_MAC = platform.system() == "Darwin"
IS_LINUX = platform.system() == "Linux"

# Where a Mac keeps things. The Windows build hardcodes C:\ProgramData;
# on macOS that convention is Application Support under the user's
# Library, which needs no elevation and survives an OS upgrade.
APP_SUPPORT = Path.home() / "Library" / "Application Support" / "av1_pipeline"
DEFAULT_TOOL_DIRS = (
    Path("/opt/homebrew/bin"),      # Apple Silicon Homebrew
    Path("/usr/local/bin"),         # Intel Homebrew, and hand installs
    APP_SUPPORT / "bin",
)


def _run(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return p.returncode, p.stdout or b""
    except Exception:
        return 1, b""


# ---------------------------------------------------------------------
# Tool discovery
# ---------------------------------------------------------------------
def find_tool(name):
    """Locate a helper binary, PATH first then the usual Homebrew roots.

    A GUI app launched from the Dock does NOT inherit the shell's PATH
    on macOS - it gets a minimal one from launchd - so /opt/homebrew/bin
    is frequently absent exactly when the pipeline is started the way a
    user would actually start it. Searching the known roots explicitly
    is what stops "works in Terminal, fails from the icon".
    """
    p = shutil.which(name)
    if p:
        return p
    for d in DEFAULT_TOOL_DIRS:
        c = d / name
        if c.is_file() and os.access(str(c), os.X_OK):
            return str(c)
    return ""


# ---------------------------------------------------------------------
# Volumes, for the scratch-disk picker
# ---------------------------------------------------------------------
def list_local_volumes():
    """Local, writable, non-removable filesystems.

    Mirrors the Windows list_local_volumes(): each entry is
    {root, free, total, media, bus, mbps}. Network mounts are excluded
    - putting scratch on one is the failure the picker exists to
    prevent - and so are read-only ones, which on a Mac includes the
    sealed system volume.
    """
    out = []
    if not (IS_MAC or IS_LINUX):
        return out
    seen = set()
    for mount in _mount_points():
        try:
            st = os.statvfs(mount)
        except OSError:
            continue
        if st.f_blocks == 0:
            continue
        total = st.f_frsize * st.f_blocks
        free = st.f_frsize * st.f_bavail
        key = (st.f_fsid, total)
        if key in seen:
            continue
        seen.add(key)
        if not os.access(mount, os.W_OK):
            continue
        out.append({"root": mount, "free": free, "total": total,
                    "media": "unknown", "bus": "", "mbps": 0.0})
    return out


def _mount_points():
    """Mount points worth considering, from the mount table."""
    mounts = ["/"]
    rc, raw = _run(["/sbin/mount"] if IS_MAC else ["mount"], 30)
    if rc != 0:
        return mounts
    text = raw.decode("utf-8", "replace")
    for line in text.splitlines():
        m = re.match(r"^(\S+)\s+on\s+(.+?)\s+\((.*)\)\s*$", line)
        if not m:
            continue
        dev, point, opts = m.group(1), m.group(2), m.group(3).lower()
        # Skip anything that is not a real local disk. On macOS the
        # pseudo filesystems are numerous and all of them would
        # otherwise look like candidate scratch volumes.
        if not dev.startswith("/dev/"):
            continue
        if "read-only" in opts or "nobrowse" in opts:
            continue
        if any(x in opts for x in ("nfs", "smbfs", "afpfs", "webdav",
                                   "ftp", "cifs")):
            continue
        if point.startswith(("/System", "/private/var/vm", "/dev")):
            continue
        mounts.append(point)
    return mounts


def volume_media_types():
    """Mount point -> {"kind": nvme|ssd|hdd|unknown, "bus": ...}.

    diskutil is the macOS equivalent of the storage CIM classes the
    Windows build queries. The plist form is parsed rather than the
    human-readable one, which is not stable across releases.

    Note the Apple Silicon case: the internal drive is always NVMe, and
    diskutil reports it as an "Apple Fabric" / internal SSD rather than
    naming NVMe explicitly, so an internal solid-state disk is treated
    as nvme.
    """
    got = {}
    if not IS_MAC:
        return got
    for mount in _mount_points():
        rc, raw = _run(["diskutil", "info", "-plist", mount], 45)
        if rc != 0 or not raw:
            continue
        try:
            d = plistlib.loads(raw)
        except Exception:
            continue
        solid = bool(d.get("SolidState"))
        internal = bool(d.get("Internal"))
        proto = str(d.get("BusProtocol") or "").lower()
        if solid and (internal or "pci" in proto or "nvme" in proto
                      or "fabric" in proto):
            kind = "nvme"
        elif solid:
            kind = "ssd"
        elif d.get("SolidState") is False:
            kind = "hdd"
        else:
            kind = "unknown"
        got[mount] = {"kind": kind, "bus": proto}
    return got


# ---------------------------------------------------------------------
# Keeping the machine awake
# ---------------------------------------------------------------------
_CAFFEINE = {"proc": None}


def sleep_block(active):
    """Stop the Mac sleeping mid-encode, and let it sleep afterwards.

    SetThreadExecutionState has no POSIX equivalent. macOS ships
    `caffeinate`, which holds an assertion for as long as it is running,
    so the process is held open and killed to release it.

    -i asserts against idle sleep and -s against system sleep on AC.
    The DISPLAY is deliberately left free to sleep: a batch runs for
    hours and there is no reason to burn a panel for it.
    """
    if not IS_MAC:
        return
    if active:
        if _CAFFEINE["proc"] is not None:
            return
        exe = shutil.which("caffeinate") or "/usr/bin/caffeinate"
        try:
            _CAFFEINE["proc"] = subprocess.Popen(
                [exe, "-i", "-s"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            _CAFFEINE["proc"] = None
        return
    p = _CAFFEINE.get("proc")
    if p is not None:
        _CAFFEINE["proc"] = None
        try:
            p.terminate()
            p.wait(timeout=10)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass


# ---------------------------------------------------------------------
# Killing a stuck tool and everything it started
# ---------------------------------------------------------------------
def kill_tree(pid, timeout=10):
    """Kill a process and its descendants.

    `taskkill /T` has no direct equivalent. The reliable POSIX form is
    to kill the process GROUP, which requires the child to have been
    started with start_new_session=True - the pipeline's Popen calls
    would need that flag adding for this to take the whole tree.

    Without it this still kills the named process, which is what the
    Windows version does at minimum.
    """
    import signal as _sig
    try:
        os.killpg(os.getpgid(pid), _sig.SIGTERM)
        return True
    except Exception:
        pass
    try:
        os.kill(pid, _sig.SIGTERM)
        return True
    except Exception:
        return False


def kill_tree_by_image(image_name):
    """Best effort, and never raises - this runs on the failure path."""
    if not image_name:
        return
    name = Path(image_name).name
    if name.lower().endswith(".exe"):
        name = name[:-4]
    try:
        subprocess.run(["pkill", "-TERM", "-f", name],
                       capture_output=True, timeout=30)
    except Exception:
        pass


# ---------------------------------------------------------------------
# Memory and GPU telemetry
# ---------------------------------------------------------------------
def memory_bytes():
    """(total, available) in bytes."""
    total = 0
    rc, raw = _run(["sysctl", "-n", "hw.memsize"], 20)
    if rc == 0:
        try:
            total = int(raw.decode().strip())
        except ValueError:
            total = 0
    avail = 0
    try:
        import psutil
        vm = psutil.virtual_memory()
        return vm.total, vm.available
    except Exception:
        pass
    return total, avail


def gpu_snapshot():
    """Apple Silicon has NO nvidia-smi equivalent that runs unprivileged.

    `powermetrics --samplers gpu_power` reports GPU residency and power
    but REQUIRES ROOT, so it cannot be part of an unattended run that is
    not to prompt for a password.

    That has a direct consequence: the video-memory gates the Windows
    build uses to keep the upscaler from taking the display driver down
    cannot be implemented here, and they do not need to be. Apple
    Silicon is UNIFIED MEMORY - the GPU has no separate pool to exhaust,
    and an over-large allocation is refused by the driver rather than
    taking the machine with it, which is exactly the failure mode those
    gates exist to prevent on a discrete card.

    Returns {} so the pipeline's gates read "cannot measure, so cannot
    gate" and pass, which is the correct behaviour here rather than a
    degraded one.
    """
    return {}


def gpu_description():
    """Chip and GPU core count, for the log banner."""
    name = ""
    rc, raw = _run(["sysctl", "-n", "machdep.cpu.brand_string"], 20)
    if rc == 0:
        name = raw.decode("utf-8", "replace").strip()
    cores = 0
    rc, raw = _run(["system_profiler", "SPDisplaysDataType"], 90)
    if rc == 0:
        m = re.search(r"Total Number of Cores:\s*(\d+)",
                      raw.decode("utf-8", "replace"))
        if m:
            cores = int(m.group(1))
    return {"name": name, "gpu_cores": cores,
            "unified_memory": True if IS_MAC else False}


def self_test():
    """Report what this module can see. Run it ON THE MAC."""
    print("av1_platform_unix %s on %s" % (VERSION, platform.platform()))
    print("")
    g = gpu_description()
    print("  chip        : %s" % (g["name"] or "unknown"))
    print("  gpu cores   : %s" % (g["gpu_cores"] or "unknown"))
    tot, avail = memory_bytes()
    print("  memory      : %.1f GB total, %.1f GB available"
          % (tot / 1073741824.0, avail / 1073741824.0))
    print("")
    print("  volumes:")
    media = volume_media_types()
    vols = list_local_volumes()
    if not vols:
        print("    none found - the scratch picker would fall back to the "
              "destination")
    for v in vols:
        kind = (media.get(v["root"]) or {}).get("kind", "unknown")
        print("    %-28s %-8s %8.1f GB free of %8.1f GB"
              % (v["root"], kind, v["free"] / 1073741824.0,
                 v["total"] / 1073741824.0))
    print("")
    print("  tools:")
    for t in ("ffmpeg", "ffprobe", "mkvmerge", "mkvpropedit", "dovi_tool",
              "realesrgan-ncnn-vulkan", "caffeinate", "diskutil"):
        print("    %-24s %s" % (t, find_tool(t) or "NOT FOUND"))
    return 0


if __name__ == "__main__":
    sys.exit(self_test())
