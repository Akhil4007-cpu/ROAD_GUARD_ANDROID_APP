/**
 * Ride session controls: start and end a ride through the backend.
 *
 * Only the session status is stored on the server. GPS points are not sent.
 * At most one ride is active; the server enforces this and the UI reflects it.
 */

import { ApiError, closeRide, fetchActiveRide, startRide } from "./api.js";

const els = {
    startButton: document.getElementById("ride-start"),
    endButton: document.getElementById("ride-end"),
    cancelButton: document.getElementById("ride-cancel"),
    status: document.getElementById("ride-status"),
    message: document.getElementById("ride-message"),
};

/** The active session as returned by the API, or null. */
let activeRide = null;
let busy = false;
let timer = null;

/** Current active ride session id, or null. */
export function getActiveRideId() {
    return activeRide?.id ?? null;
}

function notifyRideChanged() {
    window.dispatchEvent(new CustomEvent("rg:ride-changed", { detail: { ride: activeRide } }));
}

function formatElapsed(seconds) {
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    const s = seconds % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function setMessage(text, kind = "info") {
    els.message.textContent = text;
    els.message.className = `ride-message is-${kind}`;
}

function render() {
    els.startButton.disabled = busy || activeRide !== null;
    els.endButton.disabled = busy || activeRide === null;
    els.cancelButton.disabled = busy || activeRide === null;
    if (!activeRide) {
        els.status.textContent = "No ride in progress";
        els.status.classList.remove("is-active");
        return;
    }
    els.status.classList.add("is-active");
    els.status.textContent = `Ride in progress · ${formatElapsed(elapsedSeconds())}`;
}

function elapsedSeconds() {
    if (!activeRide || !activeRide.start_time) return 0;
    // Backend times are naive UTC; treat them as UTC for the elapsed display.
    const started = Date.parse(`${activeRide.start_time}Z`);
    if (Number.isNaN(started)) return 0;
    return Math.max(0, Math.floor((Date.now() - started) / 1000));
}

function startTicking() {
    stopTicking();
    timer = setInterval(render, 1000);
}

function stopTicking() {
    if (timer !== null) {
        clearInterval(timer);
        timer = null;
    }
}

async function withBusy(action) {
    busy = true;
    render();
    try {
        return await action();
    } finally {
        busy = false;
        render();
    }
}

async function onStart() {
    await withBusy(async () => {
        try {
            activeRide = await startRide();
            notifyRideChanged();
            setMessage("Ride started.", "success");
            startTicking();
        } catch (error) {
            setMessage(error instanceof ApiError ? error.message : "Could not start the ride.", "error");
        }
    });
}

async function onClose(action) {
    if (!activeRide) return;
    const verb = action === "end" ? "Ride ended." : "Ride cancelled.";
    await withBusy(async () => {
        try {
            await closeRide(activeRide.id, action);
            activeRide = null;
            notifyRideChanged();
            stopTicking();
            setMessage(verb, "success");
        } catch (error) {
            setMessage(error instanceof ApiError ? error.message : "Could not update the ride.", "error");
            // If the server says the ride is already closed, resync the view.
            await syncActive();
        }
    });
}

/** Load any active ride from the server, e.g. after a page reload. */
async function syncActive() {
    try {
        activeRide = await fetchActiveRide();
        notifyRideChanged();
        if (activeRide) startTicking();
        else stopTicking();
    } catch (error) {
        setMessage(error instanceof ApiError ? error.message : "Could not check ride status.", "error");
    }
    render();
}

/** Wire the ride buttons and load the current ride state. Call once at startup. */
export function initRideControls() {
    if (!els.startButton) return;
    els.startButton.addEventListener("click", onStart);
    els.endButton.addEventListener("click", () => onClose("end"));
    els.cancelButton.addEventListener("click", () => onClose("cancel"));
    render();
    syncActive();
}
