const $ = (id) => document.getElementById(id);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const state = {
  me: null,
  farmId: 0,
  view: "overview",
  roles: [],
  cameras: [],
  cameraSecrets: {},
  previewCamera: null,
  timer: null,
  historyData: null,
  historyHours: 24,
  allHistoryData: null,
};

const VIEW_META = {
  overview: ["工作台", "运行概况与快捷操作"],
  data: ["实时数据", "历史趋势查询与 CSV 导出"],
  devices: ["设备管理", "网关、节点与传感器配置"],
  camera: ["视频监控", "实时图传、抓拍与地址配置"],
  irrigation: ["灌溉控制", "指令下发、设备回执与任务记录"],
  alarms: ["告警中心", "阈值告警、病虫害预警与确认处置"],
  pest: ["病虫害识别", "上传图片或摄像头抓拍识别"],
  users: ["用户管理", "账号、角色与状态维护"],
  audit: ["审计日志", "关键操作留痕与导出"],
  settings: ["系统设置", "阈值规则"],
};

function fmt(v, digits = 1) {
  return (v === null || v === undefined || Number.isNaN(Number(v))) ? "--" : Number(v).toFixed(digits);
}

function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function toast(message, isError = false) {
  const el = $("toast");
  el.textContent = message;
  el.classList.toggle("error", isError);
  el.classList.add("show");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.remove("show"), 2800);
}

async function api(url, options = {}) {
  const res = await fetch(url, { credentials: "same-origin", ...options });
  if (res.status === 401) {
    location.href = "/login";
    throw new Error("未登录");
  }
  const data = await res.json();
  if (!res.ok || data.code !== 0) throw new Error(data.message || "请求失败");
  return data.data;
}

function hasPerm(code) {
  const perms = state.me?.permissions || [];
  return perms.includes("*") || perms.includes(code);
}

function statusBadge(online, textOn = "在线", textOff = "离线") {
  return `<span class="status-badge ${online ? "ok" : "off"}">${online ? textOn : textOff}</span>`;
}

/* ------------------------------ 初始化 ------------------------------ */
async function loadMe() {
  state.me = await api("/api/me");
  $("currentUser").textContent = `${state.me.name} · ${state.me.role}`;
  $$(".nav-item[data-perm]").forEach((btn) => {
    btn.hidden = !hasPerm(btn.dataset.perm);
  });
  if ($("simulateBtn")) {
    $("simulateBtn").hidden = !(hasPerm("farm:edit") || hasPerm("irrigation:control"));
  }
}

/* ------------------------------ 工作台 ------------------------------ */
async function loadOverview() {
  const [d, cams] = await Promise.all([
    api(`/api/farms/${state.farmId}/dashboard`),
    api("/api/cameras?view=screen"),
  ]);
  const map = {};
  (d.latest || []).forEach((r) => { map[r.measure_type] = r; });
  $("kAirTemp").textContent = fmt(map.air_temperature?.value);
  $("kAirHumi").textContent = fmt(map.air_humidity?.value);
  $("kSoil").textContent = fmt(map.soil_moisture?.value);
  $("kNodes").textContent = `${d.online}/${d.total_nodes}`;
  $("kAlarms").textContent = d.open_alarms;
  $("alarmCount").textContent = d.open_alarms;
  $("nodeSummary").textContent = `在线 ${d.online} / 共 ${d.total_nodes} 个节点`;

  const alarms = (d.alarms || []).filter((a) => a.status === 0).slice(0, 6);
  $("overviewAlarms").innerHTML = alarms.length ? alarms.map((a) => `
    <div class="alarm-item">
      <strong>${esc(a.alarm_type)} · 等级 ${a.level}</strong>
      <div>${esc(a.message || "")}</div>
      <small>${esc(a.created_at || "")} ${a.node_sn ? "· 节点 " + esc(a.node_sn) : ""}</small>
      ${hasPerm("alarm:ack") ? `<button class="ghost-btn ack-btn" data-id="${a.alarm_id}" type="button">确认告警</button>` : ""}
    </div>`).join("") : '<p class="muted">暂无待处理告警</p>';
  $$("#overviewAlarms .ack-btn").forEach((btn) => btn.addEventListener("click", () => ackAlarm(btn.dataset.id)));

  if (Array.isArray(d.nodes) && d.nodes.length) {
    $("overviewNodes").innerHTML = d.nodes.map((n) => `
      <tr><td>${esc(n.node_sn)}</td><td>${esc(n.location || "")}</td><td>${n.battery ?? "--"}%</td>
      <td>${n.rssi ?? "--"} dBm</td><td>${esc((n.last_heartbeat || "--").slice(11, 19))}</td>
      <td>${statusBadge(n.status === 1)}</td></tr>`).join("");
  }

  state.cameras = cams;
  const configuredCams = cams.filter((c) => c.configured);
  state.previewCamera = configuredCams.find((c) => c.online) || configuredCams[0] || cams[0] || null;
  const onlineCams = cams.filter((c) => c.online).length;
  if ($("camCount")) $("camCount").textContent = `${onlineCams}/${cams.length} 在线`;
  $("camName").textContent = state.previewCamera
    ? `${state.previewCamera.name} · ${state.previewCamera.resolution || ""}` : "--";
  mountCamera($("camPreview"), state.previewCamera, "overview");
}

async function loadOverviewNodesFallback() {
  // /api/farms/<id>/dashboard 不返回节点明细，这里异步补一次，失败不影响主面板
  try {
    const rows = await api(`/api/devices?farm_id=${state.farmId}`);
    $("overviewNodes").innerHTML = rows.map((n) => `
      <tr><td>${esc(n.node_sn)}</td><td>${esc(n.location || "")}</td><td>${n.battery ?? "--"}%</td>
      <td>${n.rssi ?? "--"} dBm</td><td>${esc((n.last_heartbeat || "--").slice(11, 19))}</td>
      <td>${statusBadge(n.status === 1)}</td></tr>`).join("");
  } catch { /* 保持空表 */ }
}

function cameraFeedHtml(cam, key) {
  const hint = !cam.configured ? "请在下方配置视频流地址"
    : (cam.source_type === "upload" ? "等待 ESP32 上传最新画面" : "等待摄像头画面");
  return `
    <img class="cam-feed" data-key="${key}" alt="">
    <div class="cam-offline"><span><b>未连接</b><small>${hint}</small></span></div>`;
}

function stopOneCameraFeed(img) {
  if (!img) return;
  img.dataset.generation = String((Number(img.dataset.generation) || 0) + 1);
  if (img._connectTimer) clearTimeout(img._connectTimer);
  if (img._retryTimer) clearTimeout(img._retryTimer);
  img._connectTimer = img._retryTimer = null;
  img.onload = img.onerror = null;
  img.dataset.loading = "";
  if (img._frameAbort) {
    img._frameAbort.abort();
    img._frameAbort = null;
  }
  if (img.dataset.objectUrl) {
    URL.revokeObjectURL(img.dataset.objectUrl);
    img.dataset.objectUrl = "";
  }
  img.removeAttribute("src");
  img.closest(".cam-preview")?.classList.remove("online", "has-last-frame");
}

