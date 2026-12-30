# RoadGuard AI

**AI-Based Road Risk Prediction and Safety Alert System**

RoadGuard AI is a web-based road safety application that will help drivers identify potential road risks along their navigation routes.

> **Status: Stages 1–5 implemented; Stage 6 implemented but not yet verified on hardware.** Stage 6 adds camera-based road-damage detection (potholes, cracks, manholes), temporal confirmation, incident and hotspot storage and an admin-protected API. **Not implemented yet:** the driving-scene vehicle detector (YOLO26n/BDD100K and ByteTrack are not wired into this repo), HERE Traffic, accident-risk prediction, weather, voice alerts, automatic rerouting and turn-by-turn guidance. See *Future work*.

---

## Project overview

| Area | Implemented | Not implemented (later stages) |
|---|---|---|
| Backend API | FastAPI app; health, location search, route, ride and road-analysis endpoints; CORS; error handling | Risk-prediction endpoints |
| Database | SQLite via SQLAlchemy; `app_metadata` and `ride_sessions` (one active ride enforced) | Per-point GPS storage, risk records |
| Frontend | Dark, responsive UI: Leaflet map, search, GPS tracking, route, ride controls, analysis panel | Voice and visual safety alerts |
| Location and maps | OpenStreetMap tiles, Nominatim search, browser GPS, OSRM driving routes | Automatic rerouting, turn-by-turn guidance |
| Road analysis | Bends from route geometry; junctions and roundabouts from OpenStreetMap (Overpass) | HERE Traffic, risk scoring |
| Camera road damage | Front camera: pothole, crack and manhole detection (SafeVixAI YOLOv8n), temporal confirmation, incidents and hotspots | Vehicle detection and tracking (not yet wired in), calibrated hazard location, verification by real users |

## Technology stack

- **Backend:** Python 3.10+, FastAPI, Uvicorn, Pydantic, pydantic-settings
- **Database:** SQLite, SQLAlchemy 2.x
- **Frontend:** HTML5, CSS3, vanilla JavaScript ES modules (no build step, no framework)
- **Routing:** OSRM Route API (driving profile), GeoJSON geometry
- **Road data:** OpenStreetMap through the Overpass API (junction and roundabout tags only)
- **Map:** Leaflet 1.9.4 (loaded from unpkg with Subresource Integrity hashes), OpenStreetMap raster tiles
- **Geocoding:** OpenStreetMap Nominatim, called only from the backend
- **Outbound HTTP:** httpx
- **Camera and model (Stage 6, optional):** OpenCV, Ultralytics YOLO (CPU), huggingface_hub
- **Testing:** pytest, httpx

## Folder structure

```
RoadGuard_AI/
├── backend/
│   ├── app/
│   │   ├── main.py                  # FastAPI application factory and entry point
│   │   ├── config.py                # Settings loaded from environment / backend/.env
│   │   ├── api/
│   │   │   ├── health.py            # GET /api/health
│   │   │   ├── location.py          # GET /api/location/search          (Stage 2)
│   │   │   ├── routing.py           # POST /api/route/calculate         (Stage 3)
│   │   │   ├── rides.py             # /api/rides/*                      (Stage 3)
│   │   │   └── road_analysis.py     # POST /api/road-analysis/analyze   (Stage 4)
│   │   ├── database/
│   │   │   ├── connection.py        # Engine, sessions, initialisation, connectivity check
│   │   │   └── models.py            # AppMetadata and RideSession ORM models
│   │   └── services/
│   │       ├── location_service.py  # Nominatim client: validation, rate limit, cache
│   │       ├── routing_service.py   # OSRM client: lon,lat order, cache, error mapping
│   │       ├── ride_service.py      # Ride lifecycle: one active session at a time
│   │       ├── road_data_service.py # Overpass client: route bounding box only, cache
│   │       └── geometry_service.py  # Bend, junction and advisory logic (pure functions)
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── index.html                   # Leaflet CSS/JS (pinned SRI) and page layout
│   ├── css/style.css
│   ├── js/
│   │   ├── config.js                # Public settings: API URL, map view, GPS and timing values
│   │   ├── api.js                   # Backend client: health, search, route, rides, analysis
│   │   ├── map.js                   # Leaflet map: tiles, markers, route and analysis layers
│   │   ├── search.js                # Search box, debounce, results, destination selection
│   │   ├── gps.js                   # watchPosition wrapper, one marker and accuracy circle, follow mode
│   │   ├── route.js                 # Route calculation from GPS position to destination
│   │   ├── ride.js                  # Start, end and cancel ride controls
│   │   ├── analysis.js              # Road analysis, feature list, show/hide layer
│   │   └── app.js                   # Entry point: wires controllers and health indicator
│   └── assets/
├── models/                          # Reserved for ML model files (later stages)
├── data/                            # Local SQLite database lives here (git-ignored)
├── tests/
│   ├── conftest.py
│   ├── test_stage1.py
│   ├── test_stage2_location.py
│   ├── test_stage3_routing_rides.py
│   ├── test_stage4_geometry.py
│   ├── test_stage5_traffic.py
│   └── test_stage6_road_damage.py
├── .gitignore
└── README.md
```

