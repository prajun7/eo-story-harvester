#!/usr/bin/env python3
"""Collect the parts of every eodashboard.org and VEDA Dashboard story into tables.

Reads public repos (cloned on first run into --cache):
  ESA-eodashboards/eodashboard-narratives  eodashboard.org stories, one Markdown file each
  ESA-eodashboards/eodashboard-catalog     dataset records behind those stories
  ESA-eodashboards/eodashboard-notebooks   the notebooks the stories link to
  NASA-IMPACT/veda-config (branch main)    VEDA Dashboard stories and datasets, MDX files
and the pages listed in web_stories.json (NASA Worldview tours, NASA SVS, NASA Earth Observatory, ESA CCI, Copernicus
Data Space, NOAA Science On a Sphere, JAXA Earth-graphy), saved in --cache/web; --refresh-web downloads them again.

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
import argparse, csv, hashlib, html, json, re, subprocess, urllib.error, urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urlparse, parse_qs, parse_qsl, urljoin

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


def fetch(url, timeout=60, accept=None):
    head = {"User-Agent": "eo-story-harvester", **({"Accept": accept} if accept else {})}
    with urllib.request.urlopen(urllib.request.Request(url, headers=head), timeout=timeout) as f:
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
            "stac_item_id": parts[1] if len(parts) > 2 and not DATE.fullmatch(parts[1]) else "",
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
    # Citations written as plain text, outside the References section: a paragraph that writes a DOI as "doi:10.…"
    # (a DOI the rows above do not already hold), and, when the story has no References section, author-year
    # citations in brackets, such as (Kameda et al, 2005; Kulk et al, 2021). Kept as written; nothing is looked up.
    held = {d.lower() for r in rows for d in r["doi_in_story"].split("\n") if d}
    for m in re.finditer(r"^[^\n]*\bdoi:\s*10\.\d{4,9}/[^\n]*$", prose, re.M | re.I):
        if any(a <= m.start() < b for a, b in spans): continue
        dois = [d.rstrip(".,;:)") for d in DOI.findall(m[0])]
        if not dois or all(d.lower() in held for d in dois): continue
        held.update(d.lower() for d in dois)
        rows.append({"story_id": sid, "kind": "Citation in text", "number_in_story": "", "as_written": tidy(m[0]),
                     "links_in_story": "", "doi_in_story": lines(dois)})
    if not spans:
        named = set()
        for m in re.finditer(r"\(([^()\n]*\bet al\b[^()\n]*)\)", prose):
            for c in re.finditer(r"[A-Z][\w’'\-]+(?:\s+et al\.?|\s+(?:and|&)\s+[A-Z][\w’'\-]+),?\s*(?:19|20)\d\d[a-z]?", m[1]):
                if c[0] in named: continue
                named.add(c[0])
                rows.append({"story_id": sid, "kind": "Citation in text", "number_in_story": "", "as_written": c[0],
                             "links_in_story": "", "doi_in_story": ""})
    n = {"Reference list": 0, "Citation in text": 0}
    for r in rows:
        n[r["kind"]] += 1
        r["reference_id"] = f"{sid}-{'ref' if r['kind'] == 'Reference list' else 'cite'}-{n[r['kind']]}"
    return rows


def catalog_papers(names, cat):
    """The papers ESA's eodashboard catalog gives for the datasets a story uses: each record's Citation, as written
    (Citation.Publication: the papers behind the data; Citation and DOI: how to cite the data)."""
    out = []
    for n in names:
        cit = (cat.get(n) or {}).get("Citation") or {}
        if not isinstance(cit, dict): continue
        for x in cit.get("Publication") or []:
            if isinstance(x, dict) and (x.get("Citation") or x.get("DOI")):
                out.append({"text": x.get("Citation") or "", "doi": str(x.get("DOI") or ""), "dataset": n, "where": "Citation.Publication"})
        if cit.get("Citation") or cit.get("DOI"):
            out.append({"text": cit.get("Citation") or "", "doi": str(cit.get("DOI") or ""), "dataset": n, "where": "Citation"})
    return out


PAPER_HEAD = re.compile(r"citation|publication|references?\b|literature|credits", re.I)


def veda_papers(ids, ds):
    """The papers a VEDA dataset file lists for the datasets a story uses: each paragraph or list item that has a
    year, under a heading such as Key Publications, Source Data Product Citation or Credits."""
    out = []
    for d in ids:
        f = (ds.get(d) or {}).get("file")
        if not f: continue
        _, body = front_matter(f.read_text(encoding="utf-8"))
        text = "\n".join(l.strip() for l in body.split("\n"))
        heads = list(re.finditer(r"^#{1,6}[ \t]+(.+)$", text, re.M))
        for i, h in enumerate(heads):
            if not PAPER_HEAD.search(h[1]): continue
            part = text[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(text)]
            part = re.sub(r"</?(Prose|Block|Figure|Caption)[^>]*>", "\n", part)
            for item in re.split(r"\n\s*\n|\n(?=\s*(?:\d+\.|[-*])\s)", part):
                item = re.sub(r"^\s*(?:\d+\.|[-*])\s+", "", item.strip())
                if not re.search(r"\b(19|20)\d\d\b", item) or len(item.split()) < 6: continue
                m = DOI.search(item)
                out.append({"text": re.sub(r"\s+", " ", item), "doi": m[0] if m else "", "dataset": d,
                            "where": f"{f.parent.name}/{f.name}, under “{tidy(h[1])}”"})
    return out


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
    if re.match(r"authors?\s*:", sub, re.I): sub = ""   # an author line, not a subtitle
    su, si = pair_cols(p for n in names for p in stac_pairs(n, cat))
    refs = references(sid, body)
    row = {"source": "eodashboard.org", "story_id": sid, "title": title, "subtitle": sub,
        "theme": fm.get("theme", ""),
        "story_url": STORY_URL.format(sid),
        "papers_in_story": lines(u for u in urls if host_is(u, PAPER_HOSTS)),
        "reference_count": str(len(refs)),
        "collection_ids": si, "stac_url": su,
        "raster_url": lines([VEDA_RASTER] if VEDA_STAC in su.split("\n") or any(v.get("raster_url") for v in views) else []),
        "images": lines(i["image_url"] for i in imgs if i["role"] == "In story"),
        "videos": lines(u for u in urls if re.search(r"youtube|youtu\.be|vimeo|\.mp4|\.webm", u)),
        "notebooks": lines(u for u in urls if re.search(r"/notebooks?/|\.ipynb|colab", u)),
        "explore_links": lines(u for u in urls if "eodashboard.org/explore" in u),
        "story_outline": lines(h for _, n, h in heads[ti + 1:] if h and h != sub),   # the section headings, in order
        "map_views": str(len({v["step"] for v in views})),
        "word_count": str(len(clean(prose).split())),
        "dataset_papers": catalog_papers(dict.fromkeys(n for n in names if n), cat)}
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
            out[str(fm["id"])] = {"name": str(fm.get("name", "")), "file": f, "layers": {str(l.get("id")): l for l in fm.get("layers") or [] if isinstance(l, dict) and l.get("id")}}
    return out


def veda_layer(ds, dataset_id, layer_id):
    """The settings of the layer a Map or Chapter names. VEDA's site finds a story map's layer by its layer ID alone
    (useMapLayers in veda-ui looks the ID up among the layers of all datasets), so a map whose datasetId names another
    dataset, or has a stray space, still shows. Done the same way here, but only when exactly one dataset has that layer."""
    layer = ds.get(dataset_id, {}).get("layers", {}).get(layer_id)
    if layer: return layer
    found = [d["layers"][layer_id] for d in ds.values() if layer_id in d["layers"]]
    return found[0] if len(found) == 1 else {}


def veda_layer_data(ds, dataset_id, layer_id):
    """(VEDA collection, STAC address of it, tile server, layer type, settings sent to the tile server) for a Map or Chapter."""
    layer = veda_layer(ds, dataset_id, layer_id)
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
                    "layer_title": str(veda_layer(ds, p.get("datasetId", ""), p.get("layerId", "")).get("name", "")),
                    "date": p.get("dateTime", "") or p.get("datetime", ""), "compare_date": p.get("compareDateTime", ""),
                    "stac_item_id": "", "service_type": kind, "tile_url": "", "raster_url": tiles, "wms_layer": "", "source_file": "",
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
    used = list(dict.fromkeys(v["dataset_in_map"] for v in views if v["dataset_in_map"]))
    refs = references(sid, md)
    row = {"source": "VEDA Dashboard", "story_id": sid, "title": str(fm.get("name", "")), "subtitle": str(fm.get("description", "")),
           "theme": lines(topics),
           "story_url": f"{VEDA_SITE}/stories/{sid}", "papers_in_story": lines(u for u in urls if host_is(u, PAPER_HOSTS)),
           "reference_count": str(len(refs)),
           **dict(zip(("stac_url", "collection_ids"), pair_cols(pairs_of(views)))), "raster_url": lines(v["raster_url"] for v in views),
           "images": lines(i["image_url"] for i in imgs if i["role"] == "In story"),
           "videos": lines(u.replace("&amp;", "&") for u in urls if re.search(r"youtube|youtu\.be|vimeo|\.mp4|\.webm", u)),
           "notebooks": lines(u for u in urls if re.search(r"/notebooks?/|\.ipynb|colab", u)),
           "story_outline": lines(h for _, _, h in heads if h), "map_views": str(len(views)),
           "word_count": str(len(clean(re.sub(r"<[^>]+>", " ", re.sub(r"\{[^{}]*\}", " ", md))).split())),
           "dataset_papers": veda_papers(dict.fromkeys(used + [a["dataset_id"] for a in access if a.get("dataset_id")]), ds)}
    return row, views, imgs, refs, out, access


# ---------------------------------------------------------------------------------------------------------------
# Stories from other websites, listed in web_stories.json (one reader per website)
# ---------------------------------------------------------------------------------------------------------------
WEB = {"cache": HERE / ".cache", "refresh": False, "got": {}}


def web_get(url, accept=None):
    """A page or file from the web. Each is saved under .cache/web the first time, and later runs read the saved
    copy, so a run gives the same tables until --refresh-web downloads the pages again. A page that is not there
    (404) gives None. accept asks for one format (an Accept header); that copy is saved apart."""
    key = url if not accept else f"{url} {accept}"
    if key in WEB["got"]: return WEB["got"][key]
    path = WEB["cache"] / "web" / (hashlib.sha1(key.encode("utf-8")).hexdigest()[:20] + ".bin")
    if path.exists() and not WEB["refresh"]:
        data = path.read_bytes()
    else:
        try:
            data = fetch(url, timeout=180, accept=accept)
        except urllib.error.HTTPError as e:
            if e.code != 404: raise
            data = None
        if data is not None:
            path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)
    WEB["got"][key] = data
    return data


VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
BLOCK = {"address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt", "figcaption", "figure", "footer", "h1", "h2",
         "h3", "h4", "h5", "h6", "header", "li", "main", "nav", "ol", "p", "section", "table", "td", "th", "tr", "ul"}
HIDDEN = {"script", "style", "noscript", "svg", "template", "button", "form", "select"}


class Node:
    """One element of a web page: its tag, attributes, and what it holds (elements and text), in order."""
    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.kids, self.parent = tag, {k: v or "" for k, v in attrs}, [], parent

    def get(self, key):
        return self.attrs.get(key, "")

    def walk(self):
        yield self
        for k in self.kids:
            if isinstance(k, Node): yield from k.walk()

    def find(self, test):
        return next((n for n in self.walk() if test(n)), None)

    def up(self, tag):
        n = self.parent
        while n is not None and n.tag != tag: n = n.parent
        return n

    def text(self):
        out = []
        def go(n):
            if isinstance(n, str): out.append(n); return
            if n.tag in HIDDEN: return
            gap = " " if n.tag in BLOCK else ""
            out.append(gap)
            for k in n.kids: go(k)
            out.append(gap)
        go(self)
        return re.sub(r"\s+", " ", "".join(out)).strip()


class Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = self.cur = Node("#root", [], None)

    def handle_starttag(self, tag, attrs):
        n = Node(tag, attrs, self.cur); self.cur.kids.append(n)
        if tag not in VOID: self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.cur.kids.append(Node(tag, attrs, self.cur))

    def handle_endtag(self, tag):
        n = self.cur
        while n.parent is not None and n.tag != tag: n = n.parent
        if n.parent is not None: self.cur = n.parent      # a closing tag with no opening one is passed over

    def handle_data(self, d):
        self.cur.kids.append(d)


def dom(text):
    t = Tree(); t.feed(text); t.close()
    return t.root


def has_class(n, *names):
    c = n.get("class").split()
    return any(x in c for x in names)


def heading_level(n):
    return int(n.tag[1]) if re.fullmatch(r"h[1-6]", n.tag) else 0


def read_part(root, base, skip=lambda n: False, level=heading_level, block=lambda n: ""):
    """The parts of the story on a page, in reading order: headings, images (with the caption of their figure),
    videos, links, interactive blocks, and the words of its text."""
    P = {"heads": [], "imgs": [], "videos": [], "links": [], "blocks": [], "words": []}
    sec = [""]
    def go(n):
        if isinstance(n, str): P["words"].append(n); return
        if n.tag in HIDDEN or skip(n): return
        lvl = level(n)
        if lvl:
            t = n.text()
            if t: P["heads"].append((lvl, t)); sec[0] = t
        role = block(n)
        if role: P["blocks"].append({"role": role, "node": n, "section": sec[0]})
        if n.tag == "img":
            src = n.get("src") or n.get("data-src")
            if src and not src.startswith("data:"):
                fig = n.up("figure")
                cap = fig.find(lambda x: x.tag == "figcaption") if fig else None
                if fig is not None and cap is None and fig.parent is not None:   # a caption placed just after its </figure>
                    after = fig.parent.kids[fig.parent.kids.index(fig) + 1:]
                    cap = next((k for k in after if isinstance(k, Node) and k.tag in ("figcaption", "figure", "img")), None)
                    cap = cap if cap is not None and cap.tag == "figcaption" else None
                P["imgs"].append({"url": urljoin(base, src.strip()), "alt": n.get("alt"), "caption": cap.text() if cap else "", "section": sec[0]})
        if n.tag == "source" and n.parent is not None and n.parent.tag == "video" and n.get("src"):
            P["videos"].append(urljoin(base, n.get("src").strip()))
        if n.tag == "video" and n.get("src"):
            P["videos"].append(urljoin(base, n.get("src").strip()))
        if n.tag == "iframe" and VIDEO.search(n.get("src")):
            P["videos"].append(urljoin(base, n.get("src").strip()))
        if n.tag == "a" and n.get("href").strip() and not n.get("href").strip().startswith(("#", "mailto:", "javascript:")):
            P["links"].append({"url": urljoin(base, n.get("href").strip()), "text": n.text(), "section": sec[0], "node": n})
        gap = " " if n.tag in BLOCK else ""
        P["words"].append(gap)
        for k in n.kids: go(k)
        P["words"].append(gap)
    go(root)
    P["text"] = re.sub(r"\s+", " ", "".join(P.pop("words"))).strip()
    return P


def items_after(root, pattern, stop_level=6):
    """The list items (or paragraphs) under the heading whose text matches pattern, up to the next heading."""
    out, on, taken = [], False, set()
    for n in root.walk():
        lvl = heading_level(n)
        if lvl and on and lvl <= stop_level: break
        if lvl and re.search(pattern, n.text(), re.I): on = True; continue
        if on and n.tag in ("li", "p") and not any(id(a) in taken for a in ancestors(n)) and n.text():
            out.append(n); taken.add(id(n))
    return out


def ancestors(n):
    n = n.parent
    while n is not None:
        yield n; n = n.parent


REF_WORDS = r"^(References?|Bibliography|Literature cited|Further reading)\b"
DATA_LINK = re.compile(r"^ftp://|^https?://(?:www\.)?(?:catalogue\.ceda\.ac\.uk|data\.ceda\.ac\.uk|cds\.climate\.copernicus\.eu|"
    r"link\.dataspace\.copernicus\.eu|browser\.dataspace\.copernicus\.eu|search\.earthdata\.nasa\.gov|cmr\.earthdata\.nasa\.gov|"
    r"worldview\.earthdata\.nasa\.gov|firms\.modaps\.eosdis\.nasa\.gov|earthexplorer\.usgs\.gov|gportal\.jaxa\.jp|data\.earth\.jaxa\.jp|"
    r"climate\.esa\.int/en/(?:catalogue|projects|Cross_ECV_Projects|data)/)|doi\.org/10\.5285/", re.I)   # data portals; 10.5285 is CEDA's DOI prefix


def ref_item(el):
    """A reference written as a list item or paragraph: its number (*1., [1], 1.), text and links."""
    t = el.text()
    m = re.match(r"^\*?\s*(?:\[(\d+)\]|(\d+)[.)])\s*", t)
    links = [urljoin("", a.get("href").strip()) for a in el.walk() if a.tag == "a" and a.get("href").startswith(("http", "ftp"))]
    return {"number": (m[1] or m[2]) if m else "", "text": t, "links": links}


def web_story(source, sid, url, d):
    """The rows of one story from another website. d holds what its reader found: title, subtitle, theme, outline,
    parts (P), references, and optional cover, map views, components and data access."""
    P = d["P"]
    imgs, seen = [], set()
    def add(u, alt, cap, sec, role):
        key = (role == "Cover", u.split("?")[0])      # a cover also shown in the story keeps its In story row
        if not u.startswith("http"): return
        if key in seen:                                # the same image again (often in another size): keep its caption if
            first = next(i for i in imgs if (i["role"] == "Cover", i["image_url"].split("?")[0]) == key)   # the first copy had none
            if role != "Cover" and first["role"] != "Cover" and not first["caption"] and cap:
                first["caption"], first["alt_text"] = tidy(cap)[:300], first["alt_text"] or tidy(alt)
            return
        seen.add(key)
        imgs.append({"story_id": sid, "role": "Logo" if role != "Cover" and re.search(r"logo", u, re.I) else role, "image_url": u,
                     "alt_text": tidy(alt), "caption": tidy(cap)[:300] if role != "Cover" else "", "section": sec if role != "Cover" else ""})
    if d.get("cover"): add(d["cover"], d.get("cover_alt", ""), "", "", "Cover")
    for i in P["imgs"]: add(i["url"], i["alt"], i["caption"], i["section"], "In story")
    for n, i in enumerate(imgs, 1): i["image_id"] = f"{sid}-img-{n}"
    links = [l["url"] for l in P["links"]]
    refs, listed = [], set()
    for it in d.get("refs", []):
        listed.update(it["links"])
        refs.append({"story_id": sid, "kind": "Reference list", "number_in_story": it["number"], "as_written": tidy(it["text"]),
                     "links_in_story": lines(it["links"]), "doi_in_story": lines(DOI.findall(" ".join([it["text"]] + it["links"])))})
    cited = set()
    for l in P["links"]:
        if host_is(l["url"], PAPER_HOSTS) and l["url"] not in listed and l["url"] not in cited:
            cited.add(l["url"])
            refs.append({"story_id": sid, "kind": "Citation in text", "number_in_story": "", "as_written": tidy(l["text"]),
                         "links_in_story": l["url"], "doi_in_story": lines(DOI.findall(l["url"]))})
    n = {"Reference list": 0, "Citation in text": 0}
    for r in refs:
        n[r["kind"]] += 1
        r["reference_id"] = f"{sid}-{'ref' if r['kind'] == 'Reference list' else 'cite'}-{n[r['kind']]}"
    comps = d.get("comps", [])
    for k, c in enumerate(comps, 1): c["component_id"] = f"{sid}-comp-{k}"
    out = [{"component_id": c["component_id"], "story_id": sid, "section": c.get("section", ""), "role": c["role"], "component": c["component"],
            "parent_id": comps[c["parent"]]["component_id"] if c.get("parent") is not None else "", "view_id": lines(c.get("view_ids", [])),
            "data_url": c.get("data_url", ""), "layer_settings": c.get("layer_settings", ""),
            "settings": json.dumps(c.get("settings", {}), ensure_ascii=False)} for c in comps]
    access = []
    for a in d.get("access", []):
        access.append({"story_id": sid, "source": source, **a, "used_by": lines(out[i]["component_id"] for i in a.get("used_by", []))})
    got = {a.get("url") for a in access}
    for l in P["links"]:
        if DATA_LINK.search(l["url"]) and l["url"] not in got:
            got.add(l["url"])
            access.append({"story_id": sid, "source": source, "kind": "Data link", "as_written": tidy(l["text"]), "url": l["url"], "used_by": ""})
    views = d.get("views", [])
    row = {"source": source, "story_id": sid, "title": d["title"], "subtitle": d.get("subtitle", ""), "theme": lines(d.get("theme", [])),
           "story_url": url, "papers_in_story": lines(u for u in links + [x for it in d.get("refs", []) for x in it["links"]] if host_is(u, PAPER_HOSTS)),
           "reference_count": str(len(refs)), **dict(zip(("stac_url", "collection_ids"), pair_cols(pairs_of(views)))), "raster_url": "",
           "images": lines(i["image_url"] for i in imgs if i["role"] == "In story"),
           "videos": lines(P["videos"] + [u for u in links if re.search(r"youtube|youtu\.be|vimeo|\.mp4|\.webm", u)]),
           "notebooks": lines(u for u in links if re.search(r"/notebooks?/|\.ipynb|colab", u)), "explore_links": "",
           "story_outline": lines(d.get("outline", [])), "map_views": str(len({v["step"] for v in views})),
           "word_count": str(d.get("words", len(P["text"].split())))}
    return row, views, imgs, refs, out, access


# NASA Worldview tours: the tour files in Worldview's code (GitHub), map layers looked up in GIBS's own layer lists
WV_SITE = "https://worldview.earthdata.nasa.gov"
WV_RAW = "https://raw.githubusercontent.com/nasa-gibs/worldview/main/"
WV_TREE = "https://api.github.com/repos/nasa-gibs/worldview/git/trees/main?recursive=1"
GIBS_CAPS = "https://gibs.earthdata.nasa.gov/wmts/{}/best/wmts.cgi?SERVICE=WMTS&REQUEST=GetCapabilities"
WV_EPSG = {"geographic": "epsg4326", "arctic": "epsg3413", "antarctic": "epsg3031"}
GIBS = {}


def gibs_layers(proj):
    """GIBS's list of layers for one map projection (its WMTS GetCapabilities): layer ID -> (title, tile address)."""
    if proj not in GIBS:
        w, o = "{http://www.opengis.net/wmts/1.0}", "{http://www.opengis.net/ows/1.1}"
        found = {}
        if proj in WV_EPSG:
            for l in ET.fromstring(web_get(GIBS_CAPS.format(WV_EPSG[proj]))).iter(w + "Layer"):
                tile = next((r.get("template") for r in l.findall(w + "ResourceURL") if r.get("resourceType") == "tile"), "")
                found[l.findtext(o + "Identifier", "")] = (l.findtext(o + "Title", "").strip(), tile)
        GIBS[proj] = found
    return GIBS[proj]