function mountCamera(wrap, cam, key) {
  if (!wrap) return;
  const img = wrap.querySelector(".cam-feed");
  const hint = wrap.querySelector(".cam-offline small");
  if (hint) {
    hint.textContent = !cam?.configured ? "请在下方配置视频流地址"
      : (cam?.source_type === "upload"
        ? (cam?.online ? "等待 ESP32 上传最新画面" : "超过时限无新画面，已清空历史帧")
        : "等待摄像头画面");
  }
  if (document.hidden || !wrap.isConnected) return;
  if (!cam || !cam.configured) {
    wrap.classList.remove("online", "has-last-frame");
    stopOneCameraFeed(img);
    return;
  }

  if (cam.source_type === "upload" && !cam.live) {
    // 离线或超过时限无新帧时清空旧画面，仅显示明确占位
    if (!cam.online || !cam.frame_url) {
      wrap.classList.remove("online", "has-last-frame");
      stopOneCameraFeed(img);
      img.dataset.mode = "upload";
      const statusLabel = wrap.closest(".cam-tile")?.querySelector(".cam-label span");
      if (statusLabel) statusLabel.textContent = "离线";
      return;
    }
    if (img.dataset.mode !== "upload") stopOneCameraFeed(img);
    img.dataset.mode = "upload";
    const generation = (Number(img.dataset.generation) || 0) + 1;
    img.dataset.generation = String(generation);
    if (img._frameAbort) img._frameAbort.abort();
    const controller = new AbortController();
    img._frameAbort = controller;
    const url = `${cam.frame_url}?t=${Date.now()}`;
    fetch(url, {
      credentials: "same-origin", cache: "no-store", signal: controller.signal,
    })
      .then((res) => {
        if (!res.ok) throw new Error("尚未收到画面");
        const online = res.headers.get("X-Camera-Online") === "1";
        cam.online = online;
        if (!online) throw new Error("画面已过期");
        return res.blob();
      })
      .then((blob) => {
        if (!wrap.isConnected || document.hidden ||
            Number(img.dataset.generation) !== generation) return;
        const objectUrl = URL.createObjectURL(blob);
        img.onload = () => {
          if (img.dataset.objectUrl) URL.revokeObjectURL(img.dataset.objectUrl);
          img.dataset.objectUrl = objectUrl;
          wrap.classList.add("has-last-frame");
          wrap.classList.toggle("online", cam.online);
          const statusLabel = wrap.closest(".cam-tile")?.querySelector(".cam-label span");
          if (statusLabel) statusLabel.textContent = cam.online ? "在线" : "离线";
        };
        img.src = objectUrl;
      })
      .catch((err) => {
        if (err.name === "AbortError") return;
        if (!wrap.isConnected || Number(img.dataset.generation) !== generation) return;
        wrap.classList.remove("online", "has-last-frame");
        stopOneCameraFeed(img);
      });
    return;
  }

  if (!cam.online || !cam.stream) {
    stopOneCameraFeed(img);
    return;
  }
  if (wrap.classList.contains("online") || img.dataset.loading === "1") return;
  if (img.dataset.mode !== "stream") stopOneCameraFeed(img);
  img.dataset.mode = "stream";
  const generation = (Number(img.dataset.generation) || 0) + 1;
  img.dataset.generation = String(generation);
  img.dataset.loading = "1";
  img._connectTimer = setTimeout(() => {
    if (Number(img.dataset.generation) !== generation) return;
    img.removeAttribute("src");
    img.dataset.loading = "";
    img._connectTimer = null;
  }, 8000);
  img.onload = () => {
    if (Number(img.dataset.generation) !== generation) return;
    clearTimeout(img._connectTimer);
    img._connectTimer = null;
    wrap.classList.add("online");
    img.dataset.loading = "";
  };
  img.onerror = () => {
    if (Number(img.dataset.generation) !== generation) return;
    clearTimeout(img._connectTimer);
    img._connectTimer = null;
    wrap.classList.remove("online");
    img.dataset.loading = "";
    if (img._retryTimer) clearTimeout(img._retryTimer);
    img._retryTimer = setTimeout(() => {
      img._retryTimer = null;
      if (!document.hidden && wrap.isConnected &&
          Number(img.dataset.generation) === generation) {
        mountCamera(wrap, cam, key);
      }
    }, 10000);
  };
  img.src = `${cam.stream}?t=${Date.now()}`;
}

function stopCameraFeeds(exceptView) {
  $$(".cam-feed").forEach((img) => {
    if (exceptView && img.closest(`#view-${exceptView}`)) return;
    stopOneCameraFeed(img);
  });
}

async function snapshotCamera(cameraId) {
  const cam = state.cameras.find((c) => c.camera_id === Number(cameraId))
    || state.previewCamera;
  if (!cam) return toast("没有可用的摄像头", true);
  if (!cam.online) return toast("摄像头当前未连接，请检查摄像头或视频源", true);
  try {
    const r = await api(`/api/cameras/${cam.camera_id}/snapshot`, { method: "POST" });
    toast(`抓拍成功：${r.file_size} 字节`);
    if (state.view === "camera") await loadCameraView();
    else window.open(r.image_url, "_blank");
  } catch (e) {
    toast(e.message, true);
  }
}

/* ------------------------------ 实时数据 ------------------------------ */
function setupCanvas(canvas) {
  const scale = Math.max(window.devicePixelRatio || 1, 2);
  const rect = canvas.getBoundingClientRect();
  const w = Math.max(rect.width, 160);
  const h = Math.max(rect.height, 120);
  canvas.width = Math.round(w * scale);
  canvas.height = Math.round(h * scale);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  ctx.imageSmoothingEnabled = true;
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  return { ctx, w, h };
}

function niceRange(values) {
  let min = Math.min(...values), max = Math.max(...values);
  if (min === max) { min -= 1; max += 1; }
  const pad = Math.max((max - min) * 0.10, 0.2);
  return [min - pad, max + pad];
}

function drawHistoryChart(canvas, points, hours, type = "line") {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  const values = points.map((p) => Number(p.value)).filter((v) => !Number.isNaN(v));
  if (!values.length) {
    ctx.fillStyle = "#7ea6a3";
    ctx.font = "14px Microsoft YaHei";
    ctx.fillText("暂无数据", 20, h / 2);
    return;
  }
  const pad = { l: 52, r: 24, t: 20, b: 32 };
  const plotW = w - pad.l - pad.r;
  const plotH = h - pad.t - pad.b;
  const [lo, hi] = niceRange(values);
  const span = Math.max(hi - lo, 0.001);
  const n = points.length;
  const x = (i) => pad.l + (plotW * i) / Math.max(n - 1, 1);

  ctx.font = "11px Microsoft YaHei";
  for (let i = 0; i <= 4; i++) {
    const yy = pad.t + (plotH * i) / 4;
    ctx.strokeStyle = i === 0 ? "rgba(55,224,213,.22)" : "rgba(55,224,213,.09)";
    ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(w - pad.r, yy); ctx.stroke();
    ctx.fillStyle = "rgba(126,166,163,.9)";
    ctx.textAlign = "right";
    ctx.fillText((hi - ((hi - lo) * i) / 4).toFixed(1), pad.l - 8, yy + 4);
  }

  if (type === "bar") {
    const bw = plotW / Math.max(n, 1);
    points.forEach((p, i) => {
      const bh = Math.max(((Number(p.value) - lo) / span) * plotH, 1);
      const bx = pad.l + i * bw + bw * 0.18;
      const by = pad.t + plotH - bh;
      const grad = ctx.createLinearGradient(0, by, 0, pad.t + plotH);
      grad.addColorStop(0, "#2be3d1");
      grad.addColorStop(1, "rgba(43,227,209,.10)");
      ctx.fillStyle = grad;
      ctx.fillRect(bx, by, bw * 0.64, bh);
    });
  } else {
    const pts = points.map((p, i) => ({ x: x(i), y: pad.t + plotH - ((Number(p.value) - lo) / span) * plotH, ts: p.ts }));
    ctx.beginPath();
    ctx.moveTo(pts[0].x, pts[0].y);
    for (let i = 1; i < pts.length - 1; i++) {
      const xc = (pts[i].x + pts[i + 1].x) / 2;
      const yc = (pts[i].y + pts[i + 1].y) / 2;
      ctx.quadraticCurveTo(pts[i].x, pts[i].y, xc, yc);
    }
    ctx.lineTo(pts[pts.length - 1].x, pts[pts.length - 1].y);
    ctx.strokeStyle = "#2be3d1";
    ctx.lineWidth = 2.2;
    ctx.shadowColor = "#2be3d1";
    ctx.shadowBlur = 8;
    ctx.stroke();
    ctx.shadowBlur = 0;
    if (type === "area") {
      const grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + plotH);
      grad.addColorStop(0, "rgba(43,227,209,.28)");
      grad.addColorStop(1, "rgba(43,227,209,0)");
      ctx.lineTo(pts[pts.length - 1].x, pad.t + plotH);
      ctx.lineTo(pts[0].x, pad.t + plotH);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();
    }
  }

  ctx.fillStyle = "rgba(126,166,163,.9)";
  ctx.textAlign = "center";
  const ticks = 6;
  for (let i = 0; i <= ticks; i++) {
    const idx = Math.round((n - 1) * i / ticks);
    if (!points[idx]) continue;
    const label = hours <= 48 ? points[idx].ts.slice(11, 16) : points[idx].ts.slice(5, 16);
    ctx.fillText(label, x(idx), h - 8);
  }
}

