/** On-device road-damage detection. Frames never leave the phone or browser. */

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

ort.env.wasm.wasmPaths = "https://cdn.jsdelivr.net/npm/onnxruntime-web@1.22.0/dist/";

let session = null;
let stream = null;

/** Letterbox the current frame into a 1x3xSIZExSIZE tensor. */
function prepare() {
    const scale = Math.min(SIZE / video.videoWidth, SIZE / video.videoHeight);
    const width = video.videoWidth * scale;
    const height = video.videoHeight * scale;
    const left = (SIZE - width) / 2;
    const top = (SIZE - height) / 2;
    inputContext.fillStyle = "rgb(114,114,114)";
    inputContext.fillRect(0, 0, SIZE, SIZE);
    inputContext.drawImage(video, left, top, width, height);
    const { data } = inputContext.getImageData(0, 0, SIZE, SIZE);
    const pixels = SIZE * SIZE;
    const values = new Float32Array(3 * pixels);
    for (let i = 0; i < pixels; i += 1) {
        for (let c = 0; c < 3; c += 1) values[c * pixels + i] = data[i * 4 + c] / 255;
    }
    return { tensor: new ort.Tensor("float32", values, [1, 3, SIZE, SIZE]), scale, left, top };
}

async function loop(active) {
    if (stream !== active) return;
    const started = performance.now();
    const { tensor, scale, left, top } = prepare();
    view.width = video.videoWidth;
    view.height = video.videoHeight;
    screen.drawImage(video, 0, 0);
    const photo = document.createElement("canvas"); // clean copy, without boxes
    photo.width = Math.min(640, video.videoWidth);
    photo.height = Math.round((video.videoHeight * photo.width) / video.videoWidth);
    photo.getContext("2d").drawImage(video, 0, 0, photo.width, photo.height);
    const output = await session.run({ [session.inputNames[0]]: tensor });
    if (stream !== active) return;
    const result = output[session.outputNames[0]];
    const found = decode(result.data, result.dims[2]);

    report(found, photo);

    screen.lineWidth = 3;
    screen.strokeStyle = "#f97316";
    screen.fillStyle = "#f97316";
    screen.font = "20px sans-serif";
    for (const d of found) {
        const x = (d.x - left) / scale;
        const y = (d.y - top) / scale;
        screen.strokeRect(x, y, d.width / scale, d.height / scale);
        screen.fillText(`${d.label} ${Math.round(d.score * 100)}%`, x, Math.max(20, y - 6));
    }
    status.textContent = `${found.length} found · ${Math.round(performance.now() - started)} ms per frame`;
    setTimeout(() => loop(active), 100); // A short pause limits heat and battery use.
}

function stop() {
    stream?.getTracks().forEach((track) => track.stop());
    stream = null;
    toggle.textContent = "Start camera";
    status.textContent = "Camera is off.";
}

async function start() {
    toggle.disabled = true;
    status.textContent = "Loading model…";
    try {
        session ??= await ort.InferenceSession.create("models/pothole.onnx");
        stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false });
        video.srcObject = stream;
        await video.play();
        toggle.textContent = "Stop camera";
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
