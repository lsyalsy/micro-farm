# 把 HLS 地址接入现有大屏（micro-farm）

> **v1.1.0 更新**：项目大屏已内置双路 HLS 卡片（默认 `USB:cam/cam1`、`指派:cam/cam2`，独立加载/断流占位/自动重连，支持 `SCREEN_HLS_STREAMS` 等环境变量与 `SCREEN_HLS_LLHLS=0` 回退，见 `app/README.md`）；LL-HLS 对应 MediaMTX 模板 `hlsVariant: lowLatency` 与 hls.js `lowLatencyMode: true`、`liveSyncDurationCount: 1`（目标 1~3 秒；不稳定时回退 `mpegts` + `SCREEN_HLS_LLHLS=0`，约 4~8 秒）。本文档保留播放地址、验证、nginx 同源反代与排错参考；第 3 节为早期手工接入片段，当前仓库已直接实现，无需重复添加。
> 本说明不改数据库与服务器上的 MediaMTX 配置；**本次未修改现网服务器、MediaMTX、nginx 或用户 VM**，现网配置需管理员按模板单独变更。
>
> **当前服务器侧前提**：MediaMTX 已启用推流鉴权（账号 `edge-publisher`，路径规则 `cam/<摄像头名称>`，公网 8554 已通），推流凭据在服务器 `/etc/mediamtx/credentials.env`，只填在 VM 本地 `video/video.env`（不提交仓库、不写入本文档/前端）；HLS 观看为只读公开，无需推流凭据。`server/install_mediamtx.sh`、`server/mediamtx.yml` 仅为全新机器参考模板（其中示例地址可能仍是旧路径、未启用鉴权，未随现网改动），**不要在现网重跑或覆盖服务器配置**；现网以服务器实际配置与本文档为准，暂不收紧安全组。

## 1. HLS 播放地址

```text
USB 直播 ：http://8.210.39.250:8888/cam/cam1/index.m3u8
指派画面 ：http://8.210.39.250:8888/cam/cam2/index.m3u8
```

- 路径规则为 `cam/<摄像头名称>`，双路默认 `cam/cam1`（USB 直播，VM `microfarm-pushcamera.service`）与 `cam/cam2`（模拟器指派画面，VM `microfarm-pushcamera-hub.service`，`PUSH_ROLE=hub`）。
- 前提：香港服务器 MediaMTX 已运行并启用鉴权；Ubuntu VM 上的 `video/push_camera.sh` 已用 `PUBLISH_USER`/`PUBLISH_PASS` 推流成功（凭据从服务器 `/etc/mediamtx/credentials.env` 获取，只放 VM 本地 `video/video.env`；默认拼出 `rtsp://edge-publisher:<密码>@8.210.39.250:8554/cam/cam1`）。
- 浏览器（hls.js / Safari 原生）会自动跟随 MediaMTX v1.22 首次访问的 `302 -> ?cookieCheck=1` 防爬跳转，播放器里直接填上面的地址即可。
- 用 `curl` 自检时必须加 `-L`（否则只看到空 302）：
  ```bash
  curl -sSL -m 8 http://8.210.39.250:8888/cam/cam1/index.m3u8 | head -12
  ```
- MediaMTX 自带网页播放器也可直接打开：`http://8.210.39.250:8888/cam/cam1/`（用于现场快速排障）。
- 若 HLS 返回 404：先在服务器 `sudo journalctl -u mediamtx -n 30` 看是否有 `is publishing to path 'cam/cam1'`；没有则说明 VM 推流未成功（常见为 401 鉴权失败或 Windows 8200 拉不到流），先按主 `README.md` 第 4 步/排错 A、B 处理。HLS 观看端不需要、也不应该填写推流密码。

## 2. 先用独立页面确认能播（推荐演示前先做）

把 `server/vendor/hls.min.js` 与 `server/hls-player.html` 放在同一目录（保持 `vendor/hls.min.js` 相对路径），在该目录用任意静态服务器打开，例如：

```bash
cd server
python3 -m http.server 9090
# 浏览器打开：
#   http://127.0.0.1:9090/hls-player.html
# 或指定地址：
#   http://127.0.0.1:9090/hls-player.html?src=http://8.210.39.250:8888/cam/cam1/index.m3u8
```

看到「播放中」且分辨率 640×480 即链路正常。该页面默认拉 `http://8.210.39.250:8888/cam/cam1/index.m3u8`（HLS 只读公开，无需推流凭据），可作为演示当晚的备用观看页。

## 3. 接入现有大屏（最小改动，新增一张 HLS 卡片）

现有大屏 `app/templates/screen.html` 的「微农园视频监控」面板由 `app/static/screen.js` 根据 `/api/cameras` 动态渲染 MJPEG 卡片。**不要动 `#cameraGrid` 的逻辑**，在旁边新增一个独立的 `<video>` 即可。

### 3.1 放置 hls.js（不依赖外网 CDN）

把 `edge-kit/server/vendor/hls.min.js` 复制到现有项目的静态目录：

```bash
cp edge-kit/server/vendor/hls.min.js /opt/microfarm/app/static/hls.min.js
```

> 现有项目用 `{{ static_url('文件名') }}` 生成静态地址，见 `app/templates/screen.html` 头部。

### 3.2 在 `app/templates/screen.html` 的视频面板里插入 `<video>`

找到：

```html
<section class="panel video-panel">
  <div class="panel-head">...微农园视频监控...</div>
  <div id="cameraGrid" class="video-grid"></div>
</section>
```

在 `<div id="cameraGrid" ...></div>` 之后、`</section>` 之前插入：

