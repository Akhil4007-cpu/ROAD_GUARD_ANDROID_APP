/**
 * Confirm and send on-device detections within a 2-second time window.
 *
 * Uses a miss-tolerant sliding window (instead of strict consecutive frames) so a
 * 2-second pothole sighting on a slower phone is never lost to a single dropped frame.
 * Reuses live GPS from gps.js when fresh, attaches the active ride session, and
 * retries transient failures in memory.
 */

import { API_BASE_URL } from "./config.js";

const CONFIRM_HITS = 2;          // Minimum detections inside the window to confirm.
const WINDOW_MS = 2500;          // 2-second detection window (small margin for frame jitter).
const MISS_GRACE_MS = 1200;      // Keep a sighting alive across a brief missed frame.
const COOLDOWN_MS = 30000;       // Per-class cooldown after a successful send.
const ALERT_COOLDOWN_MS = 6000;  // Per-class cooldown for immediate on-device voice alerts.
const REQUEST_TIMEOUT_MS = 15000;
const LIVE_GPS_MAX_AGE_MS = 9000;
const LIVE_GPS_MAX_ACC_M = 50;
const MAX_RETRIES = 2;

const token = document.getElementById("report-token");
const status = document.getElementById("report-status");

// label -> { firstAt, lastAt, hits, bestScore, bestPhotoBase64 }
const tracks = new Map();
const sentAt = new Map();
const alertedAt = new Map();
const queue = [];
let busy = false;
let latestGps = null;
let activeRideId = null;

if (token) {
    token.value = localStorage.getItem("rg-report-token") ?? "";
    const saveToken = () => localStorage.setItem("rg-report-token", token.value.trim());
    token.addEventListener("input", saveToken);
    token.addEventListener("change", saveToken);
}

window.addEventListener("rg:gps-position", (event) => {
    const fix = event.detail;
    if (fix && Number.isFinite(fix.latitude) && Number.isFinite(fix.longitude)) {
        latestGps = fix;
    }
});

window.addEventListener("rg:ride-changed", (event) => {
    activeRideId = event.detail?.ride?.id ?? null;
});

function setStatus(text) {
    if (status) status.textContent = text;
}

function getFreshLivePosition() {
    if (!latestGps) return null;
    const ageMs = Date.now() - (latestGps.timestamp ?? 0);
    if (ageMs < 0 || ageMs > LIVE_GPS_MAX_AGE_MS) return null;
    if (!Number.isFinite(latestGps.accuracy) || latestGps.accuracy > LIVE_GPS_MAX_ACC_M) return null;
    return {
        coords: {
            latitude: latestGps.latitude,
            longitude: latestGps.longitude,
            accuracy: latestGps.accuracy,
        },
        timestamp: latestGps.timestamp,
    };
}

function getPosition() {
    const live = getFreshLivePosition();
    if (live) return Promise.resolve(live);
    return new Promise((resolve, reject) => {
        if (!navigator.geolocation) {
            reject(new Error("GPS is not supported on this device."));
            return;
        }
        navigator.geolocation.getCurrentPosition(resolve, reject, {
            enableHighAccuracy: true,
            maximumAge: 5000,
            timeout: 10000,
        });
    });
}

async function postReport(item) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    try {
        const response = await fetch(`${API_BASE_URL}/api/road-damage/phone-reports`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Report-Token": item.tokenValue,
            },
            body: JSON.stringify(item.payload),
            signal: controller.signal,
        });
        let body = null;
        try {
            body = await response.json();
        } catch {
            body = null;
        }
        return { ok: response.ok, status: response.status, body };
    } finally {
        clearTimeout(timer);
    }
}

