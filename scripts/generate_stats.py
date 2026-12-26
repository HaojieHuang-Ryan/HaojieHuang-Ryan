#!/usr/bin/env python3
"""Generate clean GitHub-native light/dark SVG contribution breakdown cards.

Reads live 2026 (or current year) contribution data from GitHub GraphQL API.
Private repository names are supplied via the CATEGORY_MAP_JSON environment
variable (stored in GitHub Actions Secrets) so no private repo names are ever
committed to this public profile repository.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import pathlib
import sys
import urllib.request
import xml.etree.ElementTree as ET

GRAPHQL_URL = "https://api.github.com/graphql"

# Default fallback covers public repositories only (safe to keep in public repo).
DEFAULT_CATEGORY_MAP = {
    "commercial": [],
    "infra": [],
    "opensource": ["gitdeck", "Xingsheng", "HaojieHuang-Ryan", "GPA_Calculator", "Brain_Tumor_Detection"],
}

QUERY = """
query($from: DateTime!, $to: DateTime!, $since: GitTimestamp!, $until: GitTimestamp!, $authorId: ID!) {
  viewer {
    login
    contributionsCollection(from: $from, to: $to) {
      contributionCalendar {
        totalContributions
      }
      totalCommitContributions
      totalPullRequestContributions
      commitContributionsByRepository(maxRepositories: 100) {
        repository {
          name
          nameWithOwner
          isPrivate
        }
        contributions {
          totalCount
        }
      }
      pullRequestContributionsByRepository(maxRepositories: 100) {
        repository {
          name
          nameWithOwner
          isPrivate
        }
        contributions {
          totalCount
        }
      }
    }
    repositories(first: 100, affiliations: [OWNER, ORGANIZATION_MEMBER, COLLABORATOR], orderBy: {field: PUSHED_AT, direction: DESC}) {
      nodes {
        name
        nameWithOwner
        isPrivate
        pushedAt
        defaultBranchRef {
          target {
            ... on Commit {
              history(since: $since, until: $until, author: {id: $authorId}) {
                totalCount
              }
            }
          }
        }
      }
    }
  }
}
"""

VIEWER_ID_QUERY = "{ viewer { id login } }"


def graphql(token: str, query: str, variables: dict | None = None) -> dict:
    payload = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    req = urllib.request.Request(
        GRAPHQL_URL,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "profile-contribution-breakdown",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "errors" in data:
        raise RuntimeError(f"GraphQL errors: {data['errors']}")
    return data["data"]


def load_category_map() -> dict[str, set[str]]:
    raw = os.environ.get("CATEGORY_MAP_JSON", "").strip()
    if raw:
        parsed = json.loads(raw)
    else:
        parsed = DEFAULT_CATEGORY_MAP
    return {k: {item.lower() for item in v} for k, v in parsed.items()}


def fetch_breakdown(token: str, year: int) -> tuple[int, list[dict]]:
    viewer_info = graphql(token, VIEWER_ID_QUERY)["viewer"]
    author_id = viewer_info["id"]

    from_iso = f"{year}-01-01T00:00:00Z"
    to_iso = f"{year}-12-31T23:59:59Z"
    data = graphql(
        token,
        QUERY,
        {"from": from_iso, "to": to_iso, "since": from_iso, "until": to_iso, "authorId": author_id},
    )["viewer"]

    cc = data["contributionsCollection"]
    total = int(cc["contributionCalendar"]["totalContributions"])

    cat_map = load_category_map()
    counts = {"commercial": 0, "infra": 0, "opensource": 0}
    seen_repos: set[str] = set()

    def match_category(name: str, full_name: str, is_private: bool) -> str | None:
        nl = name.lower()
        fl = full_name.lower()
        for key in ("commercial", "infra", "opensource"):
            rules = cat_map.get(key, set())
            if nl in rules or fl in rules:
                return key
        if not is_private:
            return "opensource"
        return None

    # 1. Count commits on accessible repos (captures private repos accurately).
    for repo in data["repositories"]["nodes"]:
        if not repo:
            continue
        name = repo["name"]
        full_name = repo["nameWithOwner"]
        is_private = bool(repo["isPrivate"])
        ref = repo.get("defaultBranchRef")
        if not ref or not ref.get("target"):
            continue
        c = int(ref["target"]["history"]["totalCount"])
        if c <= 0:
            continue
        cat = match_category(name, full_name, is_private)
        if cat:
            counts[cat] += c
            seen_repos.add(full_name.lower())

    # 2. Add public contributions in external/org repos not in viewer.repositories
    #    (e.g. open-source PRs or commits to public repos of external orgs).
    for bucket in ("commitContributionsByRepository", "pullRequestContributionsByRepository"):
        for item in cc.get(bucket, []):
            repo = item["repository"]
            full_name = repo["nameWithOwner"]
            if full_name.lower() in seen_repos and bucket == "commitContributionsByRepository":
                continue
            c = int(item["contributions"]["totalCount"])
            if c <= 0:
                continue
            cat = match_category(repo["name"], full_name, bool(repo["isPrivate"]))
            if cat:
                counts[cat] += c

    categorized_sum = sum(counts.values())
    other_private = max(0, total - categorized_sum)
    if categorized_sum > total:
        total = categorized_sum

    items = [
        {
            "key": "commercial",
            "en": "Commercial & Web",
            "zh": "商业产品与官网",
            "count": counts["commercial"],
            "light": "#1a7f37",
            "dark": "#3fb950",
        },
        {
            "key": "infra",
            "en": "Infra & Ops",
            "zh": "运维与基础设施",
            "count": counts["infra"],
            "light": "#0969da",
            "dark": "#58a6ff",
        },
        {
            "key": "opensource",
            "en": "Open Source & Tools",
            "zh": "开源与效率工具",
            "count": counts["opensource"],
            "light": "#8250df",
            "dark": "#a371f7",
        },
        {
            "key": "private_work",
            "en": "Other Private Work",
            "zh": "其他私有项目贡献",
            "count": other_private,
            "light": "#afb8c1",
            "dark": "#484f58",
        },
    ]
    return total, [it for it in items if it["count"] > 0]


def render_svg(total: int, items: list[dict], year: int, lang: str, theme: str, updated: str) -> str:
    width = 840
    height = 148
    pad_x = 22
    bar_y = 50
    bar_h = 10
    bar_w = width - pad_x * 2

    if theme == "dark":
        bg = "#0d1117"
        border = "#30363d"
        title_fg = "#e6edf3"
        muted_fg = "#8b949e"
        track_bg = "#21262d"
        val_fg = "#c9d1d9"
    else:
        bg = "#ffffff"
        border = "#d1d9e0"
        title_fg = "#1f2328"
        muted_fg = "#59636e"
        track_bg = "#eaeef2"
        val_fg = "#1f2328"

    if lang == "zh":
        title = f"{year} 贡献分布"
        subtitle = f"全年共 {total:,} 次贡献（含私有仓库）· 更新于 {updated}"
        font = "-apple-system, BlinkMacSystemFont, 'PingFang SC', 'Noto Sans SC', 'Segoe UI', Helvetica, Arial, sans-serif"
    else:
        title = f"{year} Contribution Breakdown"
        subtitle = f"{total:,} contributions (incl. private) · updated {updated}"
        font = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"

    # Compute segmented bar widths with minimum visible width for small non-zero slices
    gap = 3
    n = len(items)
    usable_w = bar_w - gap * max(0, n - 1)
    min_seg = 10.0
    raw_widths = [(it["count"] / total) * usable_w if total else 0.0 for it in items]
    adjusted = [max(min_seg, w) for w in raw_widths]
    scale = usable_w / sum(adjusted) if sum(adjusted) > 0 else 1.0
    seg_widths = [w * scale for w in adjusted]

    bar_rects = []
    cx = float(pad_x)
    for idx, (it, sw) in enumerate(zip(items, seg_widths)):
        color = it[theme]
        # Round outer corners neatly via clipPath
        bar_rects.append(
            f'    <rect x="{cx:.2f}" y="{bar_y}" width="{sw:.2f}" height="{bar_h}" fill="{color}" />'
        )
        cx += sw + gap

    # 2x2 legend layout
    legend_svg = []
    col_w = (width - pad_x * 2) / 2
    for idx, it in enumerate(items):
        col = idx % 2
        row = idx // 2
        lx = pad_x + col * col_w
        ly = 90 + row * 28
        pct = (it["count"] / total * 100.0) if total else 0.0
        color = it[theme]
        label = html.escape(it[lang])
        count_str = html.escape(f'{it["count"]:,}')
        pct_str = html.escape(f"{pct:.1f}%")
        right_x = lx + col_w - (24 if col == 0 else 0)
        legend_svg.append(
            f'  <circle cx="{lx + 5:.1f}" cy="{ly - 4:.1f}" r="4.5" fill="{color}" />\n'
            f'  <text x="{lx + 18:.1f}" y="{ly}" fill="{title_fg}" font-size="13" font-weight="500">{label}</text>\n'
            f'  <text x="{right_x:.1f}" y="{ly}" fill="{val_fg}" font-size="13" font-weight="600" text-anchor="end">'
            f'{count_str}<tspan fill="{muted_fg}" font-weight="400">  ({pct_str})</tspan></text>'
        )

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(title)}: {html.escape(subtitle)}">
  <defs>
    <clipPath id="bar-clip">
      <rect x="{pad_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="5" ry="5" />
    </clipPath>
  </defs>
  <style>
    text {{ font-family: {font}; }}
  </style>
  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="6" ry="6" fill="{bg}" stroke="{border}" />
  <text x="{pad_x}" y="31" fill="{title_fg}" font-size="14" font-weight="600">{html.escape(title)}</text>
  <text x="{width - pad_x}" y="31" fill="{muted_fg}" font-size="12" text-anchor="end">{html.escape(subtitle)}</text>
  <rect x="{pad_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="5" ry="5" fill="{track_bg}" />
  <g clip-path="url(#bar-clip)">
{chr(10).join(bar_rects)}
  </g>
{chr(10).join(legend_svg)}
</svg>
"""
    ET.fromstring(svg)
    return svg


def main() -> int:
    token = os.environ.get("STATS_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("Error: STATS_TOKEN or GITHUB_TOKEN must be set.", file=sys.stderr)
        return 1

    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    year = int(os.environ.get("STATS_YEAR", now.year))
    updated = now.strftime("%Y-%m-%d")

    total, items = fetch_breakdown(token, year)

    out_dir = pathlib.Path(__file__).resolve().parent.parent / "assets"
    out_dir.mkdir(parents=True, exist_ok=True)

    for lang in ("en", "zh"):
        for theme in ("light", "dark"):
            svg = render_svg(total, items, year, lang, theme, updated)
            (out_dir / f"contributions-{lang}-{theme}.svg").write_text(svg, encoding="utf-8")

    summary = ", ".join(f"{it['key']}={it['count']}" for it in items)
    print(f"Generated {year} breakdown (total={total}): {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
