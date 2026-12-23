#!/usr/bin/env python3
"""Collect the parts of every eodashboard.org story into tables.

Reads two public repos (cloned on first run into --cache):
  ESA-eodashboards/eodashboard-narratives  the stories, one Markdown file each
  ESA-eodashboards/eodashboard-catalog     dataset records behind the stories

Writes data/stories.json, data/views.json, data/images.json and a CSV of each.
Standard library only. Nothing is guessed: a value that is not in the sources is left empty.

  python harvest.py               # tables without the story text
  python harvest.py --with-text   # also fill the opening paragraph of each story
"""
import argparse, csv, json, re, subprocess
from pathlib import Path
from urllib.parse import unquote, urlparse, parse_qs

HERE = Path(__file__).resolve().parent
ORG = "https://github.com/ESA-eodashboards/"
STORY_URL = "https://eodashboard.org/story/?id={}"
EODASH_STAC = "https://esa-eodashboards.github.io/eodashboard-catalog/trilateral/{0}/collection.json"
VEDA_STAC, VEDA_RASTER = "https://openveda.cloud/api/stac", "https://openveda.cloud/api/raster"
PAPER_HOSTS = ("doi.org", "nature.com", "sciencedirect.com", "agupubs.onlinelibrary.wiley.com", "onlinelibrary.wiley.com",
    "mdpi.com", "arxiv.org", "copernicus.org", "springer.com", "tandfonline.com", "pubs.acs.org", "science.org",
    "pnas.org", "frontiersin.org", "iopscience.iop.org", "ieeexplore.ieee.org", "ntrs.nasa.gov", "journals.ametsoc.org",
    "scholarlypublishingcollective.org", "ncbi.nlm.nih.gov", "cambridge.org", "academic.oup.com", "essd.copernicus.org")
BASE = re.compile(r"osm|cloudless|terrain|overlay|baselayer|background|borders|labels|coastline|sx-cat|anatrcticwms", re.I)
DATE = re.compile(r"(?:19|20)\d\d-\d\d(?:-\d\d)?(?:T[\d:.]+Z?)?")
lines = lambda xs: "\n".join(dict.fromkeys(str(x).strip() for x in xs if x and str(x).strip()))


def clone(cache, name):
    path = cache / name
    if not path.exists():
        cache.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", "--depth", "1", ORG + name, str(path)], check=True)
    return path


def load_catalog(path):
    cat = {}
    for f in sorted((path / "collections").glob("*.json")) + sorted((path / "indicators").glob("*.json")):   # sorted, so output order is stable
        d = json.loads(f.read_text(encoding="utf-8"))
        cat[d.get("Name", f.stem)] = d
    return cat


def json_at(text, start):
    """Decode the JSON value that begins at `start`."""
    try:
        return json.JSONDecoder().raw_decode(text[start:])[0]
    except ValueError:
        return None


def flat(layers):
    for l in layers or []:
        if not isinstance(l, dict): continue
        if l.get("type") == "Group":
            if "base" in str(l.get("properties", {}).get("id", "")).lower(): continue
            yield from flat(l.get("layers"))
        else:
            yield l


def host_is(url, hosts):
    h = urlparse(url).netloc.lower()
    return any(h == x or h.endswith("." + x) for x in hosts)


def clean(md):
    md = re.sub(r"<!--.*?-->|<[^>]+>", "", md, flags=re.S)
    md = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", md)
    md = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", md)
    return re.sub(r"\s+", " ", re.sub(r"[*_`]{1,3}", "", md)).strip()


def stac_for(name, cat):
    """STAC record of a dataset. A dataset that is only part of a group has its record under the group."""
    parent = next((k for k, d in cat.items() if name in (d.get("Collections") or [])), name)
    return EODASH_STAC.format(parent)


def veda_ids(name, cat):
    return [r["CollectionId"] for r in cat.get(name, {}).get("Resources", [])
            if "openveda.cloud" in str(r.get("EndPoint")) and r.get("CollectionId")]


