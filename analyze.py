#!/usr/bin/env python3
"""
Analyse benchmark output.

  python analyze.py            -> reads data/raw/,   writes results/
  python analyze.py --pilot    -> reads data/pilot/, writes results/pilot/

Outputs
  summary_by_browser_tabs.csv   n, median, IQR, mean, SD per browser x tab count x metric
  tests_kruskal.csv             Kruskal-Wallis test across the 4 browsers, per tab count & metric
  tests_pairwise.csv            Mann-Whitney U for every browser pair, Holm-corrected per tab count & metric
  scaling_slopes.csv            linear slope of each metric vs number of tabs, per browser, 95% bootstrap CI
  ranking_by_tabs.csv           browser rank (1 = lowest/best) per tab count & metric, by median
  per_site_load.csv             median page load time per site and browser
  data_quality.csv              failed pages, discarded/extra tabs, retries, low-memory flags
  fig_*.png                     median with interquartile range (IQR) vs tab count, one figure per metric
  results.md                    the key tables in readable form

Unit of analysis is the RUN (one browser launch). Page load time is first reduced
to the median over the pages of a run, so pages from one run are not treated as
independent samples.
"""
from __future__ import annotations

import argparse
import warnings
from itertools import combinations
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from scipy import stats  # noqa: E402

ROOT = Path(__file__).resolve().parent
ORDER = ["chrome", "edge", "brave", "firefox"]
LABEL = {"chrome": "Chrome", "edge": "Edge", "brave": "Brave", "firefox": "Firefox"}
COLOR = {"chrome": "#2a78d6", "edge": "#eb6834", "brave": "#1baf7a", "firefox": "#eda100"}
MARKER = {"chrome": "o", "edge": "s", "brave": "^", "firefox": "D"}
METRICS = {
    "uss_steady_mean_mb": "RAM, steady state (USS, MB)",
    "uss_peak_mb": "Peak RAM (USS, MB)",
    "rss_steady_mean_mb": "RAM, steady state (working set, MB)",
    "cpu_loading_cpu_s": "CPU time used while loading tabs (CPU-seconds)",
    "cpu_loading_pct": "CPU while loading tabs (% of total CPU)",
    "cpu_steady_pct": "CPU at steady state (% of total CPU)",
    "page_load_median_ms": "Page load time, median per run (ms)",
    "dcl_median_ms": "DOMContentLoaded, median per run (ms)",
}
FIGS = ["uss_steady_mean_mb", "uss_peak_mb", "cpu_loading_cpu_s", "cpu_loading_pct", "cpu_steady_pct", "page_load_median_ms"]


def holm(pvals: list[float]) -> list[float]:
    m = len(pvals)
    idx = np.argsort(pvals)
    adj = np.empty(m)
    running = 0.0
    for rank, i in enumerate(idx):
        running = max(running, (m - rank) * pvals[i])
        adj[i] = min(1.0, running)
    return adj.tolist()


