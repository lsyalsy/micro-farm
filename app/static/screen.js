const SENSOR_ORDER = [
  ["air_temperature", "i-temp", "t-temp"],
  ["air_humidity", "i-water", "t-water"],
  ["soil_temperature", "i-temp", "t-temp"],
  ["soil_moisture", "i-water", "t-water"],
  ["light", "i-sun", "t-sun"],
  ["wind_speed", "i-wind", "t-wind"],
  ["wind_direction", "i-wind", "t-wind"],
  ["soil_ph", "i-leaf", "t-leaf"],
  ["soil_ec", "i-bolt", "t-bolt"],
  ["soil_n", "i-leaf", "t-leaf"],
  ["soil_p", "i-leaf", "t-leaf"],
  ["soil_k", "i-leaf", "t-leaf"],
  ["rainfall", "i-rain", "t-rain"],
];

const $ = (id) => document.getElementById(id);

function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

const initialFarmParam = Number(new URLSearchParams(window.location.search).get("farm_id"));
let savedFarmId = 0;
try { savedFarmId = Number(localStorage.getItem("mf_screen_farm")) || 0; } catch { /* ignore */ }
const state = {
  data: null, timer: null, cameraTimer: null, toastTimer: null, toastKey: "",
  farmId: initialFarmParam || savedFarmId || 1,
  dashboardSeq: 0, cameraSeq: 0, dashboardLoading: false, cameraLoading: false,
};

function fmt(v, digits = 1) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return Number(v).toFixed(digits);
}

function clock() {
  const now = new Date();
  const weeks = ["日", "一", "二", "三", "四", "五", "六"];
  $("clockTime").textContent = now.toLocaleTimeString("zh-CN", { hour12: false });
  $("clockDate").textContent =
    `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")} 星期${weeks[now.getDay()]}`;
}

async function getJSON(url, options) {
  const res = await fetch(url, { credentials: "same-origin", ...options });
  const body = await res.json();
  if (!res.ok || body.code !== 0) throw new Error(body.message || "请求失败");
  return body;
}

async function loadSession() {
  const btn = $("authBtn");
  try {
    const res = await fetch("/api/session", { credentials: "same-origin" });
    const body = await res.json();
    if (body.code === 0 && body.data && body.data.logged_in) {
      btn.textContent = `进入管理 · ${body.data.user.name}`;
      btn.href = "/dashboard";
      btn.classList.add("logged");
    } else {
      btn.textContent = "登录";
      btn.href = "/login";
      btn.classList.remove("logged");
    }
  } catch {
    btn.textContent = "登录";
    btn.href = "/login";
  }
}

function renderSummary(s) {
  $("sumTemp").textContent = fmt(s.avg_temperature, 1);
  $("sumHumi").textContent = fmt(s.avg_humidity, 1);
  $("sumOnline").textContent = s.online_devices ?? 0;
  $("sumRain").textContent = fmt(s.rain_today, 1);
  $("sumAlarm").textContent = s.alarms_today ?? 0;
}

function renderSensors(latest) {
  $("sensorList").innerHTML = SENSOR_ORDER.map(([key, icon, cls]) => {
    const item = latest[key] || {};
    const digits = ["soil_ph", "soil_n", "soil_p", "soil_k"].includes(key) ? 2 : 1;
    return `<div class="sensor-row ${cls || ""}">
      <span class="sensor-ico"><svg><use href="#${icon}"></use></svg></span>
      <span class="label">${item.name || key}</span>
      <span class="val">${fmt(item.value, digits)}<i>${item.unit || ""}</i></span>
    </div>`;
  }).join("");
}

function renderAlerts(alerts, fresh = true) {
  if (!alerts || !alerts.length) {
    $("alertList").innerHTML = fresh
      ? '<div class="alert-item">暂无告警，系统运行正常</div>'
      : '<div class="alert-item">当前暂无传感器上报数据，等待节点重新接入</div>';
    $("toastTitle").textContent = fresh ? "系统运行正常" : "等待数据接入";
    $("toastTitle").style.color = fresh ? "var(--green)" : "var(--orange)";
    $("toastText").textContent = fresh ? "暂无告警，数据接入正常" : "当前没有新的遥测数据，请检查采集终端是否运行";
    const key = fresh ? "none" : "stale";
    if (state.toastKey !== key) {
      state.toastKey = key;
      flashToast();
    }
    return;
  }
  $("alertList").innerHTML = alerts.map((a) => `
    <div class="alert-item">
      <span class="dot ${a.resolved ? "blue" : "orange"}"></span>
      <div><b>${a.level === "info" ? "系统提示" : "告警"}</b> ${a.message}
      <small>${a.created_at || ""}</small></div>
    </div>`).join("");
  const latest = alerts[0];
  $("toastTitle").textContent = latest.resolved ? "正常数据接入" : "系统告警";
  $("toastTitle").style.color = latest.resolved ? "var(--green)" : "var(--red)";
  $("toastText").textContent = latest.message || "系统运行正常";
  const key = `${latest.created_at || ""}|${latest.message || ""}|${latest.resolved}`;
  if (key !== state.toastKey) {
    state.toastKey = key;
    flashToast();
  }
}

