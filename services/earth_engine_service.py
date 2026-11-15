from datetime import datetime, timedelta
from pathlib import Path
import os

import ee

# Load .env (if present) before reading any environment variables below, so
# EARTH_ENGINE_PROJECT_ID can be overridden per machine/user without editing
# code. Optional dependency: falls back to real OS environment variables if
# python-dotenv isn't installed.
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass


# Each Earth Engine account needs its OWN registered Google Cloud project
# (free, at https://code.earthengine.google.com) -- this default is only the
# original author's project and will NOT work for anyone else. Set your own
# project ID in a ".env" file (copy ".env.example" to ".env") as
# EARTH_ENGINE_PROJECT_ID=your-project-id, rather than editing this file.
PROJECT_ID = os.environ.get("EARTH_ENGINE_PROJECT_ID", "inner-strategy-495709-q2")
DRIVE_FOLDER = "Sentinel_Images"
CHANGE_DETECTION_DRIVE_FOLDER = "Change_Detection_Dataset"
PREVIEW_BUFFER_METERS = 300
PREVIEW_RESOLUTION_NOTE = (
    "Preview uses a buffered context area. "
    "Export remains at native 10 m resolution."
)

FINAL_BAND_ORDER = [
    "B4",
    "B3",
    "B2",
    "NDVI",
    "EVI",
    "NBR",
    "VV",
    "VH",
    "VV_VH_ratio",
    "VV_minus_VH"
]


def create_layer_tile_url(image, visualization):
    map_data = image.getMapId(visualization)

    return map_data["tile_fetcher"].url_format


def _service_account_credentials():
    """On a server (e.g. Render) there is no personal `earthengine
    authenticate` token, so a Google Cloud service-account key is used
    instead. Provide EITHER the key file's JSON text in
    EE_SERVICE_ACCOUNT_KEY (a secret env var) OR a path to the key file in
    GOOGLE_APPLICATION_CREDENTIALS. Returns None when neither is set, so
    local use keeps working with the personal token exactly as before."""
    import json

    key_json = os.environ.get("EE_SERVICE_ACCOUNT_KEY", "").strip()
    key_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if not key_json and key_path and Path(key_path).exists():
        key_json = Path(key_path).read_text(encoding="utf-8")
    if not key_json:
        return None
    email = json.loads(key_json)["client_email"]
    return ee.ServiceAccountCredentials(email, key_data=key_json)


def initialize_earth_engine():
    try:
        credentials = _service_account_credentials()
        if credentials is not None:
            ee.Initialize(credentials, project=PROJECT_ID)
            print(f"Earth Engine Connected Successfully with a service account! (project: {PROJECT_ID})")
        else:
            ee.Initialize(project=PROJECT_ID)
            print(f"Earth Engine Connected Successfully! (project: {PROJECT_ID})")

    except Exception as error:
        print(
            f"Earth Engine connection failed for project '{PROJECT_ID}': {error}\n"
            "If this project ID is not yours: copy .env.example to .env and set "
            "EARTH_ENGINE_PROJECT_ID to your own registered Earth Engine project "
            "(https://code.earthengine.google.com), then also run "
            "'earthengine authenticate' once from this terminal if you haven't."
        )
        raise


def validate_coordinates(coordinates):
    if not coordinates:
        raise ValueError("Coordinates পাওয়া যায়নি।")

    if not isinstance(coordinates, list):
        raise ValueError("Coordinates অবশ্যই list হতে হবে।")

    if len(coordinates) < 3:
        raise ValueError(
            "Polygon তৈরির জন্য কমপক্ষে ৩টি point প্রয়োজন।"
        )

    for point in coordinates:
        if not isinstance(point, list) or len(point) != 2:
            raise ValueError(
                "প্রতিটি coordinate "
                "[longitude, latitude] format-এ হতে হবে।"
            )

        longitude, latitude = point

        if not isinstance(longitude, (int, float)):
            raise ValueError(
                "Longitude অবশ্যই number হতে হবে।"
            )

        if not isinstance(latitude, (int, float)):
            raise ValueError(
                "Latitude অবশ্যই number হতে হবে।"
            )

        if longitude < -180 or longitude > 180:
            raise ValueError(
                "Longitude -180 থেকে 180-এর মধ্যে হতে হবে।"
            )

        if latitude < -90 or latitude > 90:
            raise ValueError(
                "Latitude -90 থেকে 90-এর মধ্যে হতে হবে।"
            )


def close_polygon(coordinates):
    polygon_coordinates = [
        point.copy()
        for point in coordinates
    ]

    if polygon_coordinates[0] != polygon_coordinates[-1]:
        polygon_coordinates.append(
            polygon_coordinates[0].copy()
        )

    return polygon_coordinates


def get_leaflet_bounds(coordinate_ring):
    longitudes = []
    latitudes = []

    if not isinstance(coordinate_ring, list):
        raise ValueError(
            "Preview bounds coordinates must be a list."
        )

    for point in coordinate_ring:
        if (
            not isinstance(point, (list, tuple)) or
            len(point) < 2
        ):
            continue

        longitude, latitude = point[:2]

        if not isinstance(longitude, (int, float)):
            continue

        if not isinstance(latitude, (int, float)):
            continue

        longitudes.append(longitude)
        latitudes.append(latitude)

    if not longitudes or not latitudes:
        raise ValueError(
            "Preview bounds did not contain valid coordinates."
        )

    return [
        [min(latitudes), min(longitudes)],
        [max(latitudes), max(longitudes)]
    ]


def normalize_drive_folder_name(drive_folder):
    if drive_folder is None:
        return DRIVE_FOLDER

    if not isinstance(drive_folder, str):
        raise ValueError(
            "Drive folder must be a folder name."
        )

    normalized_folder = drive_folder.strip()

    if not normalized_folder:
        return DRIVE_FOLDER

    if len(normalized_folder) > 120:
        raise ValueError(
            "Drive folder name must be 120 characters or fewer."
        )

    if (
        "://" in normalized_folder or
        "/" in normalized_folder or
        "\\" in normalized_folder
    ):
        raise ValueError(
            "Drive folder must be a folder name, not a URL or path."
        )

    if any(
        ord(character) < 32
        for character in normalized_folder
    ):
        raise ValueError(
            "Drive folder contains unsupported characters."
        )

    return normalized_folder


def mask_sentinel2(image):
    """
    SCL classification ব্যবহার করে cloud, shadow,
    cirrus এবং snow pixel বাদ দেয়।

    Class 7 (unclassified) is also excluded: Sentinel-2's Scene
    Classification Layer routinely dumps ambiguous cloud-edge and
    thin-haze pixels into this bucket rather than the cloud classes,
    so puffy white artifacts can otherwise slip through masking even
    though the scene-level cloud filter passed. SCL is still not a
    perfect cloud detector, so some residual cloud can remain even
    with this widened mask.
    """

    scl = image.select("SCL")

    mask = (
        scl.neq(3)
        .And(scl.neq(7))
        .And(scl.neq(8))
        .And(scl.neq(9))
        .And(scl.neq(10))
        .And(scl.neq(11))
    )

    return (
        image
        .updateMask(mask)
        .select(["B2", "B3", "B4", "B8", "B12"])
    )