function drawMiniSeries(canvas, seriesList, colors, fill = false) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  const all = seriesList.flatMap((s) => s.map((p) => Number(p.value)).filter((v) => !Number.isNaN(v)));
  if (!all.length) {
    ctx.fillStyle = "#7ea6a3";
    ctx.font = "12px Microsoft YaHei";
    ctx.fillText("暂无数据", 14, h / 2);
    return;
  }
  const pad = { l: 34, r: 34, t: 12, b: 22 };
  const plotW = w - pad.l - pad.r;
  const plotH = h - pad.t - pad.b;
  const ranges = seriesList.map((s) => {
    const vals = s.map((p) => Number(p.value)).filter((v) => !Number.isNaN(v));
    return vals.length ? niceRange(vals) : [0, 1];
  });
  const n = Math.max(...seriesList.map((s) => s.length), 2);
  const x = (i) => pad.l + (plotW * i) / Math.max(n - 1, 1);
  ctx.font = "9px Microsoft YaHei";
  for (let i = 0; i <= 3; i++) {
    const yy = pad.t + (plotH * i) / 3;
    ctx.strokeStyle = i === 0 ? "rgba(55,224,213,.18)" : "rgba(55,224,213,.08)";
    ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(w - pad.r, yy); ctx.stroke();
    const digits0 = ranges[0][1] - ranges[0][0] < 10 ? 1 : 0;
    const v0 = ranges[0][1] - ((ranges[0][1] - ranges[0][0]) * i) / 3;
    ctx.fillStyle = colors[0];
    ctx.textAlign = "right";
    ctx.fillText(v0.toFixed(digits0), pad.l - 4, yy + 3);
    if (seriesList[1]) {
      const digits1 = ranges[1][1] - ranges[1][0] < 10 ? 1 : 0;
      const v1 = ranges[1][1] - ((ranges[1][1] - ranges[1][0]) * i) / 3;
      ctx.fillStyle = colors[1];
      ctx.textAlign = "left";
      ctx.fillText(v1.toFixed(digits1), w - pad.r + 4, yy + 3);
    }
  }
  seriesList.forEach((points, si) => {
    if (!points.length) return;
    const [lo, hi] = ranges[si];
    const span = Math.max(hi - lo, 0.001);
    const pts = points.map((p, i) => ({ x: x(i), y: pad.t + plotH - ((Number(p.value) - lo) / span) * plotH }));
    ctx.beginPath();
    ctx.moveTo(pts[0].x, pts[0].y);
    for (let i = 1; i < pts.length - 1; i++) {
      const xc = (pts[i].x + pts[i + 1].x) / 2;
      const yc = (pts[i].y + pts[i + 1].y) / 2;
      ctx.quadraticCurveTo(pts[i].x, pts[i].y, xc, yc);
    }
    ctx.lineTo(pts[pts.length - 1].x, pts[pts.length - 1].y);
    ctx.strokeStyle = colors[si];
    ctx.lineWidth = 1.8;
    ctx.shadowColor = colors[si];
    ctx.shadowBlur = 6;
    ctx.stroke();
    ctx.shadowBlur = 0;
    if (fill && seriesList.length === 1) {
      const grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + plotH);
      grad.addColorStop(0, colors[si] + "33");
      grad.addColorStop(1, colors[si] + "00");
      ctx.lineTo(pts[pts.length - 1].x, pad.t + plotH);
      ctx.lineTo(pts[0].x, pad.t + plotH);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();
    }
  });
  const labels = seriesList.find((s) => s.length) || [];
  ctx.fillStyle = "rgba(126,166,163,.85)";
  ctx.textAlign = "center";
  for (let i = 0; i <= 3; i++) {
    const idx = Math.round((labels.length - 1) * i / 3);
    if (labels[idx]) ctx.fillText((labels[idx].ts || "").slice(11, 16), x(idx), h - 6);
  }
}

function drawMiniBars(canvas, points, color = "#55b9ff") {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  if (!points.length) {
    ctx.fillStyle = "#7ea6a3";
    ctx.font = "12px Microsoft YaHei";
    ctx.fillText("暂无数据", 14, h / 2);
    return;
  }
  const pad = { l: 28, r: 8, t: 10, b: 20 };
  const plotW = w - pad.l - pad.r;
  const plotH = h - pad.t - pad.b;
  const max = Math.max(...points.map((p) => Number(p.value)), 1) * 1.12;
  ctx.font = "9px Microsoft YaHei";
  for (let i = 0; i <= 3; i++) {
    const yy = pad.t + (plotH * i) / 3;
    ctx.strokeStyle = i === 3 ? "rgba(55,224,213,.18)" : "rgba(55,224,213,.08)";
    ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(w - pad.r, yy); ctx.stroke();
    ctx.fillStyle = "rgba(126,166,163,.85)";
    ctx.textAlign = "right";
    ctx.fillText((max * (1 - i / 3)).toFixed(0), pad.l - 4, yy + 3);
  }
  const bw = plotW / points.length;
  points.forEach((p, i) => {
    const bh = Math.max((Number(p.value) / max) * plotH, 1);
    const bx = pad.l + i * bw + bw * 0.18;
    const grad = ctx.createLinearGradient(0, pad.t + plotH - bh, 0, pad.t + plotH);
    grad.addColorStop(0, color);
    grad.addColorStop(1, color + "22");
    ctx.fillStyle = grad;
    ctx.fillRect(bx, pad.t + plotH - bh, bw * 0.64, bh);
  });
  ctx.fillStyle = "rgba(126,166,163,.85)";
  ctx.textAlign = "center";
  const step = Math.ceil(points.length / 5);
  points.forEach((p, i) => {
    if (i % step === 0) ctx.fillText((p.ts || "").slice(11, 16), pad.l + i * bw + bw / 2, h - 6);
  });
}

function drawMiniNutrient(canvas, latest) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  const values = [latest.soil_n?.value, latest.soil_p?.value, latest.soil_k?.value].map((v) => Number(v) || 0);
  const labels = ["氮 N", "磷 P", "钾 K"];
  const maxes = [40, 200, 4];
  const colors = ["#77f2a8", "#55b9ff", "#ffb45a"];
  const pad = { l: 20, r: 10, t: 18, b: 22 };
  const plotW = w - pad.l - pad.r;
  const plotH = h - pad.t - pad.b;
  const bw = plotW / 3;
  values.forEach((v, i) => {
    const bh = Math.max(Math.min(v / maxes[i], 1) * plotH, 2);
    const bx = pad.l + bw * i + bw * 0.22;
    const grad = ctx.createLinearGradient(0, pad.t + plotH - bh, 0, pad.t + plotH);
    grad.addColorStop(0, colors[i]);
    grad.addColorStop(1, colors[i] + "22");
    ctx.fillStyle = grad;
    ctx.fillRect(bx, pad.t + plotH - bh, bw * 0.56, bh);
    ctx.fillStyle = colors[i];
    ctx.font = "9px Microsoft YaHei";
    ctx.textAlign = "center";
    ctx.fillText(v.toFixed(1), bx + bw * 0.28, Math.max(pad.t + plotH - bh - 4, 10));
    ctx.fillStyle = "rgba(126,166,163,.85)";
    ctx.fillText(labels[i], bx + bw * 0.28, h - 6);
  });
}