def view_layer(layer, cat):
    p, s = layer.get("properties", {}), layer.get("source", {}) or {}
    lid, title = str(p.get("id", "")), str(p.get("title", ""))
    url = s.get("url") or (s.get("urls") or [""])[0]
    if not isinstance(url, str): url = ""
    if (BASE.search(lid + " " + str(p.get("group", ""))) and lid.split(";:;")[0] not in cat) or "s2maps" in url or s.get("type") == "OSM":
        return None
    if not url:                                   # GeoTIFF layers keep their files in `sources`
        url = next((x["url"] for x in s.get("sources") or [] if isinstance(x, dict) and x.get("url")), "")
    parts = lid.split(";:;")
    # Older stories write the id as <dataset>-<date>; newer ones as <place>;:;<date or item>;:;<dataset>;:;<projection>
    bare = re.sub(r"-(?:19|20)\d\d[-_]\d\d[-_]\d\d.*$", "", lid) if len(parts) == 1 else ""
    coll = next((x for x in parts + [bare, title] if x in cat), "")
    named = bare or (parts[2] if len(parts) > 3 else parts[0])
    params = {k.lower(): v for k, v in (s.get("params") or {}).items()}
    q = parse_qs(urlparse(url).query)
    src = unquote(q.get("url", [""])[0])
    wms = params.get("layers", "")
    wms = ", ".join(wms) if isinstance(wms, list) else str(wms)
    when = str(params.get("time") or "") or next(iter(DATE.findall(lid)), "") or next(iter(DATE.findall(unquote(url))), "") or url_date(q)
    return {"dataset_in_map": coll or named, "layer_id": lid, "layer_title": title if title != lid else "", "collection_id": coll, "date": when,
            "item_id": parts[1] if len(parts) > 2 and not DATE.fullmatch(parts[1]) else "",
            "service_type": s.get("type", ""), "tile_url": url, "raster_url": VEDA_RASTER if "openveda.cloud/api/raster" in url else "",
            "wms_layer": wms, "source_file": src}


def url_date(q):
    """Date given as separate year=, month=, day= (and hour=, min=) URL parameters, as JAXA GSMaP tiles do."""
    try:
        y, m, d = (int(q[k][0]) for k in ("year", "month", "day"))
    except (KeyError, ValueError):
        return ""
    t = f"{y:04}-{m:02}-{d:02}"
    if "hour" in q and q["hour"][0].isdigit():
        mi = q.get("min", ["0"])[0]
        t += f"T{int(q['hour'][0]):02}:{int(mi) if mi.isdigit() else 0:02}"
    return t


def caption_of(body, start, end):
    """Heading that captions a map step: text on the heading line holding the map settings, or else the
    heading straight below them when nothing comes between and it is not a higher level."""
    line = body[body.rfind("\n", 0, start) + 1:start]
    own = re.match(r"\s{0,3}(#{1,6})[ \t]*(.*)$", line)
    if own and clean(own[2]):
        return clean(own[2])
    nxt = re.match(r"\s*(#{1,6})[ \t]+([^\n]*)", body[end:])
    if nxt and (not own or len(nxt[1]) >= len(own[1])):
        return clean(nxt[2])
    return ""


def attr(d, key):
    m = re.search(r"(?<![\w-])" + key + r"\s*=\s*(\[[^\]]*\]|\"[^\"]*\"|'[^']*'|[^\s}]+)", d)
    return m.group(1).strip("\"'") if m else ""


REF_HEAD = re.compile(r"^#{1,6}[ \t]*(References?|Bibliography|Literature cited|Further reading)\b([^\n]*)$", re.M | re.I)
ANY_HEAD = re.compile(r"^#{1,6}[ \t]", re.M)
MARKER = re.compile(r"^[ \t]*(?:[-*+][ \t]+)?(?:\\?\[(\d+)\\?\][ \t]*|(\d+)\.[ \t]*)?(.*)$")
URL = re.compile(r"https?://[^\s\"<>\]\)]+")
DOI = re.compile(r"10\.\d{4,9}/[^\s\"<>\]\)]+")


def tidy(t):
    t = re.sub(r"<(https?://[^>]+)>", r"\1", t)          # <https://...> autolinks keep their address
    t = re.sub(r"<[^>]+>", "", t).replace("\\[", "[").replace("\\]", "]")
    return re.sub(r"\s+", " ", t).strip()


def links_of(t):
    urls = [u.rstrip(".,;:'") for u in URL.findall(t)]
    dois = [d.rstrip(".,;:'") for d in DOI.findall(t)]
    return lines(urls), lines(dois)


