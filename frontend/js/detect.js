/**
 * Dual-model on-device road perception:
 * - Road damage model (pothole.onnx): pothole, crack, manhole -> backend reports + alerts.
 * - Driving scene model (bdd100k.onnx): person, rider, car, truck, bus, train, motor,
 *   bike, traffic light, traffic sign -> live HUD overlay + proximity alerts only.
 *
 * In "both" mode, models alternate frames using a single shared 320x320 tensor so
 * both detectors run smoothly without doubling phone latency.
 */

import { DAMAGE_LABELS, decode, SIZE, TRAFFIC_LABELS } from "./decode.js";
import { report } from "./report.js";

const toggle = document.getElementById("toggle");
const status = document.getElementById("status");
const modeSelect = document.getElementById("detect-mode");
const view = document.getElementById("view");
const screen = view.getContext("2d");
const video = document.createElement("video");
video.muted = true;
video.playsInline = true;

const input = document.createElement("canvas");
input.width = SIZE;
input.height = SIZE;
const inputContext = input.getContext("2d", { willReadFrequently: true });

// Reusable clean snapshot canvas & tensor buffer (avoids per-frame allocations & GC churn).
const photo = document.createElement("canvas");
const photoContext = photo.getContext("2d");
const pixels = SIZE * SIZE;
const tensorBuffer = new Float32Array(3 * pixels);

ort.env.wasm.wasmPaths = "https://cdn.jsdelivr.net/npm/onnxruntime-web@1.22.0/dist/";
// Single-threaded WASM avoids SharedArrayBuffer fallback overhead in Android WebViews.
ort.env.wasm.numThreads = 1;

const MODEL_OPTS = { executionProviders: ["wasm"], graphOptimizationLevel: "all" };
const MAX_PREVIEW_DIM = 480;
const TRAFFIC_MIN_SCORE = 0.30;
const VULNERABLE_CLASSES = new Set(["person", "rider", "bike"]);
const VEHICLE_CLASSES = new Set(["car", "truck", "bus", "motor", "train"]);
const PROXIMITY_COOLDOWN_MS = 9000;
const PROXIMITY_WINDOW_MS = 2200;

let damageSession = null;
let trafficSession = null;
let stream = null;
let lastVideoW = 0;
let lastVideoH = 0;
let frameCounter = 0;
let lastDamageBoxes = [];
let lastTrafficBoxes = [];
let lastMeta = { scale: 1, left: 0, top: 0 };
let detectMode = "both";
const trafficHits = new Map();
const trafficAlertedAt = new Map();

if (modeSelect) {
    try {
        const saved = localStorage.getItem("rg-detect-mode");
        if (saved === "both" || saved === "damage" || saved === "traffic") {
            detectMode = saved;
            modeSelect.value = saved;
        }
    } catch {
        // Ignore storage errors.
    }
    modeSelect.addEventListener("change", () => {
        detectMode = modeSelect.value;
        if (detectMode === "damage") lastTrafficBoxes = [];
        if (detectMode === "traffic") lastDamageBoxes = [];
        try {
            localStorage.setItem("rg-detect-mode", detectMode);
        } catch {
            // Ignore storage errors.
        }
    });
}

function emitCameraState(running) {
    window.dispatchEvent(new CustomEvent("rg:camera-state", { detail: { running } }));
}

function ensureCanvasSizes(vw, vh) {
    if (vw === lastVideoW && vh === lastVideoH) return;
    lastVideoW = vw;
    lastVideoH = vh;
    const scale = Math.min(1, MAX_PREVIEW_DIM / Math.max(vw, vh));
    view.width = Math.max(1, Math.round(vw * scale));
    view.height = Math.max(1, Math.round(vh * scale));
    photo.width = Math.min(640, vw);
    photo.height = Math.max(1, Math.round((vh * photo.width) / vw));
}