## Installation

Requirements: Python 3.10 or newer.

```bash
git clone <repository-url> RoadGuard_AI
cd RoadGuard_AI

# Create and activate a virtual environment
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

# Install pinned dependencies
pip install -r backend/requirements.txt
```

## Environment configuration

Copy the example file and edit it if needed:

```bash
cp backend/.env.example backend/.env
```

| Variable | Default | Purpose |
|---|---|---|
| `APP_ENV` | `development` | `development`, `testing` or `production`. In `production` the `/docs`, `/redoc` and `/openapi.json` pages are disabled. |
| `DATABASE_PATH` | `data/roadguard.db` | SQLite file. Relative paths are resolved from the project root. |
| `CORS_ORIGINS` | `http://localhost:5500,http://127.0.0.1:5500` | Comma-separated origins allowed to call the API from a browser. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. |
| `NOMINATIM_BASE_URL` | `https://nominatim.openstreetmap.org` | Geocoding server. Must start with `http://` or `https://`. |
| `NOMINATIM_USER_AGENT` | `RoadGuardAI/0.2.0 (final-year project)` | Sent with every Nominatim request. Required by the usage policy. Must not be empty. |
| `NOMINATIM_CONTACT_EMAIL` | *(empty)* | Optional contact address sent as the `email` parameter, so the operator can be reached about heavy use. |
| `NOMINATIM_TIMEOUT_SECONDS` | `8` | Upstream timeout, between 0 and 30 seconds. |
| `NOMINATIM_MIN_INTERVAL_SECONDS` | `1.0` | Minimum gap between upstream requests. Keep at `1.0` for the public server. |
| `LOCATION_CACHE_TTL_SECONDS` | `600` | How long a search result stays in memory. `0` disables the cache. |
| `LOCATION_CACHE_MAX_ENTRIES` | `128` | Maximum cached queries. Least recently used entries are evicted first. |
| `OSRM_BASE_URL` | `https://router.project-osrm.org` | OSRM server. Must start with `http://` or `https://`. See *External service limitations*. |
| `OSRM_PROFILE` | `driving` | OSRM profile name (lower-case letters only). |
| `OSRM_TIMEOUT_SECONDS` | `10` | Upstream timeout for route requests, between 0 and 30 seconds. |
| `ROUTE_CACHE_TTL_SECONDS` | `300` | How long a calculated route is kept in memory. `0` disables the cache. |
| `ROUTE_CACHE_MAX_ENTRIES` | `64` | Maximum cached routes. |
| `OVERPASS_URL` | `https://overpass-api.de/api/interpreter` | Overpass endpoint for road data. |
| `OVERPASS_TIMEOUT_SECONDS` | `20` | Timeout for road-data requests, between 0 and 60 seconds. |
| `ROAD_CACHE_TTL_SECONDS` | `600` | How long road data for an area is kept in memory. |
| `ROAD_CACHE_MAX_ENTRIES` | `32` | Maximum cached road-data areas. |
| `GEOMETRY_SHARP_BEND_DEG` | `60` | Turning angle at or above which a bend is **HIGH**. |
| `TOMTOM_API_KEY` | *(empty)* | Optional. TomTom API key for live traffic. Blank disables traffic; the rest of the app works. Keep it in `backend/.env` only. |
| `TOMTOM_BASE_URL` | `https://api.tomtom.com` | TomTom API base URL. Must be `https://`. |
| `TOMTOM_TIMEOUT_SECONDS` | `8` | Timeout for each TomTom request. |
| `TRAFFIC_CACHE_TTL_SECONDS` | `120` | How long a traffic result for the same route is reused. |
| `TRAFFIC_CACHE_MAX_ENTRIES` | `64` | Maximum cached traffic results. |
| `TRAFFIC_SAMPLE_COUNT` | `12` | Points along the route where speed is sampled. |
| `GEOMETRY_BEND_DEG` | `30` | Turning angle at or above which a bend is **MEDIUM**. Must not exceed the sharp value. |
| `GEOMETRY_MIN_BEND_SPAN_M` | `25` | Distance over which a turn is measured. Keeps GPS jitter from counting as a bend. |
| `GEOMETRY_JUNCTION_MATCH_M` | `30` | How close a junction must be to the route to be reported. |

`backend/.env` is git-ignored. Settings are read from real environment variables first, then from `backend/.env`. No API keys are needed: Nominatim and OpenStreetMap tiles are public services.

## Backend startup

From the project root, with the virtual environment active:

```bash
cd backend
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

The database is created and initialised automatically at start-up. Open the interactive API docs at <http://127.0.0.1:8000/docs> (development only).

## Frontend startup

The frontend is static HTML, CSS and JavaScript modules. Serve the `frontend/` folder on the origin listed in `CORS_ORIGINS` (port 5500 by default):

```bash
cd frontend
python3 -m http.server 5500 --bind 127.0.0.1
```

Then open <http://127.0.0.1:5500>. The page needs an internet connection for Leaflet and the map tiles. The status indicator in the top bar calls the backend health endpoint and shows the real result. If the backend is stopped, it shows *Backend offline*. The API address is set by `API_BASE_URL` in `frontend/js/config.js`.

ES modules must be served over HTTP, so opening `index.html` directly from the file system will not work.

## API endpoints

### `GET /`

Confirms the application is running.

```json
{
    "application": "RoadGuard AI",
    "status": "running"
}
```

### `GET /api/health`

Runs a real `SELECT 1` against the SQLite database.

- `200 OK` when the database answers:
  ```json
  { "status": "healthy", "database": "connected" }
  ```
- `503 Service Unavailable` when the database cannot be queried:
  ```json
  { "status": "unhealthy", "database": "disconnected" }
  ```

Unknown routes return the standard `404`. Unexpected server errors return `500` with `{"detail": "Internal server error"}`; the details are written to the server log only.

### `GET /api/location/search`

Searches OpenStreetMap places through Nominatim. The backend validates the query, applies the rate limit, caches results and returns at most five matches.

Query parameter: `q` (required), 3 to 200 characters after whitespace is collapsed.

```bash
curl "http://127.0.0.1:8000/api/location/search?q=Gachibowli,%20Hyderabad"
```

```json
{
    "query": "Gachibowli, Hyderabad",
    "count": 2,
    "results": [
        {
            "name": "Gachibowli",
            "display_name": "Gachibowli, Serilingampally Mandal, Hyderabad, Telangana, India",
            "latitude": 17.4401,
            "longitude": 78.3489,
            "place_type": "suburb"
        }
    ]
}
```

Error responses use the standard `{"detail": "..."}` body with a message that is safe to show:

| Status | Cause |
|---|---|
| `400` | Empty, too short (under 3 characters), too long (over 200) or contains control characters |
| `502` | Nominatim unreachable, returned an error, or returned an unexpected body |
| `503` | Nominatim rate-limited the request (HTTP 429), or the service is busy |
| `504` | Nominatim did not answer within `NOMINATIM_TIMEOUT_SECONDS` |

Internal exception details are written to the server log and never returned to the client. An empty result is returned as `200` with `"count": 0`.

### `POST /api/route/calculate`

Calculates a driving route with OSRM between two points. Coordinates are accepted as latitude/longitude and sent to OSRM in longitude,latitude order.

```json
{
  "origin": { "latitude": 17.4401, "longitude": 78.3489 },
  "destination": { "latitude": 17.4500, "longitude": 78.3700 }
}
```

Response (`200`): `distance_m`, `duration_s`, `geometry` (GeoJSON-order `[longitude, latitude]` pairs) and `source`.

| Status | Cause |
|---|---|
| `400` | Start and destination are the same place |
| `404` | OSRM found no driving route between the points |
| `422` | Invalid coordinates (out of range, not numbers) |
| `502` | Routing service unavailable or returned an unexpected response |
| `504` | Routing service timed out |

### Ride sessions

Ride sessions use the existing `ride_sessions` table. Only the start time, end time and status are stored. GPS points are never saved.

| Method | Path | Result |
|---|---|---|
| `POST` | `/api/rides/start` | `201` with the new active session. `409` if a ride is already active. |
| `GET` | `/api/rides/active` | The active session, or `null`. |
| `POST` | `/api/rides/{id}/end` | Marks the session `completed` and sets `end_time`. |
| `POST` | `/api/rides/{id}/cancel` | Marks the session `cancelled` and sets `end_time`. |

A closed session returns `409`; an unknown id returns `404`. Only one session can be active at a time. The rule is enforced twice: by the service, and by a partial unique index on `ride_sessions.status` for `active` rows.

Response fields: `id`, `session_identifier`, `status`, `start_time`, `end_time`, `duration_seconds`, `created_at`. Times are naive UTC.

### `POST /api/traffic/route`

Live speed and incidents along a route, from TomTom. Without a key it returns `status: "not_configured"` and makes no outbound request.

Request: `{"route": [{"latitude": 17.44, "longitude": 78.34}, ...]}`, 2 to 2000 points.

Response: `status` (`ok`, `not_configured` or `unavailable`), `flow` (sampled points with current and free-flow speed and a `congestion` value of `free`, `slow`, `congested`, `blocked` or `unknown`), `incidents` (category, description, delay, road name, position), `notes`, `source`.

Errors: `422` for an invalid or oversized route, `502` when TomTom is unreachable or rejects the key, `504` on timeout. Error messages never include the key.

### `POST /api/road-analysis/analyze`

Analyses bends, junctions and roundabouts along a route. The client sends the route geometry; the server does not look up a stored route.

```json
{
  "route": [
    { "latitude": 17.4401, "longitude": 78.3489 },
    { "latitude": 17.4450, "longitude": 78.3550 }
  ]
}
```

- Between 2 and 2000 points, in travel order. Larger routes return `422`; the browser thins long routes before sending.
- The server queries Overpass only for the bounding box of the route plus about 100 m padding. Areas larger than about 55 km per side are refused, and junction data is then reported as unavailable.

Response (`200`):

| Field | Meaning |
|---|---|
| `status` | `ok` when road data was retrieved; `partial` when it was not |
| `route_length_m` | Length of the submitted route |
| `overall_advisory` | Highest advisory found; `UNKNOWN` whenever `status` is not `ok` |
| `features[]` | `feature_type` (`sharp_bend`, `bend`, `intersection`, `roundabout`), `advisory`, `latitude`, `longitude`, `turning_angle_deg`, `road_name`, `road_class`, `explanation` |
| `notes[]` | Plain-language notes, such as missing data or a capped feature list |
| `data_source` | Where road data came from |
| `disclaimer` | Fixed statement that this is not a crash-risk prediction |

## Map and search (frontend)

- **Map:** Leaflet 1.9.4 is loaded from unpkg with pinned Subresource Integrity hashes. It starts once, centred on Hyderabad at zoom 12. Zoom buttons, mouse drag, touch gestures and pinch zoom are on by default. The map resizes itself when its container changes size.
- **Tiles:** the standard OpenStreetMap tile server, `https://tile.openstreetmap.org/{z}/{x}/{y}.png`, with the OpenStreetMap attribution shown on the map. Tiles load on demand and are never downloaded or stored by the project. If tiles fail, a notice appears on the map.
- **Search:** typing waits 400 ms before searching, and a search runs only after at least 3 characters. Pressing Enter or Search runs it immediately. Identical in-flight searches share one request, and results are cached in the browser (50 queries) and on the server (see the cache settings above). Arrow keys, Enter and Escape work in the results list.
- **Results:** each result gets a marker on the map. Selecting one (from the list or a marker) moves the map, zooms to level 16, places a selected marker with a popup, and fills the *Selected location* panel with name, address, latitude and longitude.
- **Empty and error states:** an empty query, a too-short query, no results, timeouts, rate limits and an offline backend each show a message under the search box.