GIBS_META = "https://gibs.earthdata.nasa.gov/layer-metadata/v1.0/{}.json"
CMR_STAC = "https://cmr.earthdata.nasa.gov/stac/{}"


def gibs_meta(lid):
    """GIBS's description of one layer, the one Worldview shows: title, subtitle, and the NASA CMR collections it is
    made from (conceptIds). Each collection is given on CMR STAC ({provider}/collections/{short name}_{version}) only
    when that address opens and holds that ID."""
    raw = web_get(GIBS_META.format(urllib.parse.quote(lid))) if lid else None
    m = json.loads(raw) if raw else {}
    pairs = []
    for c in m.get("conceptIds") or []:
        prov, cid = str(c.get("value", "")).rsplit("-", 1)[-1], f"{c.get('shortName', '')}_{c.get('version', '')}"
        if not prov or not c.get("shortName"): continue
        try:
            got = web_get(CMR_STAC.format(prov) + "/collections/" + urllib.parse.quote(cid))
        except urllib.error.HTTPError:
            got = None
        if got and json.loads(got).get("id") == cid: pairs.append((CMR_STAC.format(prov), cid))
    title = " — ".join(x for x in (str(m.get("title", "")).strip(), str(m.get("subtitle", "")).strip()) if x)
    return title, pairs


