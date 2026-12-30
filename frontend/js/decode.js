/** Turn raw YOLOv8 output [4 box values + class scores] x anchors into detections. */

export const SIZE = 320;
const LABELS = ["pothole", "crack", "manhole"];
const MIN_SCORE = 0.35;
const NMS_IOU = 0.45;

function overlap(a, b) {
    const w = Math.max(0, Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x));
    const h = Math.max(0, Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y));
    const inter = w * h;
    if (inter <= 0) return 0;
    const union = a.width * a.height + b.width * b.height - inter;
    return union > 0 ? inter / union : 0;
}

export function decode(data, anchors, channels = 4 + LABELS.length) {
    if (!anchors || channels < 4 + LABELS.length) return [];
    const found = [];
    for (let i = 0; i < anchors; i += 1) {
        let score = 0;
        let best = 0;
        for (let c = 0; c < LABELS.length; c += 1) {
            const value = data[(4 + c) * anchors + i];
            if (value > score) {
                score = value;
                best = c;
            }
        }
        if (score < MIN_SCORE) continue;
        const cx = data[i];
        const cy = data[anchors + i];
        const width = data[2 * anchors + i];
        const height = data[3 * anchors + i];
        if (width <= 0 || height <= 0) continue;
        found.push({ label: LABELS[best], score, x: cx - width / 2, y: cy - height / 2, width, height });
    }
    if (found.length <= 1) return found;
    found.sort((a, b) => b.score - a.score);
    const kept = [];
    for (let i = 0; i < found.length; i += 1) {
        const cand = found[i];
        let suppressed = false;
        for (let j = 0; j < kept.length; j += 1) {
            if (kept[j].label === cand.label && overlap(cand, kept[j]) > NMS_IOU) {
                suppressed = true;
                break;
            }
        }
        if (!suppressed) kept.push(cand);
    }
    return kept;
}
