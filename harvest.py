#!/usr/bin/env python3
"""Collect the parts of every eodashboard.org and VEDA Dashboard story into tables.

Reads public repos (cloned on first run into --cache):
  ESA-eodashboards/eodashboard-narratives  eodashboard.org stories, one Markdown file each
  ESA-eodashboards/eodashboard-catalog     dataset records behind those stories
  ESA-eodashboards/eodashboard-notebooks   the notebooks the stories link to
  NASA-IMPACT/veda-config (branch main)    VEDA Dashboard stories and datasets, MDX files

Writes data/stories, views, images, references, components and data_access, as JSON and CSV.
Standard library only. Nothing is guessed: a value that is not in the sources is left empty.

Each story gets a complexity level, from the interactive blocks in its components table:
  Simple                text, images and video only (a YouTube or Vimeo embed counts as video)
  Interactive maps      map tours or maps, and nothing else interactive
  Maps + other tools    also charts, before/after image sliders, a data panel or an embedded page
                        (a notebook shown inside the story counts as an embedded page)
Rows added by hand in extra_stories.json have no story file, so their level is left empty.

  python harvest.py               # story text itself is not copied (the stories repo states no license)
"""
import argparse, csv, json, re, subprocess, urllib.request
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


def clone(cache, name, org=ORG, branch=None):
    path = cache / name
    if not path.exists():
        cache.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", "--depth", "1"] + (["--branch", branch] if branch else []) + [org + name, str(path)], check=True)
    return path


def fetch(url, timeout=60):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "eo-story-harvester"}), timeout=timeout) as f:
        return f.read()


PUBLISHED = set()   # records the published STAC catalog holds; only these get a STAC address


def load_published(cache):
    """Folders listed as children of the published catalog.json. Saved in the cache, so a run without a network
    uses the last list; with neither, no eodash STAC addresses are given rather than guessed ones."""
    saved = cache / "published.json"
    try:
        with urllib.request.urlopen(urllib.request.Request(EODASH_STAC.rsplit("/", 2)[0] + "/catalog.json",
                                    headers={"User-Agent": "eo-story-harvester"}), timeout=60) as f:
            links = json.load(f)["links"]
        ids = sorted({l["href"].strip("./").split("/")[0] for l in links if l.get("rel") == "child"})
        saved.write_text(json.dumps(ids), encoding="utf-8")
    except Exception as e:
        ids = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else []
        print(f"warning: published catalog not read ({e}); using {'the saved list' if ids else 'no list: STAC addresses left empty'}")
    PUBLISHED.update(ids)


STEMS = {}   # catalog file name -> the record's Name, where they differ (e.g. N1_NO2 -> NO2_daily)


def load_catalog(path):
    cat, stems = {}, {}
    for f in sorted((path / "collections").glob("*.json")) + sorted((path / "indicators").glob("*.json")):   # sorted, so output order is stable
        d = json.loads(f.read_text(encoding="utf-8"))
        cat[d.get("Name", f.stem)] = d
        stems.setdefault(f.stem, set()).add(d.get("Name", f.stem))
    # Some stories name a record by its file name. Map only an exact file name that belongs to one record and is no record's Name.
    STEMS.clear()
    STEMS.update({k: next(iter(v)) for k, v in stems.items() if len(v) == 1 and k not in cat})
    return cat


def record_of(cid, cat):
    """The catalog record a written ID stands for: its Name, or the Name behind an exact file name; empty if none."""
    return cid if cid in cat else STEMS.get(cid, "")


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
    return EODASH_STAC.format(urllib.parse.quote(parent)) if parent in PUBLISHED else ""   # some folder names hold spaces   # never an address for a record that is not published


def veda_ids(name, cat):
    return [r["CollectionId"] for r in cat.get(name, {}).get("Resources", [])
            if "openveda.cloud" in str(r.get("EndPoint")) and r.get("CollectionId")]


def split_stac(url):
    """(STAC URL, collection ID) of a collection's address. Search servers (VEDA, GHG Center, CMR) put a collection at
    {STAC URL}/collections/{ID}; the fixed-file eodashboard catalogs at {STAC URL}/{ID}/collection.json."""
    m = re.match(r"(.+?)/collections/([^/]+)/?$", url) or re.match(r"(.+)/([^/]+)/collection\.json$", url)
    return (m[1], unquote(m[2])) if m else ("", "")


def stac_pairs(rec, cat):
    """(STAC URL, collection ID) for an eodashboard catalog record, on the server that holds its files: VEDA when the
    record (or a dataset in its group) points to VEDA, else the eodashboard catalog itself."""
    if not rec: return []
    vv = veda_ids(rec, cat) + [x for c in cat.get(rec, {}).get("Collections") or [] if c in cat for x in veda_ids(c, cat)]
    if vv: return [(VEDA_STAC, x) for x in dict.fromkeys(vv)]
    url = stac_for(rec, cat)
    return [split_stac(url)] if url else []


def pair_cols(pairs):
    """Two columns that pair line by line: line n of stac_url goes with line n of the collection IDs."""
    pairs = list(dict.fromkeys((a, b) for a, b in pairs if a and b))
    return "\n".join(a for a, _ in pairs), "\n".join(b for _, b in pairs)


def pairs_of(rows, idkey="collection_id"):
    return [p for r in rows for p in zip(r.get("stac_url", "").split("\n"), r.get(idkey, "").split("\n"))]


def view_layer(layer, cat):
    p, s = layer.get("properties", {}), layer.get("source", {}) or {}
    lid, title = str(p.get("id", "")), str(p.get("title", ""))
    url = s.get("url") or (s.get("urls") or [""])[0]
    if not isinstance(url, str): url = ""
    if (BASE.search(lid + " " + str(p.get("group", ""))) and not record_of(lid.split(";:;")[0], cat)) or "s2maps" in url or s.get("type") == "OSM":
        return None
    if not url:                                   # GeoTIFF layers keep their files in `sources`
        url = next((x["url"] for x in s.get("sources") or [] if isinstance(x, dict) and x.get("url")), "")
    parts = lid.split(";:;")
    # Older stories write the id as <dataset>-<date>; newer ones as <place>;:;<date or item>;:;<dataset>;:;<projection>
    bare = re.sub(r"-(?:19|20)\d\d[-_]\d\d[-_]\d\d.*$", "", lid) if len(parts) == 1 else ""
    coll = next((x for x in parts + [bare, title] if record_of(x, cat)), "")   # kept as written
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
ANY_HEAD = re.compile(r"^(#{1,6})[ \t]*([^\n]*)$", re.M)
NUMBERED = re.compile(r"^[ \t]*(?:[-*+][ \t]+)?(?:\\?\[\d+\\?\]|\d+\.)")   # a reference item that starts with [1] or 1.