def get_collection_acquisition_metadata(collection):
    sorted_collection = collection.sort(
        "system:time_start"
    )

    acquisition_dates = ee.List(
        sorted_collection.aggregate_array(
            "system:time_start"
        )
    ).map(
        lambda timestamp: ee.Date(timestamp).format(
            "YYYY-MM-dd"
        )
    )

    metadata = ee.Dictionary({
        "image_count": sorted_collection.size(),
        "acquisition_dates": acquisition_dates
    }).getInfo()

    return (
        int(metadata.get("image_count", 0)),
        metadata.get("acquisition_dates", [])
    )


def start_sentinel_export(
    coordinates,
    start_date,
    end_date,
    cloud_percentage=20,
    export_destination="both",
    drive_folder=DRIVE_FOLDER
):
    validate_coordinates(coordinates)

    allowed_destinations = {
        "drive",
        "local",
        "both"
    }

    if (
        not isinstance(export_destination, str) or
        export_destination not in allowed_destinations
    ):
        raise ValueError(
            "Export destination must be drive, local, or both."
        )

    if export_destination in {"drive", "both"}:
        drive_folder = normalize_drive_folder_name(
            drive_folder
        )
    else:
        drive_folder = DRIVE_FOLDER

    if not start_date or not end_date:
        raise ValueError(
            "Start date এবং end date প্রয়োজন।"
        )

    try:
        start_date_object = datetime.strptime(
            start_date,
            "%Y-%m-%d"
        )

        end_date_object = datetime.strptime(
            end_date,
            "%Y-%m-%d"
        )

    except ValueError as error:
        raise ValueError(
            "Date format অবশ্যই YYYY-MM-DD হতে হবে।"
        ) from error

    if start_date_object > end_date_object:
        raise ValueError(
            "End date অবশ্যই start date-এর "
            "সমান বা পরে হতে হবে।"
        )

    # Earth Engine filterDate-এর end date exclusive।
    # তাই user-selected end date include করার জন্য ১ দিন যোগ করা হয়েছে।
    end_date_exclusive = (
        end_date_object + timedelta(days=1)
    ).strftime("%Y-%m-%d")

    days_covered = (
        end_date_object - start_date_object
    ).days + 1

    try:
        cloud_percentage = float(cloud_percentage)

    except (TypeError, ValueError) as error:
        raise ValueError(
            "Cloud percentage অবশ্যই number হতে হবে।"
        ) from error

    if cloud_percentage < 0 or cloud_percentage > 100:
        raise ValueError(
            "Cloud percentage 0 থেকে 100-এর মধ্যে হতে হবে।"
        )

    polygon_coordinates = close_polygon(
        coordinates
    )

    selected_area = ee.Geometry.Polygon(
        [polygon_coordinates],
        proj=None,
        geodesic=False
    )

    preview_region = selected_area
    preview_bounds = None

    try:
        # Buffer the actual drawn polygon for a little visual
        # context, but keep clipping to that polygon shape rather
        # than its rectangular bounding box. A bounding box around a
        # diagonal/skewed polygon can be far larger than the polygon
        # itself, pulling in unrelated ground at the corners that
        # has nothing to do with what was actually drawn.
        buffered_preview_polygon = (
            selected_area
            .buffer(PREVIEW_BUFFER_METERS)
        )

        preview_bounds_coordinates = (
            buffered_preview_polygon
            .bounds()
            .coordinates()
            .getInfo()[0]
        )

        preview_bounds = get_leaflet_bounds(
            preview_bounds_coordinates
        )
        preview_region = buffered_preview_polygon

    except Exception as error:
        print(
            "Preview-only warning: buffered bounds "
            "could not be generated. Using the original ROI:",
            error
        )

    # ========================================
    # 1. SENTINEL-2 COLLECTION
    # ========================================

    s2_source_collection = (
        ee.ImageCollection(
            "COPERNICUS/S2_SR_HARMONIZED"
        )
        .filterBounds(selected_area)
        .filterDate(
            start_date,
            end_date_exclusive
        )
    )

    s2_collection = (
        s2_source_collection
        .filter(
            ee.Filter.lte(
                "CLOUDY_PIXEL_PERCENTAGE",
                cloud_percentage
            )
        )
    )

    (
        s2_image_count,
        sentinel2_dates
    ) = get_collection_acquisition_metadata(
        s2_collection
    )

    if s2_image_count == 0:
        raise ValueError(
            "এই area, date range এবং cloud limit-এর জন্য "
            "কোনো Sentinel-2 image পাওয়া যায়নি।"
        )

    # ImageCollection reducers use a generic 1-degree default
    # projection. Preserve a real Sentinel-2 band projection for
    # preview-only resampling so valid 10 m pixels are not lost.
    s2_preview_projection = (
        ee.Image(s2_collection.first())
        .select("B4")
        .projection()
    )

    s2_scene_statistics = ee.Dictionary({
        "source_image_count": s2_source_collection.size(),
        "average_scene_cloud": (
            s2_collection.aggregate_mean(
                "CLOUDY_PIXEL_PERCENTAGE"
            )
        ),
        "best_scene_cloud": (
            s2_collection.aggregate_min(
                "CLOUDY_PIXEL_PERCENTAGE"
            )
        ),
        "worst_scene_cloud": (
            s2_collection.aggregate_max(
                "CLOUDY_PIXEL_PERCENTAGE"
            )
        )
    }).getInfo()

    source_s2_image_count = int(
        s2_scene_statistics.get(
            "source_image_count",
            s2_image_count
        )
    )

    def format_scene_cloud(metric_name):
        metric_value = s2_scene_statistics.get(
            metric_name
        )

        if metric_value is None:
            return None

        return round(float(metric_value), 2)

    # ========================================
    # 2. CLOUD MASK + MEDIAN COMPOSITE
    # ========================================

    s2_clean = s2_collection.map(
        mask_sentinel2
    )

    s2_median = (
        s2_clean
        .median()
        .clip(selected_area)
    )

    # ========================================
    # 2b. DATA QUALITY CHECK
    # ========================================
    # The same coverage check used for change-detection periods,
    # applied here too so a mostly cloud-masked composite (which
    # renders as a blank/white preview) is reported instead of
    # silently shown.

    quality_metrics = get_period_quality_metrics(
        s2_collection,
        s2_median,
        selected_area
    )

    # ========================================
    # 3. SENTINEL-2 INDICES
    # ========================================

    ndvi = (
        s2_median
        .normalizedDifference(["B8", "B4"])
        .rename("NDVI")
    )

    # Manual Earth Engine code-এর formula একই রাখা হয়েছে।
    # EVI's "+1" denominator term is only meaningful when NIR/RED/BLUE
    # are true 0-1 surface reflectance. COPERNICUS/S2_SR_HARMONIZED
    # stores reflectance as integer DN scaled by 10000, and unlike
    # NDVI/NBR (normalizedDifference, where the scale factor cancels
    # between numerator and denominator), that scale does NOT cancel
    # here because of the additive "+1" — so the inputs are divided
    # by 10000 to reflectance before the expression.
    evi = (
        s2_median
        .expression(
            (
                "2.5 * ((NIR - RED) / "
                "(NIR + 6 * RED - "
                "7.5 * BLUE + 1))"
            ),
            {
                "NIR": s2_median.select("B8").divide(10000),
                "RED": s2_median.select("B4").divide(10000),
                "BLUE": s2_median.select("B2").divide(10000)
            }
        )
        .rename("EVI")
    )

    nbr = (
        s2_median
        .normalizedDifference(["B8", "B12"])
        .rename("NBR")
    )

    # ========================================
    # 4. SENTINEL-1 COLLECTION
    # ========================================

    s1_collection = (
        ee.ImageCollection("COPERNICUS/S1_GRD")
        .filterBounds(selected_area)
        .filterDate(
            start_date,
            end_date_exclusive
        )
        .filter(
            ee.Filter.eq(
                "instrumentMode",
                "IW"
            )
        )
        .filter(
            ee.Filter.listContains(
                "transmitterReceiverPolarisation",
                "VV"
            )
        )
        .filter(
            ee.Filter.listContains(
                "transmitterReceiverPolarisation",
                "VH"
            )
        )
        .select(["VV", "VH"])
    )

    (
        s1_image_count,
        sentinel1_dates
    ) = get_collection_acquisition_metadata(
        s1_collection
    )

    if s1_image_count == 0:
        raise ValueError(
            "এই area এবং date range-এর জন্য "
            "Sentinel-1 VV/VH image পাওয়া যায়নি।"
        )

    quality_flag = compute_quality_flag(
        s2_image_count,
        s1_image_count,
        quality_metrics["average_cloud"],
        quality_metrics["missing_percentage"]
    )
    quality_warnings = build_quality_warnings(
        "This composite",
        s2_image_count,
        s1_image_count,
        quality_metrics,
        quality_flag
    )
    if quality_metrics["missing_percentage"] > 40:
        quality_warnings.append(
            f"{quality_metrics['missing_percentage']:.1f}% of the "
            "selected area has no cloud-free pixel in this date "
            "range, so most of the preview will appear blank. "
            "Widen the date range or select a less cloudy period."
        )

    # ========================================
    # 5. SENTINEL-1 MEDIAN COMPOSITE
    # ========================================

    s1_median = (
        s1_collection
        .median()
        .clip(selected_area)
    )

    # ========================================
    # 6. RADAR FEATURES
    # ========================================

    vv = s1_median.select("VV")
    vh = s1_median.select("VH")

    vv_vh_ratio = (
        vv
        .divide(vh)
        .rename("VV_VH_ratio")
    )

    vv_minus_vh = (
        vv
        .subtract(vh)
        .rename("VV_minus_VH")
    )

    # ========================================
    # 7. FINAL 10-LAYER ML STACK
    # ========================================

    stacked_image = (
        s2_median
        .select(["B4", "B3", "B2"])
        .addBands(ndvi)
        .addBands(evi)
        .addBands(nbr)
        .addBands(
            s1_median.select(["VV", "VH"])
        )
        .addBands(vv_vh_ratio)
        .addBands(vv_minus_vh)
        .select(FINAL_BAND_ORDER)
        .clip(selected_area)
        .toFloat()
    )

    # ========================================
    # 8. RGB WEBSITE PREVIEW
    # ========================================

    try:
        s2_preview_median = (
            s2_clean
            .median()
            .setDefaultProjection(
                s2_preview_projection
            )
            .clip(preview_region)
        )

        s1_preview_median = (
            s1_collection
            .median()
            .clip(preview_region)
        )

        rgb_preview_image = (
            s2_preview_median
            .select(["B4", "B3", "B2"])
            .clip(preview_region)
            .resample("bicubic")
        )

        b4_preview_image = (
            s2_preview_median
            .select("B4")
            .clip(preview_region)
        )
        b3_preview_image = (
            s2_preview_median
            .select("B3")
            .clip(preview_region)
        )
        b2_preview_image = (
            s2_preview_median
            .select("B2")
            .clip(preview_region)
        )

        ndvi_preview_image = (
            s2_preview_median
            .normalizedDifference(["B8", "B4"])
            .rename("NDVI")
            .clip(preview_region)
        )

        evi_preview_image = (
            s2_preview_median
            .expression(
                (
                    "2.5 * ((NIR - RED) / "
                    "(NIR + 6 * RED - "
                    "7.5 * BLUE + 1))"
                ),
                {
                    "NIR": s2_preview_median.select("B8").divide(10000),
                    "RED": s2_preview_median.select("B4").divide(10000),
                    "BLUE": s2_preview_median.select("B2").divide(10000)
                }
            )
            .rename("EVI")
            .clip(preview_region)
        )

        nbr_preview_image = (
            s2_preview_median
            .normalizedDifference(["B8", "B12"])
            .rename("NBR")
            .clip(preview_region)
        )

        vv_preview_image = (
            s1_preview_median
            .select("VV")
            .clip(preview_region)
        )
        vh_preview_image = (
            s1_preview_median
            .select("VH")
            .clip(preview_region)
        )
        vv_vh_ratio_preview_image = (
            vv_preview_image
            .divide(vh_preview_image)
            .rename("VV_VH_ratio")
            .clip(preview_region)
        )
        vv_minus_vh_preview_image = (
            vv_preview_image
            .subtract(vh_preview_image)
            .rename("VV_minus_VH")
            .clip(preview_region)
        )

    except Exception as error:
        print(
            "Preview-only warning: buffered preview images "
            "could not be created. Using original ROI previews:",
            error
        )

        preview_bounds = None
        preview_region = selected_area

        rgb_preview_image = (
            s2_median
            .setDefaultProjection(
                s2_preview_projection
            )
            .select(["B4", "B3", "B2"])
            .resample("bicubic")
        )
        b4_preview_image = s2_median.select("B4")
        b3_preview_image = s2_median.select("B3")
        b2_preview_image = s2_median.select("B2")
        ndvi_preview_image = ndvi
        evi_preview_image = evi
        nbr_preview_image = nbr
        vv_preview_image = vv
        vh_preview_image = vh
        vv_vh_ratio_preview_image = vv_vh_ratio
        vv_minus_vh_preview_image = vv_minus_vh

    # ========================================
    # 8b. DYNAMIC RGB STRETCH
    # ========================================
    # A fixed 0-3000 stretch overexposes to solid white whenever a
    # scene's true reflectance range sits higher than that (bright
    # rooftops/pavement/sand, or a naturally brighter composite).
    # A single shared [min, max] is used for all three bands (rather
    # than stretching each band to its own independent range) so the
    # natural color balance between R/G/B is preserved instead of
    # being flattened into a desaturated gray image.

    rgb_vis_min = 0
    rgb_vis_max = 3000

    try:
        percentile_stats = (
            rgb_preview_image
            .select(["B4", "B3", "B2"])
            .reduceRegion(
                reducer=ee.Reducer.percentile([2, 98]),
                geometry=preview_region,
                scale=10,
                bestEffort=True,
                maxPixels=1e9
            )
            .getInfo()
        ) or {}

        lows = []
        highs = []

        for band in ("B4", "B3", "B2"):
            low = percentile_stats.get(f"{band}_p2")
            high = percentile_stats.get(f"{band}_p98")

            if isinstance(low, (int, float)):
                lows.append(low)
            if isinstance(high, (int, float)):
                highs.append(high)

        if lows and highs and (min(highs) - min(lows) > 1e-6):
            rgb_vis_min = min(lows)
            rgb_vis_max = max(highs)

    except Exception as error:
        print(
            "Preview-only warning: could not compute a dynamic "
            "RGB stretch, using the fixed 0-3000 fallback:",
            error
        )

    preview_url = None
    preview_dimensions = 2048

    try:
        preview_url = rgb_preview_image.getThumbURL({
            "region": preview_region,
            "dimensions": preview_dimensions,
            "format": "png",
            "bands": ["B4", "B3", "B2"],
            "min": rgb_vis_min,
            "max": rgb_vis_max,
            "gamma": 1.1
        })

    except Exception as error:
        print(
            "Preview-only warning: 2048 px RGB thumbnail "
            "could not be generated. Retrying at 1280 px:",
            error
        )

        preview_dimensions = 1280

        try:
            preview_url = rgb_preview_image.getThumbURL({
                "region": preview_region,
                "dimensions": preview_dimensions,
                "format": "png",
                "bands": ["B4", "B3", "B2"],
                "min": rgb_vis_min,
                "max": rgb_vis_max,
                "gamma": 1.1
            })

        except Exception as fallback_error:
            preview_dimensions = None

            print(
                "Preview-only warning: RGB thumbnail could "
                "not be generated. The export is unaffected:",
                fallback_error
            )

    grayscale_palette = [
        "000000",
        "FFFFFF"
    ]
    vegetation_palette = [
        "5B0A0A",
        "D73027",
        "FEE08B",
        "A6D96A",
        "1A9850",
        "00441B"
    ]
    burn_palette = [
        "7F0000",
        "D73027",
        "FDAE61",
        "FFFFBF",
        "A6D96A",
        "1A9850",
        "006837"
    ]
    radar_feature_palette = [
        "313695",
        "74ADD1",
        "FFFFBF",
        "F46D43",
        "A50026"
    ]

    layer_preview_definitions = {
        "RGB": {
            "name": "RGB",
            "type": "composite",
            "image": rgb_preview_image,
            "visualization": {
                "bands": ["B4", "B3", "B2"],
                "min": rgb_vis_min,
                "max": rgb_vis_max,
                "gamma": 1.1
            }
        },
        "B4": {
            "name": "B4",
            "type": "spectral band",
            "image": b4_preview_image,
            "visualization": {
                "min": 0,
                "max": 3000,
                "palette": grayscale_palette
            }
        },
        "B3": {
            "name": "B3",
            "type": "spectral band",
            "image": b3_preview_image,
            "visualization": {
                "min": 0,
                "max": 3000,
                "palette": grayscale_palette
            }
        },
        "B2": {
            "name": "B2",
            "type": "spectral band",
            "image": b2_preview_image,
            "visualization": {
                "min": 0,
                "max": 3000,
                "palette": grayscale_palette
            }
        },
        "NDVI": {
            "name": "NDVI",
            "type": "index",
            "image": ndvi_preview_image,
            "visualization": {
                "min": -1,
                "max": 1,
                "palette": vegetation_palette
            }
        },
        "EVI": {
            "name": "EVI",
            "type": "index",
            "image": evi_preview_image,
            "visualization": {
                "min": -1,
                "max": 1,
                "palette": vegetation_palette
            }
        },
        "NBR": {
            "name": "NBR",
            "type": "index",
            "image": nbr_preview_image,
            "visualization": {
                "min": -1,
                "max": 1,
                "palette": burn_palette
            }
        },
        "VV": {
            "name": "VV",
            "type": "radar band",
            "image": vv_preview_image,
            "visualization": {
                "min": -25,
                "max": 5,
                "palette": grayscale_palette
            }
        },
        "VH": {
            "name": "VH",
            "type": "radar band",
            "image": vh_preview_image,
            "visualization": {
                "min": -30,
                "max": 0,
                "palette": grayscale_palette
            }
        },
        "VV_VH_ratio": {
            "name": "VV_VH_ratio",
            "type": "radar feature",
            "image": vv_vh_ratio_preview_image,
            "visualization": {
                "min": -2,
                "max": 4,
                "palette": radar_feature_palette
            }
        },
        "VV_minus_VH": {
            "name": "VV_minus_VH",
            "type": "radar feature",
            "image": vv_minus_vh_preview_image,
            "visualization": {
                "min": -10,
                "max": 20,
                "palette": radar_feature_palette
            }
        }
    }

    # ========================================
    # 9. EXPORT FILE NAME
    # ========================================

    current_time = datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    )

    file_name = (
        f"S1_S2_ML_10Band_{current_time}"
    )

    # ========================================
    # 10. EXPORT DESTINATIONS
    # ========================================

    drive_task = None
    drive_task_id = None
    drive_status = None
    download_url = None
    local_download_error = None

    if export_destination in {"drive", "both"}:
        drive_task = ee.batch.Export.image.toDrive(
            image=stacked_image,
            description=file_name,
            folder=drive_folder,
            fileNamePrefix=file_name,
            region=selected_area,
            scale=10,
            crs="EPSG:4326",
            fileFormat="GeoTIFF",
            maxPixels=1e13,
            formatOptions={
                "cloudOptimized": True
            }
        )

        drive_task.start()

        drive_task_id = drive_task.id
        drive_status = drive_task.status().get(
            "state",
            "READY"
        )

    if export_destination in {"local", "both"}:
        try:
            download_url = stacked_image.getDownloadURL({
                "name": file_name,
                "scale": 10,
                "crs": "EPSG:4326",
                "region": selected_area,
                "filePerBand": False,
                "format": "GEO_TIFF"
            })

            if not download_url:
                raise RuntimeError(
                    "Earth Engine did not return a download URL."
                )

        except Exception as error:
            local_download_error = (
                "The selected area is too large for direct "
                "download. Please select a smaller area or use "
                "Google Drive export."
            )

            print("Local download URL error:", error)

            if export_destination == "local":
                raise ValueError(
                    local_download_error
                ) from error

    layer_previews = {}

    for layer_key, layer_definition in (
        layer_preview_definitions.items()
    ):
        try:
            layer_previews[layer_key] = {
                "name": layer_definition["name"],
                "type": layer_definition["type"],
                "tile_url": create_layer_tile_url(
                    layer_definition["image"],
                    layer_definition["visualization"]
                )
            }

        except Exception as error:
            print(
                f"Could not create {layer_key} preview:",
                error
            )

    # ========================================
    # 11. TERMINAL OUTPUT
    # ========================================

    print("\nS1 + S2 ML-ready processing completed!")
    print("Export destination:", export_destination)
    print("Drive task ID:", drive_task_id)
    print("Drive status:", drive_status)
    print(
        "Local download URL generated:",
        bool(download_url)
    )
    if local_download_error:
        print(
            "Local download error:",
            local_download_error
        )
    print("Sentinel-2 images found:", s2_image_count)
    print("Sentinel-1 images found:", s1_image_count)
    print(
        "Total images used:",
        s1_image_count + s2_image_count
    )
    print("Start date:", start_date)
    print("End date:", end_date)
    print("Days covered:", days_covered)
    print("Cloud limit:", cloud_percentage)
    print("Preview URL:", preview_url)
    print("Export type: S1 + S2 ML-ready GeoTIFF")
    print("Band count:", len(FINAL_BAND_ORDER))
    print(
        "Exported bands:",
        ", ".join(FINAL_BAND_ORDER)
    )
    print("File name:", f"{file_name}.tif")

    # ========================================
    # 12. RESPONSE
    # ========================================

    return {
        "task": drive_task,
        "task_id": drive_task_id,
        "status": drive_status or "DOWNLOAD_READY",
        "export_destination": export_destination,
        "download_url": download_url,
        "local_download_error": local_download_error,

        # Existing frontend compatibility
        "image_count": s2_image_count,
        "product_id": "S1_S2_MEDIAN_COMPOSITE",
        "acquisition_date": (
            f"{start_date} to {end_date}"
        ),
        "cloud_percentage": cloud_percentage,

        # Preview
        "preview_url": preview_url,
        "preview_dimensions": preview_dimensions,
        "layer_previews": layer_previews,
        "preview_bounds": preview_bounds,
        "preview_buffer_meters": PREVIEW_BUFFER_METERS,
        "preview_resolution_note": PREVIEW_RESOLUTION_NOTE,

        # Data quality (coverage of this specific date range/AOI)
        "quality_flag": quality_flag,
        "quality_warnings": quality_warnings,
        "missing_percentage": quality_metrics["missing_percentage"],

        # Satellite acquisition summary
        "processing_method": (
            "Cloud-Masked Median Composite"
        ),
        "composite_type": "Custom-Period Median Composite",
        "days_covered": days_covered,
        "cloud_threshold": cloud_percentage,
        "resolution": "10 m",
        "coordinate_system": "EPSG:4326",
        "output_format": "GeoTIFF",
        "bands": FINAL_BAND_ORDER,
        "sentinel1_image_count": s1_image_count,
        "sentinel2_image_count": s2_image_count,
        "total_images_used": (
            s1_image_count + s2_image_count
        ),
        "sentinel1_dates": sentinel1_dates,
        "sentinel2_dates": sentinel2_dates,
        "average_scene_cloud": format_scene_cloud(
            "average_scene_cloud"
        ),
        "best_scene_cloud": format_scene_cloud(
            "best_scene_cloud"
        ),
        "worst_scene_cloud": format_scene_cloud(
            "worst_scene_cloud"
        ),
        "images_passed_filter": s2_image_count,
        "images_rejected": max(
            source_s2_image_count - s2_image_count,
            0
        ),

        # Dataset information
        "s1_image_count": s1_image_count,
        "s2_image_count": s2_image_count,
        "band_count": len(FINAL_BAND_ORDER),
        "exported_bands": FINAL_BAND_ORDER,
        "export_type": (
            "S1 + S2 ML-ready 10-band GeoTIFF"
        ),

        # Export information
        "file_name": f"{file_name}.tif",
        "drive_folder": (
            drive_folder
            if export_destination in {"drive", "both"}
            else None
        )
    }


