#!/usr/bin/env python3
"""
Browser resource and page-load benchmark: Chrome, Edge, Brave, Firefox (Windows).

Commands
  python bench.py setup <browser>   Open a browser with its TEMPLATE profile so you can
                                    configure settings by hand (see docs/SETTINGS_CHECKLIST.md).
  python bench.py info              Record environment + browser versions to data/environment.json.
  python bench.py run --pilot       1 run per browser with 20 tabs, saves screenshots -> data/pilot/
  python bench.py run               Full experiment -> data/raw/  (resumable: re-run to continue)

What is measured per run (see PROTOCOL.md for definitions)
  * RAM   - sum over ALL processes of the browser (main, renderer, GPU, utility, ...):
            USS (unique set size, primary metric), working set (RSS) and private bytes.
  * CPU   - CPU-seconds used by all browser processes in a phase (absolute work), and
            total CPU time consumed by all browser processes in a phase, divided by
            (phase duration x number of logical CPUs) -> % of total machine CPU capacity.
  * Load  - per page, from the W3C Navigation Timing API: loadEventEnd,
            domContentLoadedEventEnd and responseStart (time to first byte), in ms.
"""
from __future__ import annotations

import argparse
import csv
import json
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
BROWSERS = list(CFG["browsers"].keys())
PROFILES = ROOT / "profiles"
NCPU = psutil.cpu_count(logical=True)
MB = 1024 * 1024

# Folders/files NOT copied from the template profile, so every run starts with a
# cold cache, no saved session and no lock files.
IGNORE_CHROMIUM = ["Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache",
                   "DawnWebGPUCache", "GrShaderCache", "GraphiteDawnCache", "ShaderCache",
                   "Service Worker", "CacheStorage", "Sessions", "Current Session",
                   "Current Tabs", "Last Session", "Last Tabs", "Crashpad", "BrowserMetrics*",
                   "SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile", "*.log", "*.tmp"]
IGNORE_FIREFOX = ["cache2", "startupCache", "thumbnails", "OfflineCache", "jumpListCache",
                  "sessionstore-backups", "sessionstore.jsonlz4", "parent.lock", "lock",
                  ".parentlock", "minidumps", "crashes", "*.log"]

SUSPECT_WORDS = ("captcha", "robot", "human", "access denied", "forbidden", "403", "404", "429",
                 "too many requests", "not found", "nie możemy znaleźć", "just a moment", "attention required")

NAV_JS = """
const n = performance.getEntriesByType('navigation')[0];
return {
  load_ms: n ? n.loadEventEnd : null,
  dcl_ms: n ? n.domContentLoadedEventEnd : null,
  ttfb_ms: n ? n.responseStart : null,
  resources: performance.getEntriesByType('resource').length,
  title: document.title,
  final_url: location.href
};
"""


# --------------------------------------------------------------------------- helpers
def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def load_sites() -> list[str]:
    lines = (ROOT / "sites.txt").read_text(encoding="utf-8").splitlines()
    return [l.strip() for l in lines if l.strip() and not l.strip().startswith("#")]


def procs_named(name: str) -> list[psutil.Process]:
    name = name.lower()
    out = []
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() == name:
            out.append(p)
    return out


def append_csv(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(row.keys()))
        if new:
            w.writeheader()
        w.writerow(row)


def file_version(path: str) -> str:
    """Windows product version of an executable (e.g. the browser .exe)."""
    if platform.system() != "Windows":
        return "n/a"
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-Item '{path}').VersionInfo.ProductVersion"],
            capture_output=True, text=True, timeout=20)
        return out.stdout.strip() or "unknown"
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"


def ps(cmd: str) -> str:
    if platform.system() != "Windows":
        return "n/a"
    try:
        return subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                              capture_output=True, text=True, timeout=30).stdout.strip()
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"


