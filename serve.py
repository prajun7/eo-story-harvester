#!/usr/bin/env python3
"""Open the editable table on this computer:  python serve.py  ->  http://localhost:8000

Rows come from data/*.json (made by harvest.py). Save writes to data/edits.json, which
harvest.py never touches, so your edits stay when the data is refreshed. Standard library only.
"""
import argparse, json, os, re, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEB = HERE / "web" if (HERE / "web" / "index.html").exists() else HERE   # the page and previews: web/ or next to this file
EDITS, LOCK, TABS = HERE / "data" / "edits.json", threading.Lock(), ("stories", "views", "images")
FILES = {f"/{t}.json": (HERE / "data" / f"{t}.json", "application/json") for t in TABS}
FILES |= {"/verification.json": (HERE / "verification.json", "application/json"),
          "/paper_suggestions.json": (HERE / "paper_suggestions.json", "application/json"),
          "/thumbs.json": (WEB / "thumbs.json", "application/json"), "/thumbs.jpg": (WEB / "thumbs.jpg", "image/jpeg")}
# Gives the page the same save and download functions that it has on claude.ai
SHIM = """<script>{const L=[],api=(o)=>fetch('/api/edits',o).then(async r=>{if(!r.ok)throw Error(await r.text());return r.json()});
const snap=(all,t)=>({metadata:{fromCache:false},docs:Object.entries(all[t]||{}).map(([id,d])=>({id,data:()=>d}))});
const db={doc:p=>({set:async d=>{const all=await api({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path:p,data:d})});L.forEach(([t,f])=>f(snap(all,t)))}}),
collection:t=>({onSnapshot:(f,bad)=>{L.push([t,f]);api().then(a=>f(snap(a,t)),bad)}})};
const downloads={save:async({filename,data})=>{const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([data]));a.download=filename;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000)}};
window.claude={use:async n=>({db,downloads})[n]??null}}</script>"""


def load():
    return json.loads(EDITS.read_text(encoding="utf-8")) if EDITS.exists() else {t: {} for t in TABS}


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, kind="application/json", code=200):
        body = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + ("" if kind.startswith("image") else "; charset=utf-8"))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def local(self):                       # refuse requests that other websites send to this address
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        ok = re.fullmatch(r"(localhost|127\.0\.0\.1)(:\d+)?", host) and origin in (None, "http://" + host)
        if not ok: self.reply("Not allowed", "text/plain", 403)
        return ok

    def do_GET(self):
        if not self.local(): return
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            page = (WEB / "index.html").read_text(encoding="utf-8")
            return self.reply(page.replace("</head>", SHIM + "</head>", 1), "text/html")
        if path == "/api/edits":
            with LOCK: return self.reply(json.dumps(load()))
        f, kind = FILES.get(path, (None, ""))
        if f and f.exists(): return self.reply(f.read_bytes(), kind)
        self.reply("Not found. Run harvest.py first if data files are missing.", "text/plain", 404)

    def do_POST(self):
        if not self.local(): return
        try:
            d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            tab, key = d["path"].split("/", 1)
            if self.path != "/api/edits" or tab not in TABS or not isinstance(d["data"], dict): raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.reply("Bad request", "text/plain", 400)
        with LOCK:
            edits = load()
            edits.setdefault(tab, {})[key] = d["data"]
            tmp = EDITS.with_suffix(".tmp")
            tmp.write_text(json.dumps(edits, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, EDITS)
        self.reply(json.dumps(edits))

    def log_message(self, *a): pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8000)
    port = ap.parse_args().port
    print(f"Open http://localhost:{port}   (Ctrl+C to stop)", flush=True)
    try: ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
    except KeyboardInterrupt: pass