function drawMiniRadar(canvas, latest) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  const values = [Number(latest.soil_n?.value) || 0, Number(latest.soil_p?.value) || 0, Number(latest.soil_k?.value) || 0];
  const labels = ["N", "P", "K"];
  const maxes = [40, 200, 4];
  const angles = [-Math.PI / 2, Math.PI / 6, (5 * Math.PI) / 6];
  const cx = w / 2;
  const cy = h / 2 + 2;
  const radius = Math.min(w, h) * 0.30;
  ctx.strokeStyle = "rgba(55,224,213,.18)";
  for (let ring = 1; ring <= 3; ring++) {
    ctx.beginPath();
    angles.forEach((a, i) => {
      const r = (radius * ring) / 3;
      const x = cx + Math.cos(a) * r;
      const y = cy + Math.sin(a) * r;
      i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
    });
    ctx.closePath();
    ctx.stroke();
  }
  angles.forEach((a) => {
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(cx + Math.cos(a) * radius, cy + Math.sin(a) * radius);
    ctx.stroke();
  });
  ctx.beginPath();
  values.forEach((v, i) => {
    const ratio = Math.min(v / maxes[i], 1);
    const x = cx + Math.cos(angles[i]) * radius * ratio;
    const y = cy + Math.sin(angles[i]) * radius * ratio;
    i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  });
  ctx.closePath();
  ctx.fillStyle = "rgba(43,227,209,.18)";
  ctx.strokeStyle = "#2be3d1";
  ctx.lineWidth = 1.6;
  ctx.fill();
  ctx.stroke();
  ctx.font = "9px Microsoft YaHei";
  ctx.textAlign = "center";
  labels.forEach((label, i) => {
    ctx.fillStyle = "#bfe9e3";
    ctx.fillText(`${label} ${fmt(values[i], 1)}`, cx + Math.cos(angles[i]) * (radius + 16), cy + Math.sin(angles[i]) * (radius + 14));
  });
}

function drawMiniGauge(canvas, value, min, max, label, unit, color) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  const cx = w / 2;
  const cy = h * 0.62;
  const radius = Math.min(w, h) * 0.32;
  const start = Math.PI * 0.75;
  const end = Math.PI * 2.25;
  ctx.lineWidth = 8;
  ctx.lineCap = "round";
  ctx.strokeStyle = "rgba(55,224,213,.14)";
  ctx.beginPath();
  ctx.arc(cx, cy, radius, start, end);
  ctx.stroke();
  const v = Number(value);
  const ratio = Number.isFinite(v) ? Math.max(0, Math.min((v - min) / (max - min), 1)) : 0;
  if (ratio > 0) {
    ctx.strokeStyle = color;
    ctx.shadowColor = color;
    ctx.shadowBlur = 8;
    ctx.beginPath();
    ctx.arc(cx, cy, radius, start, start + (end - start) * ratio);
    ctx.stroke();
    ctx.shadowBlur = 0;
  }
  ctx.textAlign = "center";
  ctx.fillStyle = color;
  ctx.font = "bold 20px Microsoft YaHei";
  ctx.fillText(fmt(v, 1), cx, cy + 4);
  ctx.fillStyle = "rgba(126,166,163,.9)";
  ctx.font = "9px Microsoft YaHei";
  ctx.fillText(unit, cx, cy + 18);
  ctx.fillStyle = "#bfe9e3";
  ctx.font = "10px Microsoft YaHei";
  ctx.fillText(label, cx, cy - radius - 6);
}

function renderAllCharts(data) {
  const s = data.series || {};
  const latest = data.latest || {};
  const defs = [
    { id: "miniAir", title: "空气温湿度", tag: "双轴折线", type: "multi", keys: ["air_temperature", "air_humidity"], colors: ["#ffb45a", "#55b9ff"] },
    { id: "miniSoil", title: "土壤温湿度", tag: "双轴折线", type: "multi", keys: ["soil_temperature", "soil_moisture"], colors: ["#ffb45a", "#55b9ff"] },
    { id: "miniLight", title: "光照强度", tag: "面积图", type: "area", keys: ["light"], colors: ["#77f2a8"] },
    { id: "miniWind", title: "风速与风向", tag: "双轴折线", type: "multi", keys: ["wind_speed", "wind_direction"], colors: ["#77f2a8", "#b08cff"] },
    { id: "miniPh", title: "土壤 pH 与 EC", tag: "双轴折线", type: "multi", keys: ["soil_ph", "soil_ec"], colors: ["#b08cff", "#55b9ff"] },
    { id: "miniNpk", title: "土壤氮磷钾", tag: "当前值柱状图", type: "nutrient" },
    { id: "miniRadar", title: "养分雷达", tag: "雷达图", type: "radar" },
    { id: "miniRain", title: "小时降雨趋势", tag: "柱状图", type: "rain", keys: ["rainfall_hourly"] },
  ];
  $("allCharts").innerHTML = defs.map((d) => `
    <article class="card">
      <div class="card-head"><h3>${d.title}</h3><span class="muted">${d.tag}</span></div>
      <canvas id="${d.id}" class="mini-chart"></canvas>
    </article>`).join("") + `
    <article class="card">
      <div class="card-head"><h3>空气温度仪表</h3><span class="muted">当前值</span></div>
      <canvas id="miniTempGauge" class="mini-chart gauge-chart"></canvas>
    </article>
    <article class="card">
      <div class="card-head"><h3>土壤湿度仪表</h3><span class="muted">当前值</span></div>
      <canvas id="miniSoilGauge" class="mini-chart gauge-chart"></canvas>
    </article>`;

  defs.forEach((d) => {
    const canvas = $(d.id);
    if (!canvas) return;
    if (d.type === "multi") {
      drawMiniSeries(canvas, d.keys.map((k) => s[k]?.points || []), d.colors);
    } else if (d.type === "area") {
      drawMiniSeries(canvas, [s[d.keys[0]]?.points || []], d.colors, true);
    } else if (d.type === "rain") {
      drawMiniBars(canvas, s.rainfall_hourly?.points || [], "#55b9ff");
    } else if (d.type === "nutrient") {
      drawMiniNutrient(canvas, latest);
    } else if (d.type === "radar") {
      drawMiniRadar(canvas, latest);
    }
  });
  drawMiniGauge($("miniTempGauge"), latest.air_temperature?.value, 0, 50, "空气温度", "℃", "#ffb45a");
  drawMiniGauge($("miniSoilGauge"), latest.soil_moisture?.value, 0, 100, "土壤湿度", "%", "#55b9ff");
}

async function loadHistory() {
  const metric = $("metricSelect").value;
  const hours = Number($("rangeSelect").value);
  const [d, all] = await Promise.all([
    api(`/api/farms/${state.farmId}/history?metric=${metric}&hours=${hours}`),
    api(`/api/farms/${state.farmId}/history/all?hours=${hours}`),
  ]);
  const stats = d.stats || {};
  $("statMin").textContent = fmt(stats.min_value);
  $("statMax").textContent = fmt(stats.max_value);
  $("statAvg").textContent = fmt(stats.avg_value);
  $("statCount").textContent = stats.count ?? 0;
  const selected = $("metricSelect").selectedOptions[0]?.textContent || metric;
  $("chartTitle").textContent = `${selected}趋势`;
  const last = (d.points || []).slice(-1)[0];
  $("chartHint").textContent = last ? `最近更新 ${last.ts}` : "暂无数据";
  state.historyData = d;
  state.historyHours = hours;
  state.allHistoryData = all;
  drawHistoryChart($("historyChart"), d.points || [], hours, $("chartType").value);
  renderAllCharts(all);
}

function redrawHistoryCharts() {
  if (state.view !== "data" || !state.historyData) return;
  const canvas = $("historyChart");
  if (canvas) drawHistoryChart(canvas, state.historyData.points || [], state.historyHours, $("chartType").value);
  if (state.allHistoryData) renderAllCharts(state.allHistoryData);
}