# --------------------------------------------------------------------------- sampler
class Sampler(threading.Thread):
    """Samples every process belonging to one browser at a fixed interval.

    A process belongs to the browser if its executable name matches the browser's
    process name (e.g. chrome.exe) and it was started after this run began, or if it
    is a descendant of such a process. Matching by name (not only by parent/child
    links) matters on Windows, where Firefox's launcher process exits and leaves the
    real browser process without a living parent.
    """

    def __init__(self, process_name: str, interval: float):
        super().__init__(daemon=True)
        self.name_ = process_name.lower()
        self.interval = interval
        self.t0 = time.time()
        self.phase = "launch"
        self.phase_start = {"launch": self.t0}
        self.phase_end: dict[str, float] = {}
        self.cpu_by_phase: dict[str, float] = {}
        self.cpu_last: dict[tuple[int, float], float] = {}
        self.rows: list[dict] = []
        self.uss_failures = 0
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._last_t = self.t0

    def discover(self) -> list[psutil.Process]:
        found: dict[int, psutil.Process] = {}
        for p in psutil.process_iter(["name", "create_time"]):
            try:
                if (p.info["name"] or "").lower() == self.name_ and p.info["create_time"] >= self.t0 - 1:
                    found[p.pid] = p
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        for p in list(found.values()):
            try:
                for c in p.children(recursive=True):
                    found.setdefault(c.pid, c)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return list(found.values())

    def sample(self) -> None:
        with self._lock:
            t_start = time.time()
            uss = rss = private = cpu_delta = 0.0
            n = 0
            for p in self.discover():
                try:
                    with p.oneshot():
                        ctime = p.create_time()
                        ct = p.cpu_times()
                        total_cpu = ct.user + ct.system
                        try:
                            mi = p.memory_full_info()
                            u = mi.uss
                        except (psutil.AccessDenied, AttributeError):
                            mi = p.memory_info()
                            u = mi.rss
                            self.uss_failures += 1
                        r = mi.rss
                        pv = getattr(mi, "private", getattr(mi, "vms", 0))
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    continue
                key = (p.pid, ctime)
                baseline = 0.0 if ctime >= self.t0 - 1 else total_cpu
                prev = self.cpu_last.get(key, baseline)
                cpu_delta += max(0.0, total_cpu - prev)
                self.cpu_last[key] = total_cpu
                uss += u
                rss += r
                private += pv
                n += 1
            now = time.time()
            dt = now - self._last_t
            self._last_t = now
            self.cpu_by_phase[self.phase] = self.cpu_by_phase.get(self.phase, 0.0) + cpu_delta
            vm = psutil.virtual_memory()
            self.rows.append({
                "t_s": round(now - self.t0, 3),
                "phase": self.phase,
                "n_procs": n,
                "uss_mb": round(uss / MB, 2),
                "rss_mb": round(rss / MB, 2),
                "private_mb": round(private / MB, 2),
                "cpu_pct_interval": round(100 * cpu_delta / (dt * NCPU), 3) if dt > 0 else 0,
                "sys_available_mb": round(vm.available / MB, 1),
                "sample_cost_ms": round((now - t_start) * 1000, 1),
            })

    def mark(self, phase: str) -> None:
        """Take a sample to close the current phase exactly, then switch phase."""
        self.sample()
        with self._lock:
            now = time.time()
            self.phase_end[self.phase] = now
            self.phase = phase
            self.phase_start[phase] = now

    def run(self) -> None:
        while not self._stop_evt.is_set():
            t = time.time()
            self.sample()
            self._stop_evt.wait(max(0.0, self.interval - (time.time() - t)))

    def stop(self) -> None:
        self._stop_evt.set()
        self.join(timeout=10)

    def cpu_pct(self, phase: str) -> float | None:
        if phase not in self.phase_start or phase not in self.phase_end:
            return None
        dur = self.phase_end[phase] - self.phase_start[phase]
        if dur <= 0:
            return None
        return round(100 * self.cpu_by_phase.get(phase, 0.0) / (dur * NCPU), 3)


# --------------------------------------------------------------------------- browser control
def copy_profile(browser: str) -> Path:
    tpl = PROFILES / browser
    if not tpl.exists() or not any(tpl.iterdir()):
        sys.exit(f"Template profile for {browser} not found. Run: python bench.py setup {browser}")
    dst = Path(tempfile.mkdtemp(prefix=f"bench_{browser}_"))
    ignore = shutil.ignore_patterns(*(IGNORE_FIREFOX if browser == "firefox" else IGNORE_CHROMIUM))
    shutil.copytree(tpl, dst / "profile", ignore=ignore)
    return dst / "profile"


