/* 大屏 HLS 视频卡片：多卡片独立 hls.js 播放、原生 HLS 回退、断流占位与自动重连。
 * 每张卡片各自持有 retryTimer / watchdogTimer / hls 实例，互不共用全局定时器；
 * 配置移除或 pagehide 时会销毁定时器、事件监听与 hls 实例，避免泄漏。
 * LL-HLS：hls.js 默认 lowLatencyMode=true、liveSyncDurationCount=1；
 * 可通过 dashboard 的 hls_llhls=false 或 window.SCREEN_HLS_LLHLS=false 回退为普通 HLS。
 */
(function () {
  "use strict";

  const RETRY_MS = 3000;
  const STALL_TIMEOUT_MS = 9000;
  const LOAD_TIMEOUT_MS = 12000;

  const controllers = new Map();

  function hlsCards() {
    return Array.from(document.querySelectorAll('[data-hls="1"]'));
  }

  function createController(card) {
    const query = (selector, fallbackId) => {
      const el = card.querySelector(selector);
      return el || (fallbackId ? document.getElementById(fallbackId) : null);
    };
    const els = {
      video: query("[data-hls-video]", "hlsVideo"),
      title: query("[data-hls-title]", "hlsOfflineTitle"),
      desc: query("[data-hls-desc]", "hlsOfflineDesc"),
      tag: query("[data-hls-tag]", "hlsTag"),
      caption: query("[data-hls-caption]", "hlsCaption"),
    };
    const state = {
      url: "",
      path: "",
      label: "",
      llhls: true,
      card,
      els,
      video: els.video,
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

    function nativeSupported() {
      const video = state.video;
      if (!video || typeof video.canPlayType !== "function") return false;
      return !!video.canPlayType("application/vnd.apple.mpegurl") ||
        !!video.canPlayType("application/x-mpegURL");
    }

    function setOverlay(title, desc) {
      if (state.els.title) state.els.title.textContent = title;
      if (state.els.desc) state.els.desc.textContent = desc;
    }

    function setTag(text) {
      if (state.els.tag) state.els.tag.textContent = text;
    }

    function setCaption() {
      if (!state.els.caption) return;
      const parts = [];
      if (state.label) parts.push(state.label);
      if (state.path) parts.push(state.path);
      state.els.caption.textContent = parts.length ? parts.join(" · ") : "HLS";
    }

    function showLoading() {
      if (!state.card) return;
      state.card.classList.remove("online", "has-last-frame");
      state.card.classList.add("loading");
      setOverlay("加载中…", "正在连接 HLS 直播");
      setTag(state.llhls ? "LL-HLS · 连接中" : "HLS · 连接中");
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
      setTag(state.llhls ? "LL-HLS · 直播中" : "直播中");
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
      const hlsConfig = {
        lowLatencyMode: true,
        liveSyncDurationCount: 1,
        manifestLoadingTimeOut: 6000,
        manifestLoadingMaxRetry: 1,
        levelLoadingTimeOut: 6000,
        levelLoadingMaxRetry: 1,
        fragLoadingTimeOut: 8000,
        fragLoadingMaxRetry: 1,
      };
      if (state.llhls === false) {
        // 配置开关：SCREEN_HLS_LLHLS=0 / window.SCREEN_HLS_LLHLS=false 回退为普通 HLS
        hlsConfig.lowLatencyMode = false;
        hlsConfig.liveSyncDurationCount = 2;
      } else {
        hlsConfig.liveMaxLatencyDurationCount = 3;
      }
      let hls;
      try {
        hls = new HlsCtor(hlsConfig);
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
      if (!state.card || !state.video || !state.url) return;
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

    function configure(stream, options) {
      bindFullscreen();
      const url = stream && stream.enabled !== false && stream.url ? String(stream.url) : "";
      if (!url) {
        destroy();
        return;
      }
      const llhls = (options && options.llhls === false) ? false : true;
      const label = String(stream.label || "");
      const path = String(stream.path || "");
      const changedQuality = state.url === url && state.llhls !== llhls;
      state.label = label;
      state.path = path;
      state.llhls = llhls;
      setCaption();
      if (state.url === url && !changedQuality) {
        if (state.card.hidden) state.card.hidden = false;
        return;
      }
      if (changedQuality) {
        state.url = "";
      }
      state.url = url;
      state.preferNative = false;
      state.card.hidden = false;
      attach();
    }

    return { configure, destroy };
  }

  function normalizeStreams(cfg) {
    if (Array.isArray(cfg)) return cfg;
    if (cfg && Array.isArray(cfg.streams)) return cfg.streams;
    if (cfg && (cfg.enabled || cfg.url)) return [cfg];
    return [];
  }

  function llhlsDefault() {
    return window.SCREEN_HLS_LLHLS === false ? false : true;
  }

  function configure(cfg, options) {
    const streams = normalizeStreams(cfg).filter((s) => s && s.enabled !== false && s.url);
    const llhls = (options && options.llhls === false) ? false : llhlsDefault();
    const cards = hlsCards();
    cards.forEach((card, idx) => {
      let controller = controllers.get(card);
      if (!controller) {
        controller = createController(card);
        controllers.set(card, controller);
      }
      if (idx < streams.length) {
        controller.configure(streams[idx], { llhls });
      } else {
        controller.destroy();
      }
    });
  }

  function destroy() {
    controllers.forEach((controller) => controller.destroy());
  }

  window.ScreenHls = { configure, destroy };
})();
