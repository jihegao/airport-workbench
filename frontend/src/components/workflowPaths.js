// Route in step/role coordinates. Only the final SVG points need transposing.
// Adjacent handoffs follow the shared column edge. Branches turn between cells.
export function workflowPaths(edges, boxes, across) {
  const seams = [...new Set([...boxes.values()].map((b) => b.colEnd))];
  const turns = new Map();
  const tracks = new Map();
  const ports = new Map();

  function port(box, side) {
    const key = [box.x, side].join("/");
    const point = [box.x, side > 0 ? box.bottom : box.top];
    const bend = [box.x, side > 0 ? box.rowEnd : box.rowStart];
    if (!ports.has(key)) ports.set(key, []);
    ports.get(key).push({ point, bend });
    return [point, bend];
  }

  // Keep coincident segments apart, especially when several returns enter
  // the same block. Stay in the eight pixels of padding around each block.
  function track(start, end, side) {
    const row = start[1];
    const lo = Math.min(start[0], end[0]);
    const hi = Math.max(start[0], end[0]);
    const others = tracks.get(row) ?? [];
    const overlaps = others.filter((s) => s.lo <= hi && s.hi >= lo);
    const offset = [0, side * 3, side * 6].find((v) => overlaps.every((s) => s.offset !== v)) ?? 0;
    others.push({ lo, hi, offset });
    tracks.set(row, others);
    start[1] = end[1] = row + offset;
  }

  const paths = edges.map(({ source, target, port: kind }) => {
    const a = boxes.get(source);
    const b = boxes.get(target);
    const forward = a.x < b.x;
    const seam = forward ? a.colEnd : a.colStart;
    if (kind !== "info" && Math.abs(seam - (forward ? b.colStart : b.colEnd)) < 1) {
      return [[forward ? a.right : a.left, a.y], [seam, a.y], [seam, b.y], [forward ? b.left : b.right, b.y]];
    }

    const sameRow = a.rowStart === b.rowStart;
    const side = sameRow || a.y < b.y ? 1 : -1;
    const endSide = sameRow ? side : -side;
    const [start, from] = port(a, side);
    const [end, to] = port(b, endSide);
    if (from[1] === to[1]) {
      track(from, to, side);
      return [start, from, to, end];
    }

    const mid = (a.x + b.x) / 2;
    const options = seams.filter((x) => x > Math.min(a.x, b.x) && x < Math.max(a.x, b.x));
    const split = options.sort((x, y) => (turns.get(x) ?? 0) - (turns.get(y) ?? 0) ||
      Math.abs(x - mid) - Math.abs(y - mid))[0];
    const x = split + (turns.has(split) ? 4 : -4);
    turns.set(split, (turns.get(split) ?? 0) + 1);
    const first = [x, from[1]];
    const last = [x, to[1]];
    track(from, first, side);
    track(last, to, endSide);
    return [start, from, first, last, to, end];
  });

  for (const group of ports.values()) {
    group.forEach(({ point, bend }, i) => {
      point[0] += (i - (group.length - 1) / 2) * Math.min(12, 36 / group.length);
      bend[0] = point[0];
    });
  }
  return paths.map((points) => points.map(([x, y], i) =>
    (i ? "L" : "M") + (across ? [x, y] : [y, x]).join(" ")).join(""));
}
