/** On-device road-damage detection. Frames never leave the phone or browser unless confirmed. */

import { decode, SIZE } from "./decode.js";
import { report } from "./report.js";

const toggle = document.getElementById("toggle");
const status = document.getElementById("status");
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

let session = null;
let stream = null;
let lastVideoW = 0;
let lastVideoH = 0;

function emitCameraState(running) {
    window.dispatchEvent(new CustomEvent("rg:camera-state", { detail: { running } }));
}

const MAX_PREVIEW_DIM = 480;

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

    const { tensor, scale, left, top } = prepare(vw, vh);
    const drawScaleX = view.width / vw;
    const drawScaleY = view.height / vh;
    screen.drawImage(video, 0, 0, view.width, view.height);

    const output = await session.run({ [session.inputNames[0]]: tensor });
    if (stream !== active) return;
    const result = output[session.outputNames[0]];
    const found = decode(result.data, result.dims[2], result.dims[1]);

    // Copy the clean full-resolution snapshot ONLY when a detection is actually present.
    if (found.length) {
        photoContext.drawImage(video, 0, 0, photo.width, photo.height);
    }
    report(found, photo);

    if (found.length) {
        screen.lineWidth = 2;
        screen.strokeStyle = "#f97316";
        screen.fillStyle = "#f97316";
        screen.font = "14px sans-serif";
        for (const d of found) {
            const x = ((d.x - left) / scale) * drawScaleX;
            const y = ((d.y - top) / scale) * drawScaleY;
            screen.strokeRect(x, y, (d.width / scale) * drawScaleX, (d.height / scale) * drawScaleY);
            screen.fillText(`${d.label} ${Math.round(d.score * 100)}%`, x, Math.max(14, y - 4));
        }
    }

    const elapsed = Math.round(performance.now() - started);
    status.textContent = `${found.length} found · ${elapsed} ms per frame`;
    // Adaptive pause keeps touch input, map panning, and heat balanced on phones.
    const delay = Math.max(40, Math.min(200, Math.round(elapsed * 0.35)));
    setTimeout(() => loop(active), delay);
}

function stop() {
    stream?.getTracks().forEach((track) => track.stop());
    stream = null;
    view.classList.remove("is-active", "is-large");
    toggle.textContent = "Start camera";
    status.textContent = "Camera is off.";
    emitCameraState(false);
}

async function start() {
    toggle.disabled = true;
    status.textContent = "Loading model…";
    try {
        session ??= await ort.InferenceSession.create("models/pothole.onnx", {
            executionProviders: ["wasm"],
            graphOptimizationLevel: "all",
        });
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
