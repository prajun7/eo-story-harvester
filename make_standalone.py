#!/usr/bin/env python3
"""Make one HTML file that holds the whole table, to share without the repo:  python make_standalone.py

Writes eo-story-table.html next to this file: the page (index.html) with every row of data/*.json,
the known problems and findings of verification.json, and any saved edits in data/edits.json built in.
It opens by double-click, with no server; search, filters, tabs and both downloads work. It is read-only,
because saving needs serve.py. Image previews and links load from the web. data/edits.json is only read.
Standard library only.
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "eo-story-table.html"
TABS = ("stories", "views", "images", "references", "components", "data_access")

# The new start-up: rows come from the file itself, not from the server.
START = """async function start(){
 const EMB=JSON.parse($('emb').textContent);
 TABS.forEach(t=>{base[t]=EMB[t];saved[t]=EMB.saved[t]||{}});ver=EMB.verification;thumbs={};sprite=false;
 dl={save:async({filename,data})=>{const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([data]));a.download=filename;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),5000)}};
 $('csv').hidden=$('json').hidden=false;$('edit').hidden=true;
 ready=true;options();draw();tell()}
start()}</script>"""


def swap(page, old, new):
    """Replace text that must be in the page exactly once, so a changed page stops the build instead of breaking the copy."""
    if page.count(old) != 1:
        raise SystemExit(f"index.html has changed: could not find (exactly once) {old[:70]!r}")
    return page.replace(old, new)


def main():
    page = (HERE / "index.html").read_text(encoding="utf-8")
    start = page.find("async function start(){")
    end = page.find("start()}</script>", start)
    if start < 0 or end < 0:
        raise SystemExit("index.html has changed: could not find its start-up code")
    page = page[:start] + START + page[end + len("start()}</script>"):]
    page = swap(page, ":db?'Read-only until you press Edit':''", ":db?'Read-only until you press Edit':'Read-only copy'")
    page = swap(page, "<title>EO story inputs</title>", "<title>EO story inputs (read-only copy)</title>")
    page = swap(page, "press Edit to change cells, then Save.", "a read-only copy with every row built in.")

    edits = HERE / "data" / "edits.json"
    data = {t: json.loads((HERE / "data" / f"{t}.json").read_text(encoding="utf-8")) for t in TABS}
    data["verification"] = json.loads((HERE / "verification.json").read_text(encoding="utf-8"))
    data["saved"] = json.loads(edits.read_text(encoding="utf-8")) if edits.exists() else {t: {} for t in TABS}
    # "<" only occurs inside JSON strings, where \u003c means the same, so the data can never end the script early.
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    page = swap(page, "<script>{", '<script id="emb" type="application/json">' + blob + '</script>\n<script>{')

    OUT.write_text(page, encoding="utf-8")
    n = {t: len(data[t]) for t in TABS}
    print(f"wrote {OUT.name}: {OUT.stat().st_size / 1e6:.1f} MB; " + ", ".join(f"{t} {k}" for t, k in n.items())
          + f"; saved edits: {'yes' if edits.exists() else 'none'}")


if __name__ == "__main__":
    main()
