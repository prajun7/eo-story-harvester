# eo-story-harvester

Collects the parts of every eodashboard.org story (papers, STAC and raster addresses, collection IDs, map views, images) into tables.

    python harvest.py               # writes data/*.json and data/*.csv
    python harvest.py --with-text   # also fills the opening paragraph of each story

## Editable table

    python serve.py                 # then open http://localhost:8000

Press **Edit**, click a cell, then **Save**. Edits go to `data/edits.json`; `harvest.py` never changes that file, so they survive a refresh. The CSV and JSON files in `data/` hold the harvested values only. For a copy with your edits included, use the download buttons on the page.

Image previews load from each image's own address. If a `thumbs.jpg` preview sheet (indexed by `thumbs.json`) sits next to `index.html`, the page uses it for the images it covers. The **Checks** column shows the results of verifying stories by hand, read from `verification.json`; it cannot be edited in the page.

## Requirements

Needs Python 3.9+ and git. No other packages. The two source repos are cloned into `.cache` on the first run; delete it to refresh.

| File | One row per |
|---|---|
| `data/stories` | story (join key `story_id`) |
| `data/views` | dataset layer in a map step (`story_id`, `step`) |
| `data/images` | image, including logos (`story_id`, `role`) |
| `extra_stories.json` | hand-added rows, such as the U.S. GHG Center ones |

| Other files | Role |
|---|---|
| `harvest.py` | reads the two source repos, writes `data/*.json` and `data/*.csv` |
| `serve.py` | serves the table on this computer and saves edits |
| `index.html` | the table page (`serve.py` also accepts it in a `web/` folder) |
| `thumbs.json` | which images the optional `thumbs.jpg` preview sheet covers |
| `verification.json` | results of checking stories by hand, shown in the Checks column |
| `paper_suggestions.json` | papers suggested for stories, with tier, evidence and status; shown read-only in the Suggested papers column until you approve them |
| `data/edits.json` | your saved edits; created on the first Save, never touched by `harvest.py` |

Limits: `papers_in_story` holds links to known publisher sites found in the story text; `dataset_papers` holds the DOIs in the catalog's citations, which include some data DOIs and a few wrong DOIs (see `paper_suggestions.json`). Empty cells mean the source has no value. The narratives repo states no license, so check with ESA before republishing story text or images.