def references(sid, body):
    """One row per reference: each item of the story's References section, then citation links in the text
    that the list does not already hold. Each is kept as written; nothing is looked up here."""
    prose = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    rows, in_list, spans = [], set(), []
    for h in REF_HEAD.finditer(prose):
        end = next((m.start() for m in ANY_HEAD.finditer(prose, h.end())), len(prose))
        spans.append((h.start(), end))
        items, group = [], ""
        raw = [l for l in prose[h.end():end].split("\n")]
        for i, line in enumerate(raw):
            if not line.strip(): continue
            m = MARKER.match(line)
            starts = bool(re.match(r"^[ \t]*([-*+][ \t]+|\\?\[\d+\\?\]|\d+\.)", line))
            text = tidy(m[3] if starts else line)
            if not text: continue
            nxt = next((l for l in raw[i + 1:] if l.strip()), "")
            label = not starts and (re.fullmatch(r"\*\*[^*]+\*\*", line.strip()) or (
                len(text.split()) <= 10 and not re.search(r"[.;]|https?://|(19|20)\d\d", text)
                and re.match(r"^[ \t]*([-*+][ \t]+|\\?\[\d+\\?\]|\d+\.)", nxt)))
            if label:
                group = text.strip("* ")
            elif starts or not items:
                items.append({"number_in_story": m[1] or m[2] or "" if starts else "", "group": group, "text": text})
            else:                                          # a wrapped line belongs to the reference above it
                items[-1]["text"] += " " + text
        heading = tidy(h[1] + h[2]).strip(" #")
        for it in items:
            urls, dois = links_of(it["text"])
            in_list.update(urls.split("\n"))
            rows.append({"story_id": sid, "kind": "Reference list", "number_in_story": it["number_in_story"],
                         "group": it["group"], "section": heading, "as_written": it["text"],
                         "links_in_story": urls, "doi_in_story": dois})
    # Citation links in the text: numbered citations such as [[13]](url), and links to publisher sites
    heads = [(m.start(), tidy(re.sub(r"[#*_`]", "", m[1]))) for m in re.finditer(r"^#{1,6}[ \t]*([^\n]*)", prose, re.M)]
    seen = set()
    for m in re.finditer(r"(?<!!)\[(\[?\d+\]?|[^\]]*)\]\(\s*(https?://[^)\s]+)\s*\)|(?<![(\[])(https?://[^\s\"<>\])]+)", prose):
        if any(a <= m.start() < b for a, b in spans): continue
        url = (m[2] or m[3] or "").rstrip(".,;:'")
        numbered = bool(m[2] and re.fullmatch(r"[\[(]?\d+[\])]?", m[1] or ""))      # [[13]] or [(12)]
        if not (numbered or host_is(url, PAPER_HOSTS)) or url in in_list or url in seen: continue
        seen.add(url)
        near = [t for p, t in heads if p <= m.start() and t]
        urls, dois = links_of(url)
        rows.append({"story_id": sid, "kind": "Citation in text", "number_in_story": (m[1] or "").strip("[]()") if numbered else "",
                     "group": "", "section": near[-1] if near else "", "as_written": tidy(m[0]),
                     "links_in_story": urls, "doi_in_story": dois})
    n = {"Reference list": 0, "Citation in text": 0}
    for r in rows:
        n[r["kind"]] += 1
        r["reference_id"] = f"{sid}-{'ref' if r['kind'] == 'Reference list' else 'cite'}-{n[r['kind']]}"
    return rows