def section_end(prose, h):
    """Where a References section ends: at the next heading, except a deeper sub-heading (such as one per lake)
    whose next line starts a numbered reference; that sub-heading groups the references under it."""
    level = len(re.match(r"#+", prose[h.start():])[0])
    stop = len(prose)
    for m in ANY_HEAD.finditer(prose, h.end()):
        nxt = next((l for l in prose[m.end():].split("\n") if l.strip()), "")
        if len(m[1]) > level and NUMBERED.match(nxt): continue
        stop = m.start(); break
    close = re.search(r"^\s*</Prose>", prose[h.end():stop], re.M)   # in a VEDA page the section also ends with its <Prose> block
    return h.end() + close.start() if close else stop
MARKER = re.compile(r"^[ \t]*(?:[-*+][ \t]+)?(?:\\?\[(\d+)\\?\][ \t]*|(\d+)\.[ \t]*)?(.*)$")
SICI = r"<[^<>\s]*::[^<>\s]*>"   # old Wiley DOIs hold a part like <487::AID-JOC39>
URL = re.compile(r"https?://(?:[^\s\"<>\]]|" + SICI + ")+")
DOI = re.compile(r"10\.\d{4,9}/(?:[^\s\"<>\]?#]|" + SICI + ")+")   # a DOI in a web address ends where its query (?) or anchor (#) starts


def tidy(t):
    t = re.sub(r"<(https?://[^>]+)>", r"\1", t)          # <https://...> autolinks keep their address
    t = re.sub(r"<([\w.-]+\.[A-Za-z]{2,}[^<>\s]*)>", r"\1", t)  # <example.com>, written without https, keeps its text
    t = re.sub(r"</?[A-Za-z][^<>]*>", "", t).replace("\\[", "[").replace("\\]", "]")   # real HTML tags only: <487::AID-JOC39> in a DOI stays
    return re.sub(r"\s+", " ", t).strip()


def balanced(u):
    """Drop closing brackets and punctuation that end the sentence or the Markdown link, but keep brackets that
    belong to the address, as in 10.46326/JMES.2026.67(4).05 or 10.1002/(SICI)1097-0088(199605)16:5<...>."""
    depth = 0
    for i, ch in enumerate(u):           # a ")" with no "(" before it closes the Markdown link: cut there, whatever follows
        depth += (ch == "(") - (ch == ")")
        if depth < 0: u = u[:i]; break
    return u.rstrip(".,;:'*~")           # also Markdown bold marks around a link: **[text](url)** (not _, which links can end in)


def links_of(t):
    urls = [balanced(u) for u in URL.findall(t)]
    dois = [balanced(d) for d in DOI.findall(t)]
    return lines(urls), lines(dois)


def references(sid, body):
    """One row per reference: each item of the story's References section, then citation links in the text
    that the list does not already hold. Each is kept as written; nothing is looked up here."""
    prose = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    rows, in_list, spans = [], set(), []
    for h in REF_HEAD.finditer(prose):
        end = section_end(prose, h)
        spans.append((h.start(), end))
        items, group, gap = [], "", False
        raw = [l for l in prose[h.end():end].split("\n")]
        for i, line in enumerate(raw):
            if not line.strip():
                gap = True; continue
            if re.match(r"^#{1,6}[ \t]", line):          # a sub-heading kept inside the section names the group below it
                group = tidy(re.sub(r"[#*_`]", "", line)); continue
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
            elif starts or not items or gap:                # a new item: a list marker, or a paragraph after a blank line
                items.append({"number_in_story": m[1] or m[2] or "" if starts else "", "group": group, "text": text})
            else:                                          # a wrapped line belongs to the reference above it
                items[-1]["text"] += " " + text
            gap = False
        heading = tidy(h[1] + h[2]).strip(" #")
        for it in items:
            urls, dois = links_of(it["text"])
            in_list.update(urls.split("\n"))
            rows.append({"story_id": sid, "kind": "Reference list", "number_in_story": it["number_in_story"],
                         "as_written": it["text"],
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
                     "as_written": tidy(m[0]),
                     "links_in_story": urls, "doi_in_story": dois})
    n = {"Reference list": 0, "Citation in text": 0}
    for r in rows:
        n[r["kind"]] += 1
        r["reference_id"] = f"{sid}-{'ref' if r['kind'] == 'Reference list' else 'cite'}-{n[r['kind']]}"
    return rows


def parse(path, cat, cache=None, nb_repo=None, known_ids=frozenset()):
    t, sid = path.read_text(encoding="utf-8"), path.stem
    fm_text, body = (t.split("---", 2)[1:] if t.lstrip().startswith("---") else ("", t))
    fm = {k.strip().replace("offifial", "official"): v.strip().strip("\"'") for k, v in (l.split(":", 1) for l in fm_text.splitlines() if ":" in l)}
    heads = [(m.start(), len(m[1]), clean(m[2])) for m in re.finditer(r"^\s{0,3}(#{1,6})\s(.*)$", body, re.M)]
    title = next((h for _, n, h in heads if n == 1 and h), sid)
    ti = next((i for i, x in enumerate(heads) if x[1] == 1 and x[2]), 0)
    sub = heads[ti + 1][2] if ti + 1 < len(heads) and heads[ti + 1][1] == 3 else ""
    views, step, steps = [], 0, {}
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
            su, si = pair_cols(stac_pairs(record_of(v["collection_id"], cat), cat) if v.get("collection_id") else [])
            views.append({"view_id": f"{sid}-{step}" + (f"-{n}" if len(found) > 1 else ""), **common, **v,
                          "server_id": si, "stac_url": su})
            steps.setdefault(m.start(), []).append(views[-1])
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
    urls = [balanced(u.rstrip("\\")) for u in re.findall(r"https?://[^\s\"<>\]]+", prose)]
    urls = [u[:-1] if u.endswith(")") and u.count("(") < u.count(")") else u for u in urls]
    urls = [u.split(")")[0] if "(" not in u else u for u in urls]
    declared = [c.strip() for c in fm.get("collections", "").split(",") if c.strip()]
    declared = [c for c in declared if not re.fullmatch(r"collectionIdentifier\d+", c)]   # unfilled template text
    used = [v["collection_id"] for v in views if v.get("collection_id")]
    colls = list(dict.fromkeys(declared + used))
    names = [record_of(c, cat) for c in colls]
    known = []
    for c in filter(None, names):
        known += [c] + [x for x in cat[c].get("Collections", []) if x in cat]
    known = list(dict.fromkeys(known))
    recs = [cat[c] for c in known]
    sat = [x for r in recs for ds in (r.get("DataSource") or {}).values() if isinstance(ds, dict) for x in ds.get("Satellite", []) or []]
    if re.match(r"authors?\s*:", sub, re.I): sub = ""   # an author line, not a subtitle
    su, si = pair_cols(p for n in names for p in stac_pairs(n, cat))
    refs = references(sid, body)
    row = {"source": "eodashboard.org", "story_id": sid, "title": title, "subtitle": sub,
        "theme": fm.get("theme", ""), "tags": lines(fm.get("tags", "").split(",")),
        "story_url": STORY_URL.format(sid),
        "papers_in_story": lines(u for u in urls if host_is(u, PAPER_HOSTS)),
        "reference_count": str(len(refs)),
        "collection_ids": si, "stac_url": su,
        "raster_url": lines([VEDA_RASTER] if VEDA_STAC in su.split("\n") or any(v.get("raster_url") for v in views) else []),
        "satellites": lines(sat),
        "licenses": lines(str(r.get("License", "")) for r in recs if isinstance(r.get("License"), str)),
        "images": lines(i["image_url"] for i in imgs if i["role"] == "In story"),
        "videos": lines(u for u in urls if re.search(r"youtube|youtu\.be|vimeo|\.mp4|\.webm", u)),
        "notebooks": lines(u for u in urls if re.search(r"/notebooks?/|\.ipynb|colab", u)),
        "explore_links": lines(u for u in urls if "eodashboard.org/explore" in u),
        "sections": lines(h for _, n, h in heads[ti + 1:] if h and h != sub),
        "map_views": str(len({v["step"] for v in views})),
        "word_count": str(len(clean(prose).split())), "notes": ""}
    comps = eodash_components(sid, body, heads, steps)
    access = eodash_access(sid, row, views, comps, prose, cat, cache, nb_repo, known_ids)
    # collection_id was the catalog name, used above; in the table it is the ID on the STAC server
    views = [{**{k: x for k, x in v.items() if k not in ("collection_id", "server_id", "stac_url")}, "collection_id": v["server_id"], "stac_url": v["stac_url"]} for v in views]
    return row, views, imgs, refs, comps, access