function flashToast() {
  const toast = $("toast");
  toast.classList.remove("hide");
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => toast.classList.add("hide"), 5000);
}

function renderDevice(device, system) {
  if (device) {
    $("deviceId").textContent = device.device_id || "--";
    $("deviceStatus").textContent = device.status === "online" ? "在线" : "离线";
    $("deviceStatus").style.color = device.status === "online" ? "var(--green)" : "var(--red)";
    $("lastSeen").textContent = (device.last_seen || "--").slice(11, 19) || "--";
    $("deviceLoc").textContent = device.location || "--";
  }
  if (system) {
    $("sysStack").textContent = system.stack;
    $("sysLink").textContent = system.link;
    $("sysPeriod").textContent = system.period;
    $("sysVideo").textContent = system.video;
    if ($("sysDeploy")) $("sysDeploy").textContent = system.deploy || "--";
  }
}

/* ----------------------------- 摄像头 ----------------------------- */
function cameraTile(cam) {
  const tile = document.createElement("figure");
  tile.className = "video-card";
  tile.dataset.id = cam.camera_id;
  const hint = !cam.configured ? "管理端配置视频流地址"
    : (cam.source_type === "upload" ? "等待最新画面" : "等待摄像头画面");
  tile.innerHTML = `
    <img class="cam-feed" alt="${esc(cam.name || "摄像头")}">
    <div class="cam-offline"><span><b>未连接</b><small>${hint}</small></span></div>
    <span class="cam-tag">${cam.source_type === "upload" ? "定时画面" : (cam.resolution || "视频流")}</span>
    <figcaption><i></i>${cam.name}</figcaption>`;
  tile.addEventListener("click", () => {
    if (tile.classList.contains("online")) {
      if (document.fullscreenElement) document.exitFullscreen();
      else tile.requestFullscreen?.();
    }
  });
  return tile;
}

function stopCameraFeed(img) {
  if (!img) return;
  const generation = (Number(img.dataset.generation) || 0) + 1;
  img.dataset.generation = String(generation);
  if (img.dataset.connectTimer) clearTimeout(Number(img.dataset.connectTimer));
  img.dataset.connectTimer = "";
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
  img.closest(".video-card")?.classList.remove("online");
}

function stopAllCameraFeeds() {
  document.querySelectorAll("#cameraGrid .cam-feed").forEach(stopCameraFeed);
}

