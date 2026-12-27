"""Bend Market Pulse: builds index.html from FRED and Flexmls CSV."""
import csv
import html
import io
import os
import statistics
import urllib.request
from datetime import date, datetime, timedelta, timezone

ZIPS = ["97701", "97702", "97703"]
ZIP_LABELS = {
    "97701": "97701 - NE Bend & East",
    "97702": "97702 - South & Southeast",
    "97703": "97703 - West & Northwest",
}
ZIP_THEMES = {"97701": "pine", "97702": "ochre", "97703": "sage"}
FRED = "https://fred." + "stlouisfed.org/graph/fredgraph.csv?id="
CSV_PATH = "flexmls_export.csv"

def num(value):
    if value is None:
        return None
    cleaned = str(value).replace("$", "").replace(",", "").replace("%", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return None

def parse_date(value):
    if not value:
        return None
    s = str(value).strip().split(" ")[0]
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None

def pick_col(row, *candidates):
    lowered = {k.strip().lower(): v for k, v in row.items() if k}
    for name in candidates:
        val = lowered.get(name.lower())
        if val is not None and str(val).strip() != "":
            return val
    return None

def find_dom(row):
    val = pick_col(
        row,
        "Cumulative DOM",
        "Cumulative Days on Market",
        "Cumulative Days On Market",
        "CDOM",
        "Days On Market",
        "Days on Market",
        "Days on Market (DOM)",
        "DOM",
    )
    if val is not None:
        return num(val)
    for k, v in row.items():
        if k and ("dom" in k.lower() or "days on market" in k.lower()) and v and str(v).strip():
            n = num(v)
            if n is not None:
                return n
    return None

def mortgage(series):
    req = urllib.request.urlopen(FRED + series, timeout=60)
    text = req.read().decode("utf-8-sig")
    rows = [(r["observation_date"], num(r[series])) for r in csv.DictReader(io.StringIO(text))]
    rows = [r for r in rows if r[1] is not None]
    return {"date": rows[-1][0], "rate": rows[-1][1], "change": rows[-1][1] - rows[-5][1]}

def load_flexmls(path):
    if not os.path.exists(path):
        raise SystemExit(f"Missing {path}; upload an initial Flexmls CSV first.")
    with open(path, "r", encoding="cp1252", errors="replace", newline="") as f:
        sample = f.read(4096)
        f.seek(0)
        delim = "\t" if sample.count("\t") > sample.count(",") else ","
        rows = list(csv.DictReader(f, delimiter=delim))
    by_zip = {z: [] for z in ZIPS}
    for r in rows:
        raw_zip = str(pick_col(r, "Zip +4", "Zip", "Zip Code", "Postal Code") or "").strip()
        z = raw_zip[:5]
        if z not in by_zip:
            continue
        list_date = parse_date(pick_col(r, "Listing Contract Date", "List Date"))
        uc_date = parse_date(pick_col(r, "Under Contract Date", "Pending Date"))
        close_date = parse_date(pick_col(r, "Close Date", "Closing Date"))
        dom_val = find_dom(r)
        if dom_val is None and list_date and (uc_date or close_date):
            end_dt = uc_date or close_date
            if end_dt >= list_date:
                dom_val = float((end_dt - list_date).days)
        by_zip[z].append({
            "status": str(pick_col(r, "Status") or "").strip().lower(),
            "list_price": num(pick_col(r, "List Price")),
            "orig_price": num(pick_col(r, "Original List Price")),
            "close_price": num(pick_col(r, "Close Price", "Sold Price", "Sale Price")),
            "dom": dom_val,
            "close_date": close_date,
        })
    return by_zip

def window_stats(items, ref_date):
    """Calculate rolling 90-day closed stats and current active inventory."""
    start_90 = ref_date - timedelta(days=90)
    closed_statuses = ("closed", "c", "sld", "sold")
    active_statuses = ("active", "a", "act", "active under contract", "contingent")
    closed_90 = [
        x for x in items
        if x["status"] in closed_statuses and x["close_date"] and start_90 < x["close_date"] <= ref_date
    ]
    active = [x for x in items if x["status"] in active_statuses]

    doms = [x["dom"] for x in closed_90 if x["dom"] is not None]
    med_dom = statistics.median(doms) if doms else None

    prices = [x["close_price"] for x in closed_90 if x["close_price"]]
    med_price = statistics.median(prices) if prices else None

    ratios = [
        (x["close_price"] / x["list_price"]) * 100
        for x in closed_90
        if x["close_price"] and x["list_price"]
    ]
    stl_ratio = statistics.mean(ratios) if ratios else None

    inv_count = len(active)
    monthly_pace = len(closed_90) / 3.0
    supply = (inv_count / monthly_pace) if monthly_pace > 0 else None

    with_orig = [x for x in active if x["list_price"] and x["orig_price"]]
    drops = [x for x in with_orig if x["list_price"] < x["orig_price"]]
    pct_drops = (len(drops) / len(with_orig) * 100) if with_orig else None

    return {
        "Median days on market": med_dom,
        "Active inventory": float(inv_count),
        "Months of supply": supply,
        "Median sale price": med_price,
        "Sale-to-list ratio": stl_ratio,
        "Active with price drops": pct_drops,
    }

METRICS = [
    ("Median days on market", "{:.0f} days", "days", True),
    ("Active inventory", "{:,.0f} homes", "pct", False),
    ("Months of supply", "{:.1f} mo", "months", True),
    ("Median sale price", "${:,.0f}", "pct", True),
    ("Sale-to-list ratio", "{:.1f}%", "pts", True),
    ("Active with price drops", "{:.1f}%", "pts", False),
]

def delta(now, before, kind):
    if now is None or before is None or (kind == "pct" and not before):
        return None
    return (now / before - 1) * 100 if kind == "pct" else now - before

def arrow(change, kind, show_label):
    if change is None:
        return '<span class="badge flat">Live</span>'
    shown = round(change, 0 if kind == "days" else 1)
    unit = {"days": "d", "pct": "%", "months": " mo", "pts": " pt"}[kind]
    cls, mark = ("up", "▲") if shown > 0 else ("down", "▼") if shown < 0 else ("flat", "■")
    digits = 0 if kind == "days" else 1
    suffix = " MoM" if show_label else ""
    return f'<span class="badge {cls}">{mark} {abs(shown):.{digits}f}{unit}{suffix}</span>'

def summarize(by_zip):
    all_closes = [x["close_date"] for z in ZIPS for x in by_zip[z] if x["close_date"]]
    ref_date = max(all_closes) if all_closes else date.today()
    prior_date = ref_date - timedelta(days=30)

    data = {}
    for z in ZIPS:
        curr = window_stats(by_zip[z], ref_date)
        prev = window_stats(by_zip[z], prior_date)
        data[z] = []
        for label, fmt, kind, has_mom in METRICS:
            now = curr[label]
            chg = delta(now, prev[label], kind) if has_mom else None
            data[z].append((label, now, fmt, kind, chg, has_mom))
    return ref_date, data

def takeaways(data):
    value = {z: {m[0]: m[1] for m in data[z]} for z in ZIPS}

    def best(label, pick):
        have = [z for z in ZIPS if value[z][label] is not None]
        return pick(have, key=lambda z: value[z][label]) if have else None

    out = []
    z = best("Median days on market", min)
    if z:
        out.append(f"<b>{z} is moving fastest:</b> median {value[z]['Median days on market']:.0f} days on market.")
    z = best("Months of supply", max)
    if z:
        out.append(f"<b>{z} has the most supply:</b> {value[z]['Months of supply']:.1f} months, "
                   "buyers have more choice.")
    z = best("Active with price drops", max)
    if z:
        ratio = value[z]["Sale-to-list ratio"]
        tail = f"; homes close at {ratio:.1f}% of list" if ratio is not None else ""
        out.append(f"<b>Most price cuts in {z}:</b> "
                   f"{value[z]['Active with price drops']:.1f}% reduced{tail}.")
    return out

def pacific_now():
    utc = datetime.now(timezone.utc)

    def sunday(month, nth):
        first = datetime(utc.year, month, 1, tzinfo=timezone.utc)
        return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (nth - 1))

    dst = sunday(3, 2) + timedelta(hours=10) <= utc < sunday(11, 1) + timedelta(hours=9)
    local = utc - timedelta(hours=7 if dst else 8)
    return local.strftime("%b %d, %Y %I:%M %p ") + ("PDT" if dst else "PST")

