"""Keep GitHub traffic for good: GitHub only shows the last 14 days.

Run daily by .github/workflows/traffic.yml. It reads the repository's traffic
(views, clones, referrers, popular pages) and public counters (stars, forks,
release downloads) from the GitHub API and merges them into CSV files in DATA_DIR,
which lives on the `traffic-data` branch. This is maintainer tooling run in CI;
it is not part of Atom, which makes no network calls.

Usage: python3 snapshot.py <data_dir>
Env:   GITHUB_REPOSITORY (owner/name), TRAFFIC_TOKEN (needs Administration: read
       for the traffic endpoints), GITHUB_TOKEN (fallback for the public counters).
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"


def get(path: str, token: str):
    req = urllib.request.Request(API + path, headers={
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "atom-traffic-snapshot",
        **({"Authorization": f"Bearer {token}"} if token else {}),
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def read_rows(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write_rows(path: str, fields: list[str], rows: list[dict]) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def merge_daily(path: str, fields: list[str], new: dict[str, dict]) -> list[dict]:
    """Rows keyed by date. GitHub revises recent days, so the newest value wins."""
    rows = {r["date"]: r for r in read_rows(path)}
    for date, row in new.items():
        rows[date] = {**rows.get(date, {}), **row, "date": date}
    out = [rows[d] for d in sorted(rows)]
    for r in out:
        for f in fields:
            r.setdefault(f, "")
    write_rows(path, fields, out)
    return out


def replace_day(path: str, fields: list[str], day: str, rows: list[dict]) -> None:
    """Snapshot tables (referrers, pages, releases): one block of rows per day."""
    kept = [r for r in read_rows(path) if r["date"] != day]
    write_rows(path, fields, kept + [{"date": day, **r} for r in rows])


def main() -> int:
    data = sys.argv[1]
    os.makedirs(data, exist_ok=True)
    repo = os.environ["GITHUB_REPOSITORY"]
    traffic_token = os.environ.get("TRAFFIC_TOKEN", "")
    public_token = traffic_token or os.environ.get("GITHUB_TOKEN", "")
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()

    # Public counters work with any token.
    info = get(f"/repos/{repo}", public_token)
    releases = get(f"/repos/{repo}/releases?per_page=100", public_token)
    assets = [{"tag": r["tag_name"], "asset": a["name"], "downloads": a["download_count"]}
              for r in releases for a in r.get("assets", [])]
    merge_daily(os.path.join(data, "counters.csv"),
                ["date", "stars", "forks", "watchers", "open_issues", "release_downloads"],
                {today: {"stars": info["stargazers_count"], "forks": info["forks_count"],
                         "watchers": info["subscribers_count"], "open_issues": info["open_issues_count"],
                         "release_downloads": sum(a["downloads"] for a in assets)}})
    replace_day(os.path.join(data, "release_downloads.csv"), ["date", "tag", "asset", "downloads"], today, assets)

    if not traffic_token:
        print("::warning::TRAFFIC_TOKEN is not set: saved stars/forks only, not views or clones.")
        return 0
    try:
        views = get(f"/repos/{repo}/traffic/views", traffic_token)
        clones = get(f"/repos/{repo}/traffic/clones", traffic_token)
        refs = get(f"/repos/{repo}/traffic/popular/referrers", traffic_token)
        paths = get(f"/repos/{repo}/traffic/popular/paths", traffic_token)
    except urllib.error.HTTPError as e:
        print(f"::error::traffic API returned {e.code}: TRAFFIC_TOKEN needs Administration: read on {repo}.")
        return 1

    daily: dict[str, dict] = {}
    for v in views["views"]:
        daily.setdefault(v["timestamp"][:10], {}).update(views=v["count"], view_uniques=v["uniques"])
    for c in clones["clones"]:
        daily.setdefault(c["timestamp"][:10], {}).update(clones=c["count"], clone_uniques=c["uniques"])
    rows = merge_daily(os.path.join(data, "daily.csv"),
                       ["date", "views", "view_uniques", "clones", "clone_uniques"], daily)
    # GitHub's own 14-day totals: the only de-duplicated unique visitors and cloners
    merge_daily(os.path.join(data, "window_14d.csv"),
                ["date", "views", "view_uniques", "clones", "clone_uniques"],
                {today: {"views": views["count"], "view_uniques": views["uniques"],
                         "clones": clones["count"], "clone_uniques": clones["uniques"]}})
    # 14-day rolling tops, as GitHub shows them on the day they were fetched
    replace_day(os.path.join(data, "referrers.csv"), ["date", "referrer", "count", "uniques"], today,
                [{"referrer": r["referrer"], "count": r["count"], "uniques": r["uniques"]} for r in refs])
    replace_day(os.path.join(data, "pages.csv"), ["date", "path", "count", "uniques"], today,
                [{"path": p["path"], "count": p["count"], "uniques": p["uniques"]} for p in paths])

    total = lambda k: sum(int(r[k] or 0) for r in rows)
    first = next((r["date"] for r in rows if int(r["views"] or 0) or int(r["clones"] or 0)), today)
    with open(os.path.join(data, "README.md"), "w", encoding="utf-8") as fh:
        fh.write(f"# {repo} traffic\n\nSaved daily by `.github/workflows/traffic.yml` on main. "
                 f"Updated {today}.\n\n| Since {first} | Total |\n|---|---|\n"
                 f"| Views | {total('views')} |\n| Unique visitors, summed per day | {total('view_uniques')} |\n"
                 f"| Clones (installs) | {total('clones')} |\n| Unique cloners, summed per day | {total('clone_uniques')} |\n"
                 f"| Stars | {info['stargazers_count']} |\n| Forks | {info['forks_count']} |\n\n"
                 f"**Last 14 days (GitHub's de-duplicated count):** {views['uniques']} unique visitors, "
                 f"{clones['uniques']} unique cloners.\n\n"
                 "The per-day sums count a person again on every day they come back, so they run higher "
                 "than the true number of people; GitHub only de-duplicates within its 14-day window "
                 "(`window_14d.csv` keeps that figure for every day).\n\nFiles: `daily.csv` (views, "
                 "unique visitors, clones and unique cloners per day), `window_14d.csv` (GitHub's 14-day "
                 "totals as of each day), "
                 "`counters.csv` (stars, forks, release downloads per day), `referrers.csv` and "
                 "`pages.csv` (GitHub's 14-day top lists, one block per day), `release_downloads.csv`.\n")
    print(f"saved {len(rows)} days; views {total('views')}, clones {total('clones')}, "
          f"unique cloners (14 days) {clones['uniques']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