def make_driver(browser: str, profile_dir: Path):
    from selenium import webdriver

    b = CFG["browsers"][browser]
    w, h = CFG["window_size"]
    if browser == "firefox":
        opts = webdriver.FirefoxOptions()
        opts.binary_location = b["path"]
        opts.add_argument("-profile")
        opts.add_argument(str(profile_dir))
        svc = webdriver.FirefoxService(executable_path=b["driver_path"]) if b["driver_path"] else webdriver.FirefoxService()
        drv = webdriver.Firefox(options=opts, service=svc)
    else:
        is_edge = browser == "edge"
        opts = webdriver.EdgeOptions() if is_edge else webdriver.ChromeOptions()
        opts.binary_location = b["path"]
        for a in (f"--user-data-dir={profile_dir}", "--no-first-run",
                  "--no-default-browser-check", f"--window-size={w},{h}"):
            opts.add_argument(a)
        svc_cls = webdriver.EdgeService if is_edge else webdriver.ChromeService
        svc = svc_cls(executable_path=b["driver_path"]) if b["driver_path"] else svc_cls()
        drv = (webdriver.Edge if is_edge else webdriver.Chrome)(options=opts, service=svc)
    drv.set_window_position(0, 0)
    drv.set_window_size(w, h)
    drv.set_page_load_timeout(CFG["page_load_timeout_s"])
    return drv


def wait_gone(process_name: str, timeout: float = 30) -> int:
    """Wait for all processes of this browser to exit; kill leftovers. Returns #killed."""
    end = time.time() + timeout
    while time.time() < end:
        if not procs_named(process_name):
            return 0
        time.sleep(1)
    left = procs_named(process_name)
    for p in left:
        try:
            p.kill()
        except psutil.Error:
            pass
    time.sleep(2)
    return len(left)


def wait_idle() -> tuple[float, float]:
    """Cool-down, then wait until system CPU is below threshold for 3 consecutive seconds."""
    time.sleep(CFG["cooldown_s"])
    t0 = time.time()
    calm = 0
    last = 100.0
    while time.time() - t0 < CFG["max_idle_wait_s"]:
        last = psutil.cpu_percent(interval=1)
        calm = calm + 1 if last < CFG["idle_cpu_threshold_pct"] else 0
        if calm >= 3:
            break
    return round(last, 1), round(time.time() - t0, 1)


def check_discarded(drv, browser: str) -> int | str:
    """After measuring: count tabs the browser discarded (Chromium exposes document.wasDiscarded)."""
    if browser == "firefox":
        return "n/a"
    n = 0
    for hnd in drv.window_handles:
        try:
            drv.switch_to.window(hnd)
            if drv.execute_script("return document.wasDiscarded === true;"):
                n += 1
        except Exception:  # noqa: BLE001
            pass
    return n


