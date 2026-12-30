/** One-tap driving mode for app.html: GPS, route, analysis, ride and camera. */

const $ = (id) => document.getElementById(id);
const go = $("drive-go");
const menu = $("drive-menu");
const panels = document.querySelector(".side-panels");

let driving = false;
let needsRoute = false;
let cameraRunning = false;
let wakeLock = null;

const press = (id) => {
    const el = $(id);
    if (el && !el.disabled) el.click();
};

async function keepAwake() {
    try {
        wakeLock = await navigator.wakeLock?.request("screen");
        wakeLock?.addEventListener("release", () => {
            wakeLock = null;
        });
    } catch {
        wakeLock = null;
    }
}

window.addEventListener("rg:camera-state", (event) => {
    cameraRunning = Boolean(event.detail?.running);
});

go.addEventListener("click", () => {
    driving = !driving;
    go.textContent = driving ? "Stop" : "Go";
    go.dataset.driving = driving ? "true" : "false";
    if (driving) {
        needsRoute = true;
        press("gps-start");
        press("ride-start");
        if (!cameraRunning) press("toggle");
        keepAwake();
    } else {
        press("gps-stop");
        press("ride-end");
        if (cameraRunning) press("toggle");
        wakeLock?.release();
        wakeLock = null;
    }
});

// A route needs a GPS position, so calculate it after the first good fix.
window.addEventListener("rg:gps-position", (event) => {
    if (driving && needsRoute && event.detail?.usable && !$("route-button").disabled) {
        needsRoute = false;
        press("route-button");
    }
});

window.addEventListener("rg:route-changed", (event) => {
    if (driving && event.detail?.route) press("analysis-button");
});

menu.addEventListener("click", () => {
    const open = panels.classList.toggle("is-open");
    menu.setAttribute("aria-expanded", String(open));
    document.body.classList.toggle("sheet-open", open);
    if (open) window.dispatchEvent(new CustomEvent("rg:details-opened"));
});

$("view").addEventListener("click", () => $("view").classList.toggle("is-large"));

document.addEventListener("visibilitychange", () => {
    if (driving && document.visibilityState === "visible") keepAwake();
});
