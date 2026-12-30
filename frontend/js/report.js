/** Send a report when the same damage type is seen in several frames in a row. */

import { API_BASE_URL } from "./config.js";

const FRAMES_NEEDED = 3;
const COOLDOWN_MS = 30000;

const token = document.getElementById("report-token");
const status = document.getElementById("report-status");
const hits = new Map();
const sentAt = new Map();
let busy = false;

token.value = localStorage.getItem("rg-report-token") ?? "";
token.addEventListener("change", () => localStorage.setItem("rg-report-token", token.value));

function position() {
    return new Promise((resolve, reject) => {
        navigator.geolocation.getCurrentPosition(resolve, reject, {
            enableHighAccuracy: true,
            maximumAge: 5000,
            timeout: 10000,
        });
    });
}

async function send(detection, photo) {
    busy = true;
    try {
        const photoBase64 = photo.toDataURL("image/jpeg", 0.75).split(",")[1];
        const fix = await position();
        const response = await fetch(`${API_BASE_URL}/api/road-damage/phone-reports`, {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-Report-Token": token.value },
            body: JSON.stringify({
                class_name: detection.label,
                confidence: detection.score,
                latitude: fix.coords.latitude,
                longitude: fix.coords.longitude,
                accuracy_m: fix.coords.accuracy,
                fix_age_s: Math.max(0, (Date.now() - fix.timestamp) / 1000),
                photo_base64: photoBase64,
            }),
        });
        const body = await response.json();
        if (response.ok) sentAt.set(detection.label, Date.now());
        status.textContent = response.ok
            ? `${detection.label} report saved (#${body.incident_id}).`
            : `Not saved: ${typeof body.detail === "string" ? body.detail : response.status}`;
    } catch (error) {
        status.textContent = `Not saved: ${error.message}`;
    } finally {
        busy = false;
    }
}

export function report(found, photo) {
    const seen = new Set(found.map((d) => d.label));
    for (const label of hits.keys()) if (!seen.has(label)) hits.delete(label);
    for (const label of seen) hits.set(label, (hits.get(label) ?? 0) + 1);
    if (busy || !token.value) return;
    const next = found.find(
        (d) => hits.get(d.label) >= FRAMES_NEEDED && Date.now() - (sentAt.get(d.label) ?? 0) > COOLDOWN_MS,
    );
    if (next) send(next, photo);
}