# --------------------------------------------------------------------------- one run
def run_once(browser: str, tabs: int, rep: int, seq: int, attempt: int, out: Path,
             pilot: bool, warmup: bool) -> str:
    from selenium.common.exceptions import TimeoutException, WebDriverException

    b = CFG["browsers"][browser]
    run_id = f"{'warmup' if warmup else 'r' + str(rep)}_{browser}_{tabs}tabs"
    log(f"--- {run_id} (attempt {attempt}) ---")
    killed_before = wait_gone(b["process"], timeout=10)
    idle_cpu, idle_wait = wait_idle()
    profile = copy_profile(browser)
    sites = load_sites()[:tabs]
    sampler = Sampler(b["process"], CFG["sample_interval_s"])
    status, error, drv, browser_version = "ok", "", None, ""
    pages: list[dict] = []
    started = datetime.now().isoformat(timespec="seconds")
    launch_s = load_phase_s = None
    extra_tabs = discarded = ""
    shots = out / "screenshots"
    try:
        sampler.start()
        t = time.perf_counter()
        drv = make_driver(browser, profile)
        launch_s = round(time.perf_counter() - t, 3)
        browser_version = drv.capabilities.get("browserVersion", "")
        sampler.mark("loading")
        t_load = time.perf_counter()
        for i, url in enumerate(sites):
            if i > 0:
                drv.switch_to.new_window("tab")
            ok, err = 1, ""
            t = time.perf_counter()
            try:
                drv.get(url)
            except TimeoutException:
                ok, err = 0, "timeout"
                try:
                    drv.execute_script("window.stop();")
                except Exception:  # noqa: BLE001
                    pass
            except WebDriverException as e:
                ok, err = 0, type(e).__name__
            wall_ms = round((time.perf_counter() - t) * 1000, 1)
            try:
                m = drv.execute_script(NAV_JS) or {}
            except Exception:  # noqa: BLE001
                m = {}
            if not m.get("load_ms"):
                ok = 0
                err = err or "no_load_event"
            if pilot:
                shots.mkdir(parents=True, exist_ok=True)
                try:
                    drv.save_screenshot(str(shots / f"{run_id}_{i + 1:02d}.png"))
                except Exception:  # noqa: BLE001
                    pass
            title_l = (m.get("title") or "").lower()
            suspect = int(ok == 1 and (not title_l.strip()
                                       or (m.get("resources") or 0) <= 3
                                       or any(w in title_l for w in SUSPECT_WORDS)))
            pages.append({
                "run_id": run_id, "browser": browser, "tabs": tabs, "rep": rep,
                "tab_index": i + 1, "url": url, "final_url": m.get("final_url", ""),
                "title": (m.get("title") or "").replace("\n", " ")[:120],
                "ok": ok, "error": err, "load_ms": m.get("load_ms"), "dcl_ms": m.get("dcl_ms"),
                "ttfb_ms": m.get("ttfb_ms"), "resources_capped250": m.get("resources"),
                "selenium_wall_ms": wall_ms, "suspect": suspect,
            })
            time.sleep(CFG["gap_between_tabs_s"])
        load_phase_s = round(time.perf_counter() - t_load, 2)
        sampler.mark("settle")
        time.sleep(CFG["settle_s"])
        sampler.mark("steady")
        time.sleep(CFG["steady_window_s"])
        sampler.mark("end")
        extra_tabs = len(drv.window_handles) - tabs
        discarded = check_discarded(drv, browser)
    except Exception as e:  # noqa: BLE001
        status, error = "error", f"{type(e).__name__}: {str(e)[:200]}"
        log(f"ERROR: {error}")
        try:
            sampler.mark("end")
        except Exception:  # noqa: BLE001
            pass
    finally:
        if drv is not None:
            try:
                drv.quit()
            except Exception:  # noqa: BLE001
                pass
        sampler.stop()
        killed_after = wait_gone(b["process"])
        shutil.rmtree(profile.parent, ignore_errors=True)

    s = sampler.rows
    steady = [r for r in s if r["phase"] == "steady"]
    measured = [r for r in s if r["phase"] in ("loading", "settle", "steady")]

    def mean(rows, k):
        return round(statistics.mean(r[k] for r in rows), 2) if rows else None

    row = {
        "run_id": run_id, "seq": seq, "attempt": attempt, "status": status, "error": error,
        "warmup": int(warmup), "rep": rep, "browser": browser, "tabs": tabs,
        "browser_version": browser_version, "started": started,
        "idle_cpu_before_pct": idle_cpu, "idle_wait_s": idle_wait,
        "launch_s": launch_s, "loading_phase_s": load_phase_s,
        "uss_steady_mean_mb": mean(steady, "uss_mb"),
        "uss_peak_mb": max((r["uss_mb"] for r in measured), default=None),
        "rss_steady_mean_mb": mean(steady, "rss_mb"),
        "private_steady_mean_mb": mean(steady, "private_mb"),
        "procs_steady_mean": mean(steady, "n_procs"),
        "cpu_launch_pct": sampler.cpu_pct("launch"),
        "cpu_loading_pct": sampler.cpu_pct("loading"),
        "cpu_steady_pct": sampler.cpu_pct("steady"),
        "cpu_loading_cpu_s": round(sampler.cpu_by_phase.get("loading", 0.0), 3),
        "cpu_steady_cpu_s": round(sampler.cpu_by_phase.get("steady", 0.0), 3),
        "pages_failed": sum(1 for p in pages if not p["ok"]),
        "pages_suspect": sum(p["suspect"] for p in pages),
        "extra_tabs": extra_tabs, "discarded_tabs": discarded,
        "sys_available_min_mb": min((r["sys_available_mb"] for r in s), default=None),
        "uss_fallbacks": sampler.uss_failures,
        "sample_cost_ms_mean": mean(s, "sample_cost_ms"),
        "killed_before": killed_before, "killed_after": killed_after,
    }
    for p in pages:
        p["attempt"] = attempt
        append_csv(out / "pages.csv", p)
    samples_dir = out / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)
    with (samples_dir / f"{run_id}_a{attempt}.csv").open("w", newline="", encoding="utf-8") as f:
        if s:
            w = csv.DictWriter(f, fieldnames=list(s[0].keys()))
            w.writeheader()
            w.writerows(s)
    append_csv(out / "runs.csv", row)
    log(f"{status}: USS steady {row['uss_steady_mean_mb']} MB | CPU loading {row['cpu_loading_pct']}% "
        f"| CPU steady {row['cpu_steady_pct']}% | failed pages {row['pages_failed']} "
        f"| suspect pages {row['pages_suspect']}")
    return status


# --------------------------------------------------------------------------- commands
def build_plan(reps: int, tab_counts: list[int], browsers: list[str], seed: int, warmup: bool):
    rng = random.Random(seed)
    plan = []
    if warmup:
        wb = browsers[:]
        rng.shuffle(wb)
        plan += [(b, CFG["warmup_tabs"], 0, True) for b in wb]
    for rep in range(1, reps + 1):
        combos = [(b, t) for b in browsers for t in tab_counts]
        rng.shuffle(combos)
        plan += [(b, t, rep, False) for b, t in combos]
    return plan


