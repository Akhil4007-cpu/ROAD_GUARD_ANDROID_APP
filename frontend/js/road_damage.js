/**
 * Camera-based road-damage panel and map layers (Stage 6).
 *
 * This module only reads backend state and displays it. It never starts or stops
 * the camera and never changes incident status. It also forwards the browser's
 * latest GPS fix to the backend, using the narrow vehicle-position token, so
 * camera observations get a location.
 */

import {
    ApiError,
    fetchIncidentDetail,
    fetchRoadDamageStatus,
    fetchRoadHotspots,
    fetchRoadIncidents,
    postVehiclePosition,
} from "./api.js";
import {
    NEEDS_API_URL,
    ROAD_DAMAGE_REFRESH_MS,
    VEHICLE_POSITION_MIN_MS,
    VEHICLE_POSITION_TOKEN,
} from "./config.js";
import { getGpsSnapshot, GPS_POSITION_EVENT } from "./gps.js";
import { getActiveRideId } from "./ride.js";
import { showRoadDamageLayer, clearRoadDamageLayer, setRoadDamageVisible } from "./map.js";

const els = {
    cameraStatus: document.getElementById("rd-camera-status"),
    modelStatus: document.getElementById("rd-model-status"),
    detectionStatus: document.getElementById("rd-detection-status"),
    detections: document.getElementById("rd-detections"),
    incidents: document.getElementById("rd-incidents"),
    incidentDetail: document.getElementById("rd-incident-detail"),
    hotspots: document.getElementById("rd-hotspots"),
    toggle: document.getElementById("rd-toggle"),
    message: document.getElementById("rd-message"),
    refresh: document.getElementById("rd-refresh"),
};

const TYPE_LABEL = { POTHOLE: "Pothole", CRACK: "Crack", MANHOLE: "Manhole" };
const STATUS_LABEL = {
    PENDING: "Pending",
    ACTIVE_UNVERIFIED: "Unverified",
    VERIFIED: "Verified",
    REJECTED: "Rejected",
    EXPIRED: "Expired",
};

let lastPostedAt = 0;
let refreshTimer = null;
let pageVisible = true;

function setMessage(text, kind = "info") {
    els.message.textContent = text;
    els.message.className = `rd-message is-${kind}`;
}

/** Text-only element builder: backend and camera text never reaches innerHTML. */
function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
}

function formatTime(iso) {
    const date = new Date(iso.endsWith("Z") || /[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`);
    return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
}

function renderCamera(camera, model) {
    const cameraText = {
        running: "Connected and capturing",
        reconnecting: "Reconnecting",
        disconnected: "Disconnected",
        error: "Error",
        starting: "Starting",
        stopped: "Stopped",
    }[camera.status] ?? camera.status;
    els.cameraStatus.textContent = `Camera: ${cameraText}`;
    els.cameraStatus.dataset.state = camera.status;
    els.modelStatus.textContent = `Model: ${model.status === "ready" ? "Loaded" : model.message}`;
    els.modelStatus.dataset.state = model.status;
    els.detectionStatus.textContent = camera.worker_running
        ? `Inference ${camera.inference_fps ?? "—"} FPS · ${camera.observations_confirmed} confirmed · ${camera.incidents_recorded} recorded`
        : "Detection is not running";
    if (camera.last_error) {
        els.detectionStatus.textContent += ` · ${camera.last_error}`;
    }
}

function renderDetections(events) {
    els.detections.replaceChildren();
    if (!events.length) {
        els.detections.append(el("li", "rd-muted", "No recent detections."));
        return;
    }
    events.forEach((event) => {
        const li = el("li", `rd-event ${event.recorded ? "is-recorded" : "is-rejected"}`);
        li.append(
            el("strong", "", TYPE_LABEL[event.class_name?.toUpperCase()] ?? event.class_name),
            el("span", "rd-confidence", `${Math.round(event.confidence * 100)}% confidence`),
            el("span", "rd-time", formatTime(event.observed_at)),
            el("span", "rd-reason", event.recorded ? `Recorded as incident #${event.incident_id}` : event.reason),
        );
        els.detections.append(li);
    });
}