# =============================================
# CHANGE DETECTION — QUALITY FLAGS
# =============================================


def compute_quality_flag(
    s2_count,
    s1_count,
    average_cloud,
    missing_percentage
):
    s2_count = int(s2_count or 0)
    s1_count = int(s1_count or 0)

    try:
        average_cloud = float(average_cloud)
    except (TypeError, ValueError):
        average_cloud = 100

    try:
        missing_percentage = float(
            missing_percentage
        )
    except (TypeError, ValueError):
        missing_percentage = 100

    if s2_count == 0 or s1_count == 0:
        return "WEAK"

    if (
        s2_count >= 3 and
        s1_count >= 3 and
        average_cloud <= 20 and
        missing_percentage <= 10
    ):
        return "GOOD"

    if (
        average_cloud <= 50 and
        missing_percentage <= 35
    ):
        return "FAIR"

    return "WEAK"


def get_period_quality_metrics(
    sentinel2_collection,
    sentinel2_composite,
    selected_area
):
    pixel_area = ee.Image.pixelArea()
    valid_mask = (
        sentinel2_composite
        .select("B4")
        .mask()
        .unmask(0)
    )

    area_statistics = ee.Dictionary(
        pixel_area
        .rename("total_area")
        .addBands(
            pixel_area
            .multiply(valid_mask)
            .rename("valid_area")
        )
        .reduceRegion(
            reducer=ee.Reducer.sum(),
            geometry=selected_area,
            scale=10,
            maxPixels=1e13,
            bestEffort=True
        )
    )

    total_area = ee.Number(
        area_statistics.get("total_area", 0)
    )
    valid_area = ee.Number(
        area_statistics.get("valid_area", 0)
    )

    missing_percentage = ee.Number(
        ee.Algorithms.If(
            total_area.gt(0),
            ee.Number(100).subtract(
                valid_area
                .divide(total_area)
                .multiply(100)
            ),
            100
        )
    ).max(0).min(100)

    metrics = ee.Dictionary({
        "average_cloud": sentinel2_collection.aggregate_mean(
            "CLOUDY_PIXEL_PERCENTAGE"
        ),
        "best_cloud": sentinel2_collection.aggregate_min(
            "CLOUDY_PIXEL_PERCENTAGE"
        ),
        "worst_cloud": sentinel2_collection.aggregate_max(
            "CLOUDY_PIXEL_PERCENTAGE"
        ),
        "missing_percentage": missing_percentage
    }).getInfo()

    def get_metric(name, fallback=0):
        try:
            return round(
                float(metrics.get(name, fallback)),
                2
            )
        except (TypeError, ValueError):
            return float(fallback)

    return {
        "average_cloud": get_metric(
            "average_cloud", 100
        ),
        "best_cloud": get_metric(
            "best_cloud", 100
        ),
        "worst_cloud": get_metric(
            "worst_cloud", 100
        ),
        "missing_percentage": get_metric(
            "missing_percentage", 100
        )
    }