CMR_SEARCH = "https://cmr.earthdata.nasa.gov/search/collections.json?concept_id={}"
WV_SOURCES = "config/default/release/config/wv.json/sources.json"


def wv_layer_file(paths, lid):
    """Worldview's own file for a layer GIBS does not describe (such as one drawn by a titiler server): its title
    and subtitle, its layer type and server address as Worldview writes them, and its NASA CMR collection, given on
    CMR STAC only when that address opens and holds that ID."""
    f = next((p for p in paths if re.fullmatch(r"config/default/common/config/wv\.json/layers/.+/" + re.escape(lid) + r"\.json", p)), None)
    L = json.loads(web_get(WV_RAW + f)).get("layers", {}).get(lid, {}) if f else {}
    title = " — ".join(x for x in (str(L.get("title", "")).strip(), str(L.get("subtitle", "")).strip()) if x)
    src = {(o or {}).get("source") for o in (L.get("projections") or {}).values()} - {None}
    url = json.loads(web_get(WV_RAW + WV_SOURCES))["sources"].get(src.pop(), {}).get("url", "") if len(src) == 1 else ""
    pairs = []
    if L.get("collectionConceptID"):
        cid = L["collectionConceptID"]
        e = (json.loads(web_get(CMR_SEARCH.format(urllib.parse.quote(cid)))).get("feed", {}).get("entry") or [{}])[0]
        prov, name = cid.rsplit("-", 1)[-1], f"{e.get('short_name', '')}_{e.get('version_id', '')}"
        if e.get("id") == cid and e.get("short_name"):
            try:
                got = web_get(CMR_STAC.format(prov) + "/collections/" + urllib.parse.quote(name))
            except urllib.error.HTTPError:
                got = None
            if got and json.loads(got).get("id") == name: pairs.append((CMR_STAC.format(prov), name))
    return title, str(L.get("type", "")) if url else "", url, pairs


