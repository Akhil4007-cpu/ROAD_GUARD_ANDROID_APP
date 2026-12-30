/**
 * Search panel controller: input validation, debouncing, results list,
 * keyboard navigation, status messages and the selected-location panel.
 */

import {
    MAP_SELECTED_ZOOM,
    SEARCH_DEBOUNCE_MS,
    SEARCH_MAX_LENGTH,
    SEARCH_MIN_LENGTH,
} from "./config.js";
import { ApiError, normalizeQuery, searchLocations } from "./api.js";
import { clearMarkers, initMap, showResultMarkers, showSelectedLocation } from "./map.js";
import { setDestination } from "./route.js";

const els = {
    form: document.getElementById("search-form"),
    input: document.getElementById("location-input"),
    button: document.getElementById("search-button"),
    message: document.getElementById("search-message"),
    list: document.getElementById("search-results"),
    selectedEmpty: document.getElementById("selected-empty"),
    selectedDetails: document.getElementById("selected-details"),
    selectedName: document.getElementById("selected-name"),
    selectedAddress: document.getElementById("selected-address"),
    selectedLat: document.getElementById("selected-lat"),
    selectedLng: document.getElementById("selected-lng"),
    mapNotice: document.getElementById("map-notice"),
};

let debounceTimer = null;
/** Incremented on each search. Responses from older searches are ignored. */
let searchSequence = 0;
/** Results of the most recent successful search, shown in the list. */
let currentResults = [];
let activeIndex = -1;
let lastSubmittedKey = null;

/* ---------- Status messages ---------- */

function setMessage(text, kind = "info") {
    els.message.textContent = text;
    els.message.className = `search-message is-${kind}`;
}

function setLoading(isLoading) {
    els.button.disabled = isLoading;
    els.button.textContent = isLoading ? "Searching…" : "Search";
    els.form.classList.toggle("is-loading", isLoading);
    els.input.setAttribute("aria-busy", String(isLoading));
}

/* ---------- Results list ---------- */

function setExpanded(expanded) {
    els.list.hidden = !expanded;
    els.input.setAttribute("aria-expanded", String(expanded));
    if (!expanded) {
        els.input.removeAttribute("aria-activedescendant");
        activeIndex = -1;
    }
}

function highlightOption(index) {
    const options = els.list.querySelectorAll('[role="option"]');
    options.forEach((option, i) => {
        const active = i === index;
        option.setAttribute("aria-selected", String(active));
        option.classList.toggle("is-active", active);
        if (active) {
            els.input.setAttribute("aria-activedescendant", option.id);
            option.scrollIntoView({ block: "nearest" });
        }
    });
    activeIndex = index;
}

/** Fill the dropdown. Text is set with textContent, never HTML. */
function renderResults(results) {
    els.list.replaceChildren();
    results.forEach((result, index) => {
        const item = document.createElement("li");
        item.id = `search-option-${index}`;
        item.className = "result-item";
        item.setAttribute("role", "option");
        item.setAttribute("aria-selected", "false");

        const name = document.createElement("span");
        name.className = "result-name";
        name.textContent = result.name;

        const address = document.createElement("span");
        address.className = "result-address";
        address.textContent = result.display_name;

        item.append(name, address);
        // mousedown fires before the input loses focus, so the selection is not lost.
        item.addEventListener("mousedown", (event) => {
            event.preventDefault();
            selectResult(index);
        });
        els.list.append(item);
    });
    setExpanded(results.length > 0);
}

/* ---------- Selection ---------- */

function showSelectedDetails(result) {
    els.selectedEmpty.hidden = true;
    els.selectedDetails.hidden = false;
    els.selectedName.textContent = result.name;
    els.selectedAddress.textContent = result.display_name;
    els.selectedLat.textContent = result.latitude.toFixed(6);
    els.selectedLng.textContent = result.longitude.toFixed(6);
}

function selectResult(index) {
    const result = currentResults[index];
    if (!result) return;
    setExpanded(false);
    showSelectedDetails(result);
    showSelectedLocation(
        {
            latitude: result.latitude,
            longitude: result.longitude,
            name: result.name,
            displayName: result.display_name,
        },
        MAP_SELECTED_ZOOM,
    );
    setDestination(result);
    setMessage(`Showing ${result.name}.`, "success");
}