def parse(path, cat, with_text):
    t, sid = path.read_text(encoding="utf-8"), path.stem
    fm_text, body = (t.split("---", 2)[1:] if t.lstrip().startswith("---") else ("", t))
    fm = {k.strip().replace("offifial", "official"): v.strip().strip("\"'") for k, v in (l.split(":", 1) for l in fm_text.splitlines() if ":" in l)}
    heads = [(m.start(), len(m[1]), clean(m[2])) for m in re.finditer(r"^\s{0,3}(#{1,6})\s(.*)$", body, re.M)]
    title = next((h for _, n, h in heads if n == 1 and h), sid)
    ti = next((i for i, x in enumerate(heads) if x[1] == 1 and x[2]), 0)
    sub = heads[ti + 1][2] if ti + 1 < len(heads) and heads[ti + 1][1] == 3 else ""
    views, step = [], 0
    for m in re.finditer(r"<!--\s*\{(.*?)\}\s*-->", body, re.S):
        d = m[1]
        lm = re.search(r"layers\s*=\s*'?(?=\[)", d)
        if not lm: continue
        step += 1
        parsed = json_at(d, lm.end())
        if parsed is None:                        # one story has an unescaped quote in a map credit line
            fixed = re.sub(r'"attributions":"\{.*?\}",', "", d)
            lm2 = re.search(r"layers\s*=\s*'?(?=\[)", fixed)
            parsed = json_at(fixed, lm2.end())
        tail = re.sub(r"layers\s*=\s*'.*?\]'", " ", d, flags=re.S)
        # Section: the nearest ## (or #) heading above the map; else the nearest heading of any level after the title
        above = [(n, h) for i, (p, n, h) in enumerate(heads) if p <= m.start() and h and i > ti]
        inside = [h for n, h in above if n <= 2] or [h for _, h in above]
        c = re.findall(r"-?\d+(?:\.\d+)?", attr(tail, "center"))
        common = {"story_id": sid, "step": step, "section": inside[-1] if inside else "", "caption": caption_of(body, m.start(), m.end()), "lon": c[0] if len(c) > 1 else "",
                  "lat": c[1] if len(c) > 1 else "", "zoom": attr(tail, "zoom"), "projection": attr(tail, "projection")}
        found = [v for v in (view_layer(l, cat) for l in flat(parsed)) if v]
        if not found:
            found = [{"layer_id": "" if parsed is not None else "", "layer_title": "Background map only" if parsed is not None else "Map settings could not be read"}]
        for n, v in enumerate(found, 1):
            vv = veda_ids(v.get("collection_id", ""), cat)
            views.append({"view_id": f"{sid}-{step}" + (f"-{n}" if len(found) > 1 else ""), **common, **v,
                          "stac_url": stac_for(v["collection_id"], cat) if v.get("collection_id") else "",
                          "veda_collection_id": lines(vv), "veda_stac_url": VEDA_STAC if vv else ""})
    imgs = []
    def add(url, alt, role, pos):
        url = url.strip()
        if not url.startswith("http") or url in {i["image_url"] for i in imgs}: return
        if role != "Cover" and re.search(r"logo", url, re.I): role = "Logo"
        near = [h for p, _, h in heads if p <= pos and h]
        cap = re.search(r"<figcaption[^>]*>(.*?)</figcaption>", body[pos:pos + 1500], re.S)
        nxt = re.search(r"<img|!\[", body[pos + 10:pos + 1500])
        cap = clean(cap[1]) if cap and (not nxt or cap.start() < nxt.start() + 10) else ""
        imgs.append({"story_id": sid, "role": role, "image_url": url, "alt_text": clean(alt), "caption": cap[:300] if role != "Cover" else "", "section": near[-1] if near and role != "Cover" else ""})
    if fm.get("cover-image"): add(fm["cover-image"], "", "Cover", 0)
    for m in re.finditer(r"<img\b[^>]*>|!\[([^\]]*)\]\((\S+?)(?:\s+\"[^\"]*\")?\)|as=\"img\"[^}]*?src=\"([^\"]+)\"", body):
        if m[2]: add(m[2], m[1] or "", "In story", m.start())
        elif m[3]: add(m[3], "", "In story", m.start())
        else: add(attr(m[0], "src"), attr(m[0], "alt"), "In story", m.start())
    for n, i in enumerate(imgs, 1): i["image_id"] = f"{sid}-img-{n}"
    prose = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    urls = [u.rstrip(".,;'\\") for u in re.findall(r"https?://[^\s\"<>\]]+", prose)]
    urls = [u[:-1] if u.endswith(")") and u.count("(") < u.count(")") else u for u in urls]
    urls = [u.split(")")[0] if "(" not in u else u for u in urls]
    declared = [c.strip() for c in fm.get("collections", "").split(",") if c.strip()]
    declared = [c for c in declared if not re.fullmatch(r"collectionIdentifier\d+", c)]   # unfilled template text
    used = [v["collection_id"] for v in views if v.get("collection_id")]
    linked = [k for k, d in cat.items() if any(isinstance(s, dict) and s.get("Id") == sid for s in d.get("Stories", []) or [])]
    colls = list(dict.fromkeys(declared + used))
    related = [c for c in linked if c not in colls]
    known = []
    for c in colls:
        if c in cat: known += [c] + [x for x in cat[c].get("Collections", []) if x in cat]
    known = list(dict.fromkeys(known))
    recs = [cat[c] for c in known]
    sat = [x for r in recs for ds in (r.get("DataSource") or {}).values() if isinstance(ds, dict) for x in ds.get("Satellite", []) or []]
    dataset_papers = []
    for r in recs:                                # DOIs sit in Citation, or in each entry of Citation.Publication
        c = r.get("Citation")
        if not isinstance(c, dict): continue
        for e in [c] + [p for p in c.get("Publication") or [] if isinstance(p, dict)]:
            raw = str(e.get("DOI") or "").strip()
            doi = re.search(r"10\.\d{4,9}/[^\s,;]+", raw)     # the DOI itself, without text after it such as ", 2016"
            if raw:
                dataset_papers.append("https://doi.org/" + doi[0] if doi else raw)
    para = ""
    if with_text:
        for block in re.split(r"\n\s*\n", body[heads[ti][0]:] if heads else body):
            c = clean(block)
            if len(c) > 120 and not block.lstrip().startswith(("#", ">", "|", "<")) and "trilateral story" not in c and "This story is" not in c:
                para = c; break
    authors = ""
    if re.match(r"authors?\s*:", sub, re.I): authors, sub = re.sub(r"^authors?\s*:\s*", "", sub, flags=re.I), ""
    veda = [x for c in known for x in veda_ids(c, cat)]
    refs = references(sid, body)
    row = {"source": "eodashboard.org", "story_id": sid, "title": title, "subtitle": sub, "authors": authors, "story_type": "Earth",
        "theme": fm.get("theme", ""), "tags": lines(fm.get("tags", "").split(",")), "official": {"true": "Yes", "false": "No"}.get(fm.get("official", ""), ""),
        "story_date": fm.get("date", ""), "story_url": STORY_URL.format(sid),
        "papers_in_story": lines(u for u in urls if host_is(u, PAPER_HOSTS)), "dataset_papers": lines(dataset_papers),
        "reference_count": str(len(refs)),
        "collection_ids": lines(colls), "stac_url": lines(stac_for(c, cat) for c in colls if c in cat),
        "ids_not_in_catalog": lines(c for c in colls if c not in cat), "related_collection_ids": lines(related), "veda_collection_ids": lines(veda), "veda_stac_url": VEDA_STAC if veda else "",
        "raster_url": lines([VEDA_RASTER] if veda or any(v.get("raster_url") for v in views) else []),
        "satellites": lines(sat), "agencies": lines(a for r in recs for a in (r.get("Agency") or [])),
        "licenses": lines(str(r.get("License", "")) for r in recs if isinstance(r.get("License"), str)),
        "images": lines(i["image_url"] for i in imgs if i["role"] == "In story"),
        "videos": lines(u for u in urls if re.search(r"youtube|youtu\.be|vimeo|\.mp4|\.webm", u)),
        "notebooks": lines(u for u in urls if re.search(r"/notebooks?/|\.ipynb|colab", u)),
        "explore_links": lines(u for u in urls if "eodashboard.org/explore" in u),
        "sections": lines(h for _, n, h in heads[ti + 1:] if h and h != sub),
        "narration": para, "map_views": str(len({v["step"] for v in views})),
        "word_count": str(len(clean(prose).split())), "notes": ""}
    views = [{k: x for k, x in v.items() if k != "collection_id"} for v in views]
    return row, views, imgs, refs


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, default=HERE / ".cache")
    ap.add_argument("--out", type=Path, default=HERE / "data")
    ap.add_argument("--with-text", action="store_true", help="fill `narration` with each story's opening paragraph")
    a = ap.parse_args()
    cat = load_catalog(clone(a.cache, "eodashboard-catalog"))
    files = sorted(p for p in clone(a.cache, "eodashboard-narratives").glob("*.md") if p.stem != "README")
    stories, views, images, refs = [], [], [], []
    for p in files:
        r, v, i, f = parse(p, cat, a.with_text)
        stories.append(r); views += v; images += i; refs += f
    extra = HERE / "extra_stories.json"          # rows added by hand (GHG Center)
    if extra.exists():
        stories = [{k: x.get(k, "") for k in stories[0]} for x in json.loads(extra.read_text(encoding="utf-8"))] + stories
    for n, s in enumerate(stories, 1): s["sn"] = str(n)
    a.out.mkdir(parents=True, exist_ok=True)
    order = {"stories": ["sn"], "views": ["view_id"], "images": ["image_id"], "references": ["reference_id"]}
    for name, rows in (("stories", stories), ("views", views), ("images", images), ("references", refs)):
        cols = list(dict.fromkeys(order[name] + [k for r in rows for k in r]))
        rows = [{k: str(r.get(k, "")) for k in cols} for r in rows]
        (a.out / f"{name}.json").write_text("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]\n", encoding="utf-8")
        with open(a.out / f"{name}.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, cols); w.writeheader(); w.writerows(rows)
        print(f"{name}: {len(rows)} rows, {len(cols)} columns")


if __name__ == "__main__":
    main()