def wv_layers(s):
    """A Worldview layer list, l=A,B(hidden),C(opacity=0.5,palette=x): [(layer ID, {option: value})]."""
    out = []
    for m in re.finditer(r"([^,()]+)(?:\(([^)]*)\))?", s):
        opts = {}
        for o in (m[2] or "").split(","):
            if o:
                k, eq, v = o.partition("=")
                opts[k] = v if eq else True
        out.append((m[1].strip(), opts))
    return out


def md_part(texts):
    """The parts of Worldview step texts, which mix Markdown and HTML."""
    P = {"heads": [], "imgs": [], "videos": [], "links": [], "blocks": [], "text": " ".join(clean(t) for t in texts).strip()}
    for t in texts:
        for m in re.finditer(r"(!?)\[([^\]]*)\]\(\s*(\S+?)\s*\)", t):
            if m[1]: P["imgs"].append({"url": urljoin(WV_SITE + "/", m[3]), "alt": m[2], "caption": "", "section": ""})
            else: P["links"].append({"url": m[3], "text": clean(m[2]), "section": ""})
        h = read_part(dom(t), WV_SITE + "/")
        P["imgs"] += h["imgs"]; P["videos"] += h["videos"]; P["links"] += h["links"]
    return P


def wv_story(url):
    tid = parse_qs(urlparse(url).query)["tr"][0]
    tree = json.loads(web_get(WV_TREE))
    if tree.get("truncated"): raise SystemExit("GitHub sent only part of Worldview's file list")
    paths = [t["path"] for t in tree["tree"]]
    f = next(p for p in paths if re.fullmatch(r"config/default/common/config/wv\.json/stories/[^/]+/" + re.escape(tid) + r"\.json", p))
    s = json.loads(web_get(WV_RAW + f))["stories"][tid]
    reference = {p.rsplit("/", 1)[-1].rsplit(".", 1)[0] for p in paths if "/layers/reference/" in p}   # coastlines, place labels
    sid = "wv-" + tid
    texts = []
    for st in s["steps"]:
        md = web_get(WV_RAW + f"config/default/common/config/metadata/stories/{tid}/" + re.sub(r"\.html$", ".md", st["description"]))
        texts.append(md.decode("utf-8") if md else "")
    comps = [{"role": "Map tour", "component": "Worldview tour", "settings": {"tr": tid}}]
    views, svc = [], {}
    for n, st in enumerate(s["steps"], 1):
        q = dict(parse_qsl(st["stepLink"]))
        proj = q.get("p", "")
        gibs = gibs_layers(proj or "geographic")           # Worldview's map projection when the link names none
        both = wv_layers(q.get("l", "")) + wv_layers(q.get("l1", ""))
        shown = list(dict.fromkeys(i for i, o in both if "hidden" not in o and i not in reference))
        v = q.get("v", "").split(",")
        lon = lat = ""
        if len(v) == 4 and (proj or "geographic") == "geographic":   # the middle of the map area; elsewhere v is in metres
            lon, lat = (f"{(float(v[0]) + float(v[2])) / 2:.4f}", f"{(float(v[1]) + float(v[3])) / 2:.4f}")
        ids = []
        for k, lid in enumerate(shown or [""], 1):
            title, tile = gibs.get(lid, ("", "")) if lid else ("Background map only", "")
            shown_title, pairs = gibs_meta(lid) if lid else ("", [])
            title = shown_title or title                    # as Worldview shows it; else GIBS's WMTS title
            kind = "WMTS" if tile else ""
            if lid and not title:                           # not a GIBS layer: Worldview's own layer file
                title, kind, tile, pairs = wv_layer_file(paths, lid)
            su, si = pair_cols(pairs)
            views.append({"view_id": f"{sid}-{n}" + (f"-{k}" if len(shown) > 1 else ""), "story_id": sid, "step": n, "section": "", "caption": "",
                          "lon": lon, "lat": lat, "zoom": "", "projection": proj, "dataset_in_map": "", "layer_id": lid, "layer_title": title,
                          "date": q.get("t", ""), "stac_item_id": "", "service_type": kind, "tile_url": tile, "raster_url": "",
                          "wms_layer": "", "source_file": "", "collection_id": si, "stac_url": su, "compare_date": q.get("t1", "") if "l1" in q else ""})
            ids.append(views[-1]["view_id"])
            if tile: svc.setdefault(lid, {"kind": "Map service", "as_written": title or lid, "url": tile, "dataset_id": lid, "stac_url": su,
                                          "collection_id": si, "used_by": []})["used_by"].append(len(comps))
        opts = {i: o for i, o in both if o and i in shown}
        settings = {"stepLink": st["stepLink"]}
        if any((st.get("transition") or {}).values()): settings["transition"] = st["transition"]
        comps.append({"role": "Tour step", "component": "Worldview step", "parent": 0, "view_ids": ids,
                      "layer_settings": json.dumps(opts, ensure_ascii=False) if opts else "", "settings": settings})
    for a in svc.values(): a["used_by"] = list(dict.fromkeys(a["used_by"]))
    refs = [{"number": "", "text": r.get("title", ""), "links": [r["link"]] if r.get("link") else []} for r in s.get("readMoreLinks") or []]
    cover = f"{WV_SITE}/config/metadata/stories/{tid}/{s['backgroundImage']}" if s.get("backgroundImage") else ""
    return sid, {"title": s.get("title", ""), "subtitle": s.get("description", ""), "theme": [s["type"]] if s.get("type") not in (None, "", "default") else [],
                 "outline": [], "P": md_part(texts), "refs": refs, "cover": cover, "views": views, "comps": comps, "access": list(svc.values())}