# ---------------------------------------------------------------------------------------------------------------
# Interactive components and data access (both sources), notebooks, and VEDA Dashboard stories
# ---------------------------------------------------------------------------------------------------------------
VEDA_ORG, VEDA_REPO, VEDA_BRANCH = "https://github.com/NASA-IMPACT/", "veda-config", "main"
VEDA_SITE = "https://www.earthdata.nasa.gov/dashboard"
VEDA_RAW = "https://raw.githubusercontent.com/NASA-IMPACT/veda-config/" + VEDA_BRANCH + "/{}"
NB_SITE = "https://esa-eodashboards.github.io/eodashboard-notebooks"


def yaml_lite(text):
    """A small reader for the YAML front matter of VEDA's MDX files: mappings, lists, quoted and plain text,
    block text (| and >) and [a, b] lists. It covers what these files use; it is not a full YAML reader."""
    raw = text.split("\n")
    L = [(len(l) - len(l.lstrip(" ")), l.strip()) for l in raw]
    i = 0

    def skip():
        nonlocal i
        while i < len(L) and (not L[i][1] or L[i][1].startswith("#")): i += 1

    def scalar(v):
        v = v.strip()
        if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'":
            return v[1:-1].replace("''", "'") if v[0] == "'" else v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        if v.startswith(("[", "{")):
            try: return json.loads(v)
            except ValueError:
                if v.startswith("[") and v.endswith("]"): return [scalar(x) for x in v[1:-1].split(",") if x.strip()]
                return v
        v = re.sub(r"\s+#.*$", "", v)
        if re.fullmatch(r"-?\d+", v): return int(v)              # plain numbers and true/false stay what they are
        if re.fullmatch(r"-?\d*\.\d+(?:[eE][-+]?\d+)?", v): return float(v)
        return {"true": True, "false": False}.get(v, v)

    def continued(v, ind):              # a plain or quoted value may go on over more-indented lines
        nonlocal i
        while True:
            j = i
            while j < len(L) and not L[j][1]: j += 1
            if j < len(L) and L[j][0] > ind and not v.startswith(("[", "{")):
                v += " " + L[j][1]; i = j + 1
            else:
                return v

    def node():
        skip()
        if i >= len(L): return None
        return seq(L[i][0]) if L[i][1] == "-" or L[i][1].startswith("- ") else mapping(L[i][0])

    def text_block(ind, style):
        nonlocal i
        got = []
        while i < len(L) and (not L[i][1] or L[i][0] > ind):
            got.append(raw[i]); i += 1
        while got and not got[-1].strip(): got.pop()
        cut = min((len(g) - len(g.lstrip(" ")) for g in got if g.strip()), default=0)
        got = [g[cut:] for g in got]
        return "\n".join(got) if style == "|" else " ".join(g.strip() for g in got)

    def value(rest, ind):
        nonlocal i
        if rest[:1] in "|>" and re.fullmatch(r"[|>][-+]?", rest):
            return text_block(ind, rest[0])
        if rest == "":
            skip()
            if i < len(L) and L[i][0] > ind and not (L[i][1] == "-" or L[i][1].startswith("- ")) \
                    and not re.match(r"""^("[^"]*"|'[^']*'|[^:]+?)\s*:(\s|$)""", L[i][1]):
                first = L[i][1]; i += 1                  # plain text on the next line, e.g. "label:W cm-2"
                return scalar(continued(first, ind))
            if i < len(L) and (L[i][0] > ind or (L[i][0] == ind and (L[i][1] == "-" or L[i][1].startswith("- ")))):
                return node()
            return ""
        return scalar(continued(rest, ind))

    def seq(ind):
        nonlocal i
        out = []
        while True:
            skip()
            if i >= len(L) or L[i][0] != ind or not (L[i][1] == "-" or L[i][1].startswith("- ")): return out
            rest = L[i][1][1:].strip()
            if re.match(r"""^("[^"]*"|'[^']*'|[^\s"'\[{#-][^:]*?)\s*:(\s|$)""", rest):   # a mapping starts on the dash line
                L[i] = (ind + len(L[i][1]) - len(rest), rest)
                out.append(mapping(L[i][0]))
            else:
                i += 1
                out.append(value(rest, ind))

    def mapping(ind):
        nonlocal i
        out = {}
        while True:
            skip()
            if i >= len(L) or L[i][0] != ind or L[i][1].startswith("- "): return out
            m = re.match(r"""^("[^"]*"|'[^']*'|[^:]+?)\s*:(?:\s+(.*))?$""", L[i][1])
            if not m: return out
            i += 1
            out[m[1].strip("\"'")] = value((m[2] or "").strip(), ind)

    return node() or {}