function renderIncidents(incidents) {
    els.incidents.replaceChildren();
    if (!incidents.length) {
        els.incidents.append(el("li", "rd-muted", "No road-damage incidents recorded yet."));
        return;
    }
    incidents.forEach((inc) => {
        const li = el("li", "rd-incident");
        const button = el("button", "rd-incident-button", `${TYPE_LABEL[inc.incident_type] ?? inc.incident_type} #${inc.id}`);
        button.type = "button";
        button.addEventListener("click", () => showIncident(inc.id));
        li.append(
            button,
            el("span", "rd-badge", STATUS_LABEL[inc.verification_status] ?? inc.verification_status),
            el("span", "rd-muted", `${Math.round(inc.confidence * 100)}% · ${inc.observation_count} observations · ${inc.independent_report_count} rides`),
            el("span", "rd-muted", `Last seen ${formatTime(inc.last_observed_at)}`),
        );
        els.incidents.append(li);
    });
}

async function showIncident(id) {
    els.incidentDetail.hidden = false;
    els.incidentDetail.replaceChildren(el("p", "rd-muted", "Loading incident…"));
    try {
        const inc = await fetchIncidentDetail(id);
        renderIncidentDetail(inc);
    } catch (error) {
        els.incidentDetail.replaceChildren(
            el("p", "rd-error", error instanceof ApiError ? error.message : "Could not load this incident."),
        );
    }
}

function renderIncidentDetail(inc) {
    const dl = el("dl", "rd-detail-list");
    const rows = [
        ["Type", TYPE_LABEL[inc.incident_type] ?? inc.incident_type],
        ["Status", STATUS_LABEL[inc.verification_status] ?? inc.verification_status],
        ["Confidence", `${Math.round(inc.confidence * 100)}% (model score, not a probability)`],
        ["Vehicle position", inc.latitude !== null ? `${inc.latitude.toFixed(5)}, ${inc.longitude.toFixed(5)}` : "Not recorded"],
        ["Hazard location", "Not estimated (camera position only)"],
        ["Observations", `${inc.observation_count} sightings from ${inc.independent_report_count} ride(s)`],
        ["First seen", formatTime(inc.first_observed_at)],
        ["Last seen", formatTime(inc.last_observed_at)],
        ["Model", inc.model_name],
    ];
    rows.forEach(([label, value]) => {
        dl.append(el("dt", "", label), el("dd", "", value));
    });
    els.incidentDetail.replaceChildren(
        el("h4", "rd-heading", `${TYPE_LABEL[inc.incident_type] ?? inc.incident_type} #${inc.id}`),
        dl,
        el(
            "p",
            "rd-disclaimer",
            "Model detections are not verified until an administrator confirms them. Confidence is not a calibrated probability.",
        ),
    );
}

function renderHotspots(hotspots) {
    els.hotspots.replaceChildren();
    if (!hotspots.length) {
        els.hotspots.append(el("li", "rd-muted", "No hotspots yet. A hotspot needs reports from at least two separate rides."));
        return;
    }
    hotspots.slice(0, 20).forEach((h) => {
        const li = el("li", `rd-hotspot is-${h.severity.toLowerCase()}`);
        li.append(
            el("strong", "", `${TYPE_LABEL[h.incident_type] ?? h.incident_type} hotspot`),
            el("span", "rd-badge", `${h.severity} · ${STATUS_LABEL[h.verification_status] ?? h.verification_status}`),
            el("span", "rd-muted", `${h.independent_report_count} independent reports · ${h.incident_count} incidents`),
        );
        els.hotspots.append(li);
    });
}