# NASA SVS and NASA Earth Observatory: both are pages of science.nasa.gov, read through its WordPress data feed
WP_API = "https://science.nasa.gov/wp-json/wp/v2/"
NASA_SKIP = ("usa-breadcrumb", "usa-nav", "hds-secondary-navigation", "smd-downloads-modal", "vjs-no-js", "hds-featured-file-list", "label")


def wp_post(url):
    """The page's WordPress record, and its topics: categories that are topics on science.nasa.gov (their address is under
    /category/), not site sections, centres or missions."""
    slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    found = [p for p in json.loads(web_get(WP_API + "posts?slug=" + slug)) if p.get("link") == url]
    if len(found) != 1: raise SystemExit(f"science.nasa.gov has no single page at {url}")
    p = found[0]
    cats = json.loads(web_get(WP_API + "categories?per_page=100&include=" + ",".join(map(str, sorted(p["categories"]))))) if p["categories"] else []
    return p, sorted(html.unescape(c["name"]) for c in cats if "/category/" in c.get("link", ""))


def nasa_skip(n):
    return has_class(n, *NASA_SKIP) or (n.tag == "a" and n.get("href").startswith("#"))


def svs_story(url):
    p, topics = wp_post(url)
    c = p["content"]["rendered"]
    end = re.search(r'<h2[^>]*class="[^"]*section-heading-sm', c)            # "You may also like…"
    c = c[:end.start()] if end else c
    cut = re.search(r"<h2[^>]*>\s*Credits\s*</h2>", c)                        # the visualization, then Credits, Missions, Datasets
    story, meta = (c[:cut.start()], c[cut.start():]) if cut else (c, "")
    P = read_part(dom(story), url, nasa_skip)
    M = dom(meta)
    access = [{"kind": "Data source", "as_written": li.text(), "url": next((a.get("href") for a in li.walk() if a.tag == "a" and a.get("href").startswith("http")), "")}
              for li in items_after(M, r"^Datasets$", 2) if li.tag == "li"]
    refs = [ref_item(x) for x in items_after(M, r"^Papers$", 2) if x.tag == "li"]
    return "svs-" + p["slug"], {"title": html.unescape(p["title"]["rendered"]), "theme": topics, "P": P, "refs": refs,
                                "outline": [t for l, t in P["heads"] if l > 1], "access": access}