/* ------------------------------ 设备 ------------------------------ */
async function loadDevices() {
  const [gateways, devices, sensors] = await Promise.all([
    api(`/api/gateways?farm_id=${state.farmId}`),
    api(`/api/devices?farm_id=${state.farmId}`),
    api(`/api/sensors?farm_id=${state.farmId}`),
  ]);
  $("gatewayTable").innerHTML = gateways.map((g) => `
    <tr><td>${esc(g.gateway_sn)}</td><td>${esc(g.model || "")}</td><td>${esc(g.firmware || "")}</td>
    <td>${esc(g.ip || "")}</td><td>${esc(g.last_heartbeat || "--")}</td>
    <td>${statusBadge(g.status === 1)}</td></tr>`).join("");
  $("nodeGateway").innerHTML = gateways.map((g) =>
    `<option value="${g.gateway_id}">${esc(g.gateway_sn)}</option>`).join("");

  $("deviceTable").innerHTML = devices.map((n) => `
    <tr data-id="${n.node_id}">
      <td>${esc(n.node_sn)}</td><td>${esc(n.node_type)}</td><td>${esc(n.gateway_sn)}</td>
      <td><input class="dev-location" value="${esc(n.location || "")}"></td>
      <td><input class="dev-battery" type="number" min="0" max="100" value="${n.battery ?? ""}" style="width:70px"></td>
      <td>${n.rssi ?? "--"} dBm</td>
      <td><select class="dev-status"><option value="1" ${n.status === 1 ? "selected" : ""}>在线</option>
      <option value="2" ${n.status === 2 ? "selected" : ""}>离线</option></select></td>
      <td><button class="mini-btn dev-save" type="button">保存</button>
      <button class="mini-btn dev-del" type="button">删除</button></td>
    </tr>`).join("");
  $$(".dev-save").forEach((btn) => btn.addEventListener("click", async () => {
    const row = btn.closest("tr");
    try {
      await api(`/api/devices/${row.dataset.id}`, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          location: row.querySelector(".dev-location").value,
          battery: row.querySelector(".dev-battery").value || null,
          status: Number(row.querySelector(".dev-status").value),
        }),
      });
      toast("节点已更新");
      await loadDevices();
    } catch (e) { toast(e.message, true); }
  }));
  $$(".dev-del").forEach((btn) => btn.addEventListener("click", async () => {
    const row = btn.closest("tr");
    if (!confirm(`确认删除节点 ${row.children[0].textContent}？`)) return;
    try {
      await api(`/api/devices/${row.dataset.id}`, { method: "DELETE" });
      toast("节点已删除");
      await loadDevices();
    } catch (e) { toast(e.message, true); }
  }));

  $("sensorTable").innerHTML = sensors.map((s) => `
    <tr data-id="${s.sensor_id}">
      <td>${esc(s.sensor_code)}</td><td>${esc(s.measure_type)}</td><td>${esc(s.unit)}</td>
      <td>${esc(s.node_sn)}</td>
      <td><input class="sen-period" type="number" min="1" max="60" value="${s.period_min}" style="width:70px"></td>
      <td><input class="sen-offset" type="number" step="0.1" value="${s.calibration_offset}" style="width:80px"></td>
      <td><select class="sen-status"><option value="1" ${s.status === 1 ? "selected" : ""}>启用</option>
      <option value="0" ${s.status === 0 ? "selected" : ""}>停用</option></select></td>
      <td><button class="mini-btn sen-save" type="button">保存</button></td>
    </tr>`).join("");
  $$(".sen-save").forEach((btn) => btn.addEventListener("click", async () => {
    const row = btn.closest("tr");
    try {
      await api(`/api/sensors/${row.dataset.id}`, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          period_min: Number(row.querySelector(".sen-period").value),
          calibration_offset: Number(row.querySelector(".sen-offset").value),
          status: Number(row.querySelector(".sen-status").value),
        }),
      });
      toast("传感器配置已保存");
    } catch (e) { toast(e.message, true); }
  }));
}

/* ------------------------------ 摄像头 ------------------------------ */
function renderCameraUploadConfig(cameraId, token = "") {
  const box = $("cameraUploadBox");
  const source = $("cameraSource").value;
  box.hidden = source !== "upload";
  $("cameraUrlLabel").hidden = source === "upload";
  $("cameraUrl").disabled = source === "upload";
  $("cameraRotateBtn").hidden = !cameraId;
  if (source !== "upload") return;
  const saved = state.cameraSecrets[cameraId] || token;
  const tokenLine = saved
    ? `CAMERA_TOKEN = "${saved}"`
    : (cameraId ? 'CAMERA_TOKEN = "已保存；如遗失请点下方重置 Token"' : "# 保存摄像头后自动生成");
  $("cameraUploadConfig").textContent =
    `SERVER_BASE = "${window.location.origin}"\nCAMERA_ID = ${cameraId || "<保存后生成>"}\n${tokenLine}`;
}

function fillCameraForm(cam, token = "") {
  $("cameraId").value = cam?.camera_id || "";
  $("cameraName").value = cam?.name || "";
  $("cameraSource").value = cam?.source_type || "stream";
  $("cameraUrl").value = cam?.stream_url || "";
  $("cameraRes").value = cam?.resolution || "";
  if (cam?.camera_id && token) state.cameraSecrets[cam.camera_id] = token;
  renderCameraUploadConfig(cam?.camera_id, token);
}

function resetCameraForm() {
  fillCameraForm(null);
  $("cameraPick").value = "";
  $("cameraMsg").textContent = "";
}

async function loadCameraView() {
  const [cams, records] = await Promise.all([
    api(`/api/cameras?farm_id=${state.farmId}`),
    api("/api/video-records"),
  ]);
  state.cameras = cams;
  const pick = $("cameraPick");
  const selected = pick.value;
  pick.innerHTML = '<option value="">＋ 新建摄像头</option>' + cams.map((c) =>
    `<option value="${c.camera_id}">${esc(c.name)}（${c.source_type === "upload" ? "ESP32 直传" : esc(c.stream_url || "未配置")}）</option>`).join("");
  pick.value = cams.some((c) => String(c.camera_id) === selected) ? selected : "";
  $$("#manageCameraGrid .cam-feed").forEach(stopOneCameraFeed);
  $("manageCameraGrid").innerHTML = cams.map((cam) => `
    <div class="cam-tile" data-id="${cam.camera_id}">
      <div class="cam-preview">${cameraFeedHtml(cam, `cam-${cam.camera_id}`)}</div>
      <div class="cam-label"><b>${esc(cam.name)}</b><span>${cam.online ? "在线" : (cam.configured ? "离线" : "未配置")}</span></div>
    </div>`).join("");
  cams.forEach((cam) => {
    const wrap = document.querySelector(`.cam-tile[data-id="${cam.camera_id}"] .cam-preview`);
    mountCamera(wrap, cam, `cam-${cam.camera_id}`);
  });
  $("cameraTable").innerHTML = cams.map((cam) => `
    <tr data-id="${cam.camera_id}">
      <td>${esc(cam.name)}</td><td>${cam.source_type === "upload" ? "ESP32 主动上传 JPEG" : esc(cam.stream_url || "--")}</td><td>${esc(cam.resolution || "")}</td>
      <td>${cam.online ? statusBadge(true) : (cam.configured ? statusBadge(false) : '<span class="status-badge pending">未配置</span>')}</td>
      <td>
        <button class="mini-btn cam-edit" type="button">编辑</button>
        <button class="mini-btn cam-shot" type="button">抓拍</button>
        <button class="mini-btn cam-del" type="button">删除</button>
      </td>
    </tr>`).join("");
  $$(".cam-edit").forEach((btn) => btn.addEventListener("click", () => {
    const id = Number(btn.closest("tr").dataset.id);
    const cam = cams.find((c) => c.camera_id === id);
    $("cameraPick").value = String(cam.camera_id);
    fillCameraForm(cam);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }));
  $$(".cam-shot").forEach((btn) => btn.addEventListener("click", () => snapshotCamera(btn.closest("tr").dataset.id)));
  $$(".cam-del").forEach((btn) => btn.addEventListener("click", async () => {
    if (!confirm("确认删除该摄像头？")) return;
    try {
      await api(`/api/cameras/${btn.closest("tr").dataset.id}`, { method: "DELETE" });
      toast("摄像头已删除");
      await loadCameraView();
    } catch (e) { toast(e.message, true); }
  }));

  $("snapshotList").innerHTML = records.length ? records.map((r) => `
    <figure title="${esc(r.created_at)}">
      <a href="${esc(r.image_url)}" target="_blank"><img src="${esc(r.image_url)}" alt=""></a>
      <figcaption>${esc(r.camera_name)} · ${esc((r.created_at || "").slice(5, 16))}</figcaption>
    </figure>`).join("") : '<p class="muted">暂无抓拍记录</p>';

  const options = cams.filter((c) => c.configured).map((c) =>
    `<option value="${c.camera_id}">${esc(c.name)}</option>`).join("");
  $("pestCamera").innerHTML = '<option value="">不使用摄像头</option>' + options;
}

