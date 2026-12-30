/**
 * Safety alerts: warns on screen and by voice when a sharp bend, junction,
 * verified road-damage report, or live on-device camera detection is ahead.
 * Consumes shared incident updates from road_damage.js (no duplicate polling).
 */

import { fetchRoadIncidents } from "./api.js";
import { NEEDS_API_URL, ROAD_DAMAGE_REFRESH_MS } from "./config.js";

const WARN_DISTANCE_M = 200;
const ADVISORY_DISTANCE_M = 150;
const OFF_ROUTE_M = 60;
const LIVE_ALERT_HOLD_MS = 4000;

const text = document.getElementById("alert-text");
const voice = document.getElementById("alert-voice");

let points = [];
let routeFeatures = [];
const spoken = new Set();
let reports = [];
let hazards = [];
let liveAlertUntil = 0;
let sharedFeedActive = false;

/** Verified reports lying on the current route. */
function placeReports() {
    hazards = [];
    if (!points.length) return;
    for (const r of reports) {
        if (r.verification_status !== "VERIFIED") continue;
        const latitude = r.estimated_hazard_latitude ?? r.latitude;
        const longitude = r.estimated_hazard_longitude ?? r.longitude;
        if (latitude === null || longitude === null) continue;
        const spot = locate({ latitude, longitude });
        if (spot.offset > OFF_ROUTE_M) continue;
        const name = r.incident_type.replaceAll("_", " ").toLowerCase();
        hazards.push({ id: `report-${r.id}`, along: spot.along, name, level: "high", warnM: WARN_DISTANCE_M, speak: true });
    }
}

async function refreshReportsFallback() {
    if (sharedFeedActive || NEEDS_API_URL) return;
    try {
        reports = (await fetchRoadIncidents()).incidents ?? [];
        placeReports();
    } catch {
        // Keep the last known reports if the server cannot be reached.
    }
}

/** Nearest place on the route: {along, offset} in metres. */
function locate(p) {
    const ky = 111320;
    const kx = ky * Math.cos((p.latitude * Math.PI) / 180);
    const xy = (q) => [(q.longitude - p.longitude) * kx, (q.latitude - p.latitude) * ky];
    let best = { along: 0, offset: Infinity };
    let travelled = 0;
    for (let i = 1; i < points.length; i += 1) {
        const [ax, ay] = xy(points[i - 1]);
        const [bx, by] = xy(points[i]);
        const dx = bx - ax;
        const dy = by - ay;
        const length = Math.hypot(dx, dy);
        const t = length ? Math.min(1, Math.max(0, -(ax * dx + ay * dy) / (length * length))) : 0;
        const offset = Math.hypot(ax + t * dx, ay + t * dy);
        if (offset < best.offset) best = { along: travelled + t * length, offset };
        travelled += length;
    }
    return best;
}

function setBanner(message, level = "none") {
    if (!text) return;
    text.textContent = message;
    text.dataset.level = level;
}

function say(message, interrupt = false) {
    if (!voice?.checked || !window.speechSynthesis) return;
    if (interrupt) window.speechSynthesis.cancel();
    window.speechSynthesis.speak(new SpeechSynthesisUtterance(message));
}

// Shared incident feed from road_damage.js avoids duplicate network requests.
window.addEventListener("rg:incidents-updated", (event) => {
    sharedFeedActive = true;
    reports = event.detail?.incidents ?? [];
    placeReports();
});

// Immediate on-device alert when the phone camera confirms a hazard in a 2-second window.
window.addEventListener("rg:phone-detection", (event) => {
    const label = event.detail?.label ?? "hazard";
    const name = label.charAt(0).toUpperCase() + label.slice(1);
    liveAlertUntil = Date.now() + LIVE_ALERT_HOLD_MS;
    setBanner(`${name} detected ahead! Slow down.`, "high");
    say(`${name} detected ahead. Slow down.`, true);
});

