/**
 * Backend API client.
 *
 * Every request goes to the RoadGuard AI backend, which adds the identifying
 * User-Agent and applies Nominatim's rate limit. Results are cached in memory
 * and identical in-flight searches share one request.
 */

import {
    ANALYSIS_TIMEOUT_MS,
    API_BASE_URL,
    HEALTH_TIMEOUT_MS,
    RIDE_TIMEOUT_MS,
    ROUTE_TIMEOUT_MS,
    SEARCH_CACHE_SIZE,
    SEARCH_TIMEOUT_MS,
    TRAFFIC_TIMEOUT_MS,
    ROAD_DAMAGE_TIMEOUT_MS,
} from "./config.js";

/** Error with a message that is safe to show to the user. */
export class ApiError extends Error {
    constructor(message) {
        super(message);
        this.name = "ApiError";
    }
}

/**
 * Shared fetch helper: aborts after ``timeoutMs`` and maps network failures to ApiError.
 * Pass ``body`` to send JSON with a POST.
 */
async function requestJson(url, timeoutMs, failureMessage, body = undefined) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const init = {
        method: body === undefined ? "GET" : "POST",
        headers: { Accept: "application/json" },
        signal: controller.signal,
    };
    if (body !== undefined) {
        init.headers["Content-Type"] = "application/json";
        init.body = JSON.stringify(body);
    }
    try {
        const response = await fetch(url, init);
        let body = null;
        try {
            body = await response.json();
        } catch {
            body = null;
        }
        return { ok: response.ok, status: response.status, body };
    } catch (error) {
        if (error.name === "AbortError") {
            throw new ApiError("The request timed out. Please try again.");
        }
        throw new ApiError(failureMessage);
    } finally {
        clearTimeout(timer);
    }
}

/** Check the backend health endpoint (Stage 1). Never throws. */
export async function fetchHealth() {
    try {
        const { ok, status, body } = await requestJson(
            `${API_BASE_URL}/api/health`,
            HEALTH_TIMEOUT_MS,
            "Backend offline · cannot reach server",
        );
        if (ok && body && body.status === "healthy" && body.database === "connected") {
            return { state: "healthy", message: "Backend connected · database OK" };
        }
        if (body && body.database === "disconnected") {
            return { state: "error", message: "Backend running · database unavailable" };
        }
        return { state: "error", message: `Backend returned an unexpected response (HTTP ${status})` };
    } catch (error) {
        const reason = error instanceof ApiError && error.message.includes("timed out")
            ? "request timed out"
            : "cannot reach server";
        return { state: "error", message: `Backend offline · ${reason}` };
    }
}

/** Normalise the search text the same way the backend does, so cache keys match. */
export function normalizeQuery(text) {
    return text.trim().replace(/\s+/g, " ");
}

/** Recent successful searches, keyed by normalised lower-case query. Oldest entries are evicted first. */
const searchCache = new Map();
/** Searches currently waiting for a response, so the same query is never sent twice at once. */
const inFlight = new Map();

function cacheGet(key) {
    if (!searchCache.has(key)) return undefined;
    const value = searchCache.get(key);
    // Re-insert to mark as most recently used.
    searchCache.delete(key);
    searchCache.set(key, value);
    return value;
}

function cachePut(key, value) {
    searchCache.delete(key);
    searchCache.set(key, value);
    while (searchCache.size > SEARCH_CACHE_SIZE) {
        searchCache.delete(searchCache.keys().next().value);
    }
}

/**
 * Search for locations.
 *
 * @param {string} rawQuery Text from the search box.
 * @returns {Promise<{query: string, results: Array}>}
 * @throws {ApiError} With a user-facing message on validation, network or service failure.
 */