## GPS tracking (Stage 3)

- **Permission:** the browser asks for location access only after you click **Start tracking**. Nothing is requested at page load.
- **Requirements:** a secure context or `localhost`, and permission granted for the site. Browsers block location on plain `http://` addresses other than `localhost`.
- **Behaviour:** the position is followed with `watchPosition`, using high accuracy, a 15 s timeout and a 5 s maximum cached fix. The current-location marker and accuracy circle are created once and then moved and resized. Updates are limited to about one per second, and fixes with an accuracy worse than 1 km are not drawn.
- **Statuses shown:** waiting for permission, GPS active, searching for GPS (timeout), permission denied, GPS unavailable, not supported, tracking stopped.
- **Stop tracking** clears the watcher. The page does not use GPS while tracking is off.
- **Follow mode** centres the map on your position. Dragging or zooming the map turns it off. **Recentre** turns it back on.

## Driving routes (Stage 3)

1. Start tracking so the route has a starting point.
2. Search for a destination and select a result. The destination is set; no route is requested yet.
3. Click **Calculate route**. The route is drawn as a blue line with start and destination markers, and the distance and estimated duration are shown. The map fits the route.
4. Moving your position does **not** recalculate the route. Click **Calculate route** again to refresh it from the new position. Choosing a new destination removes the old route.

Calculated routes are cached in memory, so repeating the same request does not call OSRM again.

**Ride:** **Start ride** creates a session on the server and starts a timer. **End ride** completes it; **Cancel** cancels it. Only one ride can be active. The active ride is loaded when the page opens.

## Road geometry analysis (Stage 4)

1. Calculate a route (see above).
2. Click **Analyse road**. The browser sends the route geometry to the backend, which queries OpenStreetMap for junctions and roundabouts in the route's area.
3. Findings appear as markers on the map and in a list. Select an item to see its advisory and explanation, and the map centres on it.
4. The **Show analysis markers** checkbox hides or shows the markers without a new request.

Analysis runs only on demand, for the route currently shown. Results are kept until the route changes.

### Geometry calculation approach