def front_matter(text):
    """(front matter, body) of an MDX or Markdown file."""
    if not text.lstrip().startswith("---"): return {}, text
    _, fm, body = text.split("---", 2)
    return yaml_lite(fm), body


def jsx_elements(body):
    """Each JSX element in an MDX body: (start, end of opening tag, name, props as written)."""
    word = re.compile(r"[A-Za-z_][\w-]*")
    for m in re.finditer(r"<([A-Z][A-Za-z0-9]*|iframe)\b", body):
        i, n, props = m.end(), len(body), {}
        while i < n:
            while i < n and body[i].isspace(): i += 1
            if body.startswith("/>", i) or body[i:i + 1] == ">":
                yield m.start(), i + (2 if body[i] == "/" else 1), m[1], props
                break
            km = word.match(body, i)
            if not km:
                i += 1; continue
            key, i = km[0], km.end()
            while i < n and body[i].isspace(): i += 1
            if body[i:i + 1] != "=":
                props[key] = "true"; continue
            i += 1
            while i < n and body[i].isspace(): i += 1
            if body[i] in "\"'":
                j = body.find(body[i], i + 1); j = n - 1 if j < 0 else j
            else:                                       # {...}: find the matching brace, skipping strings
                depth, j = 0, i
                while j < n:
                    c = body[j]
                    if c in "\"'`":
                        k = j + 1
                        while k < n and body[k] != c: k += 2 if body[k] == "\\" else 1
                        j = k
                    elif c == "{": depth += 1
                    elif c == "}":
                        depth -= 1
                        if depth == 0: break
                    j += 1
            props[key] = body[i:j + 1]; i = j + 1


def prop(v):
    """A prop's value without its quotes or braces: '2006-01-01' -> 2006-01-01, {4} -> 4, {[117.2,35.6]} -> [117.2,35.6]."""
    v = (v or "").strip()
    if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'": return v[1:-1]
    if v.startswith("{") and v.endswith("}"):
        v = v[1:-1].strip()
        return v[1:-1] if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'`" else v
    return v


def repo_file(root, base, ref):
    """Raw GitHub address of a file a VEDA page refers to (new URL('./x.csv', import.meta.url) or ::file ./x.jpg);
    empty unless the file is in the repo."""
    m = re.search(r"""new URL\(\s*['"]([^'"]+)['"]""", ref or "") or re.search(r"::file\s+(\S+)", ref or "")
    if not m: return ""
    path = Path(base, m[1]).as_posix()
    path = "/".join(p for p in __import__("posixpath").normpath(path).split("/") if p != ".")
    return VEDA_RAW.format(path) if (root / path).is_file() else ""


def load_veda_datasets(root):
    """VEDA dataset id -> {name, layers: {layer id -> layer settings}} from datasets/*.data.mdx."""
    out = {}
    for f in sorted((root / "datasets").glob("*.mdx")):
        fm, _ = front_matter(f.read_text(encoding="utf-8"))
        if isinstance(fm, dict) and fm.get("id"):
            out[str(fm["id"])] = {"name": str(fm.get("name", "")), "layers": {str(l.get("id")): l for l in fm.get("layers") or [] if isinstance(l, dict) and l.get("id")}}
    return out


def veda_layer_data(ds, dataset_id, layer_id):
    """(VEDA collection, STAC address of it, tile server, layer type, settings sent to the tile server) for a Map or Chapter."""
    layer = ds.get(dataset_id, {}).get("layers", {}).get(layer_id)
    if not layer: return "", "", "", "", ""
    col = str(layer.get("stacCol", "") or "")
    stac = str(layer.get("stacApiEndpoint") or VEDA_STAC).rstrip("/")
    kind = str(layer.get("type", ""))
    tiles = str(layer.get("tileApiEndpoint") or (VEDA_RASTER if kind == "raster" and stac == VEDA_STAC else ""))
    params = layer.get("sourceParams")
    return col, f"{stac}/collections/{col}" if col else "", tiles, kind, json.dumps(params, ensure_ascii=False) if params else ""


NB_PAGES = {}   # notebook page path -> {location, source_url, title}, read from the notebook site


def load_notebook_pages(cache):
    """The notebook site's page index (myst.xref.json) and each notebook page's source file. Saved in the cache,
    so a run without a network uses the last copy; with neither, notebook files are left empty."""
    saved = cache / "notebook_pages.json"
    old = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {}
    try:
        refs = json.loads(fetch(NB_SITE + "/myst.xref.json"))["references"]
        pages = {}
        for r in refs:
            if r.get("kind") != "page": continue
            url = r["url"].rstrip("/") or "/"
            if url in old and old[url].get("data") == r.get("data"): pages[url] = old[url]; continue
            d = json.loads(fetch(NB_SITE + r["data"]))
            fm = d.get("frontmatter", {})
            pages[url] = {"data": r.get("data"), "location": d.get("location", ""), "kind": d.get("kind", ""),
                          "source_url": fm.get("source_url", ""), "title": fm.get("title", "")}
        saved.write_text(json.dumps(pages, indent=1, sort_keys=True), encoding="utf-8")
    except Exception as e:
        pages = old
        print(f"warning: notebook site not read ({e}); {'using the saved copy' if old else 'notebook files left empty'}")
    NB_PAGES.update(pages)


def notebook_code(cache, nb_repo, location, source_url):
    """The code cells of a notebook: from the cloned notebooks repo, else fetched from GitHub and kept in the cache."""
    f = nb_repo / location.lstrip("/") if location else None
    if f and not f.is_file():                    # a notebook in a git submodule: read it from that repo, at the commit pinned here
        sub = submodule_of(nb_repo, location.lstrip("/"))
        if sub: source_url = sub
    if f and f.is_file():
        text = f.read_text(encoding="utf-8")
    else:
        m = re.match(r"https://github\.com/([^/]+/[^/]+)/blob/(.+?\.ipynb)", source_url or "")
        if not m: return []
        keep = cache / "notebooks" / (re.sub(r"[^\w.-]", "_", m[1] + "_" + unquote(m[2])))
        try:
            text = fetch(f"https://raw.githubusercontent.com/{m[1]}/{m[2]}").decode("utf-8")
            keep.parent.mkdir(parents=True, exist_ok=True); keep.write_text(text, encoding="utf-8")
        except Exception as e:
            if not keep.exists():
                print(f"warning: notebook not read ({e}): {source_url}"); return []
            text = keep.read_text(encoding="utf-8")
    try:
        return ["".join(c.get("source", "")) for c in json.loads(text).get("cells", []) if c.get("cell_type") == "code"]
    except ValueError:
        return []


