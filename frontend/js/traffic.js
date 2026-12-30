/**
 * Live traffic panel (optional TomTom integration).
 *
 * Traffic is fetched only when the user clicks Check traffic, for the route
 * currently shown. Results are not refreshed on GPS updates. Results older than
 * TRAFFIC_STALE_MS are labelled stale so the rider knows to refresh.
 */

import { ApiError, fetchTraffic } from "./api.js";
import { TRAFFIC_STALE_MS } from "./config.js";

/** Same limit as the backend route validation. */
const TRAFFIC_MAX_POINTS = 2000;

/** Evenly spaced points, keeping the first and last, never more than `max`. */
function thinRoute(points, max) {
    if (points.length <= max) return points;
    const step = (points.length - 1) / (max - 1);
    return Array.from({ length: max }, (_, i) => points[Math.round(i * step)]);
}
import { getRouteGeometry, ROUTE_CHANGED_EVENT } from "./route.js";
import { showTrafficMarkers, clearTrafficMarkers, setTrafficVisible } from "./map.js";

const els = {
    button: document.getElementById("traffic-button"),
    message: document.getElementById("traffic-message"),
    toggle: document.getElementById("traffic-toggle"),
    summary: document.getElementById("traffic-summary"),
    stale: document.getElementById("traffic-stale"),
    flow: document.getElementById("traffic-flow"),
    incidents: document.getElementById("traffic-incidents"),
    notes: document.getElementById("traffic-notes"),
    source: document.getElementById("traffic-source"),
};

/** Last result and the route key it was fetched for. */
let current = null;
let fetchedAt = 0;
let inFlight = false;

const CONGESTION_LABEL = {
    free: "Free flow",
    slow: "Slow",
    congested: "Congested",
    blocked: "Closed",
    unknown: "No data",
};

function setMessage(text, kind = "info") {
    els.message.textContent = text;
    els.message.className = `traffic-message is-${kind}`;
}

function setBusy(busy) {
    els.button.disabled = busy;
    els.button.textContent = busy ? "Checking…" : "Check traffic";
}

function formatSpeed(value) {
    return value === null || value === undefined ? "—" : `${Math.round(value)} km/h`;
}

/** Summarise flow samples into one overall label: the worst state found. */
function overallCongestion(samples) {
    const rank = { blocked: 4, congested: 3, slow: 2, free: 1, unknown: 0 };
    return samples.reduce((worst, sample) => (rank[sample.congestion] > rank[worst] ? sample.congestion : worst), "unknown");
}

function renderFlow(samples) {
    els.flow.replaceChildren();
    if (samples.length === 0) {
        const li = document.createElement("li");
        li.className = "traffic-muted";
        li.textContent = "No speed data for this route.";
        els.flow.append(li);
        return;
    }
    samples.forEach((sample, index) => {
        const li = document.createElement("li");
        li.className = `traffic-flow-item is-${sample.congestion}`;
        const label = document.createElement("span");
        label.textContent = `Point ${index + 1}`;
        const state = document.createElement("span");
        state.className = "traffic-state";
        state.textContent = CONGESTION_LABEL[sample.congestion] ?? "No data";
        const speed = document.createElement("span");
        speed.className = "traffic-speed";
        speed.textContent = `${formatSpeed(sample.current_speed_kmh)} / ${formatSpeed(sample.free_flow_speed_kmh)}`;
        li.append(label, state, speed);
        els.flow.append(li);
    });
}

function renderIncidents(incidents) {
    els.incidents.replaceChildren();
    if (incidents.length === 0) {
        const li = document.createElement("li");
        li.className = "traffic-muted";
        li.textContent = "No incidents reported near this route.";
        els.incidents.append(li);
        return;
    }
    incidents.forEach((incident) => {
        const li = document.createElement("li");
        li.className = "traffic-incident";
        const title = document.createElement("strong");
        title.textContent = incident.category;
        const text = document.createElement("span");
        text.textContent = incident.road_name ? `${incident.description} · ${incident.road_name}` : incident.description;
        const delay = document.createElement("span");
        delay.className = "traffic-muted";
        delay.textContent = incident.delay_seconds ? `Delay about ${Math.round(incident.delay_seconds / 60)} min` : "";
        li.append(title, text, delay);
        els.incidents.append(li);
    });
}

function render(report) {
    els.summary.hidden = false;
    els.summary.dataset.level = overallCongestion(report.flow);
    els.summary.textContent = report.status === "not_configured"
        ? "Live traffic is not configured."
        : `Overall: ${CONGESTION_LABEL[overallCongestion(report.flow)]}`;

    renderFlow(report.flow);
    renderIncidents(report.incidents);

    els.notes.replaceChildren();
    report.notes.forEach((note) => {
        const li = document.createElement("li");
        li.textContent = note;
        els.notes.append(li);
    });
    els.source.textContent = `Source: ${report.source}. Traffic can change quickly.`;
    updateStale();
}

function updateStale() {
    const stale = current !== null && Date.now() - fetchedAt > TRAFFIC_STALE_MS;
    els.stale.hidden = !stale;
    if (stale) els.stale.textContent = "Traffic data is more than 5 minutes old. Check again for current conditions.";
}

/** Forget traffic results, e.g. when the route changes. */
export function clearTraffic() {
    current = null;
    clearTrafficMarkers();
    els.summary.hidden = true;
    els.stale.hidden = true;
    els.flow.replaceChildren();
    els.incidents.replaceChildren();
    els.notes.replaceChildren();
    els.source.textContent = "";
    setMessage("");
}

async function checkTraffic() {
    if (inFlight) return;
    const route = getRouteGeometry();
    if (!route) {
        setMessage("Calculate a route first, then check traffic along it.", "error");
        return;
    }
    if (current && current.routeKey === route.key && Date.now() - fetchedAt <= TRAFFIC_STALE_MS) {
        setMessage("Traffic for this route was checked recently. Use Check traffic again after a few minutes.", "info");
        return;
    }

    inFlight = true;
    setBusy(true);
    setMessage("Loading live traffic…", "info");
    try {
        // Send at most 2000 points, thinning long routes as the analysis panel does.
        const points = thinRoute(route.points, TRAFFIC_MAX_POINTS);
        const report = await fetchTraffic(points);
        current = { routeKey: route.key, report };
        fetchedAt = Date.now();
        showTrafficMarkers(report.incidents, report.flow);
        setTrafficVisible(els.toggle.checked);
        render(report);
        if (report.status === "not_configured") {
            setMessage("Add a TomTom key in backend/.env to enable live traffic.", "info");
        } else if (report.status === "unavailable") {
            setMessage("Live traffic is unavailable right now.", "error");
        } else {
            setMessage("Traffic updated.", "success");
        }
    } catch (error) {
        setMessage(error instanceof ApiError ? error.message : "Could not load traffic.", "error");
    } finally {
        inFlight = false;
        setBusy(false);
    }
}

/** Wire the traffic controls. Call once at startup. */
export function initTrafficControls() {
    if (!els.button) return;
    els.button.addEventListener("click", checkTraffic);
    els.toggle.addEventListener("change", () => setTrafficVisible(els.toggle.checked));
    // The traffic result belongs to a route; a new route makes it stale.
    window.addEventListener(ROUTE_CHANGED_EVENT, clearTraffic);
    setInterval(updateStale, 30000);
}