function updateCameraTile(cam) {
  const grid = $("cameraGrid");
  let tile = grid.querySelector(`[data-id="${cam.camera_id}"]`);
  if (!tile) {
    tile = cameraTile(cam);
    grid.appendChild(tile);
  }
  const img = tile.querySelector(".cam-feed");
  const hint = !cam.configured ? "管理端配置视频流地址"
    : (cam.source_type === "upload"
      ? (cam.online ? "正在接收最新画面" : "等待最新画面")
      : (cam.online ? "正在建立图传连接" : "摄像头画面未连接"));
  tile.querySelector(".cam-offline small").textContent = hint;

  if (document.hidden || !tile.isConnected) {
    stopCameraFeed(img);
    return;
  }

  if (cam.source_type === "upload" && !cam.live) {
    if (img.dataset.mode !== "upload") stopCameraFeed(img);
    img.dataset.mode = "upload";
    const generation = (Number(img.dataset.generation) || 0) + 1;
    img.dataset.generation = String(generation);
    if (img._frameAbort) img._frameAbort.abort();
    const controller = new AbortController();
    img._frameAbort = controller;
    fetch(`${cam.frame_url}?t=${Date.now()}`, {
      cache: "no-store", signal: controller.signal,
    })
      .then((res) => {
        if (!res.ok) throw new Error("尚无画面");
        cam.online = res.headers.get("X-Camera-Online") === "1";
        return res.blob();
      })
      .then((blob) => {
        if (!tile.isConnected || document.hidden ||
            Number(img.dataset.generation) !== generation) return;
        const objectUrl = URL.createObjectURL(blob);
        img.onload = () => {
          if (img.dataset.objectUrl) URL.revokeObjectURL(img.dataset.objectUrl);
          img.dataset.objectUrl = objectUrl;
          tile.classList.add("has-last-frame");
          tile.classList.toggle("online", cam.online);
        };
        img.src = objectUrl;
      })
      .catch((err) => {
        if (err.name === "AbortError") return;
        if (Number(img.dataset.generation) === generation) tile.classList.remove("online");
      });
    return;
  }

  if (!cam.online || !cam.stream) {
    stopCameraFeed(img);
    return;
  }
  if (tile.classList.contains("online") || img.dataset.loading === "1") return;
  if (img.dataset.mode !== "stream") stopCameraFeed(img);
  img.dataset.mode = "stream";
  const generation = (Number(img.dataset.generation) || 0) + 1;
  img.dataset.generation = String(generation);
  img.dataset.loading = "1";
  img.dataset.connectTimer = String(setTimeout(() => {
    if (Number(img.dataset.generation) !== generation) return;
    img.removeAttribute("src");
    img.dataset.loading = "";
    img.dataset.connectTimer = "";
  }, 8000));
  img.onload = () => {
    if (Number(img.dataset.generation) !== generation) return;
    clearTimeout(Number(img.dataset.connectTimer));
    img.dataset.connectTimer = "";
    tile.classList.add("online", "has-last-frame");
    img.dataset.loading = "";
  };
  img.onerror = () => {
    if (Number(img.dataset.generation) !== generation) return;
    clearTimeout(Number(img.dataset.connectTimer));
    img.dataset.connectTimer = "";
    tile.classList.remove("online");
    img.dataset.loading = "";
    // 不额外创建重试定时器；每 5 秒的状态轮询会统一重试，避免计时器叠加。
  };
  img.src = `${cam.stream}?t=${Date.now()}`;
  // 某些代理会先挂起响应头；首帧 10 秒未建立时释放连接，下一轮重新拉取。
  clearTimeout(Number(img.dataset.firstFrameTimer));
  img.dataset.firstFrameTimer = String(setTimeout(() => {
    if (Number(img.dataset.generation) !== generation || tile.classList.contains("online")) return;
    stopCameraFeed(img);
    img.dataset.loading = "";
  }, 10000));
}

function renderCameras(cams) {
  const grid = $("cameraGrid");
  const activeIds = new Set(cams.map((cam) => Number(cam.camera_id)));
  Array.from(grid.children).forEach((tile) => {
    if (!activeIds.has(Number(tile.dataset.id))) {
      stopCameraFeed(tile.querySelector(".cam-feed"));
      tile.remove();
    }
  });
  cams.forEach(updateCameraTile);
  const online = cams.filter((c) => c.online).length;
  const uploadCount = cams.filter((c) => c.source_type === "upload" && !c.live).length;
  const liveCount = cams.filter((c) => c.live).length;
  const modeText = liveCount ? `${liveCount} 路中继直播 · MJPEG`
    : (uploadCount ? `${uploadCount} 路定时画面 · 约 5 秒更新` : "视频流 / 图片画面");
  $("cameraTitle").textContent = `${cams.length} 路接入`;
  $("cameraSummary").textContent = `${modeText} · 在线 ${online}/${cams.length} 路`;
}

async function loadCameras() {
  if (document.hidden || state.cameraLoading) return;
  state.cameraLoading = true;
  const seq = ++state.cameraSeq;
  try {
    const body = await getJSON(`/api/cameras?farm_id=${state.farmId}`);
    if (seq !== state.cameraSeq || document.hidden) return;
    renderCameras(body.data || []);
  } catch {
    if (seq === state.cameraSeq && !document.hidden) {
      $("cameraSummary").textContent = "摄像头服务不可用";
    }
  } finally {
    state.cameraLoading = false;
  }
}

/* ----------------------------- 图表 ----------------------------- */
function setupCanvas(canvas) {
  // 至少 2 倍超采样，避免 1366/1920 屏上曲线发糊
  const scale = Math.max(window.devicePixelRatio || 1, 2);
  const rect = canvas.getBoundingClientRect();
  const w = Math.max(rect.width, 120);
  const h = Math.max(rect.height, 100);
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
  if (min === max) {
    min -= 1;
    max += 1;
  }
  const pad = Math.max((max - min) * 0.10, 0.2);
  return [min - pad, max + pad];
}