export function searchLocations(rawQuery) {
    const query = normalizeQuery(rawQuery);
    const key = query.toLowerCase();

    const cached = cacheGet(key);
    if (cached) {
        return Promise.resolve(cached);
    }
    if (inFlight.has(key)) {
        return inFlight.get(key);
    }

    const url = `${API_BASE_URL}/api/location/search?q=${encodeURIComponent(query)}`;
    const request = (async () => {
        const { ok, status, body } = await requestJson(
            url,
            SEARCH_TIMEOUT_MS,
            "Could not reach the server. Check that the backend is running.",
        );
        if (!ok) {
            const detail = body && typeof body.detail === "string" ? body.detail : null;
            throw new ApiError(detail || `Search failed (HTTP ${status}). Please try again.`);
        }
        if (!body || !Array.isArray(body.results)) {
            throw new ApiError("Unexpected response from the server.");
        }
        const value = { query: body.query, results: body.results };
        cachePut(key, value);
        return value;
    })();

    inFlight.set(key, request);
    request.finally(() => inFlight.delete(key)).catch(() => {});
    return request;
}

/* ---------- Helpers shared by Stage 3 and 4 ---------- */

/** Turn a non-OK backend response into a user-facing ApiError. */
function errorFrom(status, body, fallback) {
    const detail = body && typeof body.detail === "string" ? body.detail : null;
    return new ApiError(detail || `${fallback} (HTTP ${status}).`);
}

/* ---------- Stage 3: driving route ---------- */

/**
 * Calculate a driving route between two points.
 *
 * @param {{latitude: number, longitude: number}} origin
 * @param {{latitude: number, longitude: number}} destination
 * @returns {Promise<{distance_m: number, duration_s: number, geometry: number[][], source: string}>}
 *   ``geometry`` is GeoJSON order: [longitude, latitude].
 */
export async function calculateRoute(origin, destination) {
    const { ok, status, body } = await requestJson(
        `${API_BASE_URL}/api/route/calculate`,
        ROUTE_TIMEOUT_MS,
        "Could not reach the server to calculate the route.",
        { origin, destination },
    );
    if (!ok) throw errorFrom(status, body, "Route calculation failed");
    if (!body || !Array.isArray(body.geometry)) throw new ApiError("Unexpected response from the server.");
    return body;
}

/* ---------- Stage 3: ride sessions ---------- */

/** Fetch the active ride, or null. Throws ApiError on network failure. */
export async function fetchActiveRide() {
    const { ok, status, body } = await requestJson(
        `${API_BASE_URL}/api/rides/active`,
        RIDE_TIMEOUT_MS,
        "Could not reach the server to check ride status.",
    );
    if (!ok) throw errorFrom(status, body, "Could not check ride status");
    return body ?? null;
}

/** Start a ride session. Throws ApiError (409 when one is already active). */
export async function startRide() {
    const { ok, status, body } = await requestJson(
        `${API_BASE_URL}/api/rides/start`,
        RIDE_TIMEOUT_MS,
        "Could not reach the server to start the ride.",
        {},
    );
    if (!ok) throw errorFrom(status, body, "Could not start the ride");
    return body;
}

/** End (action = "end") or cancel (action = "cancel") a ride session. */
export async function closeRide(sessionId, action) {
    if (action !== "end" && action !== "cancel") {
        throw new ApiError("Unknown ride action.");
    }
    const { ok, status, body } = await requestJson(
        `${API_BASE_URL}/api/rides/${encodeURIComponent(sessionId)}/${action}`,
        RIDE_TIMEOUT_MS,
        "Could not reach the server to update the ride.",
        {},
    );
    if (!ok) throw errorFrom(status, body, "Could not update the ride");
    return body;
}

/* ---------- Stage 4: road geometry analysis ---------- */

/**
 * Analyse bends, junctions and roundabouts along a route.
 *
 * @param {Array<{latitude: number, longitude: number}>} route Points in travel order.
 */
export async function analyseRoad(route) {
    const { ok, status, body } = await requestJson(
        `${API_BASE_URL}/api/road-analysis/analyze`,
        ANALYSIS_TIMEOUT_MS,
        "Could not reach the server to analyse the road.",
        { route },
    );
    if (!ok) throw errorFrom(status, body, "Road analysis failed");
    if (!body || !Array.isArray(body.features)) throw new ApiError("Unexpected response from the server.");
    return body;
}

/* ---------- Live traffic (optional TomTom integration) ---------- */

/**
 * Fetch live speed and incident data for a route. The backend holds the API key;
 * this browser code never sees it.
 *
 * @param {Array<{latitude: number, longitude: number}>} route Points in travel order.
 */