- **Bends** are measured at the route's own vertices. For each vertex, the incoming bearing comes from a point at least `GEOMETRY_MIN_BEND_SPAN_M` metres behind it and the outgoing bearing from a point at least that far ahead. The turning angle is the difference between the two, folded to 0–180°.
- Adjacent vertices over the threshold are merged into one bend, reported at its sharpest vertex.
- **Junctions** are OSM nodes or ways with a `junction` tag within `GEOMETRY_JUNCTION_MATCH_M` metres of the route. Roundabouts are those tagged `junction=roundabout`. Plain road nodes and crossings are not treated as junctions.
- Distances use the haversine formula; bearings use the standard initial-bearing formula.

### Advisory rules

| Category | Rule | Message |
|---|---|---|
| **HIGH** | Turn ≥ `GEOMETRY_SHARP_BEND_DEG` (default 60°) | "Sharp bend ahead (N° turn) – reduce speed and proceed carefully." |
| **MEDIUM** | Turn ≥ `GEOMETRY_BEND_DEG` (default 30°), or a junction or roundabout | "Bend ahead …", "Intersection ahead – watch for crossing traffic.", "Roundabout ahead – approach carefully and give way to traffic already in it." |
| **LOW** | Analysis complete, no features found | Shown as "No significant bends or junctions" |
| **UNKNOWN** | Road data unavailable or incomplete | "Road data was unavailable, so junctions could not be checked." |

Road type (`highway` tag) is shown as context only. It never raises or lowers an advisory. Thresholds are configurable.

**These categories are not statistically validated crash-risk predictions.** They describe route geometry and OSM tags only. The system does not know whether a road is accident-prone, and no accident data is used.

## Camera-Based Road Damage Detection (Stage 6)

### Why this feature exists

Road surface damage (potholes, cracks, manhole covers) is a hazard that map data often lacks or lags behind. A front-mounted camera on a vehicle can notice it as the vehicle drives. RoadGuard AI records these sightings as *unverified* incidents tied to the vehicle's GPS position, and groups repeated reports into hotspots, so the information can be reviewed later.

### How camera input works

A camera service opens a USB/UVC webcam attached to the machine that runs the backend (OpenCV). A background thread captures frames and keeps only the newest one, so a slow model never builds a backlog. Reconnection after a disconnect is bounded by `CAMERA_RECONNECT_ATTEMPTS`. The camera is not opened at start-up: it starts only through the admin API.

A separate worker thread takes every `CAMERA_INFERENCE_EVERY_N`-th frame, runs the road-damage model, confirms detections over time, matches them to the vehicle's GPS fix and records incidents. FastAPI request handlers never run the model.

Browsers cannot provide a mounted external camera reliably, so camera capture is done by the backend process, not by the web page.

### Model

| Property | Value |
|---|---|
| Model | SafeVixAI YOLOv8n Pothole & Road Damage Detector |
| Repository | <https://huggingface.co/SafeVixAI/pothole-detector-yolov8n> |
| Checkpoint | `pothole.pt` (PyTorch, about 6.2 MB) |
| Architecture | Ultralytics YOLOv8n |
| Classes | `0 pothole`, `1 crack`, `2 manhole` (verified against `model.names` when loaded) |
| Licence | MIT (repository artifacts). The model card also notes that Ultralytics framework usage may fall under AGPL-3.0. |
| Attribution | Trained by the SafeVixAI project. RoadGuard AI did not train this model. |

The model card states that its validation used the training image split. This checkpoint is therefore an **initial pretrained candidate**, not independently proven production-grade detection. RoadGuard AI must be evaluated on separate unseen road images and real camera footage before its detections are relied on.

Model confidence is a score from the detector. It is **not a calibrated probability**.

The BDD100K driving-scene model is a different model. It is not used for potholes, and it is not wired into this stage.

### Automatic model download

The first time the road-damage model is needed (when the camera is started), the backend downloads `pothole.pt` with `huggingface_hub` into `models/road_damage/` (set by `ROAD_DAMAGE_MODEL_PATH`). It is downloaded only when missing, never on start-up. If the download fails, the model is reported as unavailable with a clear message, and the rest of the app keeps working. You can also place the file at the configured path yourself.

Model binaries are git-ignored (`models/**/*.pt`) and must not be committed.

### Installation

Stage 6 needs the optional camera dependencies. They are not in the base `requirements.txt` because they are large:

```bash
cd backend
pip install -r requirements.txt -r requirements-camera.txt
```

On CPU-only machines, install the CPU build of `torch` from the PyTorch index first, which is much smaller. The model runs on CPU by default (`ROAD_DAMAGE_DEVICE=auto` uses CUDA only when available).

### Starting camera detection

1. Set in `backend/.env`: `CAMERA_ENABLED=true`, `ADMIN_API_TOKEN=<a long random value>`, `VEHICLE_POSITION_TOKEN=<a different long random value>`.
2. In `frontend/js/config.js`, set `VEHICLE_POSITION_TOKEN` to the same value as the backend's `VEHICLE_POSITION_TOKEN`. The browser uses it only to post its GPS fix.
3. Start the backend, then the frontend, and start tracking in the *Live position* card.
4. Start the camera with an admin request:

