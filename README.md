# eo-story-harvester

Collects the parts of every eodashboard.org and NASA VEDA Dashboard story (papers, STAC and raster addresses, collection IDs, map views, images, interactive components and where their data can be got) into tables.

    python harvest.py               # writes data/*.json and data/*.csv
    python harvest.py --with-text   # also fills the opening paragraph of each story

## Editable table

    python serve.py                 # then open http://localhost:8000

Press **Edit**, click a cell, then **Save**. Edits go to `data/edits.json`; `harvest.py` never changes that file, so they survive a refresh. The CSV and JSON files in `data/` hold the harvested values only. For a copy with your edits included, use the download buttons on the page.

Image previews load from each image's own address. If a `thumbs.jpg` preview sheet (indexed by `thumbs.json`) sits next to `index.html`, the page uses it for the images it covers. The **Checks** column shows the results of verifying stories by hand, read from `verification.json`; it cannot be edited in the page.

## Complexity levels

The Stories table's `complexity` column sorts each story by the interactive blocks in its Components rows. `harvest.py` sets it; it cannot be edited in the page.

| Level | Meaning |
|---|---|
| 1 Simple | Text, images and video only. A YouTube or Vimeo video in the page counts as video. |
| 2 Interactive maps | Map tours or maps, and nothing else interactive. |
| 3 Maps + other tools | Also charts, before/after image sliders, a data panel or an embedded page. A notebook shown inside the story counts as an embedded page. |

A notebook that is only linked does not change the level: it is in the `notebooks` column and the Data access tab. Rows added by hand in `extra_stories.json` (GHG Center) have no story file, so they have no level. The page explains the levels above the table and filters by level.

## Requirements

Needs Python 3.9+ and git. No other packages. The source repos are cloned into `.cache` on the first run; delete it to refresh: ESA-eodashboards/eodashboard-narratives, eodashboard-catalog and eodashboard-notebooks, and NASA-IMPACT/veda-config (branch main, the one the live VEDA Dashboard is built from). The run also reads the published eodashboard STAC catalog and the notebook site's page index, and keeps a copy of both in `.cache` for runs without a network.

| File | One row per |
|---|---|
| `data/stories` | story (join key `story_id`) |
| `data/views` | dataset layer in a map step (`story_id`, `step`) |
| `data/images` | image, including logos (`story_id`, `role`) |
| `data/references` | reference: each item of a story's References section (`kind` Reference list), then numbered or publisher citation links in its text that the list does not hold (`kind` Citation in text). Kept as written, with the links and DOIs the story gives; nothing is looked up (`story_id`, `reference_id`) |
| `data/components` | interactive block in a story (`component_id`, in story order). `role` is Map tour, Tour step, Map, Chart, Image compare, Embed or Data panel; `component` is its name in the source (eodashboard: `eox-map`, `eox-stacinfo`, `iframe`; VEDA: `ScrollytellingBlock`, `Chapter`, `Map`, `Chart`, `CompareImage`, `iframe`). `settings` holds everything passed to it, exactly as written. For maps: dataset and layer as written, dates, center and zoom, the STAC record, the tile server and, for VEDA, `layer_settings` (what the dataset file sends to the tile server, such as colormap and rescale). For charts: the CSV file. Map steps also link to their `views` row. |
| `data/data_access` | place a story's data can be got (`access_id`): Dashboard link (the `indicator` resolved through the catalog's EodashIdentifier to its record, STAC record and VEDA collection), Map data (each collection the maps show), Map service (a tile service used without a catalog record), Chart data (VEDA chart CSV files), Data panel, Dataset page, and Notebook (its source file from the notebook site's own page index, the web addresses its code uses, and the known collection IDs it names). `used_by` lists the component IDs. |
| `extra_stories.json` | hand-added rows, such as the U.S. GHG Center ones |

| Other files | Role |
|---|---|
| `harvest.py` | reads the source repos, writes `data/*.json` and `data/*.csv` |
| `serve.py` | serves the table on this computer and saves edits |
| `index.html` | the table page, with tabs Stories, Map views, Images, References, Components and Data access; a story's Components and Data access counts open its rows there (`serve.py` also accepts it in a `web/` folder). A story's References count opens its rows in the References tab; that tab filters by DOI in story, Matched DOI or No DOI. Reference edits are saved like the others, under `reference_id` |
| `thumbs.json` | which images the optional `thumbs.jpg` preview sheet covers |
| `doi_matches.json` | DOIs for the plain-text references (no link or DOI in the story), each checked against the registry record. `match` is Exact match (title, year and first author agree), Confirmed after check (one of them differs and the reason is given), Not found, or Not a paper. `harvest.py` copies `doi` into `matched_doi` of `data/references` only while the reference still reads exactly as saved |
| `verification.json` | results of checking stories, shown in the Checks column: 5 stories checked field by field by hand, and all 52 eodashboard.org and GHG Center rows checked on 2026-12-22. The 34 VEDA stories were checked that day for their components and data: every STAC record and chart file in the Components and Data access tabs was opened, and maps whose dataset is not found are marked CHECK; their pages and outside links were not opened. Each eodashboard.org story was opened in Chrome (map layers, images, page errors). Its collection IDs were compared with the published STAC catalog, and its map dates with the STAC time ranges and the step captions. Every outside link was opened. When a site would not let an automated check in, the link was confirmed another way: through the doi.org registry and Crossref for papers, or through a capture saved by the Internet Archive in the last six months. The first line of each story says how many links open, how many were confirmed another way, how many are broken and how many still need opening by hand. Levels: OK, FIX, IN STORY (a problem in the story or its sources), CHECK (needs a person to look), NOTE |
| `data/edits.json` | your saved edits; created on the first Save, never touched by `harvest.py` |

Limits: `papers_in_story` holds links to known publisher sites found in the story text; `dataset_papers` holds the DOIs in the catalog's citations, exactly as the catalog gives them; some are data DOIs, and two are wrong in the catalog itself (the REMA paper and TROPOSIF). `reference_count` counts the story's rows in `data/references` (empty for the four GHG Center rows, whose papers were typed into `extra_stories.json`). `dois` lists each story's DOIs: those the story writes, then checked matches from `doi_matches.json`, marked (matched). The page's buttons put each story in one group: With a DOI, References, no DOI (it cites only web pages or news), or No references; the GHG Center rows show under All only, and an empty papers cell of a story with no references reads "No reference given in the story": that note is shown on the page only, so the cell stays empty in edits and downloads. `collection_ids` keeps each ID exactly as the story writes it. Some stories write a record's catalog file name instead of its name (for example `N1_NO2` for `NO2_daily`); such an ID is matched to its record only when it is the exact file name of one record, and `stac_url` then gives that record. `ids_not_in_catalog` lists the IDs that match no record's name or file name. For VEDA stories, `collection_ids` holds the VEDA dataset IDs the maps name, `stac_url` the VEDA STAC collection of each map layer, and `ids_not_in_catalog` the dataset IDs no VEDA dataset file has; a few stories name a layer ID or a misspelt ID as the dataset, and those maps get no data address. VEDA story text is not copied either (`--with-text` fills `narration`). Empty cells mean the source has no value. The narratives repo states no license, so check with ESA before republishing story text or images.
