# eo-story-harvester

Collects the parts of every eodashboard.org story (papers, STAC and raster addresses, collection IDs, map views, images) into tables.

    python harvest.py               # writes data/*.json and data/*.csv
    python harvest.py --with-text   # also fills the opening paragraph of each story

Needs Python 3.9+ and git. No other packages. The two source repos are cloned into `.cache` on the first run; delete it to refresh.

| File | One row per |
|---|---|
| `data/stories` | story (join key `story_id`) |
| `data/views` | dataset layer in a map step (`story_id`, `step`) |
| `data/images` | image, including logos (`story_id`, `role`) |
| `extra_stories.json` | hand-added rows, such as the U.S. GHG Center ones |

Limits: papers are links to known publisher sites found in the story text. Empty cells mean the source has no value. The narratives repo states no license, so check with ESA before republishing story text or images.