def load(data: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    runs_all = pd.read_csv(data / "runs.csv")
    pages_all = pd.read_csv(data / "pages.csv")
    runs = runs_all[(runs_all.status == "ok") & (runs_all.warmup == 0)].copy()
    runs = runs.sort_values("attempt").drop_duplicates("run_id", keep="last")
    key = runs[["run_id", "attempt"]]
    pages = pages_all.merge(key, on=["run_id", "attempt"])
    good = pages[pages.ok == 1]
    if "suspect" in good:
        good = good[good.suspect == 0]  # blocked/captcha/error pages excluded from load-time medians
    per_run = good.groupby("run_id").agg(page_load_median_ms=("load_ms", "median"),
                                         dcl_median_ms=("dcl_ms", "median"))
    runs = runs.merge(per_run, left_on="run_id", right_index=True, how="left")
    runs["browser"] = pd.Categorical(runs.browser, [b for b in ORDER if b in set(runs.browser)], ordered=True)
    return runs_all, runs, pages


def summarize(runs: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (b, t), g in runs.groupby(["browser", "tabs"], observed=True):
        for m in METRICS:
            if m not in g:
                continue
            v = g[m].dropna()
            if v.empty:
                continue
            rows.append({"browser": b, "tabs": t, "metric": m, "n": len(v),
                         "median": v.median(), "q1": v.quantile(.25), "q3": v.quantile(.75),
                         "mean": v.mean(), "sd": v.std(ddof=1) if len(v) > 1 else np.nan,
                         "min": v.min(), "max": v.max()})
    return pd.DataFrame(rows)


def tests(runs: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    kw, pw = [], []
    for t, gt in runs.groupby("tabs"):
        for m in [m for m in METRICS if m in gt]:
            groups = {b: g[m].dropna().values for b, g in gt.groupby("browser", observed=True)}
            groups = {b: v for b, v in groups.items() if len(v) >= 2}
            if len(groups) >= 2:
                try:
                    h, p = stats.kruskal(*groups.values())
                except ValueError:
                    h, p = np.nan, np.nan
                kw.append({"tabs": t, "metric": m, "H": h, "p": p,
                           "n_per_browser": ",".join(f"{b}={len(v)}" for b, v in groups.items())})
            rows = []
            for a, b in combinations(groups, 2):
                u, p = stats.mannwhitneyu(groups[a], groups[b], alternative="two-sided")
                rows.append({"tabs": t, "metric": m, "a": a, "b": b, "U": u, "p_raw": p,
                             "median_a": np.median(groups[a]), "median_b": np.median(groups[b]),
                             "diff_median_a_minus_b": np.median(groups[a]) - np.median(groups[b])})
            if rows:
                for r, padj in zip(rows, holm([r["p_raw"] for r in rows])):
                    r["p_holm"] = padj
                pw += rows
    return pd.DataFrame(kw), pd.DataFrame(pw)


def scaling(runs: pd.DataFrame, n_boot: int = 2000, seed: int = 71519) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    out = []
    for b, g in runs.groupby("browser", observed=True):
        if g.tabs.nunique() < 2:
            continue
        for m in ["uss_steady_mean_mb", "uss_peak_mb", "cpu_loading_cpu_s", "cpu_loading_pct",
                  "cpu_steady_pct", "page_load_median_ms"]:
            if m not in g:
                continue
            d = g[["tabs", m]].dropna()
            if d.tabs.nunique() < 2:
                continue
            fit = stats.linregress(d.tabs, d[m])
            boots = []
            strata = [s for _, s in d.groupby("tabs")]
            for _ in range(n_boot):
                bs = pd.concat([s.iloc[rng.integers(0, len(s), len(s))] for s in strata])
                if bs.tabs.nunique() >= 2:
                    boots.append(stats.linregress(bs.tabs, bs[m]).slope)
            out.append({"browser": b, "metric": m, "slope_per_tab": fit.slope,
                        "ci95_low": np.percentile(boots, 2.5), "ci95_high": np.percentile(boots, 97.5),
                        "intercept": fit.intercept, "r2": fit.rvalue ** 2, "n_runs": len(d)})
    return pd.DataFrame(out)


def ranking(summary: pd.DataFrame) -> pd.DataFrame:
    s = summary.copy()
    s["rank"] = s.groupby(["metric", "tabs"])["median"].rank(method="min")
    return s.pivot_table(index=["metric", "tabs"], columns="browser", values="rank", observed=True).reset_index()


def quality(runs_all: pd.DataFrame, pages: pd.DataFrame) -> pd.DataFrame:
    r = runs_all[runs_all.warmup == 0]
    q = r.groupby("browser").agg(runs_total=("run_id", "count"),
                                 runs_ok=("status", lambda s: (s == "ok").sum()),
                                 retries=("attempt", lambda a: (a > 1).sum()),
                                 pages_failed=("pages_failed", "sum"),
                                 min_available_mb=("sys_available_min_mb", "min"),
                                 uss_fallbacks=("uss_fallbacks", "sum"),
                                 processes_killed_after=("killed_after", "sum"))
    disc = pd.to_numeric(r.discarded_tabs, errors="coerce")
    if "pages_suspect" in r:
        q["pages_suspect"] = r.groupby("browser").pages_suspect.sum()
    q["discarded_tabs"] = disc.groupby(r.browser).sum(min_count=1)
    q["extra_tabs_runs"] = (pd.to_numeric(r.extra_tabs, errors="coerce") > 0).groupby(r.browser).sum()
    return q.reset_index()


def figure(summary: pd.DataFrame, metric: str, out: Path) -> None:
    d = summary[summary.metric == metric]
    if d.empty:
        return
    fig, ax = plt.subplots(figsize=(6.4, 4.2), dpi=200)
    tabs = sorted(d.tabs.unique())
    n = d.browser.nunique()
    width = 0.12 * (max(tabs) - min(tabs) or 1) / max(n, 1)
    for k, b in enumerate([b for b in ORDER if b in set(d.browser)]):
        g = d[d.browser == b].sort_values("tabs")
        x = g.tabs + (k - (n - 1) / 2) * width  # small horizontal dodge so IQR bars don't overlap
        ax.errorbar(x, g["median"], yerr=[g["median"] - g.q1, g.q3 - g["median"]],
                    color=COLOR[b], marker=MARKER[b], markersize=6, linewidth=2, capsize=3,
                    label=LABEL[b])
        last = g.iloc[-1]
        ax.annotate(LABEL[b], (x.iloc[-1], last["median"]), xytext=(8, 0), textcoords="offset points",
                    va="center", fontsize=8, color="#333333")
    ax.set_xticks(tabs)
    ax.set_xlabel("Open tabs")
    ax.set_ylabel(METRICS[metric])
    ax.set_ylim(bottom=0)
    ax.grid(axis="y", color="#e5e5e5", linewidth=0.8)
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(frameon=False, fontsize=8, loc="upper left")
    ax.set_title(METRICS[metric] + " - median and IQR", fontsize=10)
    fig.tight_layout()
    fig.savefig(out / f"fig_{metric}.png")
    plt.close(fig)


def md_table(df: pd.DataFrame, floatfmt: str = "{:.1f}") -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    for r in df.itertuples(index=False):
        cells = [floatfmt.format(v) if isinstance(v, (float, np.floating)) and not pd.isna(v) else str(v)
                 for v in r]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main() -> None:
    warnings.filterwarnings("ignore", category=RuntimeWarning)  # e.g. Kruskal-Wallis on identical values
    ap = argparse.ArgumentParser()
    ap.add_argument("--pilot", action="store_true")
    a = ap.parse_args()
    data = ROOT / "data" / ("pilot" if a.pilot else "raw")
    out = ROOT / "results" / ("pilot" if a.pilot else "")
    out.mkdir(parents=True, exist_ok=True)

    runs_all, runs, pages = load(data)
    summary = summarize(runs)
    kw, pw = tests(runs)
    sl = scaling(runs)
    rk = ranking(summary)
    q = quality(runs_all, pages)
    per_site = (pages[pages.ok == 1].groupby(["url", "browser"]).load_ms.median()
                .unstack("browser").reindex(columns=[b for b in ORDER if b in set(pages.browser)]))

    summary.to_csv(out / "summary_by_browser_tabs.csv", index=False)
    kw.to_csv(out / "tests_kruskal.csv", index=False)
    pw.to_csv(out / "tests_pairwise.csv", index=False)
    sl.to_csv(out / "scaling_slopes.csv", index=False)
    rk.to_csv(out / "ranking_by_tabs.csv", index=False)
    q.to_csv(out / "data_quality.csv", index=False)
    per_site.to_csv(out / "per_site_load.csv")
    for m in FIGS:
        figure(summary, m, out)

    md = ["# Results (generated by analyze.py)\n", f"Runs analysed: {len(runs)}\n"]
    for m in FIGS:
        t = summary[summary.metric == m].pivot_table(index="tabs", columns="browser", values="median",
                                                      observed=True)
        t = t[[b for b in ORDER if b in t.columns]].reset_index()
        t["tabs"] = t["tabs"].astype(int)
        md += [f"\n## {METRICS[m]} - median per browser\n", md_table(t)]
    if not sl.empty:
        md += ["\n## Scaling: change per additional tab (slope, 95% bootstrap CI)\n",
               md_table(sl[["browser", "metric", "slope_per_tab", "ci95_low", "ci95_high", "r2"]], "{:.3f}")]
    if not kw.empty:
        md += ["\n## Kruskal-Wallis across browsers\n", md_table(kw, "{:.4f}")]
    md += ["\n## Data quality\n", md_table(q)]
    (out / "results.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print((out / "results.md").read_text(encoding="utf-8"))
    print(f"\nAll outputs written to {out}")


if __name__ == "__main__":
    main()
