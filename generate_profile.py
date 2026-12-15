import datetime
import hashlib
import html
import json
import os
import subprocess
import unicodedata
from pathlib import Path

import requests
from PIL import Image, ImageEnhance

ROOT = Path(__file__).resolve().parent
AVATAR_PATH = ROOT / "assets" / "avatar.png"
CACHE_PATH = ROOT / "cache" / "loc_cache.json"

USERNAME = os.environ.get("GITHUB_USERNAME", "gzx5418")
DISPLAY_NAME = os.environ.get("DISPLAY_NAME", "gzx5418")
FOCUS_TEXT = os.environ.get("FOCUS_TEXT", "AI Agents, Software Tools")
TOP_REPOS_TEXT = os.environ.get("TOP_REPOS_TEXT", "lvyan-legal-agent, elder-care-app")
EMAIL_TEXT = os.environ.get("EMAIL_TEXT", "3221203462@qq.com")

GRAPHQL_URL = "https://api.github.com/graphql"


def get_token() -> str:
    token = os.environ.get("ACCESS_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if token:
        return token.strip()
    try:
        out = subprocess.check_output(["gh", "auth", "token"], text=True, stderr=subprocess.DEVNULL)
        return out.strip()
    except Exception:
        return ""


def graphql_query(query: str, variables: dict, token: str) -> dict:
    headers = {
        "Authorization": f"bearer {token}",
        "Content-Type": "application/json",
    }
    resp = requests.post(GRAPHQL_URL, json={"query": query, "variables": variables}, headers=headers, timeout=30)
    resp.raise_for_status()
    payload = resp.json()
    if "errors" in payload:
        raise RuntimeError(f"GraphQL error: {payload['errors']}")
    return payload["data"]


def display_width(text: str) -> int:
    width = 0
    for ch in text:
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            width += 2
        else:
            width += 1
    return width


def format_uptime(created_iso: str) -> str:
    created = datetime.datetime.fromisoformat(created_iso.replace("Z", "+00:00")).date()
    today = datetime.datetime.now(datetime.timezone.utc).date()

    years = today.year - created.year
    months = today.month - created.month
    days = today.day - created.day

    if days < 0:
        months -= 1
        prev_month_last = today.replace(day=1) - datetime.timedelta(days=1)
        days += prev_month_last.day
    if months < 0:
        years -= 1
        months += 12

    parts = []
    if years:
        parts.append(f"{years} {'year' if years == 1 else 'years'}")
    if months or years:
        parts.append(f"{months} {'month' if months == 1 else 'months'}")
    parts.append(f"{days} {'day' if days == 1 else 'days'}")
    return ", ".join(parts)


def fetch_github_stats(username: str, token: str) -> dict:
    overview_query = """
    query($login: String!) {
      user(login: $login) {
        login
        name
        createdAt
        followers { totalCount }
        repositories(first: 100, ownerAffiliations: OWNER) {
          totalCount
          nodes {
            nameWithOwner
            isFork
            stargazerCount
            defaultBranchRef {
              name
              target {
                ... on Commit {
                  oid
                }
              }
            }
            languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
              edges {
                size
                node { name }
              }
            }
          }
        }
        repositoriesContributedTo(first: 100, contributionTypes: [COMMIT, ISSUE, PULL_REQUEST, REPOSITORY]) {
          totalCount
        }
      }
    }
    """
    data = graphql_query(overview_query, {"login": username}, token)
    user = data["user"]
    user_id_query = """
    query($login: String!) {
      user(login: $login) { id }
    }
    """
    user_id = graphql_query(user_id_query, {"login": username}, token)["user"]["id"]

    created_dt = datetime.datetime.fromisoformat(user["createdAt"].replace("Z", "+00:00"))
    now_dt = datetime.datetime.now(datetime.timezone.utc)

    # Sum contributions year by year
    total_commits = 0
    total_issues = 0
    total_prs = 0
    contrib_query = """
    query($login: String!, $from: DateTime!, $to: DateTime!) {
      user(login: $login) {
        contributionsCollection(from: $from, to: $to) {
          totalCommitContributions
          restrictedContributionsCount
          totalIssueContributions
          totalPullRequestContributions
        }
      }
    }
    """
    for year in range(created_dt.year, now_dt.year + 1):
        start = datetime.datetime(year, 1, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)
        end = datetime.datetime(year, 12, 31, 23, 59, 59, tzinfo=datetime.timezone.utc)
        if start < created_dt:
            start = created_dt
        if end > now_dt:
            end = now_dt
        c_data = graphql_query(
            contrib_query,
            {"login": username, "from": start.isoformat(), "to": end.isoformat()},
            token,
        )
        cc = c_data["user"]["contributionsCollection"]
        total_commits += cc["totalCommitContributions"] + cc["restrictedContributionsCount"]
        total_issues += cc["totalIssueContributions"]
        total_prs += cc["totalPullRequestContributions"]

    # Language totals & stars across owned repos
    lang_sizes: dict[str, int] = {}
    total_stars = 0
    repos = user["repositories"]["nodes"]
    for repo in repos:
        total_stars += repo["stargazerCount"]
        if repo["isFork"]:
            continue
        for edge in repo["languages"]["edges"]:
            name = edge["node"]["name"]
            lang_sizes[name] = lang_sizes.get(name, 0) + edge["size"]

    # Filter out markup/config/shell noise so top languages highlight programming languages
    ignored_langs = {"HTML", "CSS", "Batchfile", "PowerShell", "Makefile", "Shell", "TeX", "Jupyter Notebook"}
    filtered_langs = {k: v for k, v in lang_sizes.items() if k not in ignored_langs}
    lang_source = filtered_langs if len(filtered_langs) >= 3 else lang_sizes
    top_langs = [name for name, _ in sorted(lang_source.items(), key=lambda kv: kv[1], reverse=True)[:4]]

    # Calculate lines of code with cache
    cache = {}
    if CACHE_PATH.exists():
        try:
            cache = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    loc_query = """
    query($owner: String!, $name: String!, $authorId: ID!, $cursor: String) {
      repository(owner: $owner, name: $name) {
        defaultBranchRef {
          target {
            ... on Commit {
              history(first: 100, author: {id: $authorId}, after: $cursor) {
                pageInfo {
                  hasNextPage
                  endCursor
                }
                edges {
                  node {
                    additions
                    deletions
                  }
                }
              }
            }
          }
        }
      }
    }
    """
    new_cache = {}
    loc_add = 0
    loc_del = 0
    for repo in repos:
        if repo["isFork"] or not repo["defaultBranchRef"]:
            continue
        full_name = repo["nameWithOwner"]
        cache_key = hashlib.sha256(full_name.encode("utf-8")).hexdigest()[:16]
        head_oid = repo["defaultBranchRef"]["target"]["oid"]
        cached = cache.get(cache_key)
        if cached and cached.get("oid") == head_oid:
            add_cnt = cached["additions"]
            del_cnt = cached["deletions"]
        else:
            owner, name = full_name.split("/", 1)
            add_cnt = 0
            del_cnt = 0
            cursor = None
            while True:
                r_data = graphql_query(
                    loc_query,
                    {"owner": owner, "name": name, "authorId": user_id, "cursor": cursor},
                    token,
                )
                branch = r_data["repository"]["defaultBranchRef"]
                if not branch:
                    break
                hist = branch["target"]["history"]
                for edge in hist["edges"]:
                    add_cnt += edge["node"]["additions"]
                    del_cnt += edge["node"]["deletions"]
                if not hist["pageInfo"]["hasNextPage"]:
                    break
                cursor = hist["pageInfo"]["endCursor"]
        new_cache[cache_key] = {"oid": head_oid, "additions": add_cnt, "deletions": del_cnt}
        loc_add += add_cnt
        loc_del += del_cnt

    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(new_cache, indent=2), encoding="utf-8")

    return {
        "login": user["login"],
        "created_date": created_dt.strftime("%Y-%m-%d"),
        "uptime": format_uptime(user["createdAt"]),
        "languages": ", ".join(top_langs) if top_langs else "Python",
        "repos": user["repositories"]["totalCount"],
        "contributed": user["repositoriesContributedTo"]["totalCount"],
        "stars": total_stars,
        "commits": total_commits,
        "followers": user["followers"]["totalCount"],
        "issues": total_issues,
        "prs": total_prs,
        "loc_total": loc_add - loc_del,
        "loc_add": loc_add,
        "loc_del": loc_del,
    }