function traceLine(ctx, pts) {
  ctx.moveTo(pts[0].x, pts[0].y);
  for (let i = 1; i < pts.length - 1; i++) {
    const xc = (pts[i].x + pts[i + 1].x) / 2;
    const yc = (pts[i].y + pts[i + 1].y) / 2;
    ctx.quadraticCurveTo(pts[i].x, pts[i].y, xc, yc);
  }
  const last = pts[pts.length - 1];
  ctx.lineTo(last.x, last.y);
}

function roundRect(ctx, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

function drawLineChart(canvas, series, colors, leftUnit, rightUnit) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  const pad = { l: 46, r: 50, t: 18, b: 28 };
  const plotW = w - pad.l - pad.r;
  const plotH = h - pad.t - pad.b;
  const all = series.flatMap((s) => s.map((p) => Number(p.value)).filter((v) => !Number.isNaN(v)));
  if (!all.length) {
    ctx.fillStyle = "#7ea6a3";
    ctx.font = "13px Microsoft YaHei";
    ctx.fillText("暂无数据", 18, h / 2);
    return;
  }
  const ranges = series.map((s) => {
    const vals = s.map((p) => Number(p.value)).filter((v) => !Number.isNaN(v));
    return vals.length ? niceRange(vals) : [0, 1];
  });
  const n = Math.max(...series.map((s) => s.length), 2);
  const x = (i) => pad.l + (plotW * i) / (n - 1);

  ctx.font = "10.5px Microsoft YaHei";
  for (let i = 0; i <= 5; i++) {
    const y = pad.t + (plotH * i) / 5;
    ctx.strokeStyle = i === 5 ? "rgba(148,214,198,.18)" : "rgba(148,214,198,.075)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad.l, y);
    ctx.lineTo(w - pad.r, y);
    ctx.stroke();
    const v0 = ranges[0][1] - ((ranges[0][1] - ranges[0][0]) * i) / 5;
    ctx.fillStyle = "rgba(158,196,188,.85)";
    ctx.textAlign = "right";
    ctx.fillText(v0.toFixed(1), pad.l - 8, y + 3.5);
    if (series[1]) {
      const v1 = ranges[1][1] - ((ranges[1][1] - ranges[1][0]) * i) / 5;
      ctx.fillStyle = "rgba(158,196,188,.85)";
      ctx.textAlign = "left";
      ctx.fillText(v1.toFixed(1), w - pad.r + 8, y + 3.5);
    }
  }

  const ends = [];
  series.forEach((points, si) => {
    if (!points.length) return;
    const [lo, hi] = ranges[si];
    const span = Math.max(hi - lo, 0.001);
    const y = (v) => pad.t + plotH - ((Number(v) - lo) / span) * plotH;
    const pts = points.map((p, i) => ({ x: x(i), y: y(p.value) }));
    ctx.beginPath();
    traceLine(ctx, pts);
    ctx.strokeStyle = colors[si];
    ctx.lineWidth = 2.3;
    ctx.stroke();
    const grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + plotH);
    grad.addColorStop(0, colors[si] + "2e");
    grad.addColorStop(1, colors[si] + "00");
    ctx.beginPath();
    traceLine(ctx, pts);
    ctx.lineTo(pts[pts.length - 1].x, pad.t + plotH);
    ctx.lineTo(pts[0].x, pad.t + plotH);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();
    const last = points[points.length - 1];
    ends.push({ x: pts[pts.length - 1].x, y: y(last.value), value: Number(last.value), color: colors[si],
      above: !series[1] || si === 0 });
  });

  // 末端圆点 + 当前值气泡，便于一眼读取最新读数
  ends.forEach((e) => {
    ctx.beginPath();
    ctx.arc(e.x, e.y, 3.2, 0, Math.PI * 2);
    ctx.fillStyle = e.color;
    ctx.fill();
    ctx.beginPath();
    ctx.arc(e.x, e.y, 5.6, 0, Math.PI * 2);
    ctx.strokeStyle = e.color + "55";
    ctx.lineWidth = 1.4;
    ctx.stroke();
    const text = e.value.toFixed(1);
    ctx.font = "600 10px Microsoft YaHei";
    const tw = ctx.measureText(text).width;
    const bw = tw + 12;
    const bh = 17;
    const bx = Math.max(pad.l - 4, e.x - bw - 8);
    let by = e.above ? e.y - bh - 8 : e.y + 8;
    by = Math.max(pad.t + 2, Math.min(pad.t + plotH - bh - 2, by));
    roundRect(ctx, bx, by, bw, bh, 5);
    ctx.fillStyle = "rgba(5,24,22,.92)";
    ctx.fill();
    ctx.strokeStyle = e.color + "66";
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = e.color;
    ctx.textAlign = "center";
    ctx.fillText(text, bx + bw / 2, by + 12);
  });

  const labels = series[0] || [];
  ctx.fillStyle = "rgba(158,196,188,.78)";
  ctx.font = "10.5px Microsoft YaHei";
  ctx.textAlign = "center";
  const ticks = 6;
  for (let i = 0; i <= ticks; i++) {
    const idx = Math.round((labels.length - 1) * i / ticks);
    if (labels[idx]) ctx.fillText((labels[idx].ts || "").slice(11, 16), x(idx), h - 8);
  }
  ctx.textAlign = "left";
  ctx.fillStyle = "rgba(158,196,188,.72)";
  ctx.fillText(leftUnit || "", 4, 12);
  if (rightUnit) {
    ctx.textAlign = "right";
    ctx.fillText(rightUnit, w - 4, 12);
  }
}