/* ------------------------------ 灌溉 ------------------------------ */
function taskStatus(code) {
  return { 0: "待执行", 1: "完成", 2: "灌溉中", 3: "故障", 4: "取消" }[code] || code;
}

async function loadIrrigation() {
  const [tasks, gateways] = await Promise.all([
    api(`/api/irrigation/tasks?farm_id=${state.farmId}`),
    api(`/api/gateways?farm_id=${state.farmId}`),
  ]);
  $("gatewayStatus").innerHTML = gateways.map((g) => `
    <div class="gateway-row"><span>${esc(g.gateway_sn)} · ${esc(g.ip || "--")}</span>
    <b>${g.status === 1 ? "在线" : "离线"} · ${esc((g.last_heartbeat || "--").slice(11, 19))}</b></div>`).join("");
  if ($("irrigationGateway")) {
    const keep = $("irrigationGateway").value;
    $("irrigationGateway").innerHTML = gateways.map((g) =>
      `<option value="${g.gateway_id}">${esc(g.gateway_sn)} · farm ${g.farm_id} · ${g.status === 1 ? "在线" : "离线"}</option>`).join("")
      || '<option value="1">GW-001</option>';
    if (keep && Array.from($("irrigationGateway").options).some((o) => o.value === keep)) {
      $("irrigationGateway").value = keep;
    }
  }
  $("irrigationTable").innerHTML = tasks.length ? tasks.map((t) => `
    <tr><td>${t.task_id}</td><td>${t.action === "start" ? "启动" : "停止"}</td>
    <td>${t.duration_sec ?? "--"} 秒</td><td>${esc(t.operator_name || "")}</td>
    <td>${taskStatus(t.status)}</td><td>${esc(t.created_at || "")}</td><td>${esc(t.result || "")}</td>
    <td>${[0, 2].includes(t.status) ? `<button class="mini-btn irr-cancel" data-id="${t.task_id}" type="button">取消</button>` : ""}</td></tr>`).join("")
    : '<tr><td colspan="8" class="muted">暂无灌溉任务</td></tr>';
  $$(".irr-cancel").forEach((btn) => btn.addEventListener("click", async () => {
    try {
      await api(`/api/irrigation/tasks/${btn.dataset.id}/cancel`, { method: "POST" });
      toast("任务已取消");
      await loadIrrigation();
    } catch (e) { toast(e.message, true); }
  }));
}

/* ------------------------------ 告警 ------------------------------ */
async function loadAlarms() {
  const filter = $("alarmFilter").value;
  const rows = await api(`/api/alarms?farm_id=${state.farmId}${filter !== "" ? `&status=${filter}` : ""}`);
  const statusText = (st) => st === 0 ? "待处理" : (st === 1 ? "已确认" : "已关闭");
  $("alarmListFull").innerHTML = rows.length ? rows.map((a) => `
    <div class="alarm-item ${a.status ? "ok" : ""}">
      <strong>${statusText(a.status)} · ${esc(a.alarm_type)} · 等级 ${a.level}</strong>
      <div>${esc(a.message || "")}</div>
      <small>${esc(a.created_at || "")} ${a.node_sn ? "· 节点 " + esc(a.node_sn) : ""}</small>
      ${hasPerm("alarm:ack") && a.status === 0 ? `<button class="ghost-btn ack-btn" data-id="${a.alarm_id}" type="button">确认告警</button>` : ""}
      ${hasPerm("alarm:ack") && a.status === 1 ? `<button class="ghost-btn close-btn" data-id="${a.alarm_id}" type="button">关闭告警</button>` : ""}
    </div>`).join("") : '<p class="muted">暂无告警</p>';
  $$("#alarmListFull .ack-btn").forEach((btn) => btn.addEventListener("click", () => ackAlarm(btn.dataset.id)));
  $$("#alarmListFull .close-btn").forEach((btn) => btn.addEventListener("click", () => closeAlarm(btn.dataset.id)));
}

async function ackAlarm(id) {
  try {
    await api(`/api/alarms/${id}/ack`, { method: "POST" });
    toast("告警已确认");
    if (state.view === "alarms") await loadAlarms();
    else await loadOverview();
  } catch (e) { toast(e.message, true); }
}

async function closeAlarm(id) {
  try {
    await api(`/api/alarms/${id}/close`, { method: "POST" });
    toast("告警已关闭");
    await loadAlarms();
  } catch (e) { toast(e.message, true); }
}

/* ------------------------------ 病虫害 ------------------------------ */
async function loadPestView() {
  const [reports, cams] = await Promise.all([
    api(`/api/pest/reports?farm_id=${state.farmId}`),
    api(`/api/cameras?farm_id=${state.farmId}`),
  ]);
  const options = cams.filter((c) => c.configured).map((c) =>
    `<option value="${c.camera_id}">${esc(c.name)}</option>`).join("");
  $("pestCamera").innerHTML = '<option value="">不使用摄像头</option>' + options;
  $("pestReports").innerHTML = reports.length ? reports.map((r) => `
    <div class="report-item">
      <a href="${esc(r.image_url)}" target="_blank"><img src="${esc(r.image_url)}" alt=""></a>
      <div><b>${esc(r.pest_type)} · 置信度 ${fmt(r.confidence, 2)}</b>
      <small>严重度 ${r.severity} · ${esc(r.camera_name || "手动上传")} · ${esc(r.created_at || "")}</small>
      <small>${esc(r.suggestion || "")}</small></div>
    </div>`).join("") : '<p class="muted">暂无识别报告</p>';
}

async function analyzePest(file, cameraId) {
  const form = new FormData();
  if (file) form.append("image", file);
  if (cameraId) form.append("camera_id", cameraId);
  const r = await api("/api/pest/analyze", { method: "POST", body: form });
  $("pestResult").textContent =
    `识别结果：${r.pest_type}，严重度 ${r.severity}，置信度 ${r.confidence}`;
  $("pestPreview").innerHTML = `<img src="${esc(r.image_url)}" alt="">`;
  toast("识别完成");
  await loadPestView();
}

/* ------------------------------ 用户 ------------------------------ */
async function loadUsers() {
  if (!hasPerm("user:manage")) return;
  const [users, roles] = await Promise.all([api("/api/users"), api("/api/roles")]);
  state.roles = roles;
  $("userRole").innerHTML = roles.map((r) => `<option value="${r.role_code}">${esc(r.role_name)}</option>`).join("");
  $("userTable").innerHTML = users.map((u) => `
    <tr>
      <td>${esc(u.username)}</td><td>${esc(u.name)}</td><td>${esc(u.phone || "--")}</td>
      <td>${esc(u.roles || "")}</td>
      <td>${statusBadge(u.status === 1, "启用", "禁用")}</td>
      <td>${esc(u.last_login_at || "--")}</td>
      <td>
        <button class="mini-btn user-toggle" data-id="${u.user_id}" data-status="${u.status}" type="button">
          ${u.status === 1 ? "禁用" : "启用"}</button>
        <button class="mini-btn user-reset" data-id="${u.user_id}" data-name="${esc(u.username)}" type="button">重置密码</button>
        <button class="mini-btn danger user-delete" data-id="${u.user_id}" data-name="${esc(u.username)}" type="button">删除</button>
      </td>
    </tr>`).join("");
  $$(".user-toggle").forEach((btn) => btn.addEventListener("click", async () => {
    try {
      await api(`/api/users/${btn.dataset.id}`, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: btn.dataset.status === "1" ? 0 : 1 }),
      });
      toast("用户状态已更新");
      await loadUsers();
    } catch (e) { toast(e.message, true); }
  }));
  $$(".user-reset").forEach((btn) => btn.addEventListener("click", async () => {
    const pwd = prompt(`给 ${btn.dataset.name} 设置新密码（至少 6 位）`);
    if (!pwd) return;
    try {
      await api(`/api/users/${btn.dataset.id}`, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: pwd }),
      });
      toast("密码已重置");
    } catch (e) { toast(e.message, true); }
  }));
  $$(".user-delete").forEach((btn) => btn.addEventListener("click", async () => {
    if (!confirm(`确认删除用户 ${btn.dataset.name}？删除后不可恢复。`)) return;
    try {
      await api(`/api/users/${btn.dataset.id}`, { method: "DELETE" });
      toast("用户已删除");
      await loadUsers();
    } catch (e) { toast(e.message, true); }
  }));
}

