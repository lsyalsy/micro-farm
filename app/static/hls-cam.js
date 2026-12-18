/* 大屏 HLS 视频卡片：hls.js 播放、原生 HLS 回退、断流占位与自动重连 */
(function () {
  "use strict";

  const RETRY_MS = 3000;
  const STALL_TIMEOUT_MS = 9000;
  const LOAD_TIMEOUT_MS = 12000;

  const $ = (id) => document.getElementById(id);

  const state = {
    url: "",
    path: "",
    card: null,
    video: null,
    hls: null,
    generation: 0,
    retryTimer: null,
    watchdogTimer: null,
    videoHandlers: null,
    lastActivityAt: 0,
    lastTime: -1,
    playing: false,
    preferNative: false,
    fullscreenBound: false,
  };

  function ensureElements() {
    if (!state.card) {
      state.card = $("hlsCard");
      state.video = $("hlsVideo");
    }
    return !!(state.card && state.video);
  }

  function nativeSupported() {
    const video = state.video;
    if (!video || typeof video.canPlayType !== "function") return false;
    return !!video.canPlayType("application/vnd.apple.mpegurl") ||
      !!video.canPlayType("application/x-mpegURL");
  }

  function setOverlay(title, desc) {
    const titleEl = $("hlsOfflineTitle");
    const descEl = $("hlsOfflineDesc");
    if (titleEl) titleEl.textContent = title;
    if (descEl) descEl.textContent = desc;
  }

  function setTag(text) {
    const tag = $("hlsTag");
    if (tag) tag.textContent = text;
  }

  function showLoading() {
    if (!state.card) return;
    state.card.classList.remove("online", "has-last-frame");
    state.card.classList.add("loading");
    setOverlay("加载中…", "正在连接 HLS 直播");
    setTag("HLS · 连接中");
  }

  function showOffline(reason) {
    if (!state.card) return;
    state.card.classList.remove("online", "has-last-frame", "loading");
    setOverlay("信号中断", reason || "直播暂时中断，正在自动重连…");
    setTag("HLS · 重连中");
  }

  function markPlaying() {
    if (!state.card) return;
    state.playing = true;
    state.lastActivityAt = Date.now();
    state.lastTime = state.video ? Number(state.video.currentTime) || 0 : -1;
    state.card.classList.remove("loading", "has-last-frame");
    state.card.classList.add("online");
    setTag("直播中");
  }

  function clearRetry() {
    if (state.retryTimer) {
      clearTimeout(state.retryTimer);
      state.retryTimer = null;
    }
  }

  function clearWatchdog() {
    if (state.watchdogTimer) {
      clearInterval(state.watchdogTimer);
      state.watchdogTimer = null;
    }
  }

  function removeVideoHandlers() {
    const video = state.video;
    const handlers = state.videoHandlers;
    if (video && handlers) {
      video.removeEventListener("playing", handlers.onPlaying);
      video.removeEventListener("error", handlers.onError);
      video.removeEventListener("timeupdate", handlers.onTimeUpdate);
    }
    state.videoHandlers = null;
  }

  function teardown() {
    clearWatchdog();
    removeVideoHandlers();
    state.playing = false;
    if (state.hls) {
      try { state.hls.destroy(); } catch (_err) { /* ignore */ }
      state.hls = null;
    }
    const video = state.video;
    if (video) {
      try { video.pause(); } catch (_err) { /* ignore */ }
      video.removeAttribute("src");
      try { video.load(); } catch (_err) { /* ignore */ }
    }
  }

  function scheduleReconnect(gen, reason) {
    if (gen !== state.generation || !state.url) return;
    if (state.retryTimer) return;
    showOffline(reason);
    const retryGen = state.generation;
    state.retryTimer = setTimeout(() => {
      state.retryTimer = null;
      if (retryGen === state.generation && state.url) attach();
    }, RETRY_MS);
    teardown();
  }

  function bindVideo(gen) {
    const video = state.video;
    const onPlaying = () => {
      if (gen !== state.generation) return;
      markPlaying();
    };
    const onError = () => {
      if (gen !== state.generation) return;
      scheduleReconnect(gen, "直播已断开，正在自动重连…");
    };
    const onTimeUpdate = () => {
      if (gen !== state.generation) return;
      const now = Date.now();
      const t = Number(video.currentTime) || 0;
      if (t !== state.lastTime) {
        state.lastTime = t;
        state.lastActivityAt = now;
      }
      if (state.playing && state.lastActivityAt === 0) state.lastActivityAt = now;
    };
    video.addEventListener("playing", onPlaying);
    video.addEventListener("error", onError);
    video.addEventListener("timeupdate", onTimeUpdate);
    state.videoHandlers = { onPlaying, onError, onTimeUpdate };
  }

  function startWatchdog(gen) {
    clearWatchdog();
    state.lastActivityAt = Date.now();
    state.lastTime = -1;
    state.watchdogTimer = setInterval(() => {
      if (gen !== state.generation) return;
      if (document.hidden) return;
      const video = state.video;
      if (!video) return;
      const now = Date.now();
      const t = Number(video.currentTime) || 0;
      if (t !== state.lastTime) {
        state.lastTime = t;
        state.lastActivityAt = now;
      }
      if (state.playing && (video.paused || video.ended ||
          now - state.lastActivityAt > STALL_TIMEOUT_MS)) {
        scheduleReconnect(gen, "直播流已中断，正在自动重连…");
        return;
      }
      if (!state.playing && now - state.lastActivityAt > LOAD_TIMEOUT_MS) {
        scheduleReconnect(gen, "直播加载超时，正在自动重连…");
      }
    }, 1000);
  }

  function startNative(gen) {
    const video = state.video;
    if (!video) return;
    state.playing = false;
    video.muted = true;
    video.autoplay = true;
    video.playsInline = true;
    bindVideo(gen);
    startWatchdog(gen);
    video.src = state.url;
    const playPromise = video.play && video.play();
    if (playPromise && typeof playPromise.catch === "function") playPromise.catch(() => {});
  }

  function startHlsJs(gen) {
    const HlsCtor = window.Hls;
    const video = state.video;
    if (!video) return;
    state.playing = false;
    video.muted = true;
    video.autoplay = true;
    video.playsInline = true;
    bindVideo(gen);
    startWatchdog(gen);
    let hls;
    try {
      hls = new HlsCtor({
        lowLatencyMode: false,
        liveSyncDurationCount: 2,
        manifestLoadingTimeOut: 6000,
        manifestLoadingMaxRetry: 1,
        levelLoadingTimeOut: 6000,
        levelLoadingMaxRetry: 1,
        fragLoadingTimeOut: 8000,
        fragLoadingMaxRetry: 1,
      });
    } catch (_err) {
      scheduleReconnect(gen, "HLS 播放器初始化失败，正在重试…");
      return;
    }
    state.hls = hls;
    hls.on(HlsCtor.Events.ERROR, (_evt, data) => {
      if (gen !== state.generation) return;
      if (!data || !data.fatal) return;
      if (data.type === HlsCtor.ErrorTypes.MEDIA_ERROR && hls) {
        try { hls.recoverMediaError(); return; } catch (_err) { /* fallthrough */ }
      }
      scheduleReconnect(gen, "直播已断开，正在自动重连…");
    });
    hls.on(HlsCtor.Events.MANIFEST_PARSED, () => {
      if (gen !== state.generation) return;
      state.lastActivityAt = Date.now();
      const playPromise = video.play && video.play();
      if (playPromise && typeof playPromise.catch === "function") playPromise.catch(() => {});
    });
    hls.on(HlsCtor.Events.FRAG_LOADED, () => {
      if (gen !== state.generation) return;
      state.lastActivityAt = Date.now();
    });
    try {
      hls.loadSource(state.url);
      hls.attachMedia(video);
    } catch (_err) {
      scheduleReconnect(gen, "HLS 加载失败，正在重试…");
    }
  }

  function attach() {
    if (!ensureElements() || !state.url) return;
    clearRetry();
    teardown();
    const gen = ++state.generation;
    showLoading();
    const useHlsJs = !state.preferNative && !!(window.Hls && window.Hls.isSupported &&
      window.Hls.isSupported());
    if (useHlsJs) {
      startHlsJs(gen);
    } else if (nativeSupported()) {
      startNative(gen);
    } else {
      showOffline("当前浏览器不支持 HLS，正在重试…");
      if (!state.retryTimer) {
        state.retryTimer = setTimeout(() => {
          state.retryTimer = null;
          if (gen === state.generation && state.url) attach();
        }, RETRY_MS);
      }
    }
  }

  function destroy() {
    clearRetry();
    teardown();
    state.generation += 1;
    state.url = "";
    state.playing = false;
    if (state.card) state.card.hidden = true;
  }

  function bindFullscreen() {
    if (state.fullscreenBound || !state.card) return;
    state.fullscreenBound = true;
    state.card.addEventListener("click", () => {
      if (!state.card.classList.contains("online")) return;
      if (document.fullscreenElement) document.exitFullscreen();
      else state.card.requestFullscreen?.();
    });
  }

  function configure(cfg) {
    if (!ensureElements()) return;
    bindFullscreen();
    const url = cfg && cfg.enabled && cfg.url ? String(cfg.url) : "";
    if (!url) {
      if (state.url || !state.card.hidden) destroy();
      return;
    }
    const path = String(cfg.path || "cam/cam1");
    const caption = $("hlsCaption");
    if (caption) caption.textContent = `农园直播 · ${path}`;
    if (state.url === url) {
      if (state.card.hidden) state.card.hidden = false;
      return;
    }
    state.url = url;
    state.path = path;
    state.preferNative = false;
    state.card.hidden = false;
    attach();
  }

  window.ScreenHls = { configure, destroy };
})();