function drawBars(canvas, points) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  if (!points.length) {
    ctx.fillStyle = "#7ea6a3";
    ctx.font = "13px Microsoft YaHei";
    ctx.fillText("暂无数据", 18, h / 2);
    return;
  }
  const pad = { l: 38, r: 10, t: 16, b: 28 };
  const plotW = w - pad.l - pad.r;
  const plotH = h - pad.t - pad.b;
  const max = Math.max(...points.map((p) => Number(p.value)), 1) * 1.15;
  ctx.font = "10.5px Microsoft YaHei";
  for (let i = 0; i <= 4; i++) {
    const y = pad.t + (plotH * i) / 4;
    ctx.strokeStyle = i === 4 ? "rgba(55,224,213,.20)" : "rgba(55,224,213,.10)";
    ctx.beginPath();
    ctx.moveTo(pad.l, y);
    ctx.lineTo(w - pad.r, y);
    ctx.stroke();
    ctx.fillStyle = "rgba(126,166,163,.9)";
    ctx.textAlign = "right";
    ctx.fillText((max * (1 - i / 4)).toFixed(0), pad.l - 6, y + 3.5);
  }
  const bw = plotW / points.length;
  points.forEach((p, i) => {
    const bh = Math.max((Number(p.value) / max) * plotH, 1);
    const x = pad.l + i * bw + bw * 0.18;
    const y = pad.t + plotH - bh;
    const grad = ctx.createLinearGradient(0, y, 0, pad.t + plotH);
    grad.addColorStop(0, "#62c3ff");
    grad.addColorStop(1, "rgba(98,195,255,.12)");
    ctx.fillStyle = grad;
    ctx.fillRect(x, y, bw * 0.64, bh);
  });
  ctx.fillStyle = "rgba(126,166,163,.9)";
  ctx.textAlign = "center";
  const step = Math.ceil(points.length / 6);
  points.forEach((p, i) => {
    if (i % step === 0) ctx.fillText((p.ts || "").slice(11, 16), pad.l + i * bw + bw / 2, h - 8);
  });
}

