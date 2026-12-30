/**
 * Leaflet map wrapper: one-time initialisation, OpenStreetMap tiles,
 * result markers and the selected-location marker.
 *
 * Leaflet is loaded as a global (`L`) by a script tag in index.html.
 */

import {
    MAP_ATTRIBUTION,
    MAP_CENTER,
    MAP_INITIAL_ZOOM,
    MAP_MAX_ZOOM,
    MAP_TILE_URL,
} from "./config.js";

let map = null;
let resultsLayer = null;
let selectedMarker = null;
let resizeObserver = null;

function textNodeEl(text) {
    const span = document.createElement("span");
    span.textContent = String(text ?? "");
    return span;
}

/** Build a small, theme-matched marker. Uses HTML/CSS instead of image files. */
function markerIcon(className) {
    return L.divIcon({
        className: "",
        html: `<span class="rg-marker ${className}"></span>`,
        iconSize: [18, 18],
        iconAnchor: [9, 9],
        popupAnchor: [0, -10],
    });
}

/**
 * Create the map once. Later calls return the existing instance.
 *
 * @param {string} containerId Element id of the map container.
 * @param {{onTileError: Function, onTileLoad: Function}} handlers Tile status callbacks.
 * @returns {L.Map}
 */
export function initMap(containerId, handlers) {
    if (map) {
        return map;
    }
    if (typeof L === "undefined") {
        throw new Error("Map library (Leaflet) did not load.");
    }

    map = L.map(containerId, {
        center: MAP_CENTER,
        zoom: MAP_INITIAL_ZOOM,
        maxZoom: MAP_MAX_ZOOM,
        zoomControl: true,
        attributionControl: true,
    });

    const tiles = L.tileLayer(MAP_TILE_URL, {
        maxZoom: MAP_MAX_ZOOM,
        attribution: MAP_ATTRIBUTION,
        // Reduce blank tiles and keep pinch-zoom smooth on mobile WebViews.
        keepBuffer: 2,
        updateWhenIdle: true,
        updateWhenZooming: false,
    });
    tiles.on("tileerror", handlers.onTileError);
    tiles.on("load", handlers.onTileLoad);
    tiles.addTo(map);

    resultsLayer = L.layerGroup().addTo(map);

    // Keep the map sized correctly when the layout changes (rotation, panel resize).
    const container = map.getContainer();
    if ("ResizeObserver" in window) {
        resizeObserver = new ResizeObserver(() => map.invalidateSize());
        resizeObserver.observe(container);
    } else {
        window.addEventListener("resize", () => map.invalidateSize());
    }

    return map;
}

/** Remove the search-result markers and the selected marker. */
export function clearMarkers() {
    if (resultsLayer) resultsLayer.clearLayers();
    if (selectedMarker) {
        selectedMarker.remove();
        selectedMarker = null;
    }
}

/**
 * Show every search result as a marker. Clicking one calls ``onSelect(index)``.
 *
 * @param {Array<{latitude: number, longitude: number, name: string}>} results
 * @param {(index: number) => void} onSelect
 */
export function showResultMarkers(results, onSelect) {
    if (!resultsLayer) return;
    resultsLayer.clearLayers();
    results.forEach((result, index) => {
        const marker = L.marker([result.latitude, result.longitude], {
            icon: markerIcon("rg-marker-result"),
            title: result.name,
            alt: result.name,
            keyboard: false,
        });
        marker.on("click", () => onSelect(index));
        marker.addTo(resultsLayer);
    });
}

/**
 * Move to a location, place the selected marker and open its popup.
 *
 * @param {{latitude: number, longitude: number, name: string, displayName: string}} location
 * @param {number} zoom
 */
export function showSelectedLocation(location, zoom) {
    if (!map) return;
    if (selectedMarker) selectedMarker.remove();

    const latLng = [location.latitude, location.longitude];
    selectedMarker = L.marker(latLng, { icon: markerIcon("rg-marker-selected"), title: location.name });
    selectedMarker.addTo(map);

    // Build the popup with text nodes, never HTML from the API.
    const popupContent = document.createElement("div");
    popupContent.className = "rg-popup";
    const title = document.createElement("strong");
    title.textContent = location.name;
    const address = document.createElement("span");
    address.textContent = location.displayName;
    const coords = document.createElement("span");
    coords.className = "rg-popup-coords";
    coords.textContent = `${location.latitude.toFixed(5)}, ${location.longitude.toFixed(5)}`;
    popupContent.append(title, address, coords);
    selectedMarker.bindPopup(popupContent, { maxWidth: 260 });

    map.setView(latLng, zoom, { animate: true });
    selectedMarker.openPopup();
}

/** Force Leaflet to recalculate its size. Call after layout changes. */
export function refreshMapSize() {
    if (map) map.invalidateSize();
}

