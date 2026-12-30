/**
 * Sharp-bend alerts: warns on screen and by voice when a sharp bend is ahead on
 * the analysed route. Works on the device from GPS fixes; no backend calls.
 */

const WARN_DISTANCE_M = 200;
const OFF_ROUTE_M = 60;

const text = document.getElementById("alert-text");
const voice = document.getElementById("alert-voice");

let points = [];
let bends = [];
const spoken = new Set();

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
        .map((f) => ({ along: locate(f).along }));
    text.textContent = points.length ? "No sharp bend nearby" : "No live alerts";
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
    bends.forEach((bend, index) => {
        const distance = bend.along - here.along;
        if (distance >= 0 && distance <= WARN_DISTANCE_M && (!next || distance < next.distance)) {
            next = { index, distance };
        }
    });
    if (!next) {
        text.textContent = "No sharp bend nearby";
        return;
    }
    text.textContent = `Sharp bend in ${Math.round(next.distance / 10) * 10} m. Slow down.`;
    if (!spoken.has(next.index)) {
        spoken.add(next.index);
        say("Sharp bend ahead. Slow down.");
    }
});

// Browsers allow speech only after a user action, so confirm on the first tap.
voice?.addEventListener("change", () => say("Voice alerts on"));
document.getElementById("gps-start")?.addEventListener("click", () => say("Alerts ready"));