/* ---------- Searching ---------- */

/** Validate the input. Returns the normalised query, or null after showing a message. */
function validateInput(raw) {
    const query = normalizeQuery(raw);
    if (!query) {
        setMessage("Enter a location to search.", "error");
        els.input.focus();
        return null;
    }
    if (query.length < SEARCH_MIN_LENGTH) {
        setMessage(`Enter at least ${SEARCH_MIN_LENGTH} characters to search.`, "error");
        return null;
    }
    if (query.length > SEARCH_MAX_LENGTH) {
        setMessage(`Search text must be ${SEARCH_MAX_LENGTH} characters or fewer.`, "error");
        return null;
    }
    return query;
}

/**
 * Run a search now. Duplicate submissions of the same query are skipped
 * while its results are already on screen.
 */
async function runSearch(rawQuery) {
    const query = validateInput(rawQuery);
    if (query === null) return;

    const key = query.toLowerCase();
    if (key === lastSubmittedKey && currentResults.length > 0) {
        setExpanded(true);
        return;
    }

    const sequence = ++searchSequence;
    setLoading(true);
    setMessage("Searching locations…", "info");
    setExpanded(false);

    try {
        const { results } = await searchLocations(query);
        if (sequence !== searchSequence) return; // A newer search has started.

        lastSubmittedKey = key;
        currentResults = results;
        clearMarkers();

        if (results.length === 0) {
            setMessage(`No locations found for "${query}". Try a different name or add a city.`, "info");
            return;
        }

        showResultMarkers(results, selectResult);
        renderResults(results);
        setMessage(`${results.length} result${results.length === 1 ? "" : "s"} found. Select one to view it on the map.`, "info");
    } catch (error) {
        if (sequence !== searchSequence) return;
        const message = error instanceof ApiError
            ? error.message
            : "Something went wrong while searching. Please try again.";
        setMessage(message, "error");
    } finally {
        if (sequence === searchSequence) setLoading(false);
    }
}

function scheduleSearch() {
    clearTimeout(debounceTimer);
    const raw = els.input.value;
    if (normalizeQuery(raw).length < SEARCH_MIN_LENGTH) {
        // Too short to search: cancel any pending request and clear stale results.
        searchSequence++;
        setLoading(false);
        setExpanded(false);
        setMessage("");
        return;
    }
    debounceTimer = setTimeout(() => runSearch(raw), SEARCH_DEBOUNCE_MS);
}

/* ---------- Keyboard and form events ---------- */

function onKeyDown(event) {
    const count = currentResults.length;
    const listOpen = !els.list.hidden && count > 0;

    if (event.key === "ArrowDown" && listOpen) {
        event.preventDefault();
        highlightOption((activeIndex + 1) % count);
    } else if (event.key === "ArrowUp" && listOpen) {
        event.preventDefault();
        highlightOption(activeIndex <= 0 ? count - 1 : activeIndex - 1);
    } else if (event.key === "Escape") {
        setExpanded(false);
    } else if (event.key === "Enter" && listOpen && activeIndex >= 0) {
        event.preventDefault();
        selectResult(activeIndex);
    }
}

function init() {
    if (!els.form) return;

    // Show a clear message instead of a blank map when Leaflet is blocked (offline, CDN issue).
    try {
        initMap("map", {
            onTileError: () => {
                els.mapNotice.textContent = "Map tiles could not load. Check your internet connection.";
                els.mapNotice.hidden = false;
            },
            onTileLoad: () => {
                els.mapNotice.hidden = true;
            },
        });
    } catch (error) {
        els.mapNotice.textContent = "The map could not start. Reload the page to try again.";
        els.mapNotice.hidden = false;
        console.error(error);
    }

    els.input.addEventListener("input", scheduleSearch);
    els.input.addEventListener("keydown", onKeyDown);
    els.input.addEventListener("blur", () => setExpanded(false));
    els.input.addEventListener("focus", () => {
        // Reopen the last results only while the box still holds a valid query.
        if (currentResults.length > 0 && normalizeQuery(els.input.value).length >= SEARCH_MIN_LENGTH) {
            setExpanded(true);
        }
    });
    els.form.addEventListener("submit", (event) => {
        event.preventDefault();
        clearTimeout(debounceTimer);
        runSearch(els.input.value);
    });
}

init();