function drawRadar(canvas, nutrients) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  const cx = w / 2, cy = h / 2 + 3, radius = Math.min(w, h) * 0.34;
  const labels = ["氮 N", "磷 P", "钾 K"];
  const values = [Number(nutrients.n) || 0, Number(nutrients.p) || 0, Number(nutrients.k) || 0];
  const maxes = [40, 200, 4];
  const angles = [-Math.PI / 2, Math.PI / 6, (5 * Math.PI) / 6];
  ctx.strokeStyle = "rgba(55,224,213,.18)";
  ctx.lineWidth = 1;
  for (let ring = 1; ring <= 4; ring++) {
    ctx.beginPath();
    angles.forEach((a, i) => {
      const r = (radius * ring) / 4;
      const x = cx + Math.cos(a) * r, y = cy + Math.sin(a) * r;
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
  ctx.lineWidth = 1.9;
  ctx.fill();
  ctx.stroke();
  values.forEach((v, i) => {
    const ratio = Math.min(v / maxes[i], 1);
    const x = cx + Math.cos(angles[i]) * radius * ratio;
    const y = cy + Math.sin(angles[i]) * radius * ratio;
    ctx.beginPath();
    ctx.arc(x, y, 3.2, 0, Math.PI * 2);
    ctx.fillStyle = "#8dffe9";
    ctx.shadowColor = "#2be3d1";
    ctx.shadowBlur = 8;
    ctx.fill();
    ctx.shadowBlur = 0;
  });
  ctx.font = "11px Microsoft YaHei";
  ctx.textAlign = "center";
  labels.forEach((label, i) => {
    const x = cx + Math.cos(angles[i]) * (radius + 26);
    const y = cy + Math.sin(angles[i]) * (radius + 21);
    ctx.fillStyle = "#bfe9e3";
    ctx.fillText(`${label} ${fmt(values[i], 2)}`, x, y);
  });
}

function drawNutrientBars(canvas, nutrients) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  const values = [Number(nutrients.n) || 0, Number(nutrients.p) || 0, Number(nutrients.k) || 0];
  const labels = ["氮 N", "磷 P", "钾 K"];
  const maxes = [40, 200, 4];
  const colors = ["#77f2a8", "#55b9ff", "#ffb45a"];
  const pad = { l: 34, r: 10, t: 24, b: 30 };
  const plotW = w - pad.l - pad.r;
  const plotH = h - pad.t - pad.b;
  ctx.font = "10px Microsoft YaHei";
  for (let i = 0; i <= 4; i++) {
    const y = pad.t + (plotH * i) / 4;
    ctx.strokeStyle = i === 4 ? "rgba(55,224,213,.2)" : "rgba(55,224,213,.09)";
    ctx.beginPath();
    ctx.moveTo(pad.l, y);
    ctx.lineTo(w - pad.r, y);
    ctx.stroke();
  }
  const bw = plotW / 3;
  values.forEach((v, i) => {
    const ratio = Math.min(v / maxes[i], 1);
    const bh = Math.max(ratio * plotH, 2);
    const x = pad.l + bw * i + bw * 0.22;
    const y = pad.t + plotH - bh;
    const grad = ctx.createLinearGradient(0, y, 0, pad.t + plotH);
    grad.addColorStop(0, colors[i]);
    grad.addColorStop(1, colors[i] + "22");
    ctx.fillStyle = grad;
    ctx.fillRect(x, y, bw * 0.56, bh);
    ctx.fillStyle = colors[i];
    ctx.textAlign = "center";
    ctx.font = "10px Microsoft YaHei";
    ctx.fillText(fmt(v, 2), x + bw * 0.28, Math.max(y - 6, 12));
    ctx.fillStyle = "rgba(126,166,163,.9)";
    ctx.fillText(labels[i], x + bw * 0.28, h - 8);
  });
}

function drawGauge(canvas, value, min, max, label, unit, color) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  const cx = w / 2;
  const cy = h * 0.60;
  const radius = Math.min(w, h) * 0.34;
  const start = Math.PI * 0.75;
  const end = Math.PI * 2.25;
  ctx.lineWidth = 9;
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
    ctx.shadowBlur = 10;
    ctx.beginPath();
    ctx.arc(cx, cy, radius, start, start + (end - start) * ratio);
    ctx.stroke();
    ctx.shadowBlur = 0;
  }
  ctx.textAlign = "center";
  ctx.fillStyle = color;
  ctx.font = "bold 22px Microsoft YaHei";
  ctx.fillText(fmt(v, 1), cx, cy + 5);
  ctx.fillStyle = "rgba(126,166,163,.9)";
  ctx.font = "10px Microsoft YaHei";
  ctx.fillText(unit, cx, cy + 22);
  ctx.fillStyle = "#bfe9e3";
  ctx.font = "11px Microsoft YaHei";
  ctx.fillText(label, cx, cy - radius - 8);
  ctx.fillStyle = "rgba(126,166,163,.75)";
  ctx.font = "9px Microsoft YaHei";
  ctx.textAlign = "left";
  ctx.fillText(String(min), cx - radius * 0.78, cy + radius * 0.68);
  ctx.textAlign = "right";
  ctx.fillText(String(max), cx + radius * 0.78, cy + radius * 0.68);
}