def build_quality_warnings(
    period_label,
    s2_count,
    s1_count,
    quality_metrics,
    quality_flag
):
    warnings = []

    if int(s2_count) < 3:
        warnings.append(
            f"{period_label} has fewer than 3 "
            "Sentinel-2 scenes."
        )

    if int(s1_count) < 3:
        warnings.append(
            f"{period_label} has fewer than 3 "
            "Sentinel-1 scenes."
        )

    if quality_metrics["average_cloud"] > 20:
        warnings.append(
            f"{period_label} average scene cloud is "
            f"{quality_metrics['average_cloud']:.2f}%."
        )

    if quality_metrics["missing_percentage"] > 10:
        warnings.append(
            f"{period_label} optical composite has "
            f"{quality_metrics['missing_percentage']:.2f}% "
            "missing coverage."
        )

    if quality_flag == "WEAK":
        warnings.append(
            f"{period_label} quality is WEAK. Widen the "
            "date range or adjust the cloud threshold "
            "before downstream comparison."
        )

    return warnings


def generate_period_metadata(
    period_label,
    start_date,
    end_date,
    s2_count,
    s1_count,
    sentinel2_dates,
    sentinel1_dates,
    cloud_threshold,
    quality_metrics,
    quality_flag,
    warnings,
    file_name
):
    return {
        "period": period_label,
        "start_date": start_date,
        "end_date": end_date,
        "date_range": {
            "start": start_date,
            "end": end_date
        },
        "sentinel2_images": int(s2_count),
        "sentinel1_images": int(s1_count),
        "sentinel2_image_count": int(s2_count),
        "sentinel1_image_count": int(s1_count),
        "total_images_used": int(s2_count + s1_count),
        "average_cloud": quality_metrics[
            "average_cloud"
        ],
        "best_cloud": quality_metrics["best_cloud"],
        "worst_cloud": quality_metrics["worst_cloud"],
        "missing_percentage": quality_metrics[
            "missing_percentage"
        ],
        "quality_flag": quality_flag,
        "warnings": list(warnings),
        "cloud_threshold": cloud_threshold,
        "bands": list(FINAL_BAND_ORDER),
        "band_count": len(FINAL_BAND_ORDER),
        "file": file_name,
        "processing_method": (
            "Cloud-Masked Median Composite"
        ),
        "resolution": "10 m",
        "coordinate_system": "EPSG:4326",
        "output_format": "GeoTIFF",
        "acquisition_dates": {
            "sentinel2": list(sentinel2_dates or []),
            "sentinel1": list(sentinel1_dates or [])
        }
    }