async function flushQueue() {
    if (busy || !queue.length) return;
    busy = true;
    try {
        while (queue.length) {
            const item = queue.shift();
            try {
                const { ok, status: httpStatus, body } = await postReport(item);
                if (ok) {
                    sentAt.set(item.label, Date.now());
                    setStatus(`${item.label} report saved (#${body?.incident_id ?? "?"}).`);
                    window.dispatchEvent(new CustomEvent("rg:report-saved", {
                        detail: { label: item.label, incident_id: body?.incident_id, created: body?.created },
                    }));
                } else if (httpStatus >= 500 && item.attempts < MAX_RETRIES) {
                    item.attempts += 1;
                    queue.unshift(item);
                    setStatus(`Retrying ${item.label} report (${item.attempts}/${MAX_RETRIES})…`);
                    await new Promise((r) => setTimeout(r, 1500));
                } else {
                    const detail = body && typeof body.detail === "string" ? body.detail : `HTTP ${httpStatus}`;
                    setStatus(`Not saved: ${detail}`);
                }
            } catch (error) {
                if (item.attempts < MAX_RETRIES) {
                    item.attempts += 1;
                    queue.unshift(item);
                    setStatus(`Network slow · retrying ${item.label} (${item.attempts}/${MAX_RETRIES})…`);
                    await new Promise((r) => setTimeout(r, 1500));
                } else {
                    const msg = error?.name === "AbortError" ? "request timed out" : (error?.message ?? "network error");
                    setStatus(`Not saved: ${msg}`);
                }
            }
        }
    } finally {
        busy = false;
    }
}

async function enqueueConfirmed(label, track) {
    const tokenValue = token?.value?.trim() ?? "";
    if (!tokenValue) {
        setStatus(`${label} detected! Enter report password in Details to save.`);
        return;
    }
    setStatus(`Saving ${label} report…`);
    try {
        const fix = await getPosition();
        const fixAgeS = Math.max(0, (Date.now() - fix.timestamp) / 1000);
        queue.push({
            label,
            tokenValue,
            attempts: 0,
            payload: {
                class_name: label,
                confidence: track.bestScore,
                latitude: fix.coords.latitude,
                longitude: fix.coords.longitude,
                accuracy_m: fix.coords.accuracy,
                fix_age_s: fixAgeS,
                photo_base64: track.bestPhotoBase64,
                ride_session_id: activeRideId,
                frame_hits: track.hits,
            },
        });
        flushQueue();
    } catch (error) {
        setStatus(`Not saved: ${error?.message ?? "Could not get GPS position."}`);
    }
}

function captureSnapshot(photo) {
    try {
        return photo.toDataURL("image/jpeg", 0.72).split(",")[1];
    } catch {
        return null;
    }
}

export function report(found, photo) {
    const now = Date.now();
    // Pick highest-confidence detection per class from this frame.
    const bestByLabel = new Map();
    for (const d of found) {
        const prev = bestByLabel.get(d.label);
        if (!prev || d.score > prev.score) bestByLabel.set(d.label, d);
    }

    // Expire stale tracks after MISS_GRACE_MS (single missed frame will not wipe progress).
    for (const [label, track] of tracks.entries()) {
        if (!bestByLabel.has(label) && now - track.lastAt > MISS_GRACE_MS) {
            tracks.delete(label);
        }
    }

    for (const [label, det] of bestByLabel.entries()) {
        let track = tracks.get(label);
        if (!track || now - track.firstAt > WINDOW_MS) {
            track = { firstAt: now, lastAt: now, hits: 0, bestScore: 0, bestPhotoBase64: null };
            tracks.set(label, track);
        }
        track.lastAt = now;
        track.hits += 1;
        if (det.score >= track.bestScore || !track.bestPhotoBase64) {
            const snap = captureSnapshot(photo);
            if (snap) {
                track.bestScore = det.score;
                track.bestPhotoBase64 = snap;
            }
        }

        if (track.hits >= CONFIRM_HITS) {
            // Immediate on-device alert regardless of upload/token status.
            if (now - (alertedAt.get(label) ?? 0) > ALERT_COOLDOWN_MS) {
                alertedAt.set(label, now);
                window.dispatchEvent(new CustomEvent("rg:phone-detection", {
                    detail: { label, confidence: track.bestScore, hits: track.hits },
                }));
            }

            if (now - (sentAt.get(label) ?? 0) > COOLDOWN_MS && track.bestPhotoBase64) {
                const confirmed = { ...track };
                sentAt.set(label, now); // Optimistically gate to prevent duplicate sends during GPS lookup.
                tracks.delete(label);
                enqueueConfirmed(label, confirmed);
            }
        }
    }
}
