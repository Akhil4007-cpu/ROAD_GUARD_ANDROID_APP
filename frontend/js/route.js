/**
 * Route controller: remembers the chosen destination, calculates the route from
 * the current GPS position, and shows the distance and duration.
 *
 * A route is calculated only when the user clicks Calculate Route. GPS updates do
 * not trigger new routes. Requests are de-duplicated while one is in flight.
 */

import { ApiError, calculateRoute } from "./api.js";
import { GPS_MAX_ACCURACY_M, ROUTE_FIT_MAX_ZOOM } from "./config.js";
import { clearRoute, fitToBounds, getMap, showRoute } from "./map.js";
import { getGpsSnapshot } from "./gps.js";

const els = {
    calcButton: document.getElementById("route-button"),
    message: document.getElementById("route-message"),
    distance: document.getElementById("route-distance"),
    duration: document.getElementById("route-duration"),
    summary: document.getElementById("route-summary"),
    destinationLabel: document.getElementById("route-destination"),
};

/** The destination the user chose from search: {latitude, longitude, name}. */
let destination = null;
/** The last route shown, so the same request is not sent again. */
let lastRouteKey = null;
/** Points of the route currently drawn, in travel order: {key, points}. */
let currentRoute = null;
let inFlight = null;

/** Dispatched on `window` whenever the drawn route is replaced or removed. */
export const ROUTE_CHANGED_EVENT = "rg:route-changed";

function notifyRouteChanged() {
    window.dispatchEvent(new CustomEvent(ROUTE_CHANGED_EVENT, { detail: { route: currentRoute } }));
}

/**
 * The route currently on the map as [latitude, longitude] points, or null.
 * Used by the road-analysis controller so it analyses the route the user sees.
 */
export function getRouteGeometry() {
    return currentRoute;
}

function setMessage(text, kind = "info") {
    els.message.textContent = text;
    els.message.className = `route-message is-${kind}`;
}

function setBusy(busy) {
    els.calcButton.disabled = busy || !destination;
    els.calcButton.textContent = busy ? "Calculating…" : "Calculate route";
}

function formatDistance(metres) {
    if (metres >= 1000) return `${(metres / 1000).toFixed(1)} km`;
    return `${Math.round(metres)} m`;
}

function formatDuration(seconds) {
    const minutes = Math.round(seconds / 60);
    if (minutes < 60) return `${Math.max(1, minutes)} min`;
    const hours = Math.floor(minutes / 60);
    const rest = minutes % 60;
    return rest ? `${hours} h ${rest} min` : `${hours} h`;
}

function renderSummary(distance_m, duration_s) {
    els.summary.hidden = false;
    els.distance.textContent = formatDistance(distance_m);
    els.duration.textContent = formatDuration(duration_s);
}

function clearSummary() {
    els.summary.hidden = true;
    els.distance.textContent = "—";
    els.duration.textContent = "—";
}

/** Called when the user picks a search result. Forgets any previous route. */
export function setDestination(place) {
    destination = { latitude: place.latitude, longitude: place.longitude, name: place.name };
    els.destinationLabel.textContent = place.name;
    if (lastRouteKey !== null) {
        clearRoute();
        clearSummary();
        lastRouteKey = null;
        currentRoute = null;
        notifyRouteChanged();
    }
    setBusy(false);
    setMessage("Destination set. Start tracking, then calculate the route.", "info");
}

/** Clear route state when the destination is removed. */
export function clearDestination() {
    destination = null;
    els.destinationLabel.textContent = "None";
    clearRoute();
    clearSummary();
    lastRouteKey = null;
    currentRoute = null;
    notifyRouteChanged();
    setBusy(false);
}

/** Current origin, or an error message to show. */
function currentOrigin() {
    const { position, tracking } = getGpsSnapshot();
    if (!tracking || !position) {
        return { error: "Start tracking first so the route can begin at your position." };
    }
    if (position.accuracy > GPS_MAX_ACCURACY_M) {
        return { error: "Your GPS position is too inaccurate for a route yet. Wait for a better fix." };
    }
    return { origin: { latitude: position.latitude, longitude: position.longitude } };
}

async function calculate() {
    if (!destination) {
        setMessage("Search for a destination and select it first.", "error");
        return;
    }
    if (inFlight) return inFlight;

    const { origin, error } = currentOrigin();
    if (error) {
        setMessage(error, "error");
        return;
    }

    const key = [origin.latitude, origin.longitude, destination.latitude, destination.longitude]
        .map((n) => n.toFixed(5))
        .join(",");
    if (key === lastRouteKey) {
        setMessage("This route is already shown. Move your position or pick another destination to recalculate.", "info");
        return;
    }

    setBusy(true);
    setMessage("Calculating the driving route…", "info");

    inFlight = (async () => {
        try {
            const route = await calculateRoute(origin, destination);
            // Replace the old route, then draw the new one.
            const bounds = showRoute(route.geometry, {
                start: origin,
                destination,
            });
            renderSummary(route.distance_m, route.duration_s);
            lastRouteKey = key;
            currentRoute = {
                key,
                // GeoJSON [lon, lat] converted to [lat, lon] for the analysis request.
                points: route.geometry.map(([lon, lat]) => ({ latitude: lat, longitude: lon })),
            };
            // Notify only after the route is assigned, so listeners read the new route.
            notifyRouteChanged();
            const map = getMap();
            if (map && bounds) fitToBounds(bounds, ROUTE_FIT_MAX_ZOOM);
            setMessage(`Route calculated from ${route.source}.`, "success");
            return route;
        } catch (error) {
            clearRoute();
            clearSummary();
            lastRouteKey = null;
            currentRoute = null;
            notifyRouteChanged();
            const message = error instanceof ApiError
                ? error.message
                : "Something went wrong while calculating the route.";
            setMessage(message, "error");
            return null;
        } finally {
            inFlight = null;
            setBusy(false);
        }
    })();
    return inFlight;
}

/** Wire up the Calculate Route button. Call once at startup. */
export function initRouteControls() {
    if (!els.calcButton) return;
    els.calcButton.disabled = true;
    els.calcButton.addEventListener("click", calculate);
}