# =============================================
# CHANGE DETECTION — DUAL PERIOD EXPORT
# =============================================


def start_change_detection_export(
    coordinates,
    a_start,
    a_end,
    b_start,
    b_end,
    cloud_percentage=20,
    export_destination="drive"
):
    validate_coordinates(coordinates)

    allowed_destinations = {
        "drive", "local", "both"
    }

    if (
        not isinstance(export_destination, str) or
        export_destination not in allowed_destinations
    ):
        raise ValueError(
            "Export destination must be drive, "
            "local, or both."
        )

    if not a_start or not a_end:
        raise ValueError(
            "Period A start and end dates required."
        )

    if not b_start or not b_end:
        raise ValueError(
            "Period B start and end dates required."
        )

    try:
        a_start_obj = datetime.strptime(
            a_start, "%Y-%m-%d"
        )
        a_end_obj = datetime.strptime(
            a_end, "%Y-%m-%d"
        )
        b_start_obj = datetime.strptime(
            b_start, "%Y-%m-%d"
        )
        b_end_obj = datetime.strptime(
            b_end, "%Y-%m-%d"
        )
    except ValueError:
        raise ValueError(
            "Date format must be YYYY-MM-DD."
        )

    if a_start_obj > a_end_obj:
        raise ValueError(
            "Period A end date must be on or after "
            "start date."
        )

    if b_start_obj > b_end_obj:
        raise ValueError(
            "Period B end date must be on or after "
            "start date."
        )

    if a_end_obj >= b_start_obj:
        raise ValueError(
            "Period A must end before Period B starts."
        )

    try:
        cloud_percentage = float(cloud_percentage)
    except (TypeError, ValueError):
        raise ValueError(
            "Cloud percentage must be a number."
        )

    if cloud_percentage < 0 or cloud_percentage > 100:
        raise ValueError(
            "Cloud percentage must be 0 to 100."
        )

    polygon_coordinates = close_polygon(coordinates)

    selected_area = ee.Geometry.Polygon(
        [polygon_coordinates],
        proj=None,
        geodesic=False
    )

    a_end_exclusive = (
        a_end_obj + timedelta(days=1)
    ).strftime("%Y-%m-%d")

    b_end_exclusive = (
        b_end_obj + timedelta(days=1)
    ).strftime("%Y-%m-%d")

    # =========================
    # PROCESS PERIOD A (BEFORE)
    # =========================

    a_s2 = (
        ee.ImageCollection(
            "COPERNICUS/S2_SR_HARMONIZED"
        )
        .filterBounds(selected_area)
        .filterDate(a_start, a_end_exclusive)
        .filter(
            ee.Filter.lte(
                "CLOUDY_PIXEL_PERCENTAGE",
                cloud_percentage
            )
        )
    )

    (
        a_s2_count,
        a_s2_dates
    ) = get_collection_acquisition_metadata(a_s2)

    if a_s2_count == 0:
        raise ValueError(
            "No Sentinel-2 images found for Period A "
            "(Before) with the given area, dates, and "
            "cloud limit."
        )

    a_s2_clean = a_s2.map(mask_sentinel2)
    a_s2_median = (
        a_s2_clean.median().clip(selected_area)
    )

    a_ndvi = (
        a_s2_median
        .normalizedDifference(["B8", "B4"])
        .rename("NDVI")
    )
    a_evi = (
        a_s2_median
        .expression(
            (
                "2.5 * ((NIR - RED) / "
                "(NIR + 6 * RED - "
                "7.5 * BLUE + 1))"
            ),
            {
                "NIR": a_s2_median.select("B8").divide(10000),
                "RED": a_s2_median.select("B4").divide(10000),
                "BLUE": a_s2_median.select("B2").divide(10000)
            }
        )
        .rename("EVI")
    )
    a_nbr = (
        a_s2_median
        .normalizedDifference(["B8", "B12"])
        .rename("NBR")
    )

    a_s1 = (
        ee.ImageCollection("COPERNICUS/S1_GRD")
        .filterBounds(selected_area)
        .filterDate(a_start, a_end_exclusive)
        .filter(
            ee.Filter.eq("instrumentMode", "IW")
        )
        .filter(
            ee.Filter.listContains(
                "transmitterReceiverPolarisation",
                "VV"
            )
        )
        .filter(
            ee.Filter.listContains(
                "transmitterReceiverPolarisation",
                "VH"
            )
        )
        .select(["VV", "VH"])
    )

    (
        a_s1_count,
        a_s1_dates
    ) = get_collection_acquisition_metadata(a_s1)

    if a_s1_count == 0:
        raise ValueError(
            "No Sentinel-1 VV/VH images found for "
            "Period A (Before)."
        )

    a_s1_median = (
        a_s1.median().clip(selected_area)
    )

    a_vv = a_s1_median.select("VV")
    a_vh = a_s1_median.select("VH")
    a_vv_vh_ratio = (
        a_vv.divide(a_vh).rename("VV_VH_ratio")
    )
    a_vv_minus_vh = (
        a_vv.subtract(a_vh).rename("VV_minus_VH")
    )

    a_stack = (
        a_s2_median
        .select(["B4", "B3", "B2"])
        .addBands(a_ndvi)
        .addBands(a_evi)
        .addBands(a_nbr)
        .addBands(a_s1_median.select(["VV", "VH"]))
        .addBands(a_vv_vh_ratio)
        .addBands(a_vv_minus_vh)
        .select(FINAL_BAND_ORDER)
        .clip(selected_area)
        .toFloat()
    )

    # ==========================
    # PROCESS PERIOD B (AFTER)
    # ==========================

    b_s2 = (
        ee.ImageCollection(
            "COPERNICUS/S2_SR_HARMONIZED"
        )
        .filterBounds(selected_area)
        .filterDate(b_start, b_end_exclusive)
        .filter(
            ee.Filter.lte(
                "CLOUDY_PIXEL_PERCENTAGE",
                cloud_percentage
            )
        )
    )

    (
        b_s2_count,
        b_s2_dates
    ) = get_collection_acquisition_metadata(b_s2)

    if b_s2_count == 0:
        raise ValueError(
            "No Sentinel-2 images found for Period B "
            "(After) with the given area, dates, and "
            "cloud limit."
        )

    b_s2_clean = b_s2.map(mask_sentinel2)
    b_s2_median = (
        b_s2_clean.median().clip(selected_area)
    )

    b_ndvi = (
        b_s2_median
        .normalizedDifference(["B8", "B4"])
        .rename("NDVI")
    )
    b_evi = (
        b_s2_median
        .expression(
            (
                "2.5 * ((NIR - RED) / "
                "(NIR + 6 * RED - "
                "7.5 * BLUE + 1))"
            ),
            {
                "NIR": b_s2_median.select("B8").divide(10000),
                "RED": b_s2_median.select("B4").divide(10000),
                "BLUE": b_s2_median.select("B2").divide(10000)
            }
        )
        .rename("EVI")
    )
    b_nbr = (
        b_s2_median
        .normalizedDifference(["B8", "B12"])
        .rename("NBR")
    )

    b_s1 = (
        ee.ImageCollection("COPERNICUS/S1_GRD")
        .filterBounds(selected_area)
        .filterDate(b_start, b_end_exclusive)
        .filter(
            ee.Filter.eq("instrumentMode", "IW")
        )
        .filter(
            ee.Filter.listContains(
                "transmitterReceiverPolarisation",
                "VV"
            )
        )
        .filter(
            ee.Filter.listContains(
                "transmitterReceiverPolarisation",
                "VH"
            )
        )
        .select(["VV", "VH"])
    )

    (
        b_s1_count,
        b_s1_dates
    ) = get_collection_acquisition_metadata(b_s1)

    if b_s1_count == 0:
        raise ValueError(
            "No Sentinel-1 VV/VH images found for "
            "Period B (After)."
        )

    b_s1_median = (
        b_s1.median().clip(selected_area)
    )

    b_vv = b_s1_median.select("VV")
    b_vh = b_s1_median.select("VH")
    b_vv_vh_ratio = (
        b_vv.divide(b_vh).rename("VV_VH_ratio")
    )
    b_vv_minus_vh = (
        b_vv.subtract(b_vh).rename("VV_minus_VH")
    )

    b_stack = (
        b_s2_median
        .select(["B4", "B3", "B2"])
        .addBands(b_ndvi)
        .addBands(b_evi)
        .addBands(b_nbr)
        .addBands(b_s1_median.select(["VV", "VH"]))
        .addBands(b_vv_vh_ratio)
        .addBands(b_vv_minus_vh)
        .select(FINAL_BAND_ORDER)
        .clip(selected_area)
        .toFloat()
    )

    # ==========================
    # QUALITY FLAGS
    # ==========================

    a_quality_metrics = get_period_quality_metrics(
        a_s2,
        a_s2_median,
        selected_area
    )
    b_quality_metrics = get_period_quality_metrics(
        b_s2,
        b_s2_median,
        selected_area
    )

    a_quality = compute_quality_flag(
        a_s2_count,
        a_s1_count,
        a_quality_metrics["average_cloud"],
        a_quality_metrics["missing_percentage"]
    )
    b_quality = compute_quality_flag(
        b_s2_count,
        b_s1_count,
        b_quality_metrics["average_cloud"],
        b_quality_metrics["missing_percentage"]
    )

    period_a_warnings = build_quality_warnings(
        "Period A (Before)",
        a_s2_count,
        a_s1_count,
        a_quality_metrics,
        a_quality
    )
    period_b_warnings = build_quality_warnings(
        "Period B (After)",
        b_s2_count,
        b_s1_count,
        b_quality_metrics,
        b_quality
    )
    quality_warnings = (
        period_a_warnings + period_b_warnings
    )

    # ==========================
    # METADATA & MANIFEST
    # ==========================

    current_time = datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    )

    before_filename = (
        f"before_10band_{current_time}"
    )
    after_filename = (
        f"after_10band_{current_time}"
    )

    period_a_metadata = generate_period_metadata(
        "Before",
        a_start,
        a_end,
        a_s2_count,
        a_s1_count,
        a_s2_dates,
        a_s1_dates,
        cloud_percentage,
        a_quality_metrics,
        a_quality,
        period_a_warnings,
        f"{before_filename}.tif"
    )

    period_b_metadata = generate_period_metadata(
        "After",
        b_start,
        b_end,
        b_s2_count,
        b_s1_count,
        b_s2_dates,
        b_s1_dates,
        cloud_percentage,
        b_quality_metrics,
        b_quality,
        period_b_warnings,
        f"{after_filename}.tif"
    )

    comparison_ready = (
        a_quality != "WEAK" and
        b_quality != "WEAK"
    )

    manifest = {
        "processing_mode": "change_detection",
        "roi_same": True,
        "resolution_same": True,
        "projection_same": True,
        "band_order_same": True,
        "processing_workflow_same": True,
        "comparison_ready": comparison_ready,
        "roi_coordinates": polygon_coordinates,
        "resolution": "10 m",
        "coordinate_system": "EPSG:4326",
        "band_order": list(FINAL_BAND_ORDER),
        "band_count": len(FINAL_BAND_ORDER),
        "output_structure": {
            "root": "Change_Detection_Dataset",
            "period_a": {
                "directory": "Period_A_Before",
                "geotiff": f"{before_filename}.tif",
                "metadata": "before_metadata.json"
            },
            "period_b": {
                "directory": "Period_B_After",
                "geotiff": f"{after_filename}.tif",
                "metadata": "after_metadata.json"
            },
            "manifest": "comparison_manifest.json"
        },
        "period_a": {
            "label": "Period_A_Before",
            "date_range": {
                "start": a_start,
                "end": a_end
            },
            "quality_flag": a_quality,
            "sentinel2_images": a_s2_count,
            "sentinel1_images": a_s1_count,
            "average_cloud": a_quality_metrics[
                "average_cloud"
            ],
            "missing_percentage": a_quality_metrics[
                "missing_percentage"
            ],
            "file": (
                f"Period_A_Before/"
                f"{before_filename}.tif"
            ),
            "metadata_file": (
                "Period_A_Before/"
                "before_metadata.json"
            )
        },
        "period_b": {
            "label": "Period_B_After",
            "date_range": {
                "start": b_start,
                "end": b_end
            },
            "quality_flag": b_quality,
            "sentinel2_images": b_s2_count,
            "sentinel1_images": b_s1_count,
            "average_cloud": b_quality_metrics[
                "average_cloud"
            ],
            "missing_percentage": b_quality_metrics[
                "missing_percentage"
            ],
            "file": (
                f"Period_B_After/"
                f"{after_filename}.tif"
            ),
            "metadata_file": (
                "Period_B_After/"
                "after_metadata.json"
            )
        },
        "quality_warnings": quality_warnings,
        "export_destination": export_destination,
        "drive_folder": (
            CHANGE_DETECTION_DRIVE_FOLDER
        ),
        "before_file_name": f"{before_filename}.tif",
        "after_file_name": f"{after_filename}.tif",
        "manifest_file": "comparison_manifest.json"
    }

    # ==========================
    # EXPORTS
    # ==========================

    drive_task_a = None
    drive_task_b = None
    drive_task_a_id = None
    drive_task_b_id = None
    drive_status_a = None
    drive_status_b = None
    before_download_url = None
    after_download_url = None
    local_download_error = None

    if export_destination in {"drive", "both"}:
        drive_task_a = ee.batch.Export.image.toDrive(
            image=a_stack,
            description=before_filename,
            folder=CHANGE_DETECTION_DRIVE_FOLDER,
            fileNamePrefix=before_filename,
            region=selected_area,
            scale=10,
            crs="EPSG:4326",
            fileFormat="GeoTIFF",
            maxPixels=1e13,
            formatOptions={
                "cloudOptimized": True
            }
        )
        drive_task_a.start()
        drive_task_a_id = drive_task_a.id
        drive_status_a = (
            drive_task_a.status().get("state", "READY")
        )

        drive_task_b = ee.batch.Export.image.toDrive(
            image=b_stack,
            description=after_filename,
            folder=CHANGE_DETECTION_DRIVE_FOLDER,
            fileNamePrefix=after_filename,
            region=selected_area,
            scale=10,
            crs="EPSG:4326",
            fileFormat="GeoTIFF",
            maxPixels=1e13,
            formatOptions={
                "cloudOptimized": True
            }
        )
        drive_task_b.start()
        drive_task_b_id = drive_task_b.id
        drive_status_b = (
            drive_task_b.status().get("state", "READY")
        )

    if export_destination in {"local", "both"}:
        try:
            before_download_url = (
                a_stack.getDownloadURL({
                    "name": before_filename,
                    "scale": 10,
                    "crs": "EPSG:4326",
                    "region": selected_area,
                    "filePerBand": False,
                    "format": "GEO_TIFF"
                })
            )
            after_download_url = (
                b_stack.getDownloadURL({
                    "name": after_filename,
                    "scale": 10,
                    "crs": "EPSG:4326",
                    "region": selected_area,
                    "filePerBand": False,
                    "format": "GEO_TIFF"
                })
            )

            if (
                not before_download_url or
                not after_download_url
            ):
                raise RuntimeError(
                    "Earth Engine did not return both "
                    "comparison download URLs."
                )

        except Exception as error:
            local_download_error = (
                "Direct comparison downloads could not be "
                "prepared. Select a smaller ROI or use "
                "Google Drive export."
            )

            print(
                "Change detection local download error:",
                error
            )

            if export_destination == "local":
                raise ValueError(
                    local_download_error
                ) from error

    total_images = (
        a_s2_count + a_s1_count +
        b_s2_count + b_s1_count
    )

    print(
        "\nChange Detection dual-period export started!"
    )
    print("Before task ID:", drive_task_a_id)
    print("After task ID:", drive_task_b_id)
    print(
        "Period A images:",
        a_s2_count, "S2 +", a_s1_count, "S1"
    )
    print(
        "Period B images:",
        b_s2_count, "S2 +", b_s1_count, "S1"
    )
    print("Total images:", total_images)
    print("Period A quality:", a_quality)
    print("Period B quality:", b_quality)
    print("Quality warnings:", quality_warnings)

    # ==========================
    # RESPONSE
    # ==========================

    return {
        "before_task": drive_task_a,
        "after_task": drive_task_b,
        "processing_mode": "change_detection",
        "task_id": None,
        "before_task_id": drive_task_a_id,
        "after_task_id": drive_task_b_id,
        "before_task_status": drive_status_a,
        "after_task_status": drive_status_b,
        "status": (
            "EXPORTING"
            if drive_task_a_id and drive_task_b_id
            else "DOWNLOAD_READY"
        ),
        "export_destination": export_destination,
        "download_url": None,
        "before_download_url": before_download_url,
        "after_download_url": after_download_url,
        "local_download_error": local_download_error,

        # Quality
        "quality_flag_a": a_quality,
        "quality_flag_b": b_quality,
        "quality_warnings": quality_warnings,

        # Period metadata
        "period_a_metadata": period_a_metadata,
        "period_b_metadata": period_b_metadata,
        "manifest": manifest,
        "comparison_ready": comparison_ready,

        # Files
        "before_file_name": (
            f"{before_filename}.tif"
        ),
        "after_file_name": (
            f"{after_filename}.tif"
        ),
        "drive_folder": (
            CHANGE_DETECTION_DRIVE_FOLDER
            if export_destination in {"drive", "both"}
            else None
        ),

        # Single-period compat fields
        "image_count": total_images,
        "product_id": "CHANGE_DETECTION",
        "acquisition_date": (
            f"A: {a_start} to {a_end} / "
            f"B: {b_start} to {b_end}"
        ),
        "cloud_percentage": cloud_percentage,

        # Empty for frontend compat
        "preview_url": None,
        "preview_dimensions": None,
        "layer_previews": {},
        "preview_bounds": None,
        "preview_buffer_meters": None,
        "preview_resolution_note": None,

        "processing_method": (
            "Cloud-Masked Median Composite"
        ),
        "composite_type": (
            "Change Detection Dual Composite"
        ),
        "days_covered": (
            (a_end_obj - a_start_obj).days + 1 +
            (b_end_obj - b_start_obj).days + 1
        ),
        "cloud_threshold": cloud_percentage,
        "resolution": "10 m",
        "coordinate_system": "EPSG:4326",
        "output_format": "GeoTIFF",
        "bands": FINAL_BAND_ORDER,
        "sentinel1_image_count": (
            a_s1_count + b_s1_count
        ),
        "sentinel2_image_count": (
            a_s2_count + b_s2_count
        ),
        "total_images_used": total_images,
        "sentinel1_dates": (
            a_s1_dates + b_s1_dates
        ),
        "sentinel2_dates": (
            a_s2_dates + b_s2_dates
        ),
        "s1_image_count": (
            a_s1_count + b_s1_count
        ),
        "s2_image_count": (
            a_s2_count + b_s2_count
        ),
        "band_count": len(FINAL_BAND_ORDER),
        "exported_bands": FINAL_BAND_ORDER,
        "export_type": (
            "Change Detection — Dual 10-band GeoTIFF"
        ),
        "file_name": (
            f"Before: {before_filename}.tif / "
            f"After: {after_filename}.tif"
        )
    }