// Local BDD100K proximity alert for close pedestrians, riders, bikes, or vehicles.
window.addEventListener("rg:traffic-detection", (event) => {
    if (Date.now() < liveAlertUntil) return; // Don't override an urgent road-damage alert.
    const kind = event.detail?.kind ?? "vehicle";
    const level = event.detail?.level ?? "medium";
    const label = event.detail?.label ?? kind;
    const display = label.charAt(0).toUpperCase() + label.slice(1);
    liveAlertUntil = Date.now() + 3000;
    if (kind === "pedestrian") {
        setBanner(`${display} close ahead! Slow down.`, "high");
        say(`${display} ahead. Slow down.`, true);
    } else {
        setBanner(`${display} close ahead. Keep distance.`, level);
        say(`${display} close ahead.`, false);
    }
});

window.addEventListener("rg:analysis", (event) => {
    spoken.clear();
    points = event.detail?.points ?? [];
    routeFeatures = (event.detail?.features ?? []).map((f, i) => {
        if (f.feature_type === "sharp_bend") {
            return { id: `feat-${i}`, along: locate(f).along, name: "sharp bend", level: "high", warnM: WARN_DISTANCE_M, speak: true };
        }
        if (f.feature_type === "roundabout") {
            return { id: `feat-${i}`, along: locate(f).along, name: "roundabout", level: "medium", warnM: ADVISORY_DISTANCE_M, speak: false };
        }
        if (f.feature_type === "intersection") {
            return { id: `feat-${i}`, along: locate(f).along, name: "intersection", level: "medium", warnM: ADVISORY_DISTANCE_M, speak: false };
        }
        return { id: `feat-${i}`, along: locate(f).along, name: "bend", level: "medium", warnM: ADVISORY_DISTANCE_M, speak: false };
    });
    placeReports();
    if (Date.now() > liveAlertUntil) {
        setBanner(points.length ? "No hazard nearby" : "No live alerts", "none");
    }
});

window.addEventListener("rg:gps-position", (event) => {
    const fix = event.detail;
    if (!fix?.usable || !points.length) return;
    if (Date.now() < liveAlertUntil) return;

    const here = locate(fix);
    if (here.offset > OFF_ROUTE_M) {
        setBanner("Off the route: alerts paused", "none");
        return;
    }

    let nextHigh = null;
    let nextMedium = null;
    for (const item of [...routeFeatures, ...hazards]) {
        const distance = item.along - here.along;
        if (distance < 0 || distance > item.warnM) continue;
        if (item.level === "high" && (!nextHigh || distance < nextHigh.distance)) {
            nextHigh = { ...item, distance };
        } else if (item.level === "medium" && (!nextMedium || distance < nextMedium.distance)) {
            nextMedium = { ...item, distance };
        }
    }

    const next = nextHigh ?? nextMedium;
    if (!next) {
        setBanner("No hazard nearby", "none");
        return;
    }

    const name = next.name.charAt(0).toUpperCase() + next.name.slice(1);
    const rounded = Math.round(next.distance / 10) * 10;
    const action = next.level === "high" ? "Slow down." : "Proceed carefully.";
    setBanner(`${name} in ${rounded} m. ${action}`, next.level);
    if (next.speak && !spoken.has(next.id)) {
        spoken.add(next.id);
        say(`${name} ahead. Slow down.`, true);
    }
});

// Fallback polling only if road_damage.js hasn't emitted a shared feed yet.
setTimeout(refreshReportsFallback, 2500);
setInterval(refreshReportsFallback, ROAD_DAMAGE_REFRESH_MS);

// Browsers allow speech only after a user action, so unlock on the first tap.
voice?.addEventListener("change", () => say("Voice alerts on"));
document.getElementById("gps-start")?.addEventListener("click", () => say("Alerts ready"));
document.getElementById("drive-go")?.addEventListener("click", () => say("Driving alerts active"));