function drawWindCompass(canvas, direction, speed) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  const cx = w / 2;
  const cy = h / 2 + 3;
  const radius = Math.min(w, h) * 0.33;
  ctx.strokeStyle = "rgba(55,224,213,.22)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.arc(cx, cy, radius, 0, Math.PI * 2);
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(cx, cy, radius * 0.62, 0, Math.PI * 2);
  ctx.strokeStyle = "rgba(55,224,213,.10)";
  ctx.stroke();
  const marks = [["N", 0], ["E", 90], ["S", 180], ["W", 270]];
  ctx.font = "10px Microsoft YaHei";
  ctx.textAlign = "center";
  marks.forEach(([text, deg]) => {
    const rad = ((deg - 90) * Math.PI) / 180;
    ctx.fillStyle = deg === 0 ? "#77f2a8" : "rgba(126,166,163,.9)";
    ctx.fillText(text, cx + Math.cos(rad) * (radius + 11), cy + Math.sin(rad) * (radius + 11) + 3);
  });
  const dir = Number(direction);
  const rad = (((Number.isFinite(dir) ? dir : 0) - 90) * Math.PI) / 180;
  const tipX = cx + Math.cos(rad) * radius * 0.72;
  const tipY = cy + Math.sin(rad) * radius * 0.72;
  ctx.strokeStyle = "#55b9ff";
  ctx.fillStyle = "#55b9ff";
  ctx.lineWidth = 3;
  ctx.beginPath();
  ctx.moveTo(cx - Math.cos(rad) * radius * 0.18, cy - Math.sin(rad) * radius * 0.18);
  ctx.lineTo(tipX, tipY);
  ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(tipX, tipY);
  ctx.lineTo(tipX - Math.cos(rad - 0.42) * 10, tipY - Math.sin(rad - 0.42) * 10);
  ctx.lineTo(tipX - Math.cos(rad + 0.42) * 10, tipY - Math.sin(rad + 0.42) * 10);
  ctx.closePath();
  ctx.fill();
  ctx.fillStyle = "#e5fffb";
  ctx.textAlign = "center";
  ctx.font = "bold 13px Microsoft YaHei";
  ctx.fillText(`${fmt(dir, 0)}°`, cx, cy - 2);
  ctx.fillStyle = "rgba(126,166,163,.9)";
  ctx.font = "9px Microsoft YaHei";
  ctx.fillText(`${fmt(speed, 1)} m/s`, cx, cy + 14);
}

function drawMetricBars(canvas, latest) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  const items = [
    ["空气温度", latest.air_temperature?.value, 50, "℃"],
    ["空气湿度", latest.air_humidity?.value, 100, "%"],
    ["土壤温度", latest.soil_temperature?.value, 50, "℃"],
    ["土壤湿度", latest.soil_moisture?.value, 100, "%"],
    ["光照", latest.light?.value, 100000, "lux"],
    ["风速", latest.wind_speed?.value, 20, "m/s"],
    ["风向", latest.wind_direction?.value, 360, "°"],
    ["土壤 pH", latest.soil_ph?.value, 14, "pH"],
    ["土壤 EC", latest.soil_ec?.value, 200, "mg/kg"],
    ["土壤氮", latest.soil_n?.value, 60, "mg/kg"],
    ["土壤磷", latest.soil_p?.value, 220, "mg/kg"],
    ["土壤钾", latest.soil_k?.value, 6, "mg/kg"],
    ["降雨量", latest.rainfall?.value, 80, "mm"],
  ];
  // 矮而窄的容器使用单列，避免 13 项挤成 7 行导致文字和进度条重叠
  const compact = h < 170;
  const cols = compact ? 1 : 2;
  const rows = Math.ceil(items.length / cols);
  const colW = (w - 16) / cols;
  const rowH = (h - 12) / rows;
  const labelW = compact ? 52 : 46;
  const valueW = compact ? 86 : 72;
  const fontSize = compact ? 9 : 8.5;
  ctx.font = `${fontSize}px Microsoft YaHei`;
  items.forEach(([label, value, max, unit], i) => {
    const col = Math.floor(i / rows);
    const row = i % rows;
    const x = 8 + col * colW;
    const y = 6 + row * rowH;
    const barW = Math.max(24, colW - labelW - valueW);
    const v = Number(value);
    const ratio = Number.isFinite(v) ? Math.max(0, Math.min(v / max, 1)) : 0;
    ctx.fillStyle = "rgba(126,166,163,.9)";
    ctx.textAlign = "left";
    ctx.fillText(label, x, y + rowH * 0.55);
    ctx.fillStyle = "rgba(55,224,213,.10)";
    ctx.fillRect(x + labelW, y + rowH * 0.30, barW, Math.max(3, rowH * 0.34));
    ctx.fillStyle = i % 2 ? "#55b9ff" : "#2be3d1";
    ctx.fillRect(x + labelW, y + rowH * 0.30, Math.max(barW * ratio, 1.5), Math.max(3, rowH * 0.34));
    ctx.fillStyle = "#e2f8f4";
    ctx.textAlign = "right";
    ctx.fillText(`${fmt(v, 1)} ${unit === "lux" ? "" : unit}`.trim(), x + colW - 4, y + rowH * 0.58);
  });
}