def build_avatar_ascii(
    img_path: Path,
    x: int = 20,
    y_start: float = 30.0,
    cols: int = 52,
    rows: int = 26,
    line_h: float = 15.0,
    dark: bool = True,
    crop_box: tuple[float, float, float, float] = (0.18, 0.18, 0.96, 0.96),
) -> str:
    img = Image.open(img_path)
    w, h = img.size
    img = img.crop((int(w * crop_box[0]), int(h * crop_box[1]), int(w * crop_box[2]), int(h * crop_box[3])))
    im_rgb = img.convert("RGB")
    im_rgb = ImageEnhance.Color(im_rgb).enhance(1.3)
    im_rgb = ImageEnhance.Contrast(im_rgb).enhance(1.2)
    im_rgb = im_rgb.resize((cols, rows), Image.Resampling.LANCZOS)
    im_gray = im_rgb.convert("L")

    chars_dark = "*+=#%@"
    chars_light = "@%#*+=-:."
    lines = []
    for r in range(rows):
        spans = []
        cur_color = None
        cur_text = ""
        for c in range(cols):
            rr, gg, bb = im_rgb.getpixel((c, r))
            lum = im_gray.getpixel((c, r))
            if dark:
                if lum < 85:
                    rr = min(255, int(rr * 1.15 + 32))
                    gg = min(255, int(gg * 1.15 + 32))
                    bb = min(255, int(bb * 1.15 + 32))
                ch = chars_dark[int(lum / 255 * (len(chars_dark) - 1))]
            else:
                if lum > 225:
                    rr, gg, bb = min(rr, 200), min(gg, 200), min(bb, 200)
                ch = chars_light[int(min(lum, 230) / 255 * (len(chars_light) - 1))]
            rq, gq, bq = (rr // 8) * 8, (gg // 8) * 8, (bb // 8) * 8
            col = f"#{rq:02x}{gq:02x}{bq:02x}"
            if col == cur_color:
                cur_text += ch
            else:
                if cur_text:
                    spans.append(f'<tspan fill="{cur_color}">{html.escape(cur_text)}</tspan>')
                cur_color = col
                cur_text = ch
        if cur_text:
            spans.append(f'<tspan fill="{cur_color}">{html.escape(cur_text)}</tspan>')
        lines.append(f'<tspan x="{x}" y="{y_start + r * line_h:.1f}">' + "".join(spans) + "</tspan>")
    return "\n".join(lines)


def dot_line(key: str, val: str, total_width: int = 58) -> str:
    # Format: ". <key>: <dots> <val>"
    used = 2 + display_width(key) + 2 + 1 + display_width(val)
    dots_len = max(1, total_width - used)
    return "." * dots_len


def header_line(title: str, total_width: int = 58, prefix_dash: bool = True) -> str:
    prefix = f"- {title} " if prefix_dash else f"{title} "
    dash_len = max(2, total_width - display_width(prefix))
    return "-" * dash_len


def render_svg(stats: dict, dark: bool = True) -> str:
    if dark:
        palette = {
            "bg": "#161b22",
            "border": "#30363d",
            "fg": "#c9d1d9",
            "key": "#ffa657",
            "val": "#a5d6ff",
            "muted": "#6e7681",
            "add": "#3fb950",
            "del": "#f85149",
            "blocks": ["#21262d", "#f85149", "#3fb950", "#d29922", "#58a6ff", "#bc8cff", "#39c5cf", "#c9d1d9"],
        }
    else:
        palette = {
            "bg": "#ffffff",
            "border": "#d0d7de",
            "fg": "#24292f",
            "key": "#bc4c00",
            "val": "#0550ae",
            "muted": "#8c959f",
            "add": "#1a7f37",
            "del": "#cf222e",
            "blocks": ["#eaeef2", "#cf222e", "#1a7f37", "#9a6700", "#0969da", "#8250df", "#1b7c83", "#24292f"],
        }

    ascii_art = build_avatar_ascii(AVATAR_PATH, x=20, y_start=32.0, cols=52, rows=26, line_h=15.0, dark=dark)
    rx = 400
    total_w = 57

    def kv_tspan(y: int, key: str, val: str) -> str:
        dots = dot_line(key, val, total_w)
        return (
            f'<tspan x="{rx}" y="{y}" class="cc">. </tspan>'
            f'<tspan class="key">{html.escape(key)}</tspan>:'
            f'<tspan class="cc"> {dots} </tspan>'
            f'<tspan class="value">{html.escape(val)}</tspan>'
        )

    def split_kv_tspan(y: int, k1: str, v1: str, k2: str, v2: str, extra1: str = "", left_col_w: int = 30) -> str:
        # Left part target left_col_w chars, right part fills remaining to total_w
        left_plain = f". {k1}: {v1}{extra1}"
        left_dots = "." * max(1, left_col_w - display_width(left_plain) - 1)
        right_plain = f" | {k2}: {v2}"
        right_dots = "." * max(1, total_w - left_col_w - display_width(right_plain) - 1)

        extra_xml = ""
        if extra1:
            # e.g. " {Contributed: 5}"
            extra_xml = f' {{<tspan class="key">Contributed</tspan>: <tspan class="value">{stats["contributed"]}</tspan>}}'

        return (
            f'<tspan x="{rx}" y="{y}" class="cc">. </tspan>'
            f'<tspan class="key">{html.escape(k1)}</tspan>:'
            f'<tspan class="cc"> {left_dots} </tspan>'
            f'<tspan class="value">{html.escape(v1)}</tspan>{extra_xml}'
            f'<tspan class="cc"> | </tspan>'
            f'<tspan class="key">{html.escape(k2)}</tspan>:'
            f'<tspan class="cc"> {right_dots} </tspan>'
            f'<tspan class="value">{html.escape(v2)}</tspan>'
        )

    repos_str = f'{stats["repos"]}'
    contrib_suffix = f' {{Contributed: {stats["contributed"]}}}'
    stars_str = f'{stats["stars"]:,}'
    commits_str = f'{stats["commits"]:,}'
    followers_str = f'{stats["followers"]:,}'
    issues_str = f'{stats["issues"]:,}'
    prs_str = f'{stats["prs"]:,}'

    loc_total_str = f'{stats["loc_total"]:,}'
    loc_add_str = f'{stats["loc_add"]:,}'
    loc_del_str = f'{stats["loc_del"]:,}'
    loc_plain_val = f'{loc_total_str} ( {loc_add_str}++, {loc_del_str}-- )'
    loc_dots = dot_line("Lines of Code", loc_plain_val, total_w)

    title_str = f'{stats["login"]}@github'
    title_dashes = header_line(title_str, total_w, prefix_dash=False)
    contact_dashes = header_line("Contact", total_w, prefix_dash=True)
    stats_dashes = header_line("GitHub Stats", total_w, prefix_dash=True)

    # Terminal palette color blocks at bottom right
    block_rects = []
    for idx, bcol in enumerate(palette["blocks"]):
        bx = rx + idx * 28
        block_rects.append(f'<rect x="{bx}" y="394" width="24" height="14" rx="2" fill="{bcol}"/>')

    svg = f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="915" height="436" viewBox="0 0 915 436">
<style>
  text, tspan {{
    white-space: pre;
    font-family: "Consolas", "SFMono-Regular", "Liberation Mono", "Courier New", monospace;
  }}
  .key {{ fill: {palette["key"]}; }}
  .value {{ fill: {palette["val"]}; }}
  .cc {{ fill: {palette["muted"]}; }}
  .addColor {{ fill: {palette["add"]}; }}
  .delColor {{ fill: {palette["del"]}; }}
</style>
<rect width="915" height="436" fill="{palette["bg"]}" stroke="{palette["border"]}" stroke-width="1" rx="12"/>
<text x="20" y="32" font-size="11.5" fill="{palette["fg"]}">
{ascii_art}
</text>
<text x="{rx}" y="34" font-size="14.5" fill="{palette["fg"]}">
<tspan x="{rx}" y="34" class="key" font-weight="bold">{html.escape(title_str)}</tspan><tspan class="cc"> {title_dashes}</tspan>
{kv_tspan(56, "Name", DISPLAY_NAME)}
{kv_tspan(77, "Created", stats["created_date"])}
{kv_tspan(98, "Uptime", stats["uptime"])}
{kv_tspan(119, "Focus", FOCUS_TEXT)}
{kv_tspan(140, "Languages", stats["languages"])}
{kv_tspan(161, "Top Repos", TOP_REPOS_TEXT)}
<tspan x="{rx}" y="191" class="cc">- </tspan><tspan class="key" font-weight="bold">Contact</tspan><tspan class="cc"> {contact_dashes}</tspan>
{kv_tspan(213, "GitHub", f'github.com/{stats["login"]}')}
{kv_tspan(234, "Email", EMAIL_TEXT)}
<tspan x="{rx}" y="264" class="cc">- </tspan><tspan class="key" font-weight="bold">GitHub Stats</tspan><tspan class="cc"> {stats_dashes}</tspan>
{split_kv_tspan(286, "Repos", repos_str, "Stars", stars_str, extra1=contrib_suffix, left_col_w=32)}
{split_kv_tspan(307, "Commits", commits_str, "Followers", followers_str, left_col_w=32)}
{split_kv_tspan(328, "Issues", issues_str, "Pull Requests", prs_str, left_col_w=32)}
<tspan x="{rx}" y="349" class="cc">. </tspan><tspan class="key">Lines of Code</tspan>:<tspan class="cc"> {loc_dots} </tspan><tspan class="value">{loc_total_str}</tspan> ( <tspan class="addColor">{loc_add_str}++</tspan>, <tspan class="delColor">{loc_del_str}--</tspan> )
</text>
{"".join(block_rects)}
</svg>
'''
    return svg


def main():
    token = get_token()
    if not token:
        raise RuntimeError("Missing GITHUB_TOKEN or ACCESS_TOKEN environment variable.")
    stats = fetch_github_stats(USERNAME, token)
    print("Fetched stats:", json.dumps(stats, ensure_ascii=False))
    (ROOT / "dark_mode.svg").write_text(render_svg(stats, dark=True), encoding="utf-8")
    (ROOT / "light_mode.svg").write_text(render_svg(stats, dark=False), encoding="utf-8")
    print("Generated dark_mode.svg and light_mode.svg successfully.")


if __name__ == "__main__":
    main()