/** Letterbox the current frame into a reused 1x3xSIZExSIZE Float32Array tensor. */
function prepare(vw, vh) {
    const scale = Math.min(SIZE / vw, SIZE / vh);
    const width = vw * scale;
    const height = vh * scale;
    const left = (SIZE - width) / 2;
    const top = (SIZE - height) / 2;
    inputContext.fillStyle = "rgb(114,114,114)";
    inputContext.fillRect(0, 0, SIZE, SIZE);
    inputContext.drawImage(video, left, top, width, height);
    const { data } = inputContext.getImageData(0, 0, SIZE, SIZE);
    const gOffset = pixels;
    const bOffset = pixels * 2;
    const inv255 = 1 / 255;
    for (let i = 0, p = 0; i < pixels; i += 1, p += 4) {
        tensorBuffer[i] = data[p] * inv255;
        tensorBuffer[gOffset + i] = data[p + 1] * inv255;
        tensorBuffer[bOffset + i] = data[p + 2] * inv255;
    }
    return { tensor: new ort.Tensor("float32", tensorBuffer, [1, 3, SIZE, SIZE]), scale, left, top };
}

function colorForLabel(label) {
    if (label === "pothole" || label === "crack" || label === "manhole") return "#f97316";
    if (VULNERABLE_CLASSES.has(label)) return "#ef4444";
    if (VEHICLE_CLASSES.has(label)) return "#38bdf8";
    return "#fbbf24"; // traffic light / traffic sign
}

function drawBoxes(boxes, meta, drawScaleX, drawScaleY) {
    screen.lineWidth = 2;
    screen.font = "12px sans-serif";
    for (const d of boxes) {
        const colour = colorForLabel(d.label);
        const x = ((d.x - meta.left) / meta.scale) * drawScaleX;
        const y = ((d.y - meta.top) / meta.scale) * drawScaleY;
        const w = (d.width / meta.scale) * drawScaleX;
        const h = (d.height / meta.scale) * drawScaleY;
        screen.strokeStyle = colour;
        screen.fillStyle = colour;
        screen.strokeRect(x, y, w, h);
        screen.fillText(`${d.label} ${Math.round(d.score * 100)}%`, x, Math.max(12, y - 3));
    }
}

/** Emit privacy-safe local alerts for close pedestrians/riders/vehicles ahead (never uploaded). */
function checkTrafficProximity(boxes) {
    const now = Date.now();
    let bestThreat = null;
    for (const d of boxes) {
        const cx = (d.x + d.width / 2) / SIZE;
        const inLane = cx >= 0.22 && cx <= 0.78;
        if (!inLane) continue;
        const hNorm = d.height / SIZE;
        const wNorm = d.width / SIZE;
        if (VULNERABLE_CLASSES.has(d.label) && hNorm >= 0.22) {
            if (!bestThreat || hNorm > bestThreat.size) {
                bestThreat = { key: "pedestrian", label: d.label, level: "high", size: hNorm };
            }
        } else if (VEHICLE_CLASSES.has(d.label) && (hNorm >= 0.30 || wNorm >= 0.42)) {
            if (!bestThreat || hNorm > bestThreat.size) {
                bestThreat = { key: "vehicle", label: d.label, level: "medium", size: hNorm };
            }
        }
    }

    for (const [key, rec] of trafficHits.entries()) {
        if (now - rec.lastAt > PROXIMITY_WINDOW_MS) trafficHits.delete(key);
    }
    if (!bestThreat) return;

    const prev = trafficHits.get(bestThreat.key);
    const rec = prev && now - prev.firstAt <= PROXIMITY_WINDOW_MS
        ? { firstAt: prev.firstAt, lastAt: now, hits: prev.hits + 1 }
        : { firstAt: now, lastAt: now, hits: 1 };
    trafficHits.set(bestThreat.key, rec);

    if (rec.hits >= 2 && now - (trafficAlertedAt.get(bestThreat.key) ?? 0) > PROXIMITY_COOLDOWN_MS) {
        trafficAlertedAt.set(bestThreat.key, now);
        trafficHits.delete(bestThreat.key);
        window.dispatchEvent(new CustomEvent("rg:traffic-detection", {
            detail: { kind: bestThreat.key, label: bestThreat.label, level: bestThreat.level },
        }));
    }
}

function summarizeCounts() {
    const parts = [];
    if (lastDamageBoxes.length) parts.push(`${lastDamageBoxes.length} damage`);
    if (lastTrafficBoxes.length) parts.push(`${lastTrafficBoxes.length} traffic`);
    return parts.length ? parts.join(" · ") : "Clear";
}