def cmd_run(args) -> None:
    browsers = args.browsers or BROWSERS
    if args.pilot:
        out, reps, tabs, warm = ROOT / "data" / "pilot", 1, [len(load_sites())], False
    else:
        out = ROOT / "data" / "raw"
        reps = args.reps or CFG["repetitions"]
        tabs = args.tabs or CFG["tab_counts"]
        warm = not args.no_warmup
    for b in browsers:
        if procs_named(CFG["browsers"][b]["process"]):
            sys.exit(f"{CFG['browsers'][b]['process']} is already running. Close ALL browser windows "
                     f"(and check the tray / Task Manager), then start again.")
        if not Path(CFG["browsers"][b]["path"]).exists():
            sys.exit(f"Browser executable not found: {CFG['browsers'][b]['path']} - fix config.json")
    plan = build_plan(reps, tabs, browsers, CFG["seed"], warm)
    done: dict[str, int] = {}
    attempts: dict[str, int] = {}
    if (out / "runs.csv").exists():
        with (out / "runs.csv").open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                attempts[r["run_id"]] = max(attempts.get(r["run_id"], 0), int(r["attempt"]))
                if r["status"] == "ok":
                    done[r["run_id"]] = 1
    (out).mkdir(parents=True, exist_ok=True)
    (out / "plan.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
    log(f"{len(plan)} runs planned, {len(done)} already completed -> {out}")
    for seq, (b, t, rep, wu) in enumerate(plan, 1):
        rid = f"{'warmup' if wu else 'r' + str(rep)}_{b}_{t}tabs"
        if rid in done:
            continue
        for _ in range(2):  # at most one automatic retry
            attempts[rid] = attempts.get(rid, 0) + 1
            if run_once(b, t, rep, seq, attempts[rid], out, args.pilot, wu) == "ok":
                break
    log("Finished. Next: python analyze.py" + (" --pilot" if args.pilot else ""))


def cmd_setup(args) -> None:
    b = args.browser
    path = CFG["browsers"][b]["path"]
    tpl = PROFILES / b
    tpl.mkdir(parents=True, exist_ok=True)
    if b == "firefox":
        cmd = [path, "-profile", str(tpl), "-no-remote"]
    else:
        cmd = [path, f"--user-data-dir={tpl}", "--no-first-run", "--no-default-browser-check"]
    log("Launching: " + " ".join(cmd))
    log("Apply every item for this browser in docs/SETTINGS_CHECKLIST.md, take screenshots, "
        "do NOT visit the test websites, then close the browser completely.")
    subprocess.Popen(cmd)


def cmd_info(_args) -> None:
    import selenium

    vm = psutil.virtual_memory()
    info = {
        "recorded": datetime.now().isoformat(timespec="seconds"),
        "os": platform.platform(),
        "os_caption": ps("(Get-CimInstance Win32_OperatingSystem).Caption"),
        "os_build": ps("(Get-CimInstance Win32_OperatingSystem).BuildNumber"),
        "cpu": ps("(Get-CimInstance Win32_Processor).Name") or platform.processor(),
        "physical_cores": psutil.cpu_count(logical=False),
        "logical_cpus": NCPU,
        "ram_gb": round(vm.total / 1024 ** 3, 1),
        "power_plan": ps("powercfg /getactivescheme"),
        "python": sys.version.split()[0],
        "psutil": psutil.__version__,
        "selenium": selenium.__version__,
        "browsers": {b: {"path": c["path"], "version": file_version(c["path"])}
                     for b, c in CFG["browsers"].items()},
        "config": CFG,
        "sites": load_sites(),
    }
    out = ROOT / "data" / "environment.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(info, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in info.items() if k not in ("config", "sites")}, indent=2))
    log(f"Saved {out}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("browser", choices=BROWSERS)
    s.set_defaults(func=cmd_setup)
    i = sub.add_parser("info")
    i.set_defaults(func=cmd_info)
    r = sub.add_parser("run")
    r.add_argument("--pilot", action="store_true", help="1 run per browser, all sites, screenshots")
    r.add_argument("--reps", type=int)
    r.add_argument("--tabs", type=int, nargs="+")
    r.add_argument("--browsers", nargs="+", choices=BROWSERS)
    r.add_argument("--no-warmup", action="store_true")
    r.set_defaults(func=cmd_run)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
