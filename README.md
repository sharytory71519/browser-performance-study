# Browser performance study

This repository has the code and data for my research project for the Student Research Challenge 2026 (Arsenii Kolesnyk, student ID 71519).

I compared how much RAM and CPU Google Chrome, Microsoft Edge, Brave and Mozilla Firefox use, and how fast they load pages, when they all get exactly the same work: 1, 5, 10 and 20 open tabs of real websites. Everything was run on my own PC (AMD Ryzen 5 5600, 16 GB RAM, Windows 11) in November 2026, so the results only apply to this setup and these browser versions.

## What the program does

`bench.py` controls the four browsers with Selenium. For every run it:

1. starts the browser with a clean copy of a prepared profile (no cache, no extensions, no history),
2. opens the first 1, 5, 10 or 20 websites from `sites.txt`, each in a new tab, and waits for every page to finish loading,
3. waits 10 seconds and then measures for another 30 seconds while nothing happens,
4. closes the browser and waits until the PC is idle again before the next run.

While a run is going, it checks every second all processes that belong to the browser (browsers split themselves into many processes, one for each tab, the GPU and so on) and saves:

- **RAM**: the USS (memory that belongs only to that process) added up over all browser processes,
- **CPU**: the CPU time used by all browser processes, while loading and while idle,
- **page load time**: `loadEventEnd` from the browser's Navigation Timing API, for every page.

Every combination was run 5 times in a random order (seed 71519), plus one warm-up run per browser that is not counted, so 84 runs in total.

`analyze.py` reads the CSV files and makes the tables, statistical tests (Kruskal–Wallis, Mann–Whitney U with Holm correction) and figures that are in the paper.

## Browser settings I changed

To make the browsers do the same amount of work, I turned off everything that blocks content or puts tabs to sleep:

- Brave: Shields (ad and tracker blocking) off, Memory Saver off
- Edge: Tracking Prevention off, Sleeping Tabs off, Efficiency mode off, Startup boost off
- Chrome: Memory Saver and Energy Saver off
- Firefox: Enhanced Tracking Protection set to Custom with everything unticked, `browser.tabs.unloadOnLowMemory` set to false

No extensions were installed and I was not signed in anywhere. Screenshots of every setting are in `docs/settings_screenshots`, and the full list is in `docs/SETTINGS_CHECKLIST.md`.

## Changes after the pilot run

Before the real experiment I did a test run with screenshots of every page (`data/pilot_v1`). Four websites did not show their real content, so I replaced them:

| Original site | Problem | Replaced with |
|---|---|---|
| ikea.com/pl/en | "page not found" page | ikea.com/pl/pl |
| imdb.com/chart/top | blank bot check page | python.org |
| openstreetmap.org | "429 Too Many Requests" in Edge | samsung.com/pl |
| nytimes.com | captcha in Chrome, Edge and Brave, but the normal page in Firefox | aljazeera.com |

The New York Times one was the important one, because Firefox was loading a much heavier page than the others. After this I also made the script flag any page that looks blocked (empty title, almost nothing loaded, or words like "captcha" or "404" in the title). The second test run (`data/pilot`) and the main experiment had no flagged pages. In the NYT screenshots my IP address is blacked out.

## What is in the folders

| Path | Contents |
|---|---|
| `bench.py`, `analyze.py` | the measuring and analysis scripts |
| `config.json`, `sites.txt` | browser paths, timings, the 20 websites |
| `data/raw/runs.csv` | one row per run (all 84 runs) |
| `data/raw/pages.csv` | one row per loaded page |
| `data/raw/samples/` | second-by-second RAM and CPU for every run |
| `data/environment.json` | exact hardware, Windows and browser versions |
| `data/pilot_v1/`, `data/pilot/` | the two test runs, with screenshots |
| `results/` | tables and figures made by `analyze.py` |
| `docs/` | browser settings checklist and screenshots |

## Running it again

You need Windows, the four browsers and Python 3.10 or newer.

```
pip install -r requirements.txt
python bench.py setup chrome      (then edge, brave, firefox: apply the settings from docs/SETTINGS_CHECKLIST.md and close the browser)
python bench.py run               (about 2 hours, do not use the PC meanwhile)
python analyze.py
```

If a browser is installed somewhere else, change its path in `config.json`.

## Limitations

The websites are live, so their content (news, ads) changes a bit between runs. Selenium starts the browsers in automation mode, which is slightly different from normal use. I only tested one PC, one version of each browser and 20 websites, so the results should not be taken as true for every computer.