/* ------------------------------ 审计 ------------------------------ */
function auditQuery() {
  const params = new URLSearchParams();
  const start = $("auditStart")?.value || "";
  const end = $("auditEnd")?.value || "";
  const action = ($("auditAction")?.value || "").trim();
  const keyword = ($("auditKeyword")?.value || "").trim();
  if (start) params.set("start", start);
  if (end) params.set("end", end);
  if (action) params.set("action", action);
  if (keyword) params.set("keyword", keyword);
  return params.toString();
}

async function loadAudit() {
  try {
    const qs = auditQuery();
    const rows = await api(`/api/audit-logs${qs ? "?" + qs : ""}`);
    $("auditTable").innerHTML = rows.length ? rows.map((a) => `
      <tr><td>${esc(a.created_at)}</td><td>${esc(a.username || "--")}</td><td>${esc(a.action)}</td>
      <td>${esc(a.object_type || "")} ${esc(a.object_id || "")}</td>
      <td>${a.result ? "成功" : "失败"}</td><td>${esc(a.ip || "")}</td>
      <td>${esc(a.detail || "")}</td></tr>`).join("")
      : '<tr><td colspan="7" class="muted">没有符合条件的审计记录</td></tr>';
  } catch (e) {
    $("auditTable").innerHTML = `<tr><td colspan="7" class="muted">${esc(e.message)}</td></tr>`;
  }
}

/* ------------------------------ 设置 ------------------------------ */
async function loadSettings() {
  const rules = await api(`/api/thresholds?farm_id=${state.farmId}`);
  $("thresholdTable").innerHTML = rules.length ? rules.map((r) => `
    <tr data-id="${r.rule_id}">
      <td>${esc(r.name)}</td>
      <td><input class="th-min" type="number" step="0.1" value="${r.min_value ?? ""}" style="width:90px"></td>
      <td><input class="th-max" type="number" step="0.1" value="${r.max_value ?? ""}" style="width:90px"></td>
      <td><input class="th-con" type="number" min="1" max="10" value="${r.consecutive}" style="width:65px"></td>
      <td><select class="th-level"><option value="1" ${r.notify_level === 1 ? "selected" : ""}>提示</option>
      <option value="2" ${r.notify_level === 2 ? "selected" : ""}>警告</option>
      <option value="3" ${r.notify_level === 3 ? "selected" : ""}>严重</option></select></td>
      <td><select class="th-enabled"><option value="1" ${r.enabled ? "selected" : ""}>启用</option>
      <option value="0" ${!r.enabled ? "selected" : ""}>停用</option></select></td>
      <td><button class="mini-btn th-save" type="button">保存</button>
      <button class="mini-btn danger th-del" type="button">删除</button></td>
    </tr>`).join("") : '<tr><td colspan="7" class="muted">暂无阈值规则</td></tr>';
  $$(".th-save").forEach((btn) => btn.addEventListener("click", async () => {
    const row = btn.closest("tr");
    try {
      await api(`/api/thresholds/${row.dataset.id}`, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          min_value: row.querySelector(".th-min").value || null,
          max_value: row.querySelector(".th-max").value || null,
          consecutive: Number(row.querySelector(".th-con").value),
          notify_level: Number(row.querySelector(".th-level").value),
          enabled: Number(row.querySelector(".th-enabled").value),
        }),
      });
      toast("阈值规则已保存");
    } catch (e) { toast(e.message, true); }
  }));
  $$(".th-del").forEach((btn) => btn.addEventListener("click", async () => {
    const row = btn.closest("tr");
    if (!confirm("确认删除该阈值规则？")) return;
    try {
      await api(`/api/thresholds/${row.dataset.id}`, { method: "DELETE" });
      toast("阈值规则已删除");
      await loadSettings();
    } catch (e) { toast(e.message, true); }
  }));
  if (hasPerm("user:manage")) {
    try {
      const configs = await api("/api/system-config");
      $("configTable").innerHTML = configs.map((c) => `
        <tr data-key="${esc(c.config_key)}">
          <td>${esc(c.config_key)}</td>
          <td><input class="cfg-val" value="${esc(c.config_value ?? "")}" style="width:140px"></td>
          <td>${esc(c.description || "")}</td>
          <td>${esc(c.updated_at || "--")} <button class="mini-btn cfg-save" type="button">保存</button></td>
        </tr>`).join("");
      $$(".cfg-save").forEach((btn) => btn.addEventListener("click", async () => {
        const row = btn.closest("tr");
        try {
          await api(`/api/system-config/${encodeURIComponent(row.dataset.key)}`, {
            method: "PUT", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ value: row.querySelector(".cfg-val").value }),
          });
          toast("系统参数已保存");
          await loadSettings();
        } catch (e) { toast(e.message, true); }
      }));
    } catch (e) { $("configTable").innerHTML = `<tr><td colspan="4" class="muted">${esc(e.message)}</td></tr>`; }
  } else {
    $("configTable").innerHTML = '<tr><td colspan="4" class="muted">仅管理员可查看系统参数</td></tr>';
  }
}

