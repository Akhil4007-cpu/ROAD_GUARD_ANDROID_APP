/**
 * RoadGuard AI frontend bootstrap.
 *
 * Starts the map and search, the GPS tracking controls, the route, ride and
 * road-analysis controllers, and keeps the backend status indicator current.
 */

import { API_BASE_URL, HEALTH_REFRESH_MS, NEEDS_API_URL } from "./config.js";
import { fetchHealth } from "./api.js";
import { GPS_STATE, getGpsSnapshot, recentre, startTracking, stopTracking } from "./gps.js";
import { initRouteControls } from "./route.js";
import { initRideControls } from "./ride.js";
import { initAnalysisControls } from "./analysis.js";
import { initTrafficControls } from "./traffic.js";
import { initRoadDamage } from "./road_damage.js";
import "./search.js";

/* ---------- Backend status ---------- */

const statusBox = document.getElementById("backend-status");
const statusText = document.getElementById("status-text");
const apiUrlLabel = document.getElementById("api-url");

function setStatus(state, message) {
    statusBox.classList.remove("is-checking", "is-healthy", "is-error");
    statusBox.classList.add(state);
    statusText.textContent = message;
}

async function refreshHealth() {
    if (NEEDS_API_URL) {
        setStatus("is-error", "Set Backend URL in Details");
        return;
    }
    if (document.visibilityState !== "visible") return;
    setStatus("is-checking", "Checking backend…");
    const { state, message } = await fetchHealth();
    setStatus(state === "healthy" ? "is-healthy" : "is-error", message);
}

/* ---------- GPS controls ---------- */

const gps = {
    status: document.getElementById("gps-status"),
    lat: document.getElementById("gps-lat"),
    lng: document.getElementById("gps-lng"),
    accuracy: document.getElementById("gps-accuracy"),
    start: document.getElementById("gps-start"),
    stop: document.getElementById("gps-stop"),
    recentre: document.getElementById("gps-recentre"),
    message: document.getElementById("gps-message"),
};

const GPS_CLASS = {
    [GPS_STATE.IDLE]: "is-idle",
    [GPS_STATE.STOPPED]: "is-idle",
    [GPS_STATE.REQUESTING]: "is-pending",
    [GPS_STATE.TRACKING]: "is-active",
    [GPS_STATE.TIMEOUT]: "is-pending",
    [GPS_STATE.DENIED]: "is-error",
    [GPS_STATE.UNAVAILABLE]: "is-error",
    [GPS_STATE.UNSUPPORTED]: "is-error",
};

const GPS_LABEL = {
    [GPS_STATE.IDLE]: "Tracking is off",
    [GPS_STATE.STOPPED]: "Tracking is off",
    [GPS_STATE.REQUESTING]: "Waiting for permission…",
    [GPS_STATE.TRACKING]: "GPS active",
    [GPS_STATE.TIMEOUT]: "Searching for GPS…",
    [GPS_STATE.DENIED]: "Permission denied",
    [GPS_STATE.UNAVAILABLE]: "GPS unavailable",
    [GPS_STATE.UNSUPPORTED]: "Not supported",
};

function formatCoord(value) {
    return Number.isFinite(value) ? value.toFixed(6) : "—";
}

function formatAccuracy(metres) {
    if (!Number.isFinite(metres)) return "—";
    return metres >= 1000 ? `±${(metres / 1000).toFixed(1)} km` : `±${Math.round(metres)} m`;
}

function renderGpsButtons(tracking, following) {
    gps.start.disabled = tracking;
    gps.stop.disabled = !tracking;
    gps.recentre.disabled = !tracking || following;
}

function onGpsStatus({ state, message }) {
    gps.status.textContent = GPS_LABEL[state] ?? "Tracking is off";
    gps.status.className = `gps-status ${GPS_CLASS[state] ?? "is-idle"}`;
    gps.message.textContent = message ?? "";
    const snapshot = getGpsSnapshot();
    renderGpsButtons(snapshot.tracking, snapshot.following);
}