/* ---------- Shared accessor and route layers (Stage 3) ---------- */

/** The map instance, or null before initMap has run. */
export function getMap() {
    return map;
}

/** Layer group holding the current route and its start and destination markers. */
let routeLayer = null;
/** Layer group holding road-analysis feature markers (Stage 4). */
let analysisLayer = null;

function ensureRouteLayer() {
    if (!map) return null;
    if (!routeLayer) routeLayer = L.layerGroup().addTo(map);
    return routeLayer;
}

/**
 * Draw one route: a polyline plus start and destination markers.
 * Any previous route and its markers are removed first, so only the latest route remains.
 *
 * @param {number[][]} geometry GeoJSON-ordered [longitude, latitude] pairs.
 * @param {{start: {latitude, longitude}, destination: {latitude, longitude, name}}} points
 * @returns {L.LatLngBounds | null} Bounds of the drawn route.
 */
export function showRoute(geometry, points) {
    const layer = ensureRouteLayer();
    if (!layer) return null;
    layer.clearLayers();

    const latLngs = geometry.map(([lon, lat]) => [lat, lon]);
    const line = L.polyline(latLngs, {
        color: "#38bdf8",
        weight: 6,
        opacity: 0.85,
        lineCap: "round",
        lineJoin: "round",
        interactive: false,
    }).addTo(layer);

    const startMarker = L.marker([points.start.latitude, points.start.longitude], {
        icon: markerIcon("rg-marker-start"),
        title: "Start",
        alt: "Start",
        keyboard: false,
    }).addTo(layer);

    const destMarker = L.marker([points.destination.latitude, points.destination.longitude], {
        icon: markerIcon("rg-marker-destination"),
        title: points.destination.name,
        alt: "Destination",
        keyboard: false,
    }).addTo(layer);

    // Keep tooltips as text nodes, never raw HTML from external services.
    destMarker.bindTooltip(textNodeEl(points.destination.name), { direction: "top" });
    startMarker.bindTooltip(textNodeEl("Start"), { direction: "top" });

    return line.getBounds();
}

/** Remove the route layers without touching the selected or GPS layers. */
export function clearRoute() {
    if (routeLayer) routeLayer.clearLayers();
}

/** Fit the view to the given bounds, with a cap on the zoom level. */
export function fitToBounds(bounds, maxZoom) {
    if (!map || !bounds) return;
    map.fitBounds(bounds, { padding: [40, 40], maxZoom, animate: true });
}

/** Ensure the analysis layer exists and return it. */
function ensureAnalysisLayer() {
    if (!map) return null;
    if (!analysisLayer) analysisLayer = L.layerGroup().addTo(map);
    return analysisLayer;
}

/** Remove all analysis markers. */
export function clearAnalysisMarkers() {
    if (analysisLayer) analysisLayer.clearLayers();
}

/** Show or hide the whole analysis layer without destroying its markers. */
export function setAnalysisVisible(visible) {
    const layer = ensureAnalysisLayer();
    if (!layer || !map) return;
    if (visible && !map.hasLayer(layer)) layer.addTo(map);
    if (!visible && map.hasLayer(layer)) map.removeLayer(layer);
}

/**
 * Show geometry findings as markers. Clicking one calls onSelect(index).
 *
 * @param {Array<{latitude, longitude, feature_type, advisory, explanation}>} features
 * @param {(index: number) => void} onSelect
 */
export function showAnalysisMarkers(features, onSelect) {
    const layer = ensureAnalysisLayer();
    if (!layer) return;
    layer.clearLayers();
    features.forEach((feature, index) => {
        const marker = L.marker([feature.latitude, feature.longitude], {
            icon: markerIcon(`rg-analysis-${feature.feature_type} rg-advisory-${feature.advisory.toLowerCase()}`),
            title: feature.explanation,
            alt: feature.explanation,
            keyboard: false,
        });
        marker.on("click", () => onSelect(index));
        marker.addTo(layer);
    });
}

/** Centre the map on one finding and open its popup. */
export function focusAnalysisFeature(feature, index) {
    if (!map) return;
    map.setView([feature.latitude, feature.longitude], Math.max(map.getZoom(), 16), { animate: true });
}

/* ---------- Live traffic layer (optional TomTom integration) ---------- */

/** Layer group for traffic incidents and congestion markers. Separate from GPS and route layers. */
let trafficLayer = null;
let trafficVisible = true;

function ensureTrafficLayer() {
    if (!map) return null;
    if (!trafficLayer) trafficLayer = L.layerGroup();
    if (trafficVisible && !map.hasLayer(trafficLayer)) trafficLayer.addTo(map);
    return trafficLayer;
}