def eo_story(url):
    p, topics = wp_post(url)
    c = p["content"]["rendered"]
    end = re.search(r'<h2 class="heading-14"|<div[^>]*class="[^"]*hds-content-lists', c)   # Share, Details, related stories
    root = dom(c[:end.start()] if end else c)
    P = read_part(root, url, nasa_skip, block=lambda n: "Image compare" if has_class(n, "wp-block-nasa-blocks-image-before-after") else "")
    comps = []
    for b in P["blocks"]:
        srcs, got = [], set()
        for i in b["node"].walk():                     # each image once (the page also gives it in other sizes, ?w=...)
            u = urljoin(url, i.get("src")) if i.tag == "img" and i.get("src") else ""
            if u and u.split("?")[0] not in got: got.add(u.split("?")[0]); srcs.append(u)
        srcs = lines(srcs)
        comps.append({"role": b["role"], "component": "image-before-after", "section": b["section"], "data_url": srcs, "settings": {}})
    refs = [ref_item(x) for x in items_after(root, REF_WORDS, 2) if x.tag == "li"]
    credit = [x for x in root.walk() if x.tag == "p" and re.match(r"NASA Earth Observatory (?:image|images|map|maps|animation|video)s? by", x.text())]
    access = [{"kind": "Data source", "as_written": x.text(), "url": lines(a.get("href") for a in x.walk() if a.tag == "a" and a.get("href").startswith("http"))} for x in credit]
    return "eo-" + p["slug"], {"title": html.unescape(p["title"]["rendered"]), "theme": topics, "P": P, "refs": refs, "comps": comps,
                               "outline": [t for l, t in P["heads"] if l > 1], "access": access}


def page_slice(url, start, end):
    t = web_get(url).decode("utf-8", errors="replace")
    i = t.find(start)
    j = t.find(end, i + 1) if i >= 0 else -1
    if i < 0 or j < 0: raise SystemExit(f"the page layout of {url} has changed: {start!r} or {end!r} not found")
    return t, t[i:j]


def cci_story(url):
    """ESA Climate Change Initiative news: section headings are written as paragraphs that are bold throughout
    (a bold paragraph that ends like a sentence, with . : or ;, is text, not a heading)."""
    _, part = page_slice(url, "<h1", "</main>")
    root = dom(part)
    def bold(n):
        if heading_level(n): return heading_level(n)
        if n.tag != "p": return 0
        b = [k for k in n.kids if isinstance(k, Node) and k.tag in ("b", "strong")]
        rest = "".join(k for k in n.kids if isinstance(k, str)).strip()
        return 2 if len(b) == 1 and not rest and len(n.kids) == 1 and b[0].text() and not b[0].text().endswith((".", ":", ";")) else 0   # a bold sentence is not a heading
    P = read_part(root, url, level=bold)
    lead = root.find(lambda n: n.tag == "p" and has_class(n, "lead"))
    slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    return "cci-" + slug, {"title": root.find(lambda n: n.tag == "h1").text(), "subtitle": lead.text() if lead else "", "P": P,
                           "outline": [t for l, t in P["heads"] if l > 1]}