function onGpsPosition(position) {
    if (!position) {
        gps.lat.textContent = "—";
        gps.lng.textContent = "—";
        gps.accuracy.textContent = "—";
        return;
    }
    gps.lat.textContent = formatCoord(position.latitude);
    gps.lng.textContent = formatCoord(position.longitude);
    gps.accuracy.textContent = position.usable
        ? formatAccuracy(position.accuracy)
        : `${formatAccuracy(position.accuracy)} (too imprecise to plot)`;
}

function onFollowChange({ enabled }) {
    const snapshot = getGpsSnapshot();
    renderGpsButtons(snapshot.tracking, enabled);
    if (snapshot.tracking) {
        gps.message.textContent = enabled
            ? "Following your position. Drag the map to look around."
            : "Map is free to move. Press Recentre to follow again.";
    }
}

function initGpsControls() {
    if (!gps.start) return;
    gps.start.addEventListener("click", () => {
        // Called from a click, so the browser can show its permission prompt.
        startTracking({
            onStatus: onGpsStatus,
            onPosition: onGpsPosition,
            onFollowChange,
        });
    });
    gps.stop.addEventListener("click", () => {
        stopTracking();
        onGpsPosition(null);
    });
    gps.recentre.addEventListener("click", recentre);
    renderGpsButtons(false, false);
}

/* ---------- Start-up ---------- */

apiUrlLabel.textContent = NEEDS_API_URL ? "Not set (open Details)" : API_BASE_URL;

const apiUrlInput = document.getElementById("api-url-input");
const apiUrlSave = document.getElementById("api-url-save");
const apiUrlCurrent = document.getElementById("api-url-current");

function normalizeBackendUrl(raw) {
    let val = (raw ?? "").trim().replace(/\/+$/, "");
    if (!val) return "";
    if (!/^https?:\/\//i.test(val)) {
        // Default to http:// for LAN IPs/localhost/ports, https:// for domains.
        const isLocalOrIp = /^(localhost|\d{1,3}(\.\d{1,3}){3})(:\d+)?(\/|$)/i.test(val);
        val = `${isLocalOrIp ? "http" : "https"}://${val}`;
    }
    return val;
}

function saveBackendUrl() {
    const normalized = normalizeBackendUrl(apiUrlInput?.value);
    try {
        if (normalized) localStorage.setItem("rg-api-url", normalized);
        else localStorage.removeItem("rg-api-url");
    } catch {
        // Ignore storage errors.
    }
    window.location.reload();
}

if (apiUrlInput) {
    try {
        apiUrlInput.value = localStorage.getItem("rg-api-url") ?? "";
    } catch {
        apiUrlInput.value = "";
    }
    if (apiUrlCurrent) {
        apiUrlCurrent.textContent = NEEDS_API_URL
            ? "No backend URL set yet. Enter your server or laptop LAN URL and tap Save."
            : `Connected target: ${API_BASE_URL}`;
    }
    apiUrlSave?.addEventListener("click", saveBackendUrl);
    apiUrlInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
            event.preventDefault();
            saveBackendUrl();
        }
    });
}

// One-tap shortcut: tapping the backend status pill opens Details on phone view.
statusBox?.addEventListener("click", () => {
    const panels = document.querySelector(".side-panels");
    const menu = document.getElementById("drive-menu");
    if (panels && menu && !panels.classList.contains("is-open")) {
        panels.classList.add("is-open");
        document.body.classList.add("sheet-open");
        menu.setAttribute("aria-expanded", "true");
        window.dispatchEvent(new CustomEvent("rg:details-opened"));
        apiUrlInput?.focus();
    }
});

// The map is created once by search.js, which owns the map notice.

initGpsControls();
initRouteControls();
initRideControls();
initAnalysisControls();
initTrafficControls();
initRoadDamage();

refreshHealth();
setInterval(refreshHealth, HEALTH_REFRESH_MS);
document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") refreshHealth();
});