```bash
curl -X POST http://127.0.0.1:8000/api/road-damage/camera/start \
  -H "Authorization: Bearer $ADMIN_API_TOKEN"
```

Stop it the same way with `/api/road-damage/camera/stop`.

Anyone who can open the local frontend page can read the `VEHICLE_POSITION_TOKEN` value it contains. That token can post GPS fixes only, but **the page must not be deployed publicly** with it.

### Security model

- Camera start and stop and incident verification need `ADMIN_API_TOKEN`. If it is not set, those actions are refused (503).
- Posting the vehicle's GPS fix needs `VEHICLE_POSITION_TOKEN`. That token cannot start the camera or verify incidents, and the admin token cannot post a position.
- Tokens are compared in constant time and never returned or logged.
- Public read endpoints never return filesystem paths.

### How observations become incidents

1. **Detection:** one model output on one frame. Not stored.
2. **Temporal confirmation:** a detection becomes an *observation* only when the same class appears in at least `OBSERVATION_MIN_FRAMES` frames within `OBSERVATION_WINDOW_SECONDS`, near the same image position. A cooldown (`OBSERVATION_COOLDOWN_SECONDS`) stops the same hazard being reported again straight away. Twenty frames of one pothole give **one** observation.
3. **GPS check:** the observation is recorded only with a recent GPS fix (`VEHICLE_POSITION_MAX_AGE_SECONDS`) and acceptable accuracy (`GPS_MAX_ACCURACY_M`). Missing, stale or poor fixes are rejected, and nothing is stored with an invented location.
4. **Incident:** the observation is attached to an existing incident of the same type within `INCIDENT_MATCH_RADIUS_M` and `INCIDENT_MATCH_WINDOW_HOURS`, or creates a new one.
5. **Independent reports:** observations from one ride session count once as an independent report. Two different ride sessions count as two.

**Location rule:** the stored latitude and longitude are the **vehicle's** position, not the hazard's. Estimated hazard coordinates are left empty, because one camera without calibration cannot place a hazard accurately. The `localization_method` field records this (`vehicle_position_only`).

### Verification

Model detections are stored as `ACTIVE_UNVERIFIED`. Only an administrator can set `VERIFIED`, `REJECTED` or `EXPIRED`, using `PUT /api/road-damage/incidents/{id}/verification`. A model never sets a verified status, and several detections alone never verify an incident or a hotspot.

### Hotspots

A hotspot groups incidents of **one type** within `HOTSPOT_RADIUS_M` of each other. It is reported only when it has at least `HOTSPOT_MIN_REPORTS` independent reports (distinct rides). Severity is a count bucket, not a probability of harm:

| Independent reports | Severity |
|---|---|
| 0 to 2 | LOW |
| 3 to 5 | MEDIUM |
| 6 or more | HIGH |

Potholes, cracks and manholes never share a hotspot. A hotspot is `VERIFIED` only when one of its incidents has been verified. Hotspots are recalculated on request and are not an accident or crash-risk measure.

### Evidence images

For each recorded observation, one JPEG is saved to `EVIDENCE_DIR` (default `data/evidence/`). Video is never stored. Files get random names and are never overwritten. The oldest files are removed when the folder exceeds `EVIDENCE_MAX_FILES`. The folder is not served by any route, and the API returns only the filename. Images may show people or number plates, so this folder is git-ignored and should be handled with care.

### API endpoints

| Method and path | Access | Purpose |
|---|---|---|
| `GET /api/road-damage/model` | Public | Model status and classes (never downloads) |
| `GET /api/road-damage/camera` | Public | Camera and worker status |
| `GET /api/road-damage/detections` | Public | Detections from the latest inferred frame |
| `GET /api/road-damage/events` | Public | Recent observations and why any were not recorded |
| `POST /api/road-damage/camera/start` | Admin | Open the camera and start the worker |
| `POST /api/road-damage/camera/stop` | Admin | Stop the worker and release the camera |
| `PUT /api/road-damage/vehicle-position` | Position token | Latest GPS fix from the browser |
| `GET /api/road-damage/incidents` | Public | List incidents (filters: type, status; limit 1–500) |
| `GET /api/road-damage/incidents/{id}` | Public | Incident with its observations |
| `PUT /api/road-damage/incidents/{id}/verification` | Admin | Set verification status |
| `GET /api/road-damage/hotspots` | Public | Hotspots, recalculated from current incidents |

### Frontend

The *Road damage (camera)* card shows camera and model status, recent detections (recorded or rejected, with the reason), incidents and hotspots. Incident and hotspot markers appear on the existing map in their own layer, and clicking an incident shows its details. The page only reads this data. It never starts the camera or changes an incident.

### Database changes

