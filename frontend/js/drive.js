/** One-tap driving mode for app.html: GPS, route, analysis, ride and camera. */

const $ = (id) => document.getElementById(id);
const go = $("drive-go");
const menu = $("drive-menu");
const panels = document.querySelector(".side-panels");

let driving = false;
let needsRoute = false;
let wakeLock = null;

const press = (id) => {
    if (!$(id).disabled) $(id).click();
};

async function keepAwake() {
    try {
        wakeLock = await navigator.wakeLock?.request("screen");
    } catch {
        wakeLock = null;
    }
}

go.addEventListener("click", () => {
    driving = !driving;
    go.textContent = driving ? "Stop" : "Go";
    if (driving) {
        needsRoute = true;
        press("gps-start");
        press("ride-start");
        if ($("toggle").textContent === "Start camera") press("toggle");
        keepAwake();
    } else {
        press("gps-stop");
        press("ride-end");
        if ($("toggle").textContent === "Stop camera") press("toggle");
        wakeLock?.release();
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
    menu.setAttribute("aria-expanded", String(panels.classList.toggle("is-open")));
});

$("view").addEventListener("click", () => $("view").classList.toggle("is-large"));

document.addEventListener("visibilitychange", () => {
    if (driving && document.visibilityState === "visible") keepAwake();
});
