# February 2025 Dataset + Manual Labeling

Draw an area on the map, name it, and the app downloads, for that area:

* **one 10-band Sentinel-1/Sentinel-2 GeoTIFF** (February 1–28, **2025 only**), and
* **one validated high-resolution basemap screenshot** (Esri World Imagery,
  up to 4096 px) covering exactly the same longitude/latitude rectangle.

Screenshots containing Esri's "Map data not yet available" placeholder (or any
blank / no-data tile) are never saved: the app steps down one zoom level at a
time until every tile is real imagery, and reports an error if no zoom of
about 4.5 m/pixel or better is fully valid.

## Setup

```
pip install -r requirements.txt
```

`.env` holds your Google Earth Engine project ID. Earth Engine's login token
lives in your Windows user profile (from running `earthengine authenticate`
once), not in this folder.

## Run

```
python app.py
```

Then open http://localhost:5055/historical

## Labels for two independent models

Polygons drawn on the Manual Labeling page are converted to real lon/lat and
saved as GeoJSON, then rasterized onto **both** image grids:

| File | Used by |
|---|---|
| `<stem>.tif` + `<stem>_mask.tif` / `<stem>_mask.png` | GeoTIFF model (same CRS, transform and size) |
| `<stem>_label.png` | same mask remapped to the 6-class U-Net scheme |
| `<stem>_screenshot.png` + `<stem>_screenshot_mask.png` | screenshot model (same size) |
| `<stem>_labels.geojson` | canonical polygons, EPSG:4326 |

Pixel value 255 means *ignore* (outside the selected polygon, or GeoTIFF
no-data). The screenshot and its mask have `.pgw`/`.prj` world files
(EPSG:3857), so they open georeferenced in QGIS/ArcGIS. "Download dataset
(ZIP)" packages all of this into `geotiff_model/`, `screenshot_model/` and
`labels/` folders with `metadata.json`, `classes.json` and a README.

## Getting the data out

* **Download dataset (ZIP)** -- to this computer.
* **Save to Google Drive** -- paste a Drive folder link; you sign in with
  your Google account in a popup and the browser uploads the dataset into
  `<that folder>/<Area>_2025_Dataset/` (same layout as the ZIP). Saving
  again after labeling replaces the files. Needs `GOOGLE_OAUTH_CLIENT_ID`
  (see below).

## Free hosting on Render

The server only processes data, so Render's **free** plan is enough
(`render.yaml`). Its disk is wiped when the free instance restarts or sleeps
(~15 idle minutes), so download or save each area to Drive before leaving it.
The labeling page pings the server while it is open to keep it awake.

1. **Earth Engine service account** (the server cannot use your personal
   login): Google Cloud Console -> your Earth Engine project -> IAM & Admin ->
   Service Accounts -> Create, roles *Earth Engine Resource Writer* and
   *Service Usage Consumer* -> Keys -> Add key -> JSON.
2. **Google Drive sign-in**: APIs & Services -> enable *Google Drive API*.
   OAuth consent screen -> External, *Testing*, add your Gmail as a test
   user. Credentials -> Create OAuth client ID -> *Web application*; under
   *Authorized JavaScript origins* add `http://localhost:5055` and your
   Render address (e.g. `https://february-2025-dataset.onrender.com`).
3. Push this folder to a **private** GitHub repository (`.gitignore` keeps
   `.env` and the data out).
4. Render -> New -> Blueprint -> pick the repo, then fill in:
   `EARTH_ENGINE_PROJECT_ID`, `EE_SERVICE_ACCOUNT_KEY` (paste the whole JSON
   key file), `GOOGLE_OAUTH_CLIENT_ID`, `APP_USERNAME`, `APP_PASSWORD`.

Free-plan limits: 512 MB RAM (so areas are capped at 4 million pixels,
~400 km²), the first visit after a sleep takes ~1 minute to wake up, and
jobs older than 24 h are deleted.

## Notes

- `historical_datasets/<job_id>/` holds each job's files and `job.json`. Jobs
  are reloaded when the server starts. Jobs created before this version did
  not store their area polygon and cannot be reopened for labeling.
- Each job folder is also mirrored (incrementally, without the ZIP) one folder
  up, next to this `App` folder. Set `EXTERNAL_MIRROR_DIR = None` in
  `services/historical_collection_service.py` to turn that off.
- Large areas are downloaded in parallel chunks on one fixed 10 m grid and
  stitched together, so Earth Engine's ~48 MB per-request limit no longer
  causes failures.
- The Bangladesh outline is the Bangladesh Bureau of Statistics admin-0
  boundary (OCHA COD-AB `cod-ab-bgd` v03, valid 2023-05-21), which includes
  rivers, the Meghna estuary, islands and char lands (145,777 km²). Anything
  beyond the India/Myanmar border in US Dept. of State LSIB 2017 is clipped
  off. Two files: `static/data/bangladesh_boundary.geojson` (~45 m, overview)
  and `bangladesh_boundary_detail.geojson` (~2 m, loaded from map zoom 10).
  The place name in the map's top-left corner comes from OpenStreetMap
  Nominatim.