def submodule_of(repo, path):
    """GitHub address of a file that sits in a git submodule of `repo`, at the commit the repo pins; empty if none."""
    gm = repo / ".gitmodules"
    if not gm.exists(): return ""
    for sub, url in re.findall(r"path\s*=\s*(\S+)\s*\n\s*url\s*=\s*(\S+)", gm.read_text(encoding="utf-8")):
        if path.startswith(sub.rstrip("/") + "/"):
            m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
            sha = subprocess.run(["git", "-C", str(repo), "ls-tree", "HEAD", sub], capture_output=True, text=True).stdout.split()
            if m and len(sha) > 2 and sha[1] == "commit":
                return f"https://github.com/{m[1]}/blob/{sha[2]}/{path[len(sub.rstrip('/')) + 1:]}"
    return ""


def notebook_rows(sid, source, urls, prose, cache, nb_repo, known_ids, start):
    """One data-access row per notebook the story links to or embeds: the source file, the web addresses
    its code uses, and the collection IDs it names (only strings that are exactly a known collection ID)."""
    rows = []
    for url in urls:
        page = ""
        if url.startswith(NB_SITE): page = urlparse(url).path[len(urlparse(NB_SITE).path):].rstrip("/")
        elif "eodashboard.org/notebook" in url: page = "/" + parse_qs(urlparse(url).query).get("id", [""])[0].strip("/")
        info = NB_PAGES.get(page, {}) if page else {}
        loc = info.get("location", "").lstrip("/")
        sub = submodule_of(nb_repo, loc) if loc and not (nb_repo / loc).is_file() else ""
        src = sub or info.get("source_url", "") or (re.sub(r"[#?].*$", "", url) if re.search(r"github\.com/.+\.ipynb", url) else "")
        code = notebook_code(cache, nb_repo, info.get("location", ""), src) if src else []
        found = lines(balanced(u) for c in code for u in re.findall(r"https?://[^\s\"'`)<>]+", c))
        strings = {x for c in code for x in re.findall(r"""["']([^"'\n]{2,120})["']""", c)}
        rows.append({"story_id": sid, "source": source, "kind": "Notebook", "as_written": link_text(prose, url), "url": url,
                     "notebook_file": src,
                     "servers_in_notebook": found, "collections_in_notebook": lines(sorted(strings & known_ids))})
    return rows


def link_text(prose, url):
    """The text of the Markdown link [text](url) in the story, if the address is written as a link."""
    m = re.search(r"\[([^\]]*)\]\(\s*" + re.escape(url), prose)
    return tidy(m[1]) if m else ""


def block_settings(d):
    """Every setting in an eodashboard block <!--{ key=value ... }--> exactly as written, in order."""
    out, i, n = {}, 0, len(d)
    key = re.compile(r"\s*([A-Za-z_][\w:-]*)\s*=\s*")
    while i < n:
        m = key.match(d, i)
        if not m:
            i += 1; continue
        k, i = m[1], m.end()
        if k == "layers" and d[i:i + 2] in ("'[", '"[') or d[i:i + 1] == "[":
            q = d[i] if d[i] in "\"'" else ""
            try:
                _, end = json.JSONDecoder().raw_decode(d[i + len(q):])
                out[k] = d[i + len(q):i + len(q) + end]; i = i + len(q) + end + len(q); continue
            except ValueError:
                pass
        if d[i:i + 1] in "\"'":
            j = d.find(d[i], i + 1); j = n if j < 0 else j
            out[k] = d[i + 1:j]; i = j + 1
        else:
            j = i
            while j < n and not d[j].isspace(): j += 1
            out[k] = d[i:j]; i = j
    return out


def eodash_components(sid, body, heads, steps):
    """One row per interactive block of an eodashboard story: map tours and their steps, maps, data panels
    and embedded pages. `steps` maps a block's position to its map step and view rows."""
    found = []
    for m in re.finditer(r"<!--\s*\{(.*?)\}\s*-->", body, re.S):
        found.append((m.start(), "block", m[1]))
    prose = re.sub(r"<!--.*?-->", lambda x: " " * len(x[0]), body, flags=re.S)
    for m in re.finditer(r"<iframe\b[^>]*>", prose, re.I):
        found.append((m.start(), "iframe", m[0]))
    rows, tour = [], None
    for pos, kind, d in sorted(found):
        if kind == "iframe":
            st = {k: v for k, v in re.findall(r"""([\w-]+)\s*=\s*["']([^"']*)["']""", d)}
            rows.append({"pos": pos, "role": "Embed", "component": "iframe", "settings": st, "data_url": st.get("src", "")})
            continue
        st = block_settings(d)
        if tour and any(tour[1] < p < pos and n <= tour[2] for p, n, _ in heads): tour = None   # a heading at the tour's level ends it
        as_ = st.get("as", "")
        if as_ == "eox-map" and st.get("mode") == "tour":
            line = body[body.rfind("\n", 0, pos) + 1:pos]
            level = len(re.match(r"\s*(#*)", line)[1]) or 6
            rows.append({"pos": pos, "role": "Map tour", "component": "eox-map", "settings": st})
            tour = (len(rows) - 1, pos, level)
        elif "layers" in st:
            rows.append({"pos": pos, "role": "Map" if as_ == "eox-map" else "Tour step" if tour else "Map step",
                         "component": as_ or "eox-map", "settings": st, "parent": tour[0] if tour and not as_ else None})
        elif as_ == "eox-stacinfo":
            rows.append({"pos": pos, "role": "Data panel", "component": as_, "settings": st, "data_url": st.get("for", "")})
        elif as_ == "iframe":
            rows.append({"pos": pos, "role": "Embed", "component": as_, "settings": st, "data_url": st.get("src", "")})
        elif as_ in ("eox-map",):
            rows.append({"pos": pos, "role": "Map", "component": as_, "settings": st})
        else:
            continue                                   # images, layout and style blocks are not interactive
        if tour is not None and as_ and rows[-1]["role"] != "Map tour": tour = None
    out = []
    for n, r in enumerate(rows, 1):
        r["component_id"] = f"{sid}-comp-{n}"
    for r in rows:
        near = [h for p, _, h in heads if p <= r["pos"] and h]
        vs = steps.get(r["pos"], [])
        st = dict(r["settings"])
        c = re.findall(r"-?\d+(?:\.\d+)?", st.get("center", ""))
        out.append({"component_id": r["component_id"], "story_id": sid, "source": "eodashboard.org", "order": "",
                    "section": near[-1] if near else "", "role": r["role"], "component": r["component"],
                    "parent_id": rows[r["parent"]]["component_id"] if r.get("parent") is not None else "",
                    "view_id": lines(v["view_id"] for v in vs), "dataset_id": lines(v.get("dataset_in_map", "") for v in vs),
                    "layer_id": lines(v.get("layer_id", "") for v in vs), "date": lines(v.get("date", "") for v in vs), "compare_date": "",
                    "lon": c[0] if len(c) > 1 else "", "lat": c[1] if len(c) > 1 else "", "zoom": st.get("zoom", ""),
                    "data_url": r.get("data_url", ""), **dict(zip(("stac_url", "collection_id"), pair_cols(pairs_of(vs, "server_id")))),
                    "raster_url": lines(v.get("raster_url", "") for v in vs), "layer_settings": "",
                    "settings": json.dumps(st, ensure_ascii=False)})
    for n, r in enumerate(out, 1): r["order"] = str(n)
    return out