def cdse_story(url):
    """Copernicus Data Space Ecosystem gallery: details (sensing date, country, category, sensor), the image by date,
    and the story text."""
    _, part = page_slice(url, "<h1", "Share this image")
    root = dom(part)
    props = {}
    for li in root.walk():
        lab = next((k for k in li.kids if isinstance(k, Node) and has_class(k, "node-header__property-label")), None) if li.tag == "li" else None
        val = next((k for k in li.kids if isinstance(k, Node) and has_class(k, "node-header__property-value")), None) if lab else None
        if lab and val: props[lab.text()] = val.text()
    skip = lambda n: has_class(n, "gallery-items__wrapper", "node-header__property", "media-download")   # image picker, details, download box
    P = read_part(root, url, skip)
    full = [a for a in root.walk() if a.tag == "a" and has_class(a, "gallery-items__media")]   # the image at each date, full size
    P["imgs"] = [{"url": urljoin(url, a.get("href")), "alt": (a.find(lambda x: x.tag == "img") or Node("img", [], None)).get("alt"),
                  "caption": "", "section": ""} for a in full] + P["imgs"]
    P["links"] += [{"url": a.get("href"), "text": a.text(), "section": ""} for a in root.walk()
                   if a.tag == "a" and a.up("div") is not None and has_class(a.up("div"), "form-actions")]
    slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    return "cdse-" + slug, {"title": root.find(lambda n: n.tag == "h1").text(), "theme": [props["Category"]] if props.get("Category") else [],
                            "P": P, "outline": [t for l, t in P["heads"] if l > 1]}


def sos_description(root, url):
    """The Description part of a Science On a Sphere page: its own headings (such as Notable Features), and the
    data sources it lists after a "Sources:" line, each with the link the page gives it."""
    heads, src, on, listed = [], [], False, False
    for n in root.walk():
        lvl = heading_level(n)
        if lvl:
            if on and lvl <= 2: break
            if on: heads.append(n.text())
            on, listed = on or (lvl == 2 and n.text() == "Description"), False
        elif on and n.tag == "p" and n.text():
            listed = bool(re.fullmatch(r"(data )?sources?\s*:?", n.text(), re.I))
        elif on and listed and n.tag == "li":
            a = n.find(lambda x: x.tag == "a")
            src.append({"kind": "Data source", "as_written": n.text(), "url": urljoin(url, a.get("href")) if a is not None else ""})
    return heads, src


def sos_story(url):
    """NOAA Science On a Sphere catalog: the dataset's details, description, files and data sources. Its main
    headings (Details, Description, Contacts) are the same on every page, so the outline has only the
    Description's own headings."""
    _, part = page_slice(url, "<h1", 'id="related-datasets"')
    root = dom(part)
    det = {}
    for dt in root.walk():
        if dt.tag == "dt":
            vals, n = [], dt.parent.kids.index(dt) + 1
            for k in dt.parent.kids[n:]:
                if isinstance(k, Node) and k.tag == "dt": break
                if isinstance(k, Node) and k.tag == "dd": vals.append(k)
            det[dt.text()] = vals
    P = read_part(root, url)
    desc = items_after(root, r"^Description$", 2)
    src = items_after(root, r"^Data Source$", 3)
    access = [{"kind": "Data source", "as_written": x.text(), "url": ""} for x in src if x.tag == "p"]
    heads, listed = sos_description(root, url)
    for dd in det.get("Download", []):
        a = dd.find(lambda x: x.tag == "a")
        if a is not None and re.search(r"dataset files", dd.text(), re.I):
            access.append({"kind": "Data link", "as_written": dd.text(), "url": urljoin(url, a.get("href"))})
    for dd in det.get("Download", []):
        a = dd.find(lambda x: x.tag == "a")
        if a is not None and re.search(r"^video", dd.text(), re.I): P["videos"].append(urljoin(url, a.get("href")))
    access += listed
    slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    return "sos-" + slug, {"title": root.find(lambda n: n.tag == "h1").text(), "theme": [x.text() for x in det.get("Categories", [])],
                           "P": P, "access": access, "outline": heads, "words": sum(len(x.text().split()) for x in desc if x.tag == "p")}


def jaxa_story(url):
    """JAXA Earth-graphy: the article, its category, and its references: the Reference list, and numbered notes
    (*1. …) wherever the article puts them."""
    t, part = page_slice(url, "<h1", "postarea__mainContent--share")
    root = dom(part)
    cat = re.search(r'class="postTtl__cat[^"]*"[^>]*>(.*?)</', t, re.S)
    mv = re.search(r'<img[^>]*class="[^"]*wp-post-image[^"]*"[^>]*>', t[t.find("postMV"):]) if "postMV" in t else None
    P = read_part(root, url)
    listed = [x for x in items_after(root, r"^References?\b", 2) if x.tag == "p"]
    notes = [n for n in root.walk() if n.tag == "p" and re.match(r"\*\d+\.\s", n.text()) and all(n is not x for x in listed)]
    refs = [ref_item(x) for x in listed + notes]        # also numbered notes (*1. …) under another heading
    m = re.search(r"/(\d+)/index\.html$", url)
    return "jaxa-" + m[1], {"title": root.find(lambda n: n.tag == "h1").text(), "theme": [tidy(html.unescape(cat[1]))] if cat else [],
                            "P": P, "refs": refs, "cover": urljoin(url, attr(mv[0], "src")) if mv else "",
                            "outline": [t for l, t in P["heads"] if l > 1]}


WEB_READERS = {"NASA Worldview": wv_story, "NASA SVS": svs_story, "NASA Earth Observatory": eo_story, "ESA CCI": cci_story,
               "Copernicus Data Space": cdse_story, "NOAA Science On a Sphere": sos_story, "JAXA Earth-graphy": jaxa_story}


def web_stories():
    """Every story listed in web_stories.json, read by the reader for its website."""
    listed = HERE / "web_stories.json"
    out = []
    for w in (json.loads(listed.read_text(encoding="utf-8")) if listed.exists() else []):
        sid, d = WEB_READERS[w["source"]](w["url"])
        out.append(web_story(w["source"], sid, w["url"], d))
    return out


LEVELS = {1: "Simple", 2: "Interactive maps", 3: "Maps + other tools"}   # defined in the docstring above
VIDEO = re.compile(r"youtube\.com|youtu\.be|vimeo\.com", re.I)