Three tables are added with `create_all`, so existing databases gain them without losing data (verified against a copy holding a ride row): `road_incidents`, `incident_observations` and `road_hotspots`. Existing tables are unchanged. The schema version is unchanged.

### Configuration

See the Stage 6 block in `backend/.env.example`. Defaults are chosen for a modest CPU machine: 10 frames per second capture, inference on every third frame, and a confidence threshold of 0.35.

To disable camera detection entirely, leave `CAMERA_ENABLED=false` (the default) or set `ROAD_DAMAGE_ENABLED=false`. Nothing starts or downloads.

### Limitations

- **Model quality is unverified** in this project (see the validation note above). Expect false positives and misses, especially in poor light or on unusual surfaces.
- **No hazard geolocation.** Incidents are placed at the vehicle's position, which can be many metres from the hazard.
- **Simple tracking.** Matching uses image position and class, not a full multi-object tracker.
- **Single camera, single backend process.** There is no multi-camera or multi-user operation.
- **Shared token for the browser.** `VEHICLE_POSITION_TOKEN` in the page is visible to anyone who can open it. Use it for local runs only.
- **Hardware untested here.** The camera path is tested with a fake camera. Real capture, reconnection and frame rate on a USB webcam still need checking on the target machine.

### Requires physical testing

Real webcam capture and reconnection, actual inference frame rate on the Ryzen 5 5600G with 8 GB RAM, the effect of vehicle speed on detections, and the GPS-to-observation timing in a real drive.

## Live traffic (Stage 5, optional)

Live traffic uses TomTom's Flow Segment Data (speed) and Traffic Incidents APIs. It is optional: without `TOMTOM_API_KEY` the panel says traffic is not configured and the rest of the app works.

- **On demand only.** Traffic is fetched when you press **Check traffic** for the current route. It is not refreshed on each GPS update. The panel marks results older than 5 minutes as stale.
- **Congestion** compares current speed with free-flow speed: ratio ≥ 0.8 is `free`, ≥ 0.5 is `slow`, below that `congested`. A closed road is `blocked`.
- **Incidents** are matched to the route corridor (about 150 m). The list is capped at 50.
- **Key handling.** The key is sent only as a query parameter from the backend, to the TomTom host. It is never returned by the API, never sent to the browser, and never logged. The `httpx` loggers are set to `WARNING` so request URLs (which contain the key) are not written at `INFO`. Tests check this.
- **Caching.** Results are cached per rounded route endpoints for `TRAFFIC_CACHE_TTL_SECONDS`. Failures are not cached.

Get a key at the TomTom developer portal. Put it in `backend/.env` as `TOMTOM_API_KEY=...`. If a key was ever pasted into a chat, log, or screenshot, rotate it in the TomTom portal.

## External service limitations

- **OSRM public demo server** (`router.project-osrm.org`): intended for development and light use, not production. It may rate-limit or change without notice. For anything beyond development, run your own OSRM instance and set `OSRM_BASE_URL`.
- **Overpass API** (`overpass-api.de`): a shared public service with fair-use limits. The project queries only the bounding box of the analysed route, caches results and uses a timeout. For many users, run a local Overpass instance.
- **GPS accuracy** depends on the device and environment. Phone GPS in buildings, tunnels or under dense tree cover can be off by tens or hundreds of metres.
- **Routes and road analysis are estimates.** OSRM durations do not include live traffic. Junction and bend data depends on OpenStreetMap completeness; missing tags mean missing warnings. The analysis cannot see signs, lane markings, road surface or weather.
- **Not a navigation system.** The application shows a route and advisories. It gives no turn-by-turn instructions and does not reroute automatically.
- **Nominatim public server:** the usage policy limits clients to at most one request per second, requires an identifying User-Agent, and forbids bulk geocoding, heavy use, and automated use without permission. The backend enforces the one-second interval and sends `NOMINATIM_USER_AGENT`. Do not lower `NOMINATIM_MIN_INTERVAL_SECONDS` for the public server. For heavier use, run your own Nominatim instance and set `NOMINATIM_BASE_URL` to it. Policy: <https://operations.osmfoundation.org/policies/nominatim/>.
- **Nominatim results:** the data is OpenStreetMap-based and may be incomplete or out of date for some places. Results are sorted by Nominatim's relevance, and ambiguous names can return places in other cities.
- **OpenStreetMap tiles:** the public tile server is for light use. The OSM tile usage policy asks for a valid User-Agent and does not allow heavy or bulk use. This project loads tiles only as the map view needs them. Heavy use requires a commercial or self-hosted tile provider, which would change `MAP_TILE_URL` in `frontend/js/config.js`.
- **Leaflet and tiles need the internet:** the page cannot show a map offline. The search and backend status still work when the map tiles are blocked.
- **Cache:** the server-side cache is in memory only. It is cleared on restart and is not shared between server processes. Nominatim's rate limit applies per server process, so running several workers with `--workers` multiplies the request rate. Run a single worker.