/** Remove all traffic markers. */
export function clearTrafficMarkers() {
    if (trafficLayer) trafficLayer.clearLayers();
}

/** Show or hide the traffic layer without discarding its markers. */
export function setTrafficVisible(visible) {
    trafficVisible = visible;
    if (!map) return;
    const layer = ensureTrafficLayer();
    if (!layer) return;
    if (visible && !map.hasLayer(layer)) layer.addTo(map);
    if (!visible && map.hasLayer(layer)) map.removeLayer(layer);
}

/**
 * Draw incident markers and congested sample points for one traffic report.
 *
 * @param {Array} incidents Incident objects with latitude, longitude, category, description.
 * @param {Array} flow Flow samples with latitude, longitude and congestion.
 */
export function showTrafficMarkers(incidents, flow) {
    const layer = ensureTrafficLayer();
    if (!layer) return;
    layer.clearLayers();

    flow
        .filter((sample) => sample.congestion === "slow" || sample.congestion === "congested" || sample.congestion === "blocked")
        .forEach((sample) => {
            L.circleMarker([sample.latitude, sample.longitude], {
                radius: 7,
                color: sample.congestion === "congested" || sample.congestion === "blocked" ? "#f87171" : "#fbbf24",
                weight: 2,
                fillOpacity: 0.5,
                interactive: false,
            }).addTo(layer);
        });

    incidents.forEach((incident) => {
        const marker = L.marker([incident.latitude, incident.longitude], {
            icon: markerIcon("rg-marker-incident"),
            title: incident.category,
            alt: incident.category,
            keyboard: false,
        });
        // Text only: incident descriptions come from a third-party service.
        const body = document.createElement("div");
        body.className = "rg-popup";
        const title = document.createElement("strong");
        title.textContent = incident.category;
        const text = document.createElement("span");
        text.textContent = incident.description;
        body.append(title, text);
        marker.bindPopup(body, { maxWidth: 240 });
        marker.addTo(layer);
    });
}

/* ---------- Road-damage layer (Stage 6) ---------- */

/** Separate layer group for road-damage incidents and hotspots. */
let roadDamageLayer = null;
let roadDamageVisible = true;

const INCIDENT_COLOURS = { POTHOLE: "#f97316", CRACK: "#a78bfa", MANHOLE: "#38bdf8" };
const HOTSPOT_COLOURS = { LOW: "#fbbf24", MEDIUM: "#fb923c", HIGH: "#f87171" };

function ensureRoadDamageLayer() {
    if (!map) return null;
    if (!roadDamageLayer) roadDamageLayer = L.layerGroup();
    if (roadDamageVisible && !map.hasLayer(roadDamageLayer)) roadDamageLayer.addTo(map);
    return roadDamageLayer;
}

/** Remove all road-damage markers. */
export function clearRoadDamageLayer() {
    if (roadDamageLayer) roadDamageLayer.clearLayers();
}

/** Show or hide the road-damage layer without discarding its markers. */
export function setRoadDamageVisible(visible) {
    roadDamageVisible = visible;
    if (!map) return;
    const layer = ensureRoadDamageLayer();
    if (!layer) return;
    if (visible && !map.hasLayer(layer)) layer.addTo(map);
    if (!visible && map.hasLayer(layer)) map.removeLayer(layer);
}

/**
 * Road-damage markers. Text is set with textContent, never HTML, because the labels come from the backend.
 */
export const showRoadDamageLayer = {
    /** A verified or unverified incident at its vehicle-position coordinate. */
    incident({ latitude, longitude, type, status, label, onSelect }) {
        const layer = ensureRoadDamageLayer();
        if (!layer) return;
        const colour = INCIDENT_COLOURS[type] ?? "#e5e7eb";
        const verified = status === "VERIFIED";
        const marker = L.circleMarker([latitude, longitude], {
            radius: verified ? 8 : 6,
            color: colour,
            weight: verified ? 3 : 2,
            fillColor: colour,
            fillOpacity: verified ? 0.9 : 0.35,
            dashArray: verified ? null : "3 3",
        });
        marker.bindTooltip(textNodeEl(label));
        marker.on("click", () => onSelect && onSelect());
        marker.addTo(layer);
    },

    /** A geographic hotspot. Drawn larger and in severity colour. Labels are plain text. */
    hotspot({ latitude, longitude, severity, label }) {
        const layer = ensureRoadDamageLayer();
        if (!layer) return;
        const colour = HOTSPOT_COLOURS[severity] ?? HOTSPOT_COLOURS.LOW;
        const circle = L.circle([latitude, longitude], {
            radius: 100,
            color: colour,
            weight: 1,
            fillColor: colour,
            fillOpacity: 0.15,
            interactive: true,
        });
        circle.bindTooltip(textNodeEl(label));
        circle.addTo(layer);
    },
};