def complexity(comps):
    """The level of one story, from its rows in the components table."""
    def tool(c):
        return c["role"] in ("Chart", "Image compare", "Data panel") or (c["role"] == "Embed" and not VIDEO.search(c.get("data_url", "")))
    if any(tool(c) for c in comps): return LEVELS[3]
    if any(c["role"] in ("Map tour", "Tour step", "Map") for c in comps): return LEVELS[2]
    return LEVELS[1]


DOI_HANDLE = "https://doi.org/api/handles/{}"


def doi_registered(doi):
    """True when doi.org holds this DOI (its handle record says responseCode 1); the answer is saved like a web page."""
    data = web_get(DOI_HANDLE.format(quote(doi, safe="/")))
    return bool(data) and json.loads(data).get("responseCode") == 1


def doi_title(doi):
    """The title the DOI's registry holds for it (doi.org, asked for citation JSON), or "" if it gives none."""
    data = web_get("https://doi.org/" + quote(doi, safe="/"), accept="application/vnd.citationstyles.csl+json")
    title = (json.loads(data).get("title") if data else "") or ""
    return clean(title[0] if isinstance(title, list) and title else str(title))


def title_in(title, text):
    """True when at least two thirds of the words of a title (4 or more letters) are in the citation text
    (spaces and hyphens aside, so "data set" is found in "dataset")."""
    words = set(re.findall(r"[^\W\d_]{4,}", title.lower()))
    have = re.sub(r"[\W_]+", "", text.lower())
    return bool(words) and 3 * sum(w in have for w in words) >= 2 * len(words)


def dataset_papers(stories, refs, listed, matches):
    """For a story with no reference list that gives no paper with a DOI, the papers its data sources list for the datasets it uses
    (eodashboard: ESA's catalog record; VEDA: the dataset's page file), as rows of kind "Dataset paper", after the
    story's own references. The story itself does not cite them; match_note says where each was found. A DOI is
    kept in matched_doi only if doi.org has it registered and its registered title matches the citation, or a
    check by hand in doi_matches.json confirms it (for a registered title in another language)."""
    own = {}
    for r in refs: own.setdefault(r["story_id"], []).append(r)
    out = []
    for s in stories:
        sid, rows = s["story_id"], own.get(s["story_id"], [])
        out += rows
        have = {d.lower() for r in rows for d in (r["doi_in_story"].split("\n") + [r["matched_doi"]]) if d}
        if have or DOI.search(s.get("papers_in_story", "")) or any(r["kind"] == "Reference list" for r in rows) or not listed.get(sid): continue
        seen, n = set(), 0
        for x in listed[sid]:
            m = DOI.search(x["doi"]) or DOI.search(x["text"])
            doi = re.split(r"\)?\[|\]", m[0])[0].rstrip(".,;:)") if m else ""   # a Markdown link ends at ")[" or "]"
            key = doi.lower() or re.sub(r"\W+", " ", x["text"]).lower().strip()
            if not key or key in seen: continue
            seen.add(key)
            ok = bool(doi) and doi_registered(doi)
            title = doi_title(doi) if ok else ""
            fits = ok and title_in(title, x["text"] or title)
            rid = f"{sid}-dataset-{n + 1}"
            hand = matches.get(rid) if ok and not fits else None
            hand = hand if hand and hand.get("as_written") == (x["text"] or doi) and hand.get("doi") == doi else None
            where = (f"ESA eodashboard catalog, collections/{x['dataset']}.json, field {x['where']}" if not x["where"].startswith("datasets/")
                     else f"VEDA dataset file {x['where']}")
            note = (f"Listed for the dataset {x['dataset']} in the {where}. The story itself does not cite it."
                    + (f" The DOI is registered at doi.org, for “{title}”." if fits
                       else f" The DOI is registered at doi.org. {hand['evidence']}" if hand
                       else f" The DOI given with it, {doi}, is registered at doi.org for “{title}”, which does not match this citation, so it is left out." if ok
                       else f" The DOI as written, {doi}, is not registered at doi.org, so it is left out." if doi else ""))
            n += 1
            out.append({"story_id": sid, "kind": "Dataset paper", "number_in_story": "", "as_written": x["text"] or doi,
                        "links_in_story": "", "doi_in_story": "", "reference_id": rid,
                        "matched_doi": doi if fits or hand else "", "match": "Listed for its data", "match_note": note})
        s["reference_count"] = str(len(rows) + n)
    assert sum(r["kind"] != "Dataset paper" for r in out) == len(refs)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, default=HERE / ".cache")
    ap.add_argument("--out", type=Path, default=HERE / "data")
    ap.add_argument("--refresh-web", action="store_true", help="download the pages in web_stories.json again instead of using the saved copies")
    a = ap.parse_args()
    WEB["cache"], WEB["refresh"] = a.cache, a.refresh_web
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
    for r, v, i, f, c, d in web_stories():         # stories from the other websites in web_stories.json
        stories.append({k: r.get(k, "") for k in stories[0]}); views += v; images += i; refs += f; comps += c; access += d
    ids = [s["story_id"] for s in stories]
    clash = sorted({x for x in ids if ids.count(x) > 1})
    if clash: raise SystemExit(f"story IDs used by more than one story: {clash}")   # edits are stored by story ID
    extra = HERE / "extra_stories.json"          # rows added by hand (GHG Center)
    if extra.exists():
        stories = [{k: x.get(k, "") for k in stories[0]} for x in json.loads(extra.read_text(encoding="utf-8"))] + stories
    for n, s in enumerate(stories, 1): s["sn"] = str(n)
    listed = {s["story_id"]: s.pop("dataset_papers", None) or [] for s in stories}
    # eodashboard.org data that NASA hosts is given on VEDA: its VEDA dataset file's papers count as well
    on_veda = {}
    for d, x in ds.items():
        for l in x["layers"].values():
            if l.get("stacCol"): on_veda.setdefault(str(l["stacCol"]), []).append(d)
    for s in stories:
        if s["source"] == "eodashboard.org":
            got = [d for u, c in zip(s["stac_url"].split("\n"), s["collection_ids"].split("\n")) if u == VEDA_STAC for d in on_veda.get(c, [])]
            listed[s["story_id"]] += veda_papers(dict.fromkeys(got), ds)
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
    refs = dataset_papers(stories, refs, listed, matches)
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