async function ensureSessions() {
    if (detectMode !== "traffic" && !damageSession) {
        status.textContent = "Loading pothole model…";
        damageSession = await ort.InferenceSession.create("models/pothole.onnx", MODEL_OPTS);
    }
    if (detectMode !== "damage" && !trafficSession) {
        status.textContent = "Loading BDD100K traffic model…";
        trafficSession = await ort.InferenceSession.create("models/bdd100k.onnx", MODEL_OPTS);
    }
}

async function loop(active) {
    if (stream !== active) return;
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    if (!vw || !vh) {
        setTimeout(() => loop(active), 80);
        return;
    }
    const started = performance.now();
    ensureCanvasSizes(vw, vh);
    await ensureSessions();
    if (stream !== active) return;

    const { tensor, scale, left, top } = prepare(vw, vh);
    lastMeta = { scale, left, top };
    const drawScaleX = view.width / vw;
    const drawScaleY = view.height / vh;
    screen.drawImage(video, 0, 0, view.width, view.height);

    frameCounter += 1;
    const runDamage = detectMode === "damage" || (detectMode === "both" && frameCounter % 2 === 1);
    const runTraffic = detectMode === "traffic" || (detectMode === "both" && frameCounter % 2 === 0);

    if (runDamage && damageSession) {
        const output = await damageSession.run({ [damageSession.inputNames[0]]: tensor });
        if (stream !== active) return;
        const result = output[damageSession.outputNames[0]];
        lastDamageBoxes = decode(result.data, result.dims[2], result.dims[1], DAMAGE_LABELS, 0.35);
        // Copy clean snapshot ONLY when road damage is detected.
        if (lastDamageBoxes.length) {
            photoContext.drawImage(video, 0, 0, photo.width, photo.height);
        }
        report(lastDamageBoxes, photo);
    } else if (runTraffic && trafficSession) {
        const output = await trafficSession.run({ [trafficSession.inputNames[0]]: tensor });
        if (stream !== active) return;
        const result = output[trafficSession.outputNames[0]];
        lastTrafficBoxes = decode(result.data, result.dims[2], result.dims[1], TRAFFIC_LABELS, TRAFFIC_MIN_SCORE);
        checkTrafficProximity(lastTrafficBoxes);
    }

    if (lastTrafficBoxes.length) drawBoxes(lastTrafficBoxes, lastMeta, drawScaleX, drawScaleY);
    if (lastDamageBoxes.length) drawBoxes(lastDamageBoxes, lastMeta, drawScaleX, drawScaleY);

    const elapsed = Math.round(performance.now() - started);
    const modeTag = runDamage ? "pothole" : "traffic";
    status.textContent = `${summarizeCounts()} · ${modeTag} ${elapsed} ms`;
    const delay = Math.max(40, Math.min(200, Math.round(elapsed * 0.35)));
    setTimeout(() => loop(active), delay);
}

function stop() {
    stream?.getTracks().forEach((track) => track.stop());
    stream = null;
    lastDamageBoxes = [];
    lastTrafficBoxes = [];
    view.classList.remove("is-active", "is-large");
    toggle.textContent = "Start camera";
    status.textContent = "Camera is off.";
    emitCameraState(false);
}

async function start() {
    toggle.disabled = true;
    try {
        await ensureSessions();
        status.textContent = "Starting camera…";
        stream = await navigator.mediaDevices.getUserMedia({
            video: { facingMode: "environment", width: { ideal: 640 }, height: { ideal: 480 } },
            audio: false,
        });
        video.srcObject = stream;
        await video.play();
        view.classList.add("is-active");
        toggle.textContent = "Stop camera";
        emitCameraState(true);
        loop(stream).catch((error) => {
            stop();
            status.textContent = `Detection stopped: ${error.message}`;
        });
    } catch (error) {
        stop();
        status.textContent = `Could not start: ${error.message}`;
    } finally {
        toggle.disabled = false;
    }
}

toggle.addEventListener("click", () => {
    if (stream) stop();
    else start();
});