def rate_box(name, m):
    c = round(m["change"], 2)
    cls, mark = ("up", "▲") if c > 0 else ("down", "▼") if c < 0 else ("flat", "■")
    return (f'<div class="card"><div class="rate-title">{name} Fixed</div>'
            f'<div class="rate-val">{m["rate"]:.2f}%</div>'
            f'<div class="rate-sub"><span class="{cls}">{mark} {abs(c):.2f} pt / 4 wk</span> · Freddie Mac PMMS</div></div>')

def render(r30, r15, ref_date, data):
    cards = ""
    for z in ZIPS:
        rows = ""
        for label, now, fmt, kind, chg, has_mom in data[z]:
            shown = "n/a" if now is None else fmt.format(now)
            badge = arrow(chg, kind, label in ("Median days on market", "Median sale price"))
            rows += (f'<div class="metric-row"><span class="metric-label">{label}:</span>'
                     f'<span class="metric-right"><span class="metric-val">{shown}</span>{badge}</span></div>')
        cards += (f'<div class="card"><div class="zip-pill theme-{ZIP_THEMES[z]}">'
                  f'{ZIP_LABELS[z]}</div>{rows}</div>')

    items = "".join(f"<li>{t}</li>" for t in takeaways(data))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Bend Pulse">
<meta name="theme-color" content="#1E3A2F">
<title>Bend Market Pulse | Scott Powers</title>
<style>
:root{{--bg:#F9F8F5;--card:#FFFFFF;--pine:#1E3A2F;--sage:#4B6F5E;--ochre:#C87A4B;--text:#1C2420;--muted:#5C6661;--border:#E5E2DC;--row-border:#F0EDE6;--badge-bg:#F4F2ED;--footer:#7A827E;--up:#1E7E48;--down:#B83A3A}}
html.dark{{--bg:#111815;--card:#19231E;--text:#EDF2EF;--muted:#9CA8A2;--border:#2A3831;--row-border:#24312B;--badge-bg:#223029;--footer:#8A9690;--up:#45C47E;--down:#F07171}}
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--text);line-height:1.45;transition:background .2s,color .2s}}
header{{position:relative;background:#1C342A;color:#FFF;border-bottom:4px solid var(--ochre);overflow:hidden}}
.header-inner{{max-width:1120px;margin:0 auto;padding:24px 20px 48px;position:relative;z-index:2;display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-start;gap:16px}}
h1{{font-size:clamp(1.5rem,3.2vw,2.1rem);letter-spacing:.04em;font-weight:800;line-height:1.15;color:#F0B289;text-shadow:0 1px 5px rgba(0,0,0,.55)}}
.updated{{font-size:.85rem;color:#CBD5CF;margin-top:5px;text-shadow:0 1px 3px rgba(0,0,0,.45)}}
.header-right{{display:flex;flex-direction:column;align-items:flex-end;gap:10px}}
.theme-btn{{background:rgba(17,24,21,.55);color:#EDF2EF;border:1px solid rgba(255,255,255,.24);border-radius:999px;padding:5px 12px;font-size:.78rem;font-weight:600;cursor:pointer;backdrop-filter:blur(4px);display:inline-flex;align-items:center;gap:5px}}
.theme-btn:hover{{background:rgba(17,24,21,.8)}}
.broker-block{{text-align:right;line-height:1.35;text-shadow:0 1px 4px rgba(0,0,0,.55)}}
.broker-name{{font-size:clamp(.95rem,1.9vw,1.2rem);font-weight:700;color:#FFF;letter-spacing:.01em}}
.broker-firm{{font-size:clamp(.82rem,1.3vw,.92rem);color:#E5ECE8;font-weight:500;margin-top:2px}}
.broker-email{{display:inline-flex;align-items:center;gap:5px;margin-top:4px;color:#F3C4A5;text-decoration:none;font-size:clamp(.8rem,1.2vw,.88rem);font-weight:600}}
.bachelor-art{{position:absolute;right:0;bottom:0;width:min(880px,100%);height:100%;object-fit:cover;object-position:right bottom;opacity:.48;pointer-events:none;z-index:1}}
main{{max-width:1120px;margin:20px auto;padding:0 16px;display:grid;gap:16px}}
.top-grid{{display:grid;grid-template-columns:1fr 1fr 2fr;gap:16px}}
.card{{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:18px;box-shadow:0 2px 6px rgba(0,0,0,.04);transition:background .2s,border-color .2s}}
.rate-title{{font-size:.85rem;font-weight:600;color:var(--muted)}}
.rate-val{{font-size:1.95rem;font-weight:800;margin:4px 0}}
.rate-sub{{font-size:.8rem;color:var(--muted)}}
.takeaways{{border-left:4px solid var(--ochre)}}
.takeaways h2{{font-size:1rem;margin-bottom:8px}}
.takeaways ul{{padding-left:18px;font-size:.92rem}}
.takeaways li{{margin-bottom:5px}}
.zip-grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}}
.zip-pill{{display:inline-block;color:#FFF;font-size:.82rem;font-weight:700;padding:4px 10px;border-radius:6px;margin-bottom:12px}}
.theme-pine{{background:var(--pine)}}
.theme-ochre{{background:var(--ochre)}}
.theme-sage{{background:var(--sage)}}
.metric-row{{display:flex;justify-content:space-between;align-items:baseline;padding:8px 0;border-bottom:1px solid var(--row-border);font-size:.9rem}}
.metric-row:last-child{{border-bottom:none}}
.metric-label{{color:var(--muted)}}
.metric-right{{text-align:right;display:flex;gap:8px;align-items:baseline}}
.metric-val{{font-weight:700}}
.badge{{font-size:.75rem;font-weight:600;padding:2px 6px;border-radius:4px;background:var(--badge-bg);white-space:nowrap}}
.up{{color:var(--up)}}.down{{color:var(--down)}}.flat{{color:var(--muted)}}
footer{{max-width:1120px;margin:10px auto 32px;padding:0 16px;font-size:.78rem;color:var(--footer);line-height:1.5}}
@media(max-width:860px){{
  .top-grid{{grid-template-columns:1fr 1fr;gap:12px}}
  .takeaways{{grid-column:1/-1}}
  .zip-grid{{grid-template-columns:1fr;gap:12px}}
  .header-inner{{padding:16px 16px 38px;gap:8px}}
  h1{{font-size:1.35rem;letter-spacing:.03em}}
  .updated{{font-size:.76rem;margin-top:2px}}
  .header-right{{width:100%;flex-direction:row-reverse;justify-content:space-between;align-items:flex-end;margin-top:2px}}
  .broker-block{{text-align:left;line-height:1.28}}
  .broker-name{{font-size:.92rem}}
  .broker-firm{{font-size:.78rem}}
  .broker-email{{font-size:.78rem;margin-top:2px}}
  .bachelor-art{{object-position:62% bottom;opacity:.52}}
  main{{margin:14px auto;gap:12px}}
  .card{{padding:14px}}
}}
</style>
<script>
if(localStorage.getItem("bendPulseTheme")==="dark")document.documentElement.classList.add("dark");
</script>
</head>
<body>
<header>
  <div class="header-inner">
    <div>
      <h1>BEND MARKET PULSE</h1>
      <div class="updated">Last updated {html.escape(pacific_now())}</div>
    </div>
    <div class="header-right">
      <button class="theme-btn" id="themeToggle" type="button" aria-label="Toggle night mode">🌙 Night</button>
      <div class="broker-block">
        <div class="broker-name">Scott Powers, Principal Broker</div>
        <div class="broker-firm">Knightsbridge Int'l Real Estate</div>
        <a class="broker-email" href="mailto:PowersBend@Gmail.com">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/></svg>
          PowersBend@Gmail.com
        </a>
      </div>
    </div>
  </div>
  <img class="bachelor-art" src="Bend logo.jpg" alt="">
</header>
<main>
  <section class="top-grid">
    {rate_box("30-yr", r30)}
    {rate_box("15-yr", r15)}
    <div class="card takeaways"><h2>Out-the-Door Takeaways</h2><ul>{items}</ul></div>
  </section>
  <section class="zip-grid">{cards}</section>
</main>
<footer>
  Data provided by Oregon Data Share (ODS) / Cascades East MLS for residential listings (rolling 90-day aggregate through most recent MLS close). Deemed reliable but not guaranteed. Rates as of {r30["date"]} via FRED / Freddie Mac.
</footer>
<script>
(function(){{
  var btn=document.getElementById("themeToggle");
  function sync(){{
    var isDark=document.documentElement.classList.contains("dark");
    btn.textContent=isDark?"☀️ Day":"🌙 Night";
  }}
  sync();
  btn.addEventListener("click",function(){{
    document.documentElement.classList.toggle("dark");
    localStorage.setItem("bendPulseTheme",document.documentElement.classList.contains("dark")?"dark":"light");
    sync();
  }});
}})();
</script>
</body>
</html>
"""

def main():
    r30, r15 = mortgage("MORTGAGE30US"), mortgage("MORTGAGE15US")
    print("Rates:", r30["rate"], r15["rate"], flush=True)
    by_zip = load_flexmls(CSV_PATH)
    ref_date, data = summarize(by_zip)
    page = render(r30, r15, ref_date, data)
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(page)
    print("Wrote index.html from Flexmls CSV through", ref_date, flush=True)
    for z in ZIPS:
        print(z, [(m[0], m[1]) for m in data[z]], flush=True)

if __name__ == "__main__":
    main()