```html
<div class="panel-head" style="margin-top:10px">
  <span class="mark"></span><h2>农园直播 · HLS</h2>
  <span class="muted" id="farmHlsStatus">连接中…</span>
</div>
<video id="farmHlsVideo" muted autoplay playsinline controls
       style="width:100%;max-width:640px;aspect-ratio:4/3;background:#000;border-radius:8px;display:block;margin:0 auto"></video>
```

并在页面底部 `<script src="{{ static_url('screen.js') }}"></script>` 之后追加：

```html
<script src="{{ static_url('hls.min.js') }}"></script>
<script src="{{ static_url('hls-cam.js') }}"></script>
```

### 3.3 新建 `app/static/hls-cam.js`

```js
(function () {
  var HLS_URL = "http://8.210.39.250:8888/cam/cam1/index.m3u8";
  var video = document.getElementById("farmHlsVideo");
  var statusEl = document.getElementById("farmHlsStatus");
  if (!video) return;
  var hls = null, retryTimer = null;

  function setStatus(text) { if (statusEl) statusEl.textContent = text; }
  function retry(reason) {
    setStatus("重连中… " + reason);
    if (retryTimer) return;
    retryTimer = setTimeout(function () { retryTimer = null; attach(); }, 3000);
  }
  function attach() {
    if (hls) { try { hls.destroy(); } catch (e) {} hls = null; }
    if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = HLS_URL;
      video.play().catch(function () {});
      return;
    }
    if (!window.Hls || !Hls.isSupported()) { setStatus("浏览器不支持 HLS"); return; }
    hls = new Hls({ lowLatencyMode: false, liveSyncDurationCount: 2 });
    hls.loadSource(HLS_URL);
    hls.attachMedia(video);
    hls.on(Hls.Events.MANIFEST_PARSED, function () { video.play().catch(function () {}); });
    hls.on(Hls.Events.ERROR, function (_e, data) {
      if (!data || !data.fatal) return;
      if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
        try { hls.recoverMediaError(); } catch (e) { retry("media"); }
      } else {
        retry(data.details || "fatal");
      }
    });
  }
  video.addEventListener("playing", function () { setStatus("直播中"); });
  video.addEventListener("waiting", function () { setStatus("缓冲中…"); });
  attach();
})();
```

### 3.4 部署与验证

```bash
sudo cp app/static/hls.min.js app/static/hls-cam.js /opt/microfarm/app/static/
sudo cp app/templates/screen.html /opt/microfarm/app/templates/screen.html   # 若直接改的服务器文件则跳过
# Flask 模板/静态文件通常无需重启 gunicorn；保险起见：
sudo systemctl restart microfarm
```

浏览器打开 `http://8.210.39.250/`，F12 Network 应看到 `index.m3u8`、`main_stream.m3u8`、`*_seg*.ts` 依次 200；新卡片在 3~8 秒内出画面。

## 4. 备选：用 nginx 80 端口同源代理 /cam/cam1/（无需对公网开放 8888）

如果不想在云安全组开放 8888，或希望大屏与 HLS 同源（避免跨端口/CORS），在现有 nginx 站点配置（`app/deploy/nginx-microfarm.conf` 对应的 `/etc/nginx/sites-enabled/` 文件）里，**放在 `location / { ... }` 之前**加入：

```nginx
    # MediaMTX HLS 同源反代：保持 /cam/cam1/ 前缀不变，302 Location 才不会被改写坏
    location ^~ /cam/cam1/ {
        proxy_pass http://127.0.0.1:8888/cam/cam1/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 60s;
        add_header Access-Control-Allow-Origin * always;
    }
    # 指派画面第二路：同样保持 /cam/cam2/ 前缀
    location ^~ /cam/cam2/ {
        proxy_pass http://127.0.0.1:8888/cam/cam2/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 60s;
        add_header Access-Control-Allow-Origin * always;
    }
```

```bash
sudo nginx -t && sudo systemctl reload nginx
# 新 HLS 地址（端口 80）：
#   http://8.210.39.250/cam/cam1/index.m3u8
curl -sSL -m 8 http://8.210.39.250/cam/cam1/index.m3u8 | head -8
```

然后将 3.3 中的 `HLS_URL` 改成 `http://8.210.39.250/cam/cam1/index.m3u8` 即可；原有 MJPEG 代理、Flask 接口不受影响。

> 注意：不要用 `/hls/` 这种不同前缀反代——MediaMTX 首次 302 的 `Location` 是根路径 `/cam/cam1/index.m3u8?cookieCheck=1`，前缀变了会跳到 Flask 404。使用相同 `/cam/cam1/` 前缀可回避该问题。
> 若走此方案，云安全组/ufw 的 8888 可以只允许本机或直接关闭对公网放行，仅保留 80 与 8554。

## 5. 预期表现与注意点

| 项目 | 预期 |
|---|---|
| 分辨率 / 帧率 | 640×480 / 约 8 fps（H.264 Constrained Baseline） |
| 码率 | 约 200~450 kbps（FFmpeg `BITRATE=350k` / `MAXRATE=450k`） |
| 端到端延迟 | LL-HLS（`hlsVariant: lowLatency` + hls.js `lowLatencyMode` + `liveSyncDurationCount: 1`）目标 1~3 秒；回退普通 `mpegts` HLS 约 4~8 秒 |
| 无推流时 | `index.m3u8` 返回 404；有推流后自动恢复，无须重启 MediaMTX |
| 大屏原有 MJPEG | 保持原样；HLS 卡片是新增 DOM，不影响 `screen.js` 的摄像头轮询 |

## 6. 回退

删除 `screen.html` 中新增的 `<video>` 卡片与两个 `<script>`、删除 `hls-cam.js` / `hls.min.js`，重载 Flask/nginx 即恢复原状。