function drawAll(data) {
  const t = data.trends || {};
  const latest = data.latest || {};
  drawLineChart($("airChart"),
    [t.air_temperature || [], t.air_humidity || []],
    ["#ffb45a", "#55b9ff"], "℃", "%");
  drawLineChart($("soilChart"),
    [t.soil_temperature || [], t.soil_moisture || []],
    ["#ffb45a", "#55b9ff"], "℃", "%");
  drawBars($("rainChart"), data.rain || []);
  drawRadar($("radarChart"), data.nutrients || {});
  drawLineChart($("lightChart"), [t.light || []], ["#77f2a8"], "lux");
  drawLineChart($("windChart"),
    [t.wind_speed || [], t.wind_direction || []],
    ["#77f2a8", "#b08cff"], "m/s", "°");
  drawLineChart($("phChart"),
    [t.soil_ph || [], t.soil_ec || []],
    ["#b08cff", "#55b9ff"], "pH", "mg/kg");
  drawNutrientBars($("npkChart"), data.nutrients || {});
  drawGauge($("tempGauge"), latest.air_temperature?.value, 0, 50, "空气温度", "℃", "#ffb45a");
  drawGauge($("soilGauge"), latest.soil_moisture?.value, 0, 100, "土壤湿度", "%", "#55b9ff");
  drawWindCompass($("windCompass"), latest.wind_direction?.value, latest.wind_speed?.value);
  drawMetricBars($("metricBars"), latest);
}

async function load() {
  if (document.hidden || state.dashboardLoading) return;
  state.dashboardLoading = true;
  const seq = ++state.dashboardSeq;
  try {
    const body = await getJSON(`/api/screen/dashboard?farm_id=${state.farmId}`);
    if (seq !== state.dashboardSeq) return;
    if (Number(body.farm?.farm_id) !== Number(state.farmId)) return;
    state.data = body;
    const fresh = body.fresh !== false;
    const pill = $("livePill");
    if (pill) {
      pill.classList.toggle("stale", !fresh);
      pill.innerHTML = `<i></i>${fresh ? "实时监测" : "等待数据"}`;
    }
    renderSummary(body.summary);
    renderSensors(body.latest);
    renderAlerts(body.alerts, fresh);
    renderDevice(body.device, body.system);
    drawAll(body);
  } catch (err) {
    if (seq !== state.dashboardSeq) return;
    $("toastTitle").textContent = "数据连接异常";
    $("toastTitle").style.color = "var(--red)";
    $("toastText").textContent = err.message || "无法连接数据库，请检查服务";
  } finally {
    state.dashboardLoading = false;
  }
}

async function loadFarms() {
  try {
    const body = await getJSON("/api/screen/farms");
    const farms = body.data || [];
    const select = $("farmSelect");
    if (!farms.length) { select.style.display = "none"; return; }
    if (!farms.some((farm) => farm.farm_id === state.farmId)) state.farmId = farms[0].farm_id;
    select.innerHTML = farms.map((farm) =>
      `<option value="${farm.farm_id}">${esc(farm.name)}</option>`).join("");
    select.value = String(state.farmId);
    select.addEventListener("change", () => selectFarm(Number(select.value)));
  } catch {
    $("farmSelect").style.display = "none";
  }
}

function selectFarm(farmId) {
  if (!farmId || farmId === state.farmId) return;
  state.farmId = farmId;
  try { localStorage.setItem("mf_screen_farm", String(farmId)); } catch { /* ignore */ }
  const url = new URL(window.location.href);
  url.searchParams.set("farm_id", String(farmId));
  history.replaceState(null, "", url);
  state.dashboardSeq += 1;
  state.cameraSeq += 1;
  state.dashboardLoading = false;
  state.cameraLoading = false;
  stopAllCameraFeeds();
  $("cameraGrid").innerHTML = "";
  load();
  loadCameras();
}

async function init() {
  clock();
  setInterval(clock, 1000);
  loadSession();
  await loadFarms();
  load();
  loadCameras();
  state.timer = setInterval(load, 3000);
  state.cameraTimer = setInterval(loadCameras, 5000);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      state.cameraSeq += 1;
      stopAllCameraFeeds();
    } else {
      load();
      loadCameras();
    }
  });
  window.addEventListener("pagehide", () => {
    state.cameraSeq += 1;
    stopAllCameraFeeds();
  });
  window.addEventListener("resize", () => {
    clearTimeout(window.__resizeTimer);
    window.__resizeTimer = setTimeout(() => { if (state.data) drawAll(state.data); }, 180);
  });
}

document.addEventListener("DOMContentLoaded", init);
