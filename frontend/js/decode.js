/** Turn raw YOLOv8 output [4 box values + class scores] x anchors into detections. */

export const SIZE = 320;
const LABELS = ["pothole", "crack", "manhole"];
const MIN_SCORE = 0.35;

function overlap(a, b) {
    const w = Math.max(0, Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x));
    const h = Math.max(0, Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y));
    return (w * h) / (a.width * a.height + b.width * b.height - w * h);
}

export function decode(data, anchors) {
    const found = [];
    for (let i = 0; i < anchors; i += 1) {
        let score = 0;
        let best = 0;
        LABELS.forEach((_, c) => {
            const value = data[(4 + c) * anchors + i];
            if (value > score) [score, best] = [value, c];
        });
        if (score < MIN_SCORE) continue;
        const [cx, cy, width, height] = [0, 1, 2, 3].map((k) => data[k * anchors + i]);
        found.push({ label: LABELS[best], score, x: cx - width / 2, y: cy - height / 2, width, height });
    }
    found.sort((a, b) => b.score - a.score);
    return found.filter((d, i) => !found.slice(0, i).some((e) => e.label === d.label && overlap(d, e) > 0.45));
}
