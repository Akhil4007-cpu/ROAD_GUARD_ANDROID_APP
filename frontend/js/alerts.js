/**
 * Safety alerts: warns on screen and by voice when a sharp bend or a verified
 * road-damage report is ahead on the analysed route. Distances are worked out on
 * the device; reports are refreshed from the backend.
 */

import { fetchRoadIncidents } from "./api.js";
import { ROAD_DAMAGE_REFRESH_MS } from "./config.js";

const WARN_DISTANCE_M = 200;
const OFF_ROUTE_M = 60;

const text = document.getElementById("alert-text");
const voice = document.getElementById("alert-voice");

let points = [];
let bends = [];
const spoken = new Set();
let reports = [];
let hazards = [];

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
        hazards.push({ id: `report-${r.id}`, along: spot.along, name });
    }
}

async function refreshReports() {
    try {
        reports = (await fetchRoadIncidents()).incidents;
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

function say(message) {
    if (!voice?.checked || !window.speechSynthesis) return;
    window.speechSynthesis.speak(new SpeechSynthesisUtterance(message));
}

window.addEventListener("rg:analysis", (event) => {
    spoken.clear();
    points = event.detail?.points ?? [];
    bends = (event.detail?.features ?? [])
        .filter((f) => f.feature_type === "sharp_bend")
        .map((f, i) => ({ id: `bend-${i}`, along: locate(f).along, name: "sharp bend" }));
    placeReports();
    text.textContent = points.length ? "No hazard nearby" : "No live alerts";
});

window.addEventListener("rg:gps-position", (event) => {
    const fix = event.detail;
    if (!fix?.usable || !points.length) return;
    const here = locate(fix);
    if (here.offset > OFF_ROUTE_M) {
        text.textContent = "Off the route: alerts paused";
        return;
    }
    let next = null;
    [...bends, ...hazards].forEach((item) => {
        const distance = item.along - here.along;
        if (distance >= 0 && distance <= WARN_DISTANCE_M && (!next || distance < next.distance)) {
            next = { ...item, distance };
        }
    });
    if (!next) {
        text.textContent = "No hazard nearby";
        return;
    }
    const name = next.name.charAt(0).toUpperCase() + next.name.slice(1);
    text.textContent = `${name} in ${Math.round(next.distance / 10) * 10} m. Slow down.`;
    if (!spoken.has(next.id)) {
        spoken.add(next.id);
        say(`${name} ahead. Slow down.`);
    }
});

refreshReports();
setInterval(refreshReports, ROAD_DAMAGE_REFRESH_MS);

// Browsers allow speech only after a user action, so confirm on the first tap.
voice?.addEventListener("change", () => say("Voice alerts on"));
document.getElementById("gps-start")?.addEventListener("click", () => say("Alerts ready"));