export async function fetchTraffic(route) {
    const { ok, status, body } = await requestJson(
        `${API_BASE_URL}/api/traffic/route`,
        TRAFFIC_TIMEOUT_MS,
        "Could not reach the server to load traffic.",
        { route },
    );
    if (!ok) throw errorFrom(status, body, "Traffic request failed");
    if (!body || !Array.isArray(body.flow) || !Array.isArray(body.incidents)) {
        throw new ApiError("Unexpected traffic response from the server.");
    }
    return body;
}

/* ---------- Road-damage perception (Stage 6, public read endpoints only) ---------- */

/**
 * Camera-based road-damage endpoints. The admin token is deliberately not part of
 * this browser code: starting or stopping the camera and verifying incidents are
 * done by an administrator with the API directly, never from this page.
 */
export async function fetchRoadDamageStatus() {
    const [model, camera, events] = await Promise.all([
        requestJson(`${API_BASE_URL}/api/road-damage/model`, ROAD_DAMAGE_TIMEOUT_MS, "Could not reach the server for model status."),
        requestJson(`${API_BASE_URL}/api/road-damage/camera`, ROAD_DAMAGE_TIMEOUT_MS, "Could not reach the server for camera status."),
        requestJson(`${API_BASE_URL}/api/road-damage/events?limit=10`, ROAD_DAMAGE_TIMEOUT_MS, "Could not reach the server for detections."),
    ]);
    if (!model.ok) throw errorFrom(model.status, model.body, "Model status failed");
    if (!camera.ok) throw errorFrom(camera.status, camera.body, "Camera status failed");
    if (!events.ok) throw errorFrom(events.status, events.body, "Detections failed");
    return { model: model.body, camera: camera.body, events: events.body };
}

/** Incidents and hotspots for the map. Read-only; hotspots are recomputed server-side. */
export async function fetchRoadIncidents() {
    const { ok, status, body } = await requestJson(
        `${API_BASE_URL}/api/road-damage/incidents?limit=300`,
        ROAD_DAMAGE_TIMEOUT_MS,
        "Could not reach the server for road incidents.",
    );
    if (!ok) throw errorFrom(status, body, "Incident request failed");
    return body;
}

export async function fetchRoadHotspots() {
    const { ok, status, body } = await requestJson(
        `${API_BASE_URL}/api/road-damage/hotspots`,
        ROAD_DAMAGE_TIMEOUT_MS,
        "Could not reach the server for hotspots.",
    );
    if (!ok) throw errorFrom(status, body, "Hotspot request failed");
    return body;
}

export async function fetchIncidentDetail(incidentId) {
    const id = Number(incidentId);
    if (!Number.isInteger(id) || id < 1) throw new ApiError("Invalid incident.");
    const { ok, status, body } = await requestJson(
        `${API_BASE_URL}/api/road-damage/incidents/${id}`,
        ROAD_DAMAGE_TIMEOUT_MS,
        "Could not reach the server for incident details.",
    );
    if (!ok) throw errorFrom(status, body, "Incident detail failed");
    return body;
}

/**
 * Send the browser's latest GPS fix to the backend so camera observations get a location.
 * Uses the narrow vehicle-position token only. Camera control and verification are not reachable with it.
 *
 * @param {{latitude: number, longitude: number, accuracy: number, heading: number|null, timestamp: number}} fix
 * @param {string} token VEHICLE_POSITION_TOKEN from frontend/js/config.js
 * @param {number|null} rideSessionId Active ride id when known.
 */
export async function postVehiclePosition(fix, token, rideSessionId = null) {
    if (!token) return { ok: false, status: 0, reason: "not-configured" };
    const body = {
        latitude: fix.latitude,
        longitude: fix.longitude,
        accuracy_m: Number.isFinite(fix.accuracy) ? fix.accuracy : null,
        heading_deg: Number.isFinite(fix.heading) ? fix.heading : null,
        gps_time: new Date(fix.timestamp).toISOString(),
        ride_session_id: rideSessionId,
    };
    try {
        const response = await fetch(`${API_BASE_URL}/api/road-damage/vehicle-position`, {
            method: "PUT",
            headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
            body: JSON.stringify(body),
        });
        return { ok: response.ok, status: response.status, reason: response.ok ? null : "rejected" };
    } catch {
        return { ok: false, status: 0, reason: "network" };
    }
}
