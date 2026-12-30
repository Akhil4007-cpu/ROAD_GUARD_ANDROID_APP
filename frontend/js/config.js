/**
 * Frontend configuration. Values here are public, so they are not secrets.
 */

/** Base URL of the FastAPI backend. Must be listed in the backend's CORS_ORIGINS. */
export function getSavedApiUrl() {
    try {
        const override = globalThis.localStorage?.getItem("rg-api-url")?.trim();
        if (override && /^https?:\/\//i.test(override)) {
            return override.replace(/\/+$/, "");
        }
    } catch {
        // Ignore storage errors (private mode, restricted WebView).
    }
    return "";
}

/** True when running inside the Capacitor Android APK WebView without a saved backend URL. */
export const IS_NATIVE_APP = (() => {
    try {
        if (globalThis.Capacitor?.isNativePlatform?.()) return true;
        const proto = globalThis.location?.protocol ?? "";
        const host = globalThis.location?.hostname ?? "";
        return proto === "capacitor:" || (proto === "https:" && host === "localhost");
    } catch {
        return false;
    }
})();

export const NEEDS_API_URL = IS_NATIVE_APP && !getSavedApiUrl();

export const API_BASE_URL = (() => {
    const saved = getSavedApiUrl();
    if (saved) return saved;
    // Served from a remote host (for example a Preview proxy): call the API on the same origin.
    // Local desktop development keeps calling the backend directly at 127.0.0.1:8000.
    const host = globalThis.location?.hostname ?? "";
    const local = host === "localhost" || host === "127.0.0.1" || host === "";
    return local ? "http://127.0.0.1:8000" : globalThis.location.origin;
})();

/** Health-check polling (Stage 1). */
export const HEALTH_REFRESH_MS = 15000;
export const HEALTH_TIMEOUT_MS = 5000;

/** Location search. The backend calls Nominatim; the browser never contacts Nominatim directly. */
export const SEARCH_DEBOUNCE_MS = 400;
export const SEARCH_TIMEOUT_MS = 12000;
export const SEARCH_MIN_LENGTH = 3;
export const SEARCH_MAX_LENGTH = 200;
/** Number of successful searches kept in the browser to avoid repeat requests. */
export const SEARCH_CACHE_SIZE = 50;

/** Map: initial view centred on Hyderabad, India. */
export const MAP_CENTER = [17.385, 78.4867];
export const MAP_INITIAL_ZOOM = 12;
/** Zoom used when a search result is selected. */
export const MAP_SELECTED_ZOOM = 16;

/** Standard OpenStreetMap tile service. Tiles are loaded on demand and never stored locally. */
export const MAP_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
export const MAP_ATTRIBUTION =
    '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors';
export const MAP_MAX_ZOOM = 19;

/* ---------- Stage 3: GPS tracking and routing ---------- */

/** Geolocation options. Accuracy is high so motorcycle positions are precise. */
export const GPS_OPTIONS = {
    enableHighAccuracy: true,
    timeout: 15000,
    maximumAge: 5000,
};
/** Minimum milliseconds between marker updates, so frequent GPS fixes do not churn the map. */
export const GPS_UPDATE_MIN_MS = 1000;
/** Ignore GPS fixes whose reported accuracy is worse than this (metres). */
export const GPS_MAX_ACCURACY_M = 1000;

/** Route timeouts. The backend has its own OSRM timeout; this covers the browser-to-backend hop. */
export const ROUTE_TIMEOUT_MS = 15000;
export const RIDE_TIMEOUT_MS = 8000;
/** Zoom used when fitting the map to a calculated route is capped at this level. */
export const ROUTE_FIT_MAX_ZOOM = 15;

/* ---------- Stage 4: road geometry analysis ---------- */

/** Largest route (in points) the browser sends for analysis. Matches the backend limit. */
export const ANALYSIS_MAX_POINTS = 2000;
/** Analysis requests can be slow because Overpass is queried. */
export const ANALYSIS_TIMEOUT_MS = 30000;

/* ---------- Live traffic (TomTom, optional) ---------- */

/** Traffic requests are on-demand and can be slower than routing. */
export const TRAFFIC_TIMEOUT_MS = 15000;
/** Traffic data is only trusted for this long before it is marked stale in the UI (ms). */
export const TRAFFIC_STALE_MS = 5 * 60 * 1000;

/* ---------- Road-damage perception (Stage 6) ---------- */

/** Public read calls for the camera panel and map layers. */
export const ROAD_DAMAGE_TIMEOUT_MS = 10000;
/** How often the panel and map refresh road-damage data while the page is open (ms). */
export const ROAD_DAMAGE_REFRESH_MS = 20000;
/** Send the vehicle position to the backend at most this often (ms). */
export const VEHICLE_POSITION_MIN_MS = 3000;

/**
 * Narrow token that lets this page post its GPS fix (vehicle-position only).
 * Leave empty in git; set locally only when using a server-side USB camera.
 */
export const VEHICLE_POSITION_TOKEN = "";