def eodash_access(sid, row, views, comps, prose, cat, cache, nb_repo, known_ids):
    """Where an eodashboard story's data can be got: dashboard links (resolved through the catalog), the data behind
    its maps, data panels and notebooks."""
    eid = {}
    for k, d in cat.items():
        if d.get("EodashIdentifier"): eid.setdefault(str(d["EodashIdentifier"]), set()).add(k)
    rows = []
    for url in row["explore_links"].split("\n"):
        if not url: continue
        ind = parse_qs(urlparse(url).query).get("indicator", [""])[0]
        rec = record_of(ind, cat) or (next(iter(eid[ind])) if len(eid.get(ind, ())) == 1 else "")
        su, si = pair_cols(stac_pairs(rec, cat))
        rows.append({"kind": "Dashboard link", "as_written": link_text(prose, url), "url": url, "dataset_id": ind,
                     "collection_id": si, "stac_url": su, "raster_url": VEDA_RASTER if VEDA_STAC in su.split("\n") else ""})
    by = {}
    for c in comps:
        for vid in c["view_id"].split("\n"):
            if vid: by.setdefault(vid, []).append(c["component_id"])
    seen = {}
    for v in views:
        coll = v.get("collection_id", "")
        key = ("coll", coll) if coll else ("svc", re.sub(r"[?#].*$", "", v.get("tile_url", "")), v.get("wms_layer", ""))
        if key[1] == "": continue
        r = seen.get(key)
        if not r:
            r = seen[key] = {"kind": "Map data" if coll else "Map service", "as_written": v.get("layer_title", "") or v.get("layer_id", ""),
                             "url": "" if coll else key[1], "dataset_id": coll or v.get("wms_layer", "") or v.get("dataset_in_map", ""),
                             "collection_id": v.get("server_id", ""), "stac_url": v.get("stac_url", ""),
                             "raster_url": v.get("raster_url", "") or (VEDA_RASTER if VEDA_STAC in v.get("stac_url", "").split("\n") else ""), "used_by": []}
            rows.append(r)
        r["used_by"] += by.get(v["view_id"], [])
    for c in comps:
        if c["role"] == "Data panel":
            su, si = split_stac(c["data_url"])
            rows.append({"kind": "Data panel", "as_written": "", "url": c["data_url"], "stac_url": su, "collection_id": si, "used_by": [c["component_id"]]})
    nbs = [u for u in row["notebooks"].split("\n") if u]
    rows += notebook_rows(sid, "eodashboard.org", nbs, prose, cache, nb_repo, known_ids, len(rows))
    for r in rows:
        r.setdefault("story_id", sid); r.setdefault("source", "eodashboard.org")
        r["used_by"] = lines(r.get("used_by") or [])
    return rows