## Database schema

Tables are created automatically on start-up (`Base.metadata.create_all`). Start-up is idempotent: existing tables and metadata are kept.

**`app_metadata`**

| Column | Type | Constraints |
|---|---|---|
| `id` | INTEGER | PRIMARY KEY |
| `key` | VARCHAR(100) | NOT NULL, UNIQUE |
| `value` | VARCHAR(500) | NOT NULL |
| `created_at` | DATETIME | NOT NULL |
| `updated_at` | DATETIME | NOT NULL |

Seeded rows: `application = "RoadGuard AI"`, `schema_version = "1"`.

**`ride_sessions`**

| Column | Type | Constraints |
|---|---|---|
| `id` | INTEGER | PRIMARY KEY |
| `session_identifier` | VARCHAR(64) | NOT NULL, UNIQUE, indexed |
| `start_time` | DATETIME | NULL allowed, indexed |
| `end_time` | DATETIME | NULL allowed |
| `status` | VARCHAR(20) | NOT NULL, default `pending`, indexed, CHECK in (`pending`, `active`, `completed`, `cancelled`) |
| `created_at` | DATETIME | NOT NULL |

A CHECK constraint `end_time >= start_time` applies when both are set. A partial unique index `uq_ride_sessions_single_active` on `status` (for rows where `status = 'active'`) allows at most one active ride. Timestamps are stored as naive UTC. GPS points are not stored.

## Testing

```bash
source .venv/bin/activate
python -m pytest -v
```

The tests use temporary databases and mock HTTP transports, so the real `data/roadguard.db` is never touched and no external service (Nominatim, OSRM, Overpass) is contacted.

- `test_stage1.py`: start-up, root and health endpoints (including the 503 path), SQLite initialisation and idempotency, connectivity, and the `ride_sessions` schema and constraints.
- `test_stage2_location.py`: query validation, Nominatim parsing, User-Agent and contact e-mail, the five-result limit, failure mapping, the cache (TTL and LRU), the one-second rate spacing and the HTTP route.
- `test_stage6_road_damage.py`: model download and load failure handling, class mapping, detection parsing and confidence filtering, camera disconnect, reconnect and shutdown, temporal confirmation, duplicate suppression, independent-report counting, GPS rejection, incident status rules, hotspot aggregation, evidence retention and path refusal, the perception worker, and the admin and position-token API rules. Runs with a fake camera and detector and no network.
- `test_stage5_traffic.py`: no-key path (no outbound request), congestion thresholds, incident parsing (GeoJSON order), partial failures, caching, and that the TomTom key never appears in responses, logs or error messages.
- `test_stage3_routing_rides.py`: OSRM request order (longitude,latitude), response parsing, failure mapping, route caching, the route endpoint, ride start/end/cancel, the one-active-ride rule and the partial unique index.
- `test_stage4_geometry.py`: turning angles, bend detection (including jitter rejection and configurable thresholds), junction and roundabout matching, advisory status rules, the Overpass query and parsing, and the analysis endpoint.

Stages 3 and 4 were checked with focused unit tests and static checks only (`python -m py_compile`, `node --check` on each module, and an import-name check across the frontend modules). Browser testing of GPS, routing and analysis, and any end-to-end flow, has not been run. Full integration testing is planned for the final testing stage.

## Notes

- Python 3.14 was used for verification. Code targets 3.10+, but 3.10 has not been tested.
- `models/` is a placeholder for later stages.
- Location search runs on one server process. The rate limit is held in memory, so it only holds with a single worker.

## Future work (not implemented)

- Driving-scene vehicle detection and ByteTrack tracking (YOLO26n/BDD100K is not wired into this repo), calibrated hazard location, HERE Traffic API, machine-learning risk models, accident-blackspot data, weather, voice alerts, automatic rerouting and advanced navigation instructions. These belong to later stages.

## Startup instructions

```bash
# 1. Set up once
python3 -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt
cp backend/.env.example backend/.env      # optional; set NOMINATIM_CONTACT_EMAIL if you have one

# 2. Backend (terminal 1, from the project root)
cd backend && uvicorn app.main:app --host 127.0.0.1 --port 8000

# 3. Frontend (terminal 2, from the project root)
cd frontend && python3 -m http.server 5500 --bind 127.0.0.1

# 4. Open http://127.0.0.1:5500 and search, for example "Gachibowli, Hyderabad".
```

Stop either server with Ctrl+C.

### Using Stages 3 and 4

1. Open the page and wait for *Backend connected*.
2. Click **Start tracking** and allow location access in the browser prompt.
3. Search for a destination and select a result.
4. Click **Calculate route**.
5. Click **Start ride** when you set off, and **End ride** when you arrive.
6. Click **Analyse road** for bend, junction and roundabout advisories on the route.

OSRM and Overpass are public services, so a route or analysis may fail or be slow at busy times; the page shows the reason.
