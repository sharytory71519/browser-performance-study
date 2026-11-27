# Browser settings checklist

Purpose: make the four browsers perform the **same work** on the same pages, so that
differences come from the browsers themselves and not from blocking, tab sleeping,
extensions or background features. This answers the coordinator's question about
equivalent workloads.

**Principle:** keep defaults *except* where a default would change the amount of work
(content blocking) or would unload tabs during measurement (tab sleeping / memory
saver). Every change below is recorded here and shown in a screenshot.

## How
1. Close every browser window (check the system tray and Task Manager).
2. `python bench.py setup <browser>` opens the browser with a **separate template
   profile** in `profiles/<browser>/` (your normal profile is not touched).
3. Apply the items below. **Take a screenshot of every settings page you change** and
   save it in `docs/settings_screenshots/` (e.g. `edge_tracking_prevention_off.png`).
4. Do **not** visit any test website, do **not** sign in, do **not** install extensions.
5. Close the browser completely. Every run copies this template to a fresh temporary
   folder *without* cache, so each run starts with a cold cache.

Record the exact version (from the "About" page) in your notes. `python bench.py info`
also saves it.

## Google Chrome
- [1] Skip / dismiss the sign-in prompt. Do not sign in.
- [1] Settings → Performance → **Memory Saver: Off**
- [1] Settings → Performance → **Energy Saver: Off**
- [1] Settings → System → **Continue running background apps when Chrome is closed: Off**
- [1] Settings → System → Use graphics acceleration when available: **On** (default, verify)
- [1] `chrome://extensions` is empty
- [1] Everything else left at defaults

## Microsoft Edge
- [1] Skip the first-run wizard / sign-in. Do not sign in.
- [1] Settings → System and performance → **Startup boost: Off**
- [1] Settings → System and performance → **Continue running background extensions and apps when Microsoft Edge is closed: Off**
- [1] Settings → System and performance → **Efficiency mode: Off**
- [1] Settings → System and performance → **Save resources with sleeping tabs: Off**
- [1] Settings → System and performance → Use graphics acceleration when available: **On** (verify)
- [1] Settings → Privacy, search, and services → **Tracking prevention: Off** *(default "Balanced" blocks trackers, which would reduce Edge's workload)*
- [1] Settings → Sidebar / Copilot → **turn off the sidebar and Copilot button** (avoids extra background content)
- [1] `edge://extensions` is empty
- [1] Everything else left at defaults

## Brave
- [1] Skip onboarding. Do not enable Rewards, Wallet, VPN or Brave News.
- [1] Settings → Shields → **Trackers & ads blocking: Disabled**
- [1] Settings → Shields → **Block cookies: allow all** (or the least restrictive option)
- [1] Settings → Shields → **Block fingerprinting: Off / allow** (least restrictive option)
- [1] Settings → Shields → Block scripts: Off (default, verify)
- [1] Settings → System → **Memory Saver: Off**
- [1] Settings → System → **Continue running background apps when Brave is closed: Off**
- [1] Settings → System → Use graphics acceleration when available: **On** (verify)
- [1] `brave://extensions` is empty
- [1] Everything else left at defaults

## Mozilla Firefox
- [1] Dismiss the welcome / import screens. Do not sign in to a Mozilla account.
- [1] Settings → Privacy & Security → Enhanced Tracking Protection → **Custom**, and **untick every box** (cookies, tracking content, cryptominers, known/suspected fingerprinters) *(default "Standard" blocks some trackers)*
- [1] Settings → General → Performance → "Use recommended performance settings": **ticked** (default, keeps hardware acceleration on)
- [1] `about:config` → `browser.tabs.unloadOnLowMemory` → **false**
- [1] `about:addons` → no extensions (built-in system add-ons cannot be removed; leave them)
- [1] Everything else left at defaults

## Windows (before every session of runs)
- [1] Laptop/PC on mains power; power plan recorded (`bench.py info` saves it)
- [1] Display sleep and screen saver **disabled** for the session (Settings → System → Power) - browsers throttle hidden/occluded windows
- [1] Close all other applications (Discord, Steam, OneDrive sync, game launchers, IDEs ...)
- [1] Pause Windows Update for the session
- [1] Wired network if possible; note the connection type
- [1] Do not use the computer while the experiment runs; do not cover the browser window
