/**
 * Road geometry analysis controller (Stage 4).
 *
 * Analysis runs only when the user clicks Analyse Road, for the route currently
 * shown. The result is kept until the route changes, so toggling the layer never
 * calls the backend again. Findings are shown as map markers and in a list.
 */

import { ApiError, analyseRoad } from "./api.js";
import { ANALYSIS_MAX_POINTS } from "./config.js";
import {
    clearAnalysisMarkers,
    focusAnalysisFeature,
    setAnalysisVisible,
    showAnalysisMarkers,
} from "./map.js";
import { getRouteGeometry, ROUTE_CHANGED_EVENT } from "./route.js";

const els = {
    button: document.getElementById("analysis-button"),
    message: document.getElementById("analysis-message"),
    toggle: document.getElementById("analysis-toggle"),
    summary: document.getElementById("analysis-summary"),
    advisory: document.getElementById("analysis-advisory"),
    list: document.getElementById("analysis-list"),
    detail: document.getElementById("analysis-detail"),
    notes: document.getElementById("analysis-notes"),
    disclaimer: document.getElementById("analysis-disclaimer"),
};

/** Result for the route it was computed for: {routeKey, result}. */
let current = null;
let inFlight = false;

const ADVISORY_LABEL = {
    HIGH: "High – extra caution",
    MEDIUM: "Medium – be attentive",
    LOW: "Low – normal geometry",
    UNKNOWN: "Unknown – insufficient road data",
};

function setMessage(text, kind = "info") {
    els.message.textContent = text;
    els.message.className = `analysis-message is-${kind}`;
}

function setBusy(busy) {
    els.button.disabled = busy;
    els.button.textContent = busy ? "Analysing…" : "Analyse road";
}

/** Downsample a route to at most ANALYSIS_MAX_POINTS, keeping the first and last point. */
function downsample(points) {
    if (points.length <= ANALYSIS_MAX_POINTS) return points;
    const step = (points.length - 1) / (ANALYSIS_MAX_POINTS - 1);
    const out = [];
    for (let i = 0; i < ANALYSIS_MAX_POINTS; i += 1) {
        out.push(points[Math.round(i * step)]);
    }
    return out;
}

function renderList(features) {
    els.list.replaceChildren();
    features.forEach((feature, index) => {
        const item = document.createElement("li");
        item.className = "feature-item";

        const button = document.createElement("button");
        button.type = "button";
        button.className = `feature-button rg-advisory-${feature.advisory.toLowerCase()}`;
        button.dataset.index = String(index);

        const badge = document.createElement("span");
        badge.className = "feature-badge";
        badge.textContent = feature.advisory;

        const label = document.createElement("span");
        label.className = "feature-label";
        label.textContent = featureTitle(feature);

        button.append(badge, label);
        button.addEventListener("click", () => selectFeature(index));
        item.append(button);
        els.list.append(item);
    });
}

function featureTitle(feature) {
    switch (feature.feature_type) {
        case "sharp_bend": return "Sharp bend";
        case "bend": return "Bend";
        case "intersection": return "Intersection";
        case "roundabout": return "Roundabout";
        default: return "Road feature";
    }
}

/** Show one finding's explanation, road details and source in the detail panel. */
function selectFeature(index) {
    if (!current) return;
    const feature = current.result.features[index];
    if (!feature) return;

    focusAnalysisFeature(feature, index);
    els.list.querySelectorAll(".feature-button").forEach((button) => {
        button.classList.toggle("is-selected", Number(button.dataset.index) === index);
    });

    els.detail.hidden = false;
    els.detail.replaceChildren();
    const title = document.createElement("strong");
    title.textContent = `${featureTitle(feature)} · ${feature.advisory}`;
    const text = document.createElement("p");
    text.textContent = feature.explanation;
    els.detail.append(title, text);

    const facts = [];
    if (feature.turning_angle_deg !== null) facts.push(`Turn: ${feature.turning_angle_deg}°`);
    if (feature.road_name) facts.push(`Road: ${feature.road_name}`);
    if (feature.road_class) facts.push(`Road type: ${feature.road_class}`);
    if (facts.length) {
        const meta = document.createElement("p");
        meta.className = "feature-meta";
        meta.textContent = facts.join(" · ");
        els.detail.append(meta);
    }
}

function renderResult(result) {
    window.dispatchEvent(new CustomEvent("rg:analysis", {
        detail: { features: result.features, points: getRouteGeometry()?.points ?? [] },
    }));
    current = { routeKey: current?.routeKey ?? null, result };
    els.summary.hidden = false;
    els.advisory.textContent = ADVISORY_LABEL[result.overall_advisory] ?? result.overall_advisory;
    els.advisory.className = `analysis-advisory rg-advisory-${result.overall_advisory.toLowerCase()}`;

    els.notes.replaceChildren();
    result.notes.forEach((note) => {
        const li = document.createElement("li");
        li.textContent = note;
        els.notes.append(li);
    });
    els.disclaimer.textContent = `${result.disclaimer} Source: ${result.data_source}.`;

    if (result.features.length === 0) {
        els.list.replaceChildren();
        els.detail.hidden = true;
        clearAnalysisMarkers();
        setMessage(result.status === "partial"
            ? "Road data was unavailable, so junctions could not be checked."
            : "No significant bends or junctions found on this route.", "info");
        return;
    }

    renderList(result.features);
    showAnalysisMarkers(result.features, selectFeature);
    els.detail.hidden = true;
    setAnalysisVisible(els.toggle.checked);
    setMessage(`${result.features.length} feature${result.features.length === 1 ? "" : "s"} found on this route.`, "success");
}

/** Forget the analysis, e.g. when the route changes. */
export function clearAnalysis() {
    window.dispatchEvent(new CustomEvent("rg:analysis"));
    current = null;
    clearAnalysisMarkers();
    els.summary.hidden = true;
    els.list.replaceChildren();
    els.detail.hidden = true;
    setMessage("");
}

async function analyse() {
    if (inFlight) return;
    const route = getRouteGeometry();
    if (!route) {
        setMessage("Calculate a route first, then analyse it.", "error");
        return;
    }
    if (current && current.routeKey === route.key) {
        setMessage("This route is already analysed.", "info");
        return;
    }

    inFlight = true;
    setBusy(true);
    setMessage("Retrieving road information…", "info");
    try {
        const result = await analyseRoad(downsample(route.points));
        current = { routeKey: route.key, result };
        renderResult(result);
    } catch (error) {
        setMessage(error instanceof ApiError ? error.message : "Road analysis failed.", "error");
    } finally {
        inFlight = false;
        setBusy(false);
    }
}

/** Wire up the analysis controls. Call once at startup. */
export function initAnalysisControls() {
    if (!els.button) return;
    els.button.addEventListener("click", analyse);
    els.toggle.addEventListener("change", () => setAnalysisVisible(els.toggle.checked));
    // A new or cleared route makes the old findings stale.
    window.addEventListener(ROUTE_CHANGED_EVENT, clearAnalysis);
    setAnalysisVisible(els.toggle.checked);
}