function drawMap(incidents, hotspots) {
    clearRoadDamageLayer();
    incidents.forEach((inc) => {
        if (inc.latitude === null || inc.longitude === null) return;
        showRoadDamageLayer.incident({
            id: inc.id,
            latitude: inc.latitude,
            longitude: inc.longitude,
            type: inc.incident_type,
            status: inc.verification_status,
            label: `${TYPE_LABEL[inc.incident_type] ?? inc.incident_type} #${inc.id}`,
            onSelect: () => showIncident(inc.id),
        });
    });
    hotspots.forEach((h) => {
        showRoadDamageLayer.hotspot({
            latitude: h.latitude,
            longitude: h.longitude,
            severity: h.severity,
            label: `${TYPE_LABEL[h.incident_type] ?? h.incident_type} hotspot · ${h.independent_report_count} rides`,
        });
    });
}

/** Forward the latest usable GPS fix, at most every VEHICLE_POSITION_MIN_MS. */
async function forwardPosition() {
    if (!VEHICLE_POSITION_TOKEN) return;
    const snapshot = getGpsSnapshot();
    const fix = snapshot?.position;
    if (!fix || !Number.isFinite(fix.latitude) || !Number.isFinite(fix.longitude)) return;
    if (Number.isFinite(fix.accuracy) && fix.accuracy > 1000) return;
    const now = Date.now();
    if (now - lastPostedAt < VEHICLE_POSITION_MIN_MS) return;
    lastPostedAt = now;
    const result = await postVehiclePosition(fix, VEHICLE_POSITION_TOKEN, getActiveRideId());
    if (!result.ok && result.reason === "rejected" && result.status === 401) {
        setMessage("The server rejected the vehicle-position token.", "error");
    }
}

export async function refreshRoadDamage(includeStatus = false) {
    if (NEEDS_API_URL) {
        setMessage("Set Backend URL in Details to sync road damage.", "info");
        return;
    }
    try {
        const panelsOpen = document.querySelector(".side-panels")?.classList.contains("is-open") ?? true;
        const shouldFetchStatus = includeStatus || panelsOpen || !document.body.classList.contains("drive");
        const tasks = [fetchRoadIncidents(), fetchRoadHotspots()];
        if (shouldFetchStatus) tasks.push(fetchRoadDamageStatus());
        const [incidentsBody, hotspotsBody, status] = await Promise.all(tasks);
        if (status) {
            renderCamera(status.camera, status.model);
            renderDetections(status.events);
        }
        renderIncidents(incidentsBody.incidents);
        renderHotspots(hotspotsBody.hotspots);
        drawMap(incidentsBody.incidents, hotspotsBody.hotspots);
        window.dispatchEvent(new CustomEvent("rg:incidents-updated", { detail: { incidents: incidentsBody.incidents } }));
        setMessage("Road-damage data updated.", "success");
    } catch (error) {
        setMessage(error instanceof ApiError ? error.message : "Could not load road-damage data.", "error");
    }
}

function scheduleRefresh() {
    clearInterval(refreshTimer);
    refreshTimer = setInterval(() => {
        if (pageVisible) refreshRoadDamage();
    }, ROAD_DAMAGE_REFRESH_MS);
}

/** Wire the panel. Call once at start-up. Map layers are created when the map exists. */
export function initRoadDamage() {
    if (!els.refresh) return;
    els.refresh.addEventListener("click", () => refreshRoadDamage(true));
    els.toggle.addEventListener("change", () => setRoadDamageVisible(els.toggle.checked));
    document.addEventListener("visibilitychange", () => {
        pageVisible = document.visibilityState === "visible";
        if (pageVisible) refreshRoadDamage(false);
    });
    window.addEventListener("rg:details-opened", () => refreshRoadDamage(true));
    window.addEventListener(GPS_POSITION_EVENT, forwardPosition);
    window.addEventListener("rg:report-saved", () => refreshRoadDamage(false));
    refreshRoadDamage(false);
    scheduleRefresh();
}