/* ------------------------------ 视图切换 ------------------------------ */
async function switchView(view) {
  if (!VIEW_META[view]) return;
  if (view === "users" && !hasPerm("user:manage")) return toast("无用户管理权限", true);
  if (view === "audit" && !hasPerm("audit:view")) return toast("无审计查看权限", true);
  state.view = view;
  $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${view}`));
  $("pageTitle").textContent = VIEW_META[view][0];
  $("pageSub").textContent = VIEW_META[view][1];
  stopCameraFeeds(view);
  try {
    if (view === "overview") { await loadOverview(); await loadOverviewNodesFallback(); }
    if (view === "data") await loadHistory();
    if (view === "devices") await loadDevices();
    if (view === "camera") await loadCameraView();
    if (view === "irrigation") await loadIrrigation();
    if (view === "alarms") await loadAlarms();
    if (view === "pest") await loadPestView();
    if (view === "users") await loadUsers();
    if (view === "audit") await loadAudit();
    if (view === "settings") await loadSettings();
  } catch (e) {
    toast(e.message, true);
  }
}

/* ------------------------------ 事件绑定 ------------------------------ */
function bindEvents() {
  $$(".nav-item[data-view]").forEach((btn) => btn.addEventListener("click", () => switchView(btn.dataset.view)));
  $$(".quick-btn").forEach((btn) => btn.addEventListener("click", () => switchView(btn.dataset.view)));
  $("refreshBtn").addEventListener("click", () => switchView(state.view));
  $("metricSelect").addEventListener("change", loadHistory);
  $("rangeSelect").addEventListener("change", loadHistory);
  $("chartType").addEventListener("change", loadHistory);
  $("exportHistoryBtn").addEventListener("click", () => {
    const metric = $("metricSelect").value;
    const hours = $("rangeSelect").value;
    window.location = `/api/export/history.csv?farm_id=${state.farmId}&metric=${metric}&hours=${hours}`;
  });
  $("exportAlarmsBtn").addEventListener("click", () => {
    window.location = `/api/export/alarms.csv?farm_id=${state.farmId}`;
  });
  $("exportAuditBtn").addEventListener("click", () => {
    const qs = auditQuery();
    window.location = `/api/export/audit.csv${qs ? "?" + qs : ""}`;
  });
  $("auditSearchBtn")?.addEventListener("click", loadAudit);
  $("auditResetBtn")?.addEventListener("click", () => {
    ["auditStart", "auditEnd", "auditAction", "auditKeyword"].forEach((id) => {
      if ($(id)) $(id).value = "";
    });
    loadAudit();
  });
  $("simulateBtn")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/simulate", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ farm_id: state.farmId || 1 }),
      });
      toast(`模拟采集完成：新增 ${r.inserted} 条`);
      await switchView(state.view);
    } catch (e) { toast(e.message, true); }
  });
  $("thresholdForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("thresholdMsg");
    try {
      await api("/api/thresholds", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          farm_id: state.farmId || 1,
          metric: $("thresholdMetric").value,
          min_value: $("thresholdMin").value || null,
          max_value: $("thresholdMax").value || null,
          consecutive: Number($("thresholdConsecutive").value),
          notify_level: Number($("thresholdLevel").value),
        }),
      });
      msg.textContent = "阈值规则已新增";
      $("thresholdMin").value = ""; $("thresholdMax").value = "";
      await loadSettings();
    } catch (err) { msg.textContent = err.message; }
  });
  $("backupBtn")?.addEventListener("click", async () => {
    try {
      const res = await fetch("/api/system/backup", { credentials: "same-origin" });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.message || "备份失败");
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `microfarm_backup_${Date.now()}.db`;
      a.click();
      URL.revokeObjectURL(url);
      $("backupMsg").textContent = "备份已下载";
    } catch (e) { $("backupMsg").textContent = e.message; }
  });
  $("alarmFilter").addEventListener("change", loadAlarms);
  $("snapshotBtn").addEventListener("click", () => snapshotCamera(state.previewCamera?.camera_id));
  $("pestFromCamBtn").addEventListener("click", async () => {
    if (!state.previewCamera) return toast("没有可用摄像头", true);
    await switchView("pest");
    $("pestCamera").value = String(state.previewCamera.camera_id);
    try {
      await analyzePest(null, state.previewCamera.camera_id);
    } catch (e) { toast(e.message, true); }
  });
  $("logoutBtn").addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    location.href = "/login";
  });

  $("deviceForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("deviceMsg");
    msg.textContent = "";
    try {
      await api("/api/devices", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          node_sn: $("nodeSn").value.trim(),
          node_type: $("nodeType").value,
          location: $("nodeLocation").value.trim(),
          gateway_id: Number($("nodeGateway").value),
        }),
      });
      $("nodeSn").value = ""; $("nodeLocation").value = "";
      msg.textContent = "节点已创建";
      await loadDevices();
    } catch (err) { msg.textContent = err.message; }
  });

  $("cameraPick").addEventListener("change", () => {
    const cam = state.cameras.find((c) => c.camera_id === Number($("cameraPick").value));
    if (cam) fillCameraForm(cam);
    else resetCameraForm();
    $("cameraMsg").textContent = "";
  });
  $("cameraSource").addEventListener("change", () => {
    renderCameraUploadConfig(Number($("cameraId").value) || 0);
  });
  $("cameraRotateBtn").addEventListener("click", async () => {
    const id = Number($("cameraId").value);
    if (!id || !confirm("重置后旧 Token 立即失效，确定继续？")) return;
    try {
      const result = await api(`/api/cameras/${id}/rotate-token`, { method: "POST" });
      state.cameraSecrets[id] = result.upload_token;
      renderCameraUploadConfig(id, result.upload_token);
      $("cameraMsg").textContent = "Token 已重置，请同步更新 ESP32 固件配置";
    } catch (err) { $("cameraMsg").textContent = err.message; }
  });

  $("cameraForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("cameraMsg");
    msg.textContent = "";
    const id = $("cameraId").value;
    const sourceType = $("cameraSource").value;
    const payload = {
      name: $("cameraName").value.trim(),
      source_type: sourceType,
      stream_url: sourceType === "upload" ? "" : $("cameraUrl").value.trim(),
      resolution: $("cameraRes").value.trim() || undefined,
    };
    try {
      const result = id
        ? await api(`/api/cameras/${id}`, {
          method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        })
        : await api("/api/cameras", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        });
      const cameraId = result.camera_id || Number(id);
      if (result.upload_token) state.cameraSecrets[cameraId] = result.upload_token;
      msg.textContent = result.upload_token
        ? "直传摄像头已创建；请立即复制下方 Token 到 ESP32（关闭页面后无法再次查看）"
        : "摄像头已保存";
      await loadCameraView();
      const cam = state.cameras.find((c) => c.camera_id === cameraId);
      if (cam) {
        $("cameraPick").value = String(cameraId);
        fillCameraForm(cam, result.upload_token || "");
      }
    } catch (err) { msg.textContent = err.message; }
  });
  $("cameraResetBtn").addEventListener("click", resetCameraForm);

  $("irrigationForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("irrigationMsg");
    msg.textContent = "";
    const action = $("irrigationAction").value;
    const duration = Number($("irrigationDuration").value);
    const gatewayId = Number($("irrigationGateway")?.value || 1);
    if (!confirm(action === "start" ? `确认启动灌溉 ${duration} 秒？（二次确认）` : "确认停止灌溉？")) return;
    try {
      const r = await api("/api/control/irrigation", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          gateway_id: gatewayId,
          action,
          duration,
          confirmed: true,
          nonce: `web-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`,
        }),
      });
      msg.textContent = `指令已创建（#${r.task_id}）：${r.status}`;
      toast("灌溉指令已下发");
      await loadIrrigation();
    } catch (err) { msg.textContent = err.message; }
  });

  $("pestForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const file = $("pestFile").files[0];
    const cameraId = $("pestCamera").value;
    if (!file && !cameraId) return toast("请选择图片或摄像头", true);
    try {
      await analyzePest(file || null, cameraId || null);
      $("pestFile").value = "";
    } catch (err) { $("pestResult").textContent = err.message; }
  });

  $("userForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("userMsg");
    msg.textContent = "";
    try {
      await api("/api/users", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: $("userUsername").value.trim(),
          name: $("userName").value.trim(),
          phone: $("userPhone").value.trim() || null,
          password: $("userPassword").value,
          role_code: $("userRole").value,
        }),
      });
      msg.textContent = "用户已创建";
      $("userUsername").value = ""; $("userName").value = ""; $("userPhone").value = ""; $("userPassword").value = "";
      await loadUsers();
    } catch (err) { msg.textContent = err.message; }
  });
}

async function init() {
  bindEvents();
  await loadMe();
  await loadOverview();
  await loadOverviewNodesFallback();
  state.timer = setInterval(() => {
    if (document.hidden) return;
    if (state.view === "overview") loadOverview().catch(() => {});
    if (state.view === "camera") {
      state.cameras.filter((cam) => cam.source_type === "upload" && !cam.live).forEach((cam) => {
        const wrap = document.querySelector(`.cam-tile[data-id="${cam.camera_id}"] .cam-preview`);
        if (wrap) mountCamera(wrap, cam, `cam-${cam.camera_id}`);
      });
    }
  }, 5000);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stopCameraFeeds();
    } else if (state.view === "overview") {
      loadOverview().catch(() => {});
    } else if (state.view === "camera") {
      loadCameraView().catch(() => {});
    }
  });
  window.addEventListener("pagehide", () => stopCameraFeeds());
  window.addEventListener("resize", () => {
    clearTimeout(window.__resizeTimer);
    window.__resizeTimer = setTimeout(redrawHistoryCharts, 160);
  });
  if (window.ResizeObserver) {
    const main = document.querySelector(".console-main");
    if (main) {
      const ro = new ResizeObserver(() => {
        clearTimeout(window.__chartResizeTimer);
        window.__chartResizeTimer = setTimeout(redrawHistoryCharts, 160);
      });
      ro.observe(main);
    }
  }
}

init().catch((err) => {
  if (err.message !== "未登录") {
    document.body.innerHTML = `<div style="padding:40px;color:#ff7070;font:14px Microsoft YaHei">控制台加载失败：${esc(err.message)}</div>`;
  }
});