def veda_story(path, root, ds, cache=None, nb_repo=None, known_ids=frozenset()):
    """One VEDA Dashboard story: (story row, map views, images, references, components, data access)."""
    fm, body = front_matter(path.read_text(encoding="utf-8"))
    sid = str(fm.get("id") or path.name.split(".")[0])
    base = path.parent.relative_to(root).as_posix()
    md = "\n".join(l.strip() for l in body.split("\n"))           # MDX indents Markdown inside <Prose>; read it unindented
    heads = [(m.start(), len(m[1]), clean(m[2])) for m in re.finditer(r"^\s*(#{1,6})\s+(.*)$", body, re.M)]
    els = list(jsx_elements(body))
    def inner(start, name):
        end = body.find(f"</{name}>", start)
        return body[start:end] if end > 0 else ""
    def section(pos):
        near = [h for p, _, h in heads if p <= pos and h]
        return near[-1] if near else ""
    comps, views, imgs, tour, step = [], [], [], None, 0
    for start, end, name, pr in els:
        p = {k: prop(v) for k, v in pr.items()}
        if name == "ScrollytellingBlock":
            close = body.find("</ScrollytellingBlock>", end)
            comps.append({"pos": start, "role": "Map tour", "component": name, "pr": pr}); tour = (len(comps) - 1, close)
            continue
        if tour and start > tour[1]: tour = None
        row = {"pos": start, "component": name, "pr": pr}
        if name in ("Map", "Chapter"):
            step += 1
            col, stac, tiles, kind, params = veda_layer_data(ds, p.get("datasetId", ""), p.get("layerId", ""))
            c = re.findall(r"-?\d+(?:\.\d+)?", p.get("center", ""))
            text = inner(end, name) if name == "Chapter" else ""
            cap = next((clean(h) for h in re.findall(r"^\s*#{1,6}\s+(.*)$", text, re.M)), "") if text else ""
            if name == "Map":
                nxt = re.match(r"\s*</Figure>|\s*<Caption\b[^>]*>(.*?)</Caption>", body[end:end + 1500], re.S)
                cap = clean(nxt[1]) if nxt and nxt[1] else ""
            view = {"view_id": f"{sid}-{step}", "story_id": sid, "step": step, "section": section(start), "caption": cap,
                    "lon": c[0] if len(c) > 1 else "", "lat": c[1] if len(c) > 1 else "", "zoom": p.get("zoom", ""), "projection": "",
                    "dataset_in_map": p.get("datasetId", ""), "layer_id": p.get("layerId", ""),
                    "layer_title": str(ds.get(p.get("datasetId", ""), {}).get("layers", {}).get(p.get("layerId", ""), {}).get("name", "")),
                    "date": p.get("dateTime", "") or p.get("datetime", ""), "compare_date": p.get("compareDateTime", ""),
                    "item_id": "", "service_type": kind, "tile_url": "", "raster_url": tiles, "wms_layer": "", "source_file": "",
                    "collection_id": col if stac else "", "stac_url": split_stac(stac)[0] if stac else ""}
            views.append(view)
            row.update(role="Tour step" if name == "Chapter" else "Map", view=view, params=params,
                       parent=tour[0] if tour and name == "Chapter" else None)
        elif name == "Chart":
            row.update(role="Chart", data_url=repo_file(root, base, pr.get("dataPath", "")) or (p.get("dataPath", "") if p.get("dataPath", "").startswith("http") else ""))
        elif name == "CompareImage":
            row.update(role="Image compare", data_url=lines(repo_file(root, base, pr.get(k, "")) or (p.get(k, "") if p.get(k, "").startswith("http") else "") for k in ("leftImageSrc", "rightImageSrc")))
        elif name == "iframe":
            row.update(role="Embed", data_url=p.get("src", "").replace("&amp;", "&"))
        elif name == "Image":
            url = repo_file(root, base, pr.get("src", "")) or (p.get("src", "") if p.get("src", "").startswith("http") else "")
            if url and url not in {i["image_url"] for i in imgs}:
                imgs.append({"story_id": sid, "role": "In story", "image_url": url, "alt_text": clean(p.get("alt", "")),
                             "caption": "", "section": section(start)})
            continue
        else:
            continue
        comps.append(row)
    cover = repo_file(root, base, str((fm.get("media") or {}).get("src", ""))) if isinstance(fm.get("media"), dict) else ""
    if cover: imgs.insert(0, {"story_id": sid, "role": "Cover", "image_url": cover, "alt_text": clean(str(fm["media"].get("alt", ""))), "caption": "", "section": ""})
    for n, i in enumerate(imgs, 1): i["image_id"] = f"{sid}-img-{n}"
    for n, c in enumerate(comps, 1): c["component_id"] = f"{sid}-comp-{n}"
    out = []
    for n, c in enumerate(comps, 1):
        v = c.get("view") or {}
        out.append({"component_id": c["component_id"], "story_id": sid, "source": "VEDA Dashboard", "order": str(n), "section": section(c["pos"]),
                    "role": c["role"], "component": c["component"],
                    "parent_id": comps[c["parent"]]["component_id"] if c.get("parent") is not None else "",
                    "view_id": v.get("view_id", ""), "dataset_id": v.get("dataset_in_map", ""), "layer_id": v.get("layer_id", ""),
                    "date": v.get("date", ""), "compare_date": v.get("compare_date", ""), "lon": v.get("lon", ""), "lat": v.get("lat", ""),
                    "zoom": v.get("zoom", ""), "data_url": c.get("data_url", ""), "stac_url": v.get("stac_url", ""),
                    "collection_id": v.get("collection_id", ""), "raster_url": v.get("raster_url", ""),
                    "layer_settings": c.get("params", ""), "settings": json.dumps(c["pr"], ensure_ascii=False)})
    prose = re.sub(r"<[^>]*>", " ", md)
    urls = [balanced(u) for u in re.findall(r"https?://[^\s\"'<>\]`]+", body)]
    access, seen = [], {}
    for c in out:
        if c["view_id"]:
            key = (c["dataset_id"], c["layer_id"])
            if key not in seen:
                seen[key] = {"story_id": sid, "source": "VEDA Dashboard", "kind": "Map data", "url": "",
                             "as_written": f"datasetId={c['dataset_id']} layerId={c['layer_id']}",
                             "dataset_id": c["dataset_id"], "stac_url": c["stac_url"], "collection_id": c["collection_id"],
                             "raster_url": c["raster_url"], "used_by": []}
                access.append(seen[key])
            seen[key]["used_by"].append(c["component_id"])
        elif c["role"] == "Chart":
            written = json.loads(c["settings"]).get("dataPath", "")
            written = (re.search(r"""new URL\(\s*['"]([^'"]+)""", written) or [None, prop(written)])[1]
            key = ("chart", c["data_url"] or written)
            if key not in seen:
                seen[key] = {"story_id": sid, "source": "VEDA Dashboard", "kind": "Chart data", "as_written": written, "url": c["data_url"], "used_by": []}
                access.append(seen[key])
            seen[key]["used_by"].append(c["component_id"])
    for to in re.findall(r"""<Link\s+to=\{?["']/data-catalog/([^"']+)["']""", body):
        access.append({"story_id": sid, "source": "VEDA Dashboard", "kind": "Dataset page", "as_written": "/data-catalog/" + to,
                       "url": f"{VEDA_SITE}/data-catalog/{to}", "dataset_id": to})
    nbs = lines(u for u in urls if re.search(r"/notebooks?/|\.ipynb|colab", u)).split("\n")
    access += notebook_rows(sid, "VEDA Dashboard", [u for u in nbs if u], md, cache, nb_repo, known_ids, len(access))
    for a in access: a["used_by"] = lines(a.get("used_by") or [])
    tax = fm.get("taxonomy") or []
    topics = [v for t in tax if isinstance(t, dict) and t.get("name") == "Topics" for v in t.get("values") or []]
    other = [v for t in tax if isinstance(t, dict) and t.get("name") != "Topics" for v in t.get("values") or []]
    used = list(dict.fromkeys(v["dataset_in_map"] for v in views if v["dataset_in_map"]))
    refs = references(sid, md)
    row = {"source": "VEDA Dashboard", "story_id": sid, "title": str(fm.get("name", "")), "subtitle": str(fm.get("description", "")),
           "theme": lines(topics), "tags": lines(other),
           "story_url": f"{VEDA_SITE}/stories/{sid}", "papers_in_story": lines(u for u in urls if host_is(u, PAPER_HOSTS)),
           "reference_count": str(len(refs)),
           **dict(zip(("stac_url", "collection_ids"), pair_cols(pairs_of(views)))), "raster_url": lines(v["raster_url"] for v in views),
           "images": lines(i["image_url"] for i in imgs if i["role"] == "In story"),
           "videos": lines(u.replace("&amp;", "&") for u in urls if re.search(r"youtube|youtu\.be|vimeo|\.mp4|\.webm", u)),
           "notebooks": lines(u for u in urls if re.search(r"/notebooks?/|\.ipynb|colab", u)),
           "sections": lines(h for _, _, h in heads if h), "map_views": str(len(views)),
           "word_count": str(len(clean(re.sub(r"<[^>]+>", " ", re.sub(r"\{[^{}]*\}", " ", md))).split())), "notes": ""}
    return row, views, imgs, refs, out, access


LEVELS = {1: "Simple", 2: "Interactive maps", 3: "Maps + other tools"}   # defined in the docstring above
VIDEO = re.compile(r"youtube\.com|youtu\.be|vimeo\.com", re.I)


