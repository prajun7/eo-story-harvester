# eo-story-harvester

Collects the parts of every eodashboard.org and NASA VEDA Dashboard story (papers, STAC and raster addresses, collection IDs, map views, images, interactive components and where their data can be got) into tables.

    python harvest.py               # writes data/*.json and data/*.csv

## Editable table

    python serve.py                 # then open http://localhost:8000

Press **Edit**, click a cell, then **Save**. Edits go to `data/edits.json`; `harvest.py` never changes that file, so they survive a refresh. The CSV and JSON files in `data/` hold the harvested values only. For a copy with your edits included, use the download buttons on the page.

Every tab shows only the columns the story-writing agent uses: what a story is about and how it is laid out, its data (STAC URL, collection ID, raster and tile addresses, data files), its interactive tools with their settings, papers, images and video, and the link to the original story. SN, Notes and Checks are there for checking.

Image previews load from each image's own address. If a `thumbs.jpg` preview sheet (indexed by `thumbs.json`) sits next to `index.html`, the page uses it for the images it covers. The **Checks** column shows the results of verifying stories by hand, read from `verification.json`; it cannot be edited in the page.

## Complexity levels

The Stories table's `complexity` column sorts each story by the interactive blocks in its Components rows. `harvest.py` sets it; it cannot be edited in the page.

| Level | Meaning |
|---|---|
| Simple | Text, images and video only. A YouTube or Vimeo video in the page counts as video. |
| Interactive maps | Map tours or maps, and nothing else interactive. |
| Maps + other tools | Also charts, before/after image sliders, a data panel or an embedded page. A notebook shown inside the story counts as an embedded page. |

A notebook that is only linked does not change the level: it is listed in the Data access tab. Rows added by hand in `extra_stories.json` (GHG Center) have no story file, so they have no level. The page explains the levels above the table and filters by level.

## Requirements

Needs Python 3.9+ and git. No other packages. The source repos are cloned into `.cache` on the first run; delete it to refresh: ESA-eodashboards/eodashboard-narratives, eodashboard-catalog and eodashboard-notebooks, and NASA-IMPACT/veda-config (branch main, the one the live VEDA Dashboard is built from). The run also reads the published eodashboard STAC catalog and the notebook site's page index, and keeps a copy of both in `.cache` for runs without a network.

| File | One row per |
|---|---|
| `data/stories` | story (join key `story_id`) |
| `data/views` | dataset layer in a map step (`view_id` is `{story_id}-{step}`, plus `-{n}` when a step shows several layers) |
| `data/images` | cover and in-story image (`story_id`, `role`); the agency logos repeated on many stories are left out, and the other images keep their IDs |
| `data/references` | reference: each item of a story's References section (`kind` Reference list), then numbered or publisher citation links in its text that the list does not hold (`kind` Citation in text). Kept as written, with the links and DOIs the story gives; nothing is looked up (`story_id`, `reference_id`) |
| `data/components` | interactive block in a story (`component_id`, in story order). `role` is Map tour, Tour step, Map, Chart, Image compare, Embed or Data panel; `component` is its name in the source (eodashboard: `eox-map`, `eox-stacinfo`, `iframe`; VEDA: `ScrollytellingBlock`, `Chapter`, `Map`, `Chart`, `CompareImage`, `iframe`). `settings` holds everything passed to it, exactly as written. For VEDA maps, `layer_settings` is what the dataset file sends to the tile server, such as colormap and rescale. For charts, `data_url` is the CSV file. A map's dataset and layer as written, dates, center, zoom, STAC URL, collection ID and tile server are in its Map views rows, joined by `view_id`; `parent_id` is the tour a step belongs to. The component's number in the story is the number at the end of `component_id`. |
| `data/data_access` | place a story's data can be got (`access_id`): Dashboard link (the `indicator` resolved through the catalog's EodashIdentifier to its record and the STAC URL and collection ID of its data), Map data (each collection the maps show), Map service (a tile service used without a catalog record), Chart data (VEDA chart CSV files), Data panel, Dataset page, and Notebook (its source file from the notebook site's own page index, the web addresses its code uses, and the known collection IDs it names). `used_by` lists the component IDs. |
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

Limits: `papers` lists each paper once: first the links to known publisher sites in the story text, then the DOIs of the story's references and their checked matches from `doi_matches.json`. A paper whose DOI is known is given as a `https://doi.org/` link (also when the story links to the publisher's page), otherwise as the story's own link; a DOI found by lookup is given like any other; which DOIs were found that way, and the evidence, are in the References tab (`matched_doi`, `match`, `match_note`). All 39 found DOIs were rechecked on 2026-12-23: 18 on the paper's own page, and 21 whose publisher pages refuse automated reading in OpenAlex and Semantic Scholar; `doi_matches.json` records how for each (`rechecked`). Every DOI in it was looked up in the DOI registry on 2026-12-23; the three that are not there are written that way in the stories and are flagged in Checks. Your team can add a paper to the cell. `reference_count` counts the story's rows in `data/references` (empty for the four GHG Center rows, whose papers were typed into `extra_stories.json`). The page's buttons put each story in one group: With a DOI (at least one doi.org link in `papers`), References, no DOI (it cites only web pages, news or paper links without a DOI), or No references; GHG Center rows with a DOI show under With a DOI, the other two under All only, and an empty papers cell of a story with no references reads "No reference given in the story": that note is shown on the page only, so the cell stays empty in edits and downloads. `stac_url` and `collection_ids` (`collection_id` in the other tabs) name each collection on the STAC server that holds its files, the same way for every source: line 1 of `stac_url` goes with line 1 of the IDs. A collection's record is at `{stac_url}/collections/{id}` on search servers (VEDA, GHG Center, NASA CMR) and at `{stac_url}/{id}/collection.json` on the eodashboard catalog, which is a set of fixed files with no search. eodashboard.org data that NASA hosts is given on VEDA (`OMI_trno2-COG`, not the catalog's `N9_OMI_trno2-COG`); the rest on the eodashboard catalog. VEDA stories give the collection the map layer loads (`OMSO2PCA-COG`), not the story's dataset name (`so2`). The ID as the story writes it stays in Map views (`dataset_in_map`) and Data access (`dataset_id`). Some stories write a record's catalog file name instead of its name (for example `N1_NO2` for `NO2_daily`); such an ID is matched to its record only when it is the exact file name of one record. A name a story writes that matches no record's name or file name gives no data and is not in the table; the Checks column notes each one: in an eodashboard.org story it is only in the list of data at the top of the file (the maps use other, real names), while a few VEDA maps name a layer ID or a misspelt ID as the dataset, and those maps get no data address. Story text is not copied into the tables, for eodashboard.org or VEDA; `story_url` links to each story. Only the title, the subtitle (in eodashboard.org the small heading under the title, in VEDA the story's `description`) and `story_outline` (the story's section headings, in order) are copied, exactly as the story writes them. Empty cells mean the source has no value. The narratives repo states no license, so check with ESA before republishing story text or images.
