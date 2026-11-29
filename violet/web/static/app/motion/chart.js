/**
 * Interaction #4b: Horizontally Scrubbable SVG Line Chart with Magnetic Data-Point Snapping
 * coupled in real time with the top Odometer Rolling Counter.
 */

import { clear, el } from "../core/dom.js";
import { tr } from "../core/i18n.js";
import { createOdometer } from "./odometer.js";
import { animateSpringGroup } from "./spring.js";

const SVG_NS = "http://www.w3.org/2000/svg";

function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v != null) node.setAttribute(k, String(v));
  }
  return node;
}

function buildSmoothPath(pts) {
  if (!pts.length) return "";
  if (pts.length === 1) return `M ${pts[0].x} ${pts[0].y}`;
  let d = `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[Math.max(0, i - 1)];
    const p1 = pts[i];
    const p2 = pts[i + 1];
    const p3 = pts[Math.min(pts.length - 1, i + 2)];
    const c1x = p1.x + (p2.x - p0.x) / 6;
    const c1y = p1.y + (p2.y - p0.y) / 6;
    const c2x = p2.x - (p3.x - p1.x) / 6;
    const c2y = p2.y - (p3.y - p1.y) / 6;
    d += ` C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
  }
  return d;
}

export function createMagneticChart(series, { metrics } = {}) {
  const list = Array.isArray(series) && series.length ? series : [];
  const metricDefs = metrics || [
    { key: "tokens", label: "Token 消耗", unit: "" },
    { key: "messages", label: "对话消息", unit: "" },
    { key: "calls", label: "模型调用", unit: "" },
    { key: "proactive", label: "主动联系", unit: "" },
  ];

  let activeMetric = metricDefs[0];
  let activeIdx = Math.max(0, list.length - 1);

  const odometer = createOdometer(0);
  const subLabel = el("div", { className: "v-chart-sub" }, tr("横向滑动图表，自动磁吸各日数据点"));
  const metricTabs = el("div", { className: "v-tabs" });
  const chartHost = el("div", { className: "v-chart-wrap" });
  const labelsRow = el("div", { className: "v-chart-labels" });

  const container = el(
    "div",
    { className: "v-col" },
    el(
      "div",
      { className: "v-chart-meta" },
      el("div", null, odometer.el, subLabel),
      metricTabs,
    ),
    chartHost,
    labelsRow,
  );

  let stopCursorAnim = null;

  const renderChart = () => {
    clear(chartHost);
    clear(labelsRow);
    if (!list.length) {
      chartHost.appendChild(el("div", { className: "v-empty" }, tr("暂无趋势数据")));
      odometer.setValue(0);
      return;
    }

    const W = 720;
    const H = 200;
    const padX = 16;
    const padTop = 18;
    const padBot = 16;
    const values = list.map((d) => Number(d[activeMetric.key] || 0));
    const maxVal = Math.max(1, ...values);

    const pts = list.map((d, i) => {
      const ratio = list.length > 1 ? i / (list.length - 1) : 0.5;
      const x = padX + ratio * (W - padX * 2);
      const y = padTop + (1 - values[i] / maxVal) * (H - padTop - padBot);
      return { x, y, val: values[i], raw: d, index: i };
    });

    const svg = svgEl("svg", {
      class: "v-chart-svg",
      viewBox: `0 0 ${W} ${H}`,
      preserveAspectRatio: "none",
      role: "img",
      "aria-label": tr(activeMetric.label),
    });

    const defs = svgEl("defs");
    const strokeGrad = svgEl("linearGradient", { id: "v-chart-grad-stroke", x1: "0%", y1: "0%", x2: "100%", y2: "0%" });
    strokeGrad.append(
      svgEl("stop", { offset: "0%", "stop-color": "#8b5cf6" }),
      svgEl("stop", { offset: "55%", "stop-color": "#ec4899" }),
      svgEl("stop", { offset: "100%", "stop-color": "#38bdf8" }),
    );
    const fillGrad = svgEl("linearGradient", { id: "v-chart-grad-fill", x1: "0%", y1: "0%", x2: "0%", y2: "100%" });
    fillGrad.append(
      svgEl("stop", { offset: "0%", "stop-color": "#8b5cf6", "stop-opacity": "0.34" }),
      svgEl("stop", { offset: "100%", "stop-color": "#8b5cf6", "stop-opacity": "0.0" }),
    );
    defs.append(strokeGrad, fillGrad);
    svg.appendChild(defs);

    const grid = svgEl("g", { class: "v-chart-grid" });
    for (let g = 0; g < 4; g++) {
      const gy = padTop + (g / 3) * (H - padTop - padBot);
      grid.appendChild(svgEl("line", { x1: padX, y1: gy, x2: W - padX, y2: gy }));
    }
    svg.appendChild(grid);

    const lineD = buildSmoothPath(pts);
    const areaD = `${lineD} L ${pts[pts.length - 1].x.toFixed(1)} ${H - padBot} L ${pts[0].x.toFixed(1)} ${H - padBot} Z`;
    svg.appendChild(svgEl("path", { class: "v-chart-area", d: areaD }));
    svg.appendChild(svgEl("path", { class: "v-chart-line", d: lineD }));

    const hairline = svgEl("line", { class: "v-chart-hairline", x1: pts[activeIdx].x, y1: padTop, x2: pts[activeIdx].x, y2: H - padBot });
    const halo = svgEl("circle", { cx: pts[activeIdx].x, cy: pts[activeIdx].y, r: "11", fill: "rgba(236,72,153,0.22)" });
    const cursorDot = svgEl("circle", { cx: pts[activeIdx].x, cy: pts[activeIdx].y, r: "5", class: "v-chart-dot is-active" });

    const dotNodes = pts.map((p) => {
      const dot = svgEl("circle", {
        cx: p.x.toFixed(1),
        cy: p.y.toFixed(1),
        r: p.index === activeIdx ? "4.5" : "3",
        class: p.index === activeIdx ? "v-chart-dot is-active" : "v-chart-dot",
      });
      svg.appendChild(dot);
      return dot;
    });
    svg.append(hairline, halo, cursorDot);
    chartHost.appendChild(svg);

    let cursorPos = { x: pts[activeIdx].x, y: pts[activeIdx].y };

    const snapToIndex = (idx, animate = true) => {
      const clamped = Math.max(0, Math.min(pts.length - 1, idx));
      activeIdx = clamped;
      const target = pts[clamped];
      dotNodes.forEach((d, i) => {
        d.classList.toggle("is-active", i === clamped);
        d.setAttribute("r", i === clamped ? "4.5" : "3");
      });
      odometer.setValue(target.val, activeMetric.unit || "");
      const extra =
        activeMetric.key === "tokens" && target.raw.cached
          ? tr("{0} · 命中缓存 {1}", target.raw.day, target.raw.cached.toLocaleString("en-US"))
          : tr("{0} · {1}", target.raw.day, tr(activeMetric.label));
      subLabel.textContent = extra;
      chartHost.dataset.snappedDay = target.raw.day;
      chartHost.dataset.snappedIndex = String(clamped);

      const moveCursor = (x, y) => {
        cursorPos = { x, y };
        hairline.setAttribute("x1", x.toFixed(1));
        hairline.setAttribute("x2", x.toFixed(1));
        halo.setAttribute("cx", x.toFixed(1));
        halo.setAttribute("cy", y.toFixed(1));
        cursorDot.setAttribute("cx", x.toFixed(1));
        cursorDot.setAttribute("cy", y.toFixed(1));
      };

      if (stopCursorAnim) stopCursorAnim();
      if (!animate) {
        moveCursor(target.x, target.y);
      } else {
        stopCursorAnim = animateSpringGroup({
          from: cursorPos,
          to: { x: target.x, y: target.y },
          stiffness: 380,
          damping: 26,
          precision: 0.3,
          onUpdate: (p) => moveCursor(p.x, p.y),
        });
      }
    };

    const scrubFromClientX = (clientX) => {
      const rect = svg.getBoundingClientRect();
      if (!rect.width) return;
      const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
      const targetSvgX = ratio * W;
      let nearest = 0;
      let bestDist = Infinity;
      for (let i = 0; i < pts.length; i++) {
        const dist = Math.abs(pts[i].x - targetSvgX);
        if (dist < bestDist) {
          bestDist = dist;
          nearest = i;
        }
      }
      if (nearest !== activeIdx) {
        snapToIndex(nearest, true);
      }
    };

    let scrubbing = false;
    svg.addEventListener("pointerdown", (ev) => {
      scrubbing = true;
      if (svg.setPointerCapture) {
        try {
          svg.setPointerCapture(ev.pointerId);
        } catch {
          // ignore synthetic pointer events
        }
      }
      scrubFromClientX(ev.clientX);
    });
    svg.addEventListener("pointermove", (ev) => {
      if (scrubbing || ev.pointerType === "mouse") {
        scrubFromClientX(ev.clientX);
      }
    });
    svg.addEventListener("pointerup", () => {
      scrubbing = false;
    });
    svg.addEventListener("pointercancel", () => {
      scrubbing = false;
    });

    // Sparse date ticks
    const tickIndices = [0, Math.floor(list.length / 3), Math.floor((list.length * 2) / 3), list.length - 1];
    const uniqueTicks = Array.from(new Set(tickIndices)).filter((i) => i >= 0 && i < list.length);
    for (const i of uniqueTicks) {
      labelsRow.appendChild(el("span", null, list[i].day.slice(5)));
    }

    snapToIndex(activeIdx, false);
  };

  const renderMetricTabs = () => {
    clear(metricTabs);
    for (const def of metricDefs) {
      const btn = el(
        "button",
        {
          type: "button",
          className: `v-tab ${def.key === activeMetric.key ? "is-active" : ""}`,
          onClick: () => {
            activeMetric = def;
            renderMetricTabs();
            renderChart();
          },
        },
        tr(def.label),
      );
      metricTabs.appendChild(btn);
    }
  };

  renderMetricTabs();
  renderChart();

  return container;
}
