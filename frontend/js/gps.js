/**
 * Live GPS tracking.
 *
 * Permission is requested only when the user clicks Start Tracking. The watcher
 * is cleared on Stop, so GPS is never used in the background. One marker and one
 * accuracy circle are created and then moved and resized in place.
 *
 * Follow mode keeps the map centred on the user. Any manual map drag or zoom
 * turns it off, and the user can turn it back on.
 */

import { GPS_MAX_ACCURACY_M, GPS_OPTIONS, GPS_UPDATE_MIN_MS } from "./config.js";
import { getMap } from "./map.js";

/** GPS status states shown to the user. */
/** Fired on window for every usable-or-not fix, so other modules can forward it. */
export const GPS_POSITION_EVENT = "rg:gps-position";

export const GPS_STATE = Object.freeze({
    IDLE: "idle",
    REQUESTING: "requesting",
    TRACKING: "tracking",
    DENIED: "denied",
    UNAVAILABLE: "unavailable",
    TIMEOUT: "timeout",
    UNSUPPORTED: "unsupported",
    STOPPED: "stopped",
});

let watchId = null;
let marker = null;
let accuracyCircle = null;
let lastUpdateAt = 0;
let followMode = false;
let listeners = null;
let state = GPS_STATE.IDLE;
let lastPosition = null;
let mapEventsBound = false;

/** Ignore map movements caused by the app itself (follow-mode recentring). */
let programmaticMove = false;

function emit(kind, payload) {
    if (listeners && typeof listeners[kind] === "function") {
        listeners[kind](payload);
    }
}

function setState(next, message) {
    state = next;
    emit("status", { state, message });
}

/** Create the marker and circle once; later updates only move them. */
function ensureLayers(map, latLng, accuracy) {
    if (!marker) {
        marker = L.circleMarker(latLng, {
            radius: 8,
            color: "#0b1120",
            weight: 2,
            fillColor: "#34d399",
            fillOpacity: 1,
            interactive: false,
            className: "rg-gps-marker",
        }).addTo(map);
    } else {
        marker.setLatLng(latLng);
    }
    if (!accuracyCircle) {
        accuracyCircle = L.circle(latLng, {
            radius: accuracy,
            color: "#34d399",
            weight: 1,
            fillColor: "#34d399",
            fillOpacity: 0.12,
            interactive: false,
        }).addTo(map);
    } else {
        accuracyCircle.setLatLng(latLng);
        accuracyCircle.setRadius(accuracy);
    }
}

function onPosition(position) {
    const map = getMap();
    if (!map) return;

    const { latitude, longitude, accuracy, heading } = position.coords;
    if (!Number.isFinite(latitude) || !Number.isFinite(longitude) || !Number.isFinite(accuracy)) {
        return;
    }
    // Very inaccurate fixes are reported, but not drawn as a precise position.
    const usable = accuracy <= GPS_MAX_ACCURACY_M;

    lastPosition = {
        latitude,
        longitude,
        accuracy,
        heading: Number.isFinite(heading) ? heading : null,
        timestamp: position.timestamp,
    };
    emit("position", { ...lastPosition, usable });
    window.dispatchEvent(new CustomEvent(GPS_POSITION_EVENT, { detail: { ...lastPosition, usable } }));

    const now = Date.now();
    if (!usable || now - lastUpdateAt < GPS_UPDATE_MIN_MS) {
        return;
    }
    lastUpdateAt = now;

    const latLng = [latitude, longitude];
    ensureLayers(map, latLng, accuracy);

    if (followMode) {
        programmaticMove = true;
        map.panTo(latLng, { animate: true, duration: 0.5 });
        // panTo fires moveend asynchronously; clear the flag once it has settled.
        map.once("moveend", () => {
            programmaticMove = false;
        });
    }

    if (state !== GPS_STATE.TRACKING) {
        setState(GPS_STATE.TRACKING, "GPS active");
    }
}

function onError(error) {
    // GeolocationPositionError codes: 1 denied, 2 unavailable, 3 timeout.
    switch (error.code) {
        case error.PERMISSION_DENIED:
            stopWatching();
            setState(GPS_STATE.DENIED, "Location permission denied. Allow location access in your browser to track your position.");
            break;
        case error.POSITION_UNAVAILABLE:
            setState(GPS_STATE.UNAVAILABLE, "GPS signal unavailable. Move to an open area and try again.");
            break;
        case error.TIMEOUT:
            // A timeout is often temporary while the watcher keeps trying, so the watch stays on.
            setState(GPS_STATE.TIMEOUT, "GPS is taking too long to respond. Still searching…");
            break;
        default:
            setState(GPS_STATE.UNAVAILABLE, "Could not read your location.");
    }
}

/** Clear the watcher. Safe to call more than once. */
function stopWatching() {
    if (watchId !== null && navigator.geolocation) {
        navigator.geolocation.clearWatch(watchId);
    }
    watchId = null;
}

/**
 * Begin watching the device position. Must be called from a user gesture
 * (a button click) so the browser shows its permission prompt.
 *
 * @param {{onStatus?: Function, onPosition?: Function, onFollowChange?: Function}} handlers
 */
export function startTracking(handlers = {}) {
    listeners = handlers;
    if (!navigator.geolocation) {
        setState(GPS_STATE.UNSUPPORTED, "This browser does not support location tracking.");
        return;
    }
    if (watchId !== null) return; // Already watching: do not create a second watcher.

    bindMapEvents();
    setState(GPS_STATE.REQUESTING, "Waiting for location permission…");
    followMode = true;
    emit("follow", { enabled: true });
    watchId = navigator.geolocation.watchPosition(onPosition, onError, GPS_OPTIONS);
}

/** Stop the watcher and remove the position layers. */
export function stopTracking() {
    stopWatching();
    const map = getMap();
    if (map) {
        if (marker) map.removeLayer(marker);
        if (accuracyCircle) map.removeLayer(accuracyCircle);
    }
    marker = null;
    accuracyCircle = null;
    lastPosition = null;
    lastUpdateAt = 0;
    setFollow(false);
    setState(GPS_STATE.STOPPED, "Tracking stopped.");
    emit("position", null);
}

/** Turn follow mode on or off. Manual map movement turns it off automatically. */
export function setFollow(enabled) {
    if (followMode === enabled) return;
    followMode = enabled;
    emit("follow", { enabled });
}

/** Recentre on the last known position and turn follow mode back on. */
export function recentre() {
    const map = getMap();
    if (!map || !lastPosition) return;
    setFollow(true);
    programmaticMove = true;
    map.setView([lastPosition.latitude, lastPosition.longitude], Math.max(map.getZoom(), 15), { animate: true });
    map.once("moveend", () => {
        programmaticMove = false;
    });
}

/** Map events that mean the user took control of the view. */
function bindMapEvents() {
    if (mapEventsBound) return;
    const map = getMap();
    if (!map) return;
    mapEventsBound = true;
    // Dragging or zooming with the mouse, touch or keyboard counts as a manual move.
    map.on("dragstart", () => {
        if (!programmaticMove) setFollow(false);
    });
    map.on("zoomstart", () => {
        if (!programmaticMove) setFollow(false);
    });
}

/** Current GPS status as a plain object, for initial UI rendering. */
export function getGpsSnapshot() {
    return { state, position: lastPosition, following: followMode, tracking: watchId !== null };
}