def complexity(comps):
    """The level of one story, from its rows in the components table."""
    def tool(c):
        return c["role"] in ("Chart", "Image compare", "Data panel") or (c["role"] == "Embed" and not VIDEO.search(c.get("data_url", "")))
    if any(tool(c) for c in comps): return LEVELS[3]
    if any(c["role"] in ("Map tour", "Tour step", "Map") for c in comps): return LEVELS[2]
    return LEVELS[1]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, default=HERE / ".cache")
    ap.add_argument("--out", type=Path, default=HERE / "data")
    a = ap.parse_args()
    cat = load_catalog(clone(a.cache, "eodashboard-catalog")); load_published(a.cache)
    nb_repo = clone(a.cache, "eodashboard-notebooks"); load_notebook_pages(a.cache)
    veda_root = clone(a.cache, VEDA_REPO, VEDA_ORG, VEDA_BRANCH)
    ds = load_veda_datasets(veda_root)
    known_ids = set(cat) | {x for k in cat for x in veda_ids(k, cat)} | {str(l.get("stacCol")) for d in ds.values() for l in d["layers"].values() if l.get("stacCol")}
    files = sorted(p for p in clone(a.cache, "eodashboard-narratives").glob("*.md") if p.stem != "README")
    stories, views, images, refs, comps, access = [], [], [], [], [], []
    for p in files:
        r, v, i, f, c, d = parse(p, cat, a.cache, nb_repo, known_ids)
        stories.append(r); views += v; images += i; refs += f; comps += c; access += d
    for p in sorted((veda_root / "stories").glob("*.mdx")):
        r, v, i, f, c, d = veda_story(p, veda_root, ds, a.cache, nb_repo, known_ids)
        stories.append({k: r.get(k, "") for k in stories[0]}); views += v; images += i; refs += f; comps += c; access += d
    ids = [s["story_id"] for s in stories]
    clash = sorted({x for x in ids if ids.count(x) > 1})
    if clash: raise SystemExit(f"story IDs used by more than one story: {clash}")   # edits are stored by story ID
    extra = HERE / "extra_stories.json"          # rows added by hand (GHG Center)
    if extra.exists():
        stories = [{k: x.get(k, "") for k in stories[0]} for x in json.loads(extra.read_text(encoding="utf-8"))] + stories
    for n, s in enumerate(stories, 1): s["sn"] = str(n)
    by_comp = {}
    for c in comps: by_comp.setdefault(c["story_id"], []).append(c)
    # notebooks and explore_links were needed only to build data_access, which holds them in full
    INTERNAL = {"complexity", "notebooks", "explore_links"}
    for i, s in enumerate(stories):              # the level goes right after subtitle
        level = complexity(by_comp.get(s["story_id"], [])) if s["story_id"] in ids else ""
        keys = [k for k in s if k not in INTERNAL]
        at = keys.index("subtitle") + 1
        stories[i] = {k: (level if k == "complexity" else s[k]) for k in keys[:at] + ["complexity"] + keys[at:]}
    # DOIs for plain-text references, checked one by one and saved in doi_matches.json. A saved result is used
    # only while the reference still reads exactly the same, so a changed story never keeps an old match.
    saved = HERE / "doi_matches.json"
    matches = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {}
    for r in refs:
        m = matches.get(r["reference_id"])
        ok = m and m.get("as_written") == r["as_written"]
        r["matched_doi"] = m["doi"] if ok else ""
        r["match"] = m["match"] if ok else ""
        r["match_note"] = " ".join(x for x in (m.get("evidence", ""), m.get("note", ""), m.get("rechecked", "")) if x) if ok else ""
    # Each story's DOIs: those the story writes, then checked matches for its plain-text references (which ones were
    # matched, and how, stays in the References tab: matched_doi, match, match_note)
    by_story = {}
    for r in refs:
        got = by_story.setdefault(r["story_id"], {})
        for d in r["doi_in_story"].split("\n"):
            if d: got.setdefault(d.lower(), d)
        if r["matched_doi"]: got.setdefault(r["matched_doi"].lower(), r["matched_doi"])
    # One papers column: each paper once, as a doi.org link when its DOI is known, else the story's own link.
    # First the paper links in the story text, then the DOIs of its references.
    for i, s in enumerate(stories):
        known = by_story.get(s["story_id"], {})
        seen, out = set(), []
        for u in (x for x in s.get("papers_in_story", "").split("\n") if x):
            m = DOI.search(u)
            if m:   # a link cut short at "<" in an old-style DOI is the same paper as the full DOI the references give
                d = next((k for k in known if k.startswith(m[0].lower())), m[0].lower())
                if d not in seen: seen.add(d); out.append("https://doi.org/" + known.get(d, m[0]))
            elif u not in seen: seen.add(u); out.append(u)
        for d, shown in known.items():
            if d not in seen: seen.add(d); out.append("https://doi.org/" + shown)
        stories[i] = {("papers" if k == "papers_in_story" else k): ("\n".join(out) if k == "papers_in_story" else v)
                      for k, v in s.items() if k != "dois"}
    a.out.mkdir(parents=True, exist_ok=True)
    n = {}
    for d in access:                               # numbered within each story, in the order found
        n[d["story_id"]] = n.get(d["story_id"], 0) + 1
        d["access_id"] = f"{d['story_id']}-data-{n[d['story_id']]}"
    acols = ["access_id", "story_id", "kind", "as_written", "url", "dataset_id", "stac_url", "collection_id", "raster_url", "notebook_file", "servers_in_notebook", "collections_in_notebook", "used_by"]
    access = [{k: d.get(k, "") for k in acols} for d in access]
    # Used above to build the tables, but copies in them: a component's map settings are its Map views rows
    # (joined by view_id), its order and a view's step are the numbers in their IDs, and source is the story's.
    # Logos (the same agency logos on many stories) are left out; the other images keep their IDs.
    comps = [{k: v for k, v in c.items() if k not in ("source", "order", "dataset_id", "layer_id", "date", "compare_date", "lon", "lat",
              "zoom", "stac_url", "collection_id", "raster_url")} for c in comps]
    views = [{k: x for k, x in v.items() if k != "step"} for v in views]
    images = [i for i in images if i["role"] != "Logo"]
    order = {"stories": ["sn"], "views": ["view_id"], "images": ["image_id"], "references": ["reference_id"],
             "components": ["component_id"], "data_access": ["access_id"]}
    for name, rows in (("stories", stories), ("views", views), ("images", images), ("references", refs),
                       ("components", comps), ("data_access", access)):
        cols = list(dict.fromkeys(order[name] + [k for r in rows for k in r]))
        rows = [{k: str(r.get(k, "")) for k in cols} for r in rows]
        (a.out / f"{name}.json").write_text("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]\n", encoding="utf-8")
        with open(a.out / f"{name}.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, cols); w.writeheader(); w.writerows(rows)
        print(f"{name}: {len(rows)} rows, {len(cols)} columns")


if __name__ == "__main__":
    main()
