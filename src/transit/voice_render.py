"""
语音分享零构建单文件播放页渲染

使用纯原生 HTML + CSS + Vanilla JS 服务端渲染（无外部 CDN 依赖）：
- 自定义播放器（隐藏原生控件，禁右键/拖拽，无下载按钮）
- 桌面与移动端响应式适配，支持播放/暂停、拖动进度、±15s、倍速、音量与有效期倒计时
- 短效票据过期或 Range 拉流异常时静默调用 GET /v/{token}/ticket 原位续播
- 覆盖 410 过期页、404 不存在页、格式不支持与网络重试提示
"""

import html
import json
import re
from datetime import datetime

_PLACEHOLDER_RE = re.compile(r"__([A-Z0-9_]+)__")


def _safe_json_for_script(data: object) -> str:
    """将对象安全序列化为内嵌 <script> JSON，阻止脚本标签闭合与字符注入"""
    raw = json.dumps(data, ensure_ascii=False)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _format_size(size_bytes: int) -> str:
    value = float(max(0, size_bytes))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0:
            return f"{int(value)} B" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{value:.2f} TB"


def _format_mime_badge(content_type: str) -> str:
    subtype = content_type.split("/", 1)[-1].split(";", 1)[0].strip().upper()
    if subtype == "MPEG":
        return "MP3"
    if subtype == "MP4":
        return "M4A"
    return subtype or "AUDIO"


def _render_template(template: str, replacements: dict[str, str]) -> str:
    return _PLACEHOLDER_RE.sub(lambda m: replacements.get(m.group(0), m.group(0)), template)


_BASE_STYLES = """
:root {
  --paper: #F2F4F3;
  --card: #FFFFFF;
  --ink: #121B22;
  --body: #333B40;
  --muted: #647077;
  --rule: #D6DCDA;
  --accent: #1F6F64;
  --accent-soft: #E6F2F0;
  --warn-bg: #FEF7EC;
  --warn-border: #F2C97D;
  --warn-ink: #8A5A2B;
  --err-bg: #FEF2F2;
  --err-border: #FECACA;
  --err-ink: #B91C1C;
  --mono: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
  --sans: system-ui, -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
html { -webkit-text-size-adjust: 100%; }
body {
  min-height: 100dvh;
  background: var(--paper);
  color: var(--body);
  font: 15px/1.6 var(--sans);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 20px 16px max(24px, env(safe-area-inset-bottom));
}
.panel {
  width: 100%;
  max-width: 540px;
  background: var(--card);
  border: 1px solid var(--rule);
  border-top: 3px solid var(--accent);
  border-radius: 12px;
  padding: 24px 22px 22px;
  box-shadow: 0 8px 28px rgba(18, 27, 34, 0.06);
  user-select: none;
  -webkit-user-select: none;
}
.panel.is-status { border-top-color: var(--warn-ink); }
.panel.is-error { border-top-color: var(--err-ink); }
.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}
.brand {
  font: 600 12px/1 var(--mono);
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--muted);
}
.pill {
  font: 500 11px/1.3 var(--mono);
  padding: 3px 9px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent);
  white-space: nowrap;
}
h1 {
  font: 600 20px/1.35 var(--sans);
  color: var(--ink);
  word-break: break-word;
  margin-bottom: 8px;
}
.meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 14px;
  font: 12px/1.5 var(--mono);
  color: var(--muted);
  margin-bottom: 16px;
}
.notice {
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 13px;
  line-height: 1.5;
  margin-bottom: 16px;
}
.notice.warn {
  background: var(--warn-bg);
  border: 1px solid var(--warn-border);
  color: var(--warn-ink);
}
.notice.err {
  background: var(--err-bg);
  border: 1px solid var(--err-border);
  color: var(--err-ink);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.notice.hidden { display: none; }
.progress-wrap { margin: 8px 0 18px; }
.bar-box {
  position: relative;
  height: 28px;
  display: flex;
  align-items: center;
}
.bar-track {
  position: absolute;
  left: 0;
  right: 0;
  height: 6px;
  background: #E2E7E5;
  border-radius: 999px;
  overflow: hidden;
  pointer-events: none;
}
.bar-buf {
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 0%;
  background: #C5D4D1;
  transition: width 0.15s linear;
}
.bar-play {
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 0%;
  background: var(--accent);
}
#seek-input {
  position: relative;
  width: 100%;
  height: 28px;
  margin: 0;
  background: transparent;
  -webkit-appearance: none;
  appearance: none;
  cursor: pointer;
  z-index: 2;
}
#seek-input:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
#seek-input::-webkit-slider-thumb {
  -webkit-appearance: none;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: var(--accent);
  border: 2px solid #FFFFFF;
  box-shadow: 0 1px 4px rgba(18, 27, 34, 0.25);
}
#seek-input::-moz-range-thumb {
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: var(--accent);
  border: 2px solid #FFFFFF;
  box-shadow: 0 1px 4px rgba(18, 27, 34, 0.25);
}
.time-row {
  display: flex;
  justify-content: space-between;
  font: 12px/1.2 var(--mono);
  color: var(--muted);
  margin-top: 2px;
}
.controls-main {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 20px;
  margin-bottom: 18px;
}
.btn-skip {
  border: 1px solid var(--rule);
  background: #F8FAFA;
  color: var(--ink);
  border-radius: 999px;
  height: 44px;
  min-width: 62px;
  padding: 0 14px;
  font: 600 13px/1 var(--mono);
  cursor: pointer;
}
.btn-skip:hover { background: #EDF2F1; }
.btn-play {
  width: 64px;
  height: 64px;
  border: none;
  border-radius: 50%;
  background: var(--accent);
  color: #FFFFFF;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  box-shadow: 0 4px 14px rgba(31, 111, 100, 0.28);
}
.btn-play:hover { filter: brightness(1.06); }
.btn-play:active { transform: scale(0.97); }
.btn-play:focus-visible, .btn-skip:focus-visible, .btn-sub:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.controls-sub {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-top: 14px;
  border-top: 1px solid var(--rule);
  flex-wrap: wrap;
}
.speed-group {
  display: inline-flex;
  gap: 4px;
  flex-wrap: wrap;
}
.btn-sub {
  border: 1px solid var(--rule);
  background: #FFFFFF;
  color: var(--body);
  border-radius: 6px;
  padding: 5px 9px;
  font: 500 12px/1.2 var(--mono);
  cursor: pointer;
}
.btn-sub.active {
  background: var(--ink);
  border-color: var(--ink);
  color: #FFFFFF;
}
.vol-wrap {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
#vol-input {
  width: 82px;
  accent-color: var(--accent);
  cursor: pointer;
}
.status-line {
  margin-top: 14px;
  font: 12px/1.4 var(--mono);
  color: var(--muted);
  display: flex;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.btn-retry {
  border: 1px solid var(--err-border);
  background: #FFFFFF;
  color: var(--err-ink);
  border-radius: 6px;
  padding: 4px 10px;
  font: 600 12px/1.2 var(--sans);
  cursor: pointer;
}
.state-desc {
  color: var(--muted);
  font-size: 14px;
  line-height: 1.65;
  margin-top: 8px;
}
.foot {
  margin-top: 16px;
  font: 11px/1.5 var(--mono);
  color: var(--muted);
  text-align: center;
}
.hidden { display: none !important; }
@media (max-width: 520px) {
  .panel { padding: 20px 16px 18px; border-radius: 10px; }
  .vol-wrap { display: none; }
  .controls-main { gap: 16px; }
}
@media (prefers-reduced-motion: reduce) {
  * { transition: none !important; }
}
"""

_PLAYER_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex, nofollow">
<title>__PAGE_TITLE__</title>
<style>__STYLES__</style>
</head>
<body>
<main class="panel" id="player-card">
  <div class="head">
    <span class="brand">transit · voice</span>
    <span class="pill">仅限在线播放</span>
  </div>
  <h1>__DISPLAY_TITLE__</h1>
  <div class="meta-row">
    <span>格式 __FORMAT_BADGE__</span>
    <span>大小 __FILE_SIZE__</span>
    <span id="expiry-text">__EXPIRY_TEXT__</span>
  </div>
  __COMPAT_NOTICE__
  <div id="error-box" class="notice err hidden" role="alert">
    <span id="error-msg"></span>
    <button type="button" class="btn-retry" id="retry-btn">重试</button>
  </div>
  <audio id="voice-audio" preload="metadata"
    controlsList="nodownload noplaybackrate" disableRemotePlayback></audio>
  <div class="progress-wrap">
    <div class="bar-box">
      <div class="bar-track">
        <div class="bar-buf" id="buf-bar"></div>
        <div class="bar-play" id="play-bar"></div>
      </div>
      <input id="seek-input" type="range" min="0" max="1000"
        value="0" step="1" aria-label="播放进度">
    </div>
    <div class="time-row">
      <span id="cur-time">00:00</span>
      <span id="dur-time">--:--</span>
    </div>
  </div>
  <div class="controls-main">
    <button type="button" class="btn-skip" id="back-btn" aria-label="后退 15 秒">-15s</button>
    <button type="button" class="btn-play" id="play-btn" aria-label="播放">
      <svg id="icon-play" width="24" height="24"
        viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
        <path d="M8 5v14l11-7z"/>
      </svg>
      <svg id="icon-pause" class="hidden" width="24" height="24"
        viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
        <path d="M6 5h4v14H6zm8 0h4v14h-4z"/>
      </svg>
    </button>
    <button type="button" class="btn-skip" id="fwd-btn" aria-label="前进 15 秒">+15s</button>
  </div>
  <div class="controls-sub">
    <div class="speed-group" id="speed-group" aria-label="播放倍速">
      <button type="button" class="btn-sub" data-rate="0.75">0.75x</button>
      <button type="button" class="btn-sub active" data-rate="1">1.0x</button>
      <button type="button" class="btn-sub" data-rate="1.25">1.25x</button>
      <button type="button" class="btn-sub" data-rate="1.5">1.5x</button>
      <button type="button" class="btn-sub" data-rate="2">2.0x</button>
    </div>
    <div class="vol-wrap">
      <button type="button" class="btn-sub" id="mute-btn" aria-label="静音切换">音量</button>
      <input id="vol-input" type="range" min="0" max="1" step="0.05" value="1" aria-label="音量">
    </div>
  </div>
  <div class="status-line">
    <span id="status-text">点击播放开始收听</span>
    <span id="countdown-text"></span>
  </div>
</main>
<main class="panel is-status hidden" id="expired-card">
  <div class="head">
    <span class="brand">transit · voice</span>
    <span class="pill">410 · 已过期</span>
  </div>
  <h1>语音分享已过期</h1>
  <p class="state-desc">「__DISPLAY_TITLE__」已超出分享有效期，当前无法继续播放。</p>
</main>
<footer class="foot">受保护在线播放 · 不提供原文件下载</footer>
<script>
(function () {
  var cfg = __CONFIG_JSON__;
  var audio = document.getElementById("voice-audio");
  var playerCard = document.getElementById("player-card");
  var expiredCard = document.getElementById("expired-card");
  var playBtn = document.getElementById("play-btn");
  var iconPlay = document.getElementById("icon-play");
  var iconPause = document.getElementById("icon-pause");
  var backBtn = document.getElementById("back-btn");
  var fwdBtn = document.getElementById("fwd-btn");
  var seekInput = document.getElementById("seek-input");
  var bufBar = document.getElementById("buf-bar");
  var playBar = document.getElementById("play-bar");
  var curTimeEl = document.getElementById("cur-time");
  var durTimeEl = document.getElementById("dur-time");
  var statusEl = document.getElementById("status-text");
  var countdownEl = document.getElementById("countdown-text");
  var errorBox = document.getElementById("error-box");
  var errorMsg = document.getElementById("error-msg");
  var retryBtn = document.getElementById("retry-btn");
  var speedGroup = document.getElementById("speed-group");
  var muteBtn = document.getElementById("mute-btn");
  var volInput = document.getElementById("vol-input");

  var streamUrl = cfg.streamUrl;
  var ticketExp = cfg.ticketExpiresAt || 0;
  var shareExp = cfg.shareExpiresAt || null;
  var seeking = false;
  var refreshing = false;
  var retryCount = 0;
  var currentRate = 1;
  var isExpired = false;
  var countdownTimer = null;

  document.addEventListener("contextmenu", function (e) { e.preventDefault(); });
  document.addEventListener("dragstart", function (e) { e.preventDefault(); });

  function fmtTime(sec) {
    if (!isFinite(sec) || sec < 0) return "--:--";
    var total = Math.floor(sec);
    var h = Math.floor(total / 3600);
    var m = Math.floor((total % 3600) / 60);
    var s = total % 60;
    var mm = m < 10 ? "0" + m : String(m);
    var ss = s < 10 ? "0" + s : String(s);
    return h > 0 ? h + ":" + mm + ":" + ss : mm + ":" + ss;
  }

  function setPlayingIcon(playing) {
    iconPlay.classList.toggle("hidden", playing);
    iconPause.classList.toggle("hidden", !playing);
    playBtn.setAttribute("aria-label", playing ? "暂停" : "播放");
  }

  function showError(msg, allowRetry) {
    errorMsg.textContent = msg;
    retryBtn.classList.toggle("hidden", !allowRetry);
    errorBox.classList.remove("hidden");
  }

  function clearError() {
    errorBox.classList.add("hidden");
    errorMsg.textContent = "";
  }

  function switchToExpired() {
    if (isExpired) return;
    isExpired = true;
    try { audio.pause(); } catch (_) {}
    audio.removeAttribute("src");
    try { audio.load(); } catch (_) {}
    if (countdownTimer) {
      clearInterval(countdownTimer);
      countdownTimer = null;
    }
    playerCard.classList.add("hidden");
    expiredCard.classList.remove("hidden");
  }

  function updateProgressUI() {
    var dur = audio.duration;
    var cur = audio.currentTime || 0;
    curTimeEl.textContent = fmtTime(cur);
    if (isFinite(dur) && dur > 0) {
      durTimeEl.textContent = fmtTime(dur);
      if (!seeking) {
        var ratio = Math.max(0, Math.min(1, cur / dur));
        seekInput.value = String(Math.round(ratio * 1000));
        playBar.style.width = (ratio * 100).toFixed(2) + "%";
      }
      if (audio.buffered && audio.buffered.length > 0) {
        var end = audio.buffered.end(audio.buffered.length - 1);
        var bufRatio = Math.max(0, Math.min(1, end / dur));
        bufBar.style.width = (bufRatio * 100).toFixed(2) + "%";
      }
    }
  }

  function refreshTicket(resumePlay, targetTime) {
    if (isExpired || refreshing) return Promise.resolve(false);
    refreshing = true;
    statusEl.textContent = "正在续期播放凭据…";
    return fetch(cfg.ticketUrl, { credentials: "same-origin", cache: "no-store" })
      .then(function (res) {
        if (res.status === 410) {
          switchToExpired();
          return false;
        }
        if (!res.ok) {
          throw new Error("ticket_" + res.status);
        }
        return res.json();
      })
      .then(function (payload) {
        if (!payload || isExpired) return false;
        streamUrl = payload.stream_url;
        ticketExp = payload.ticket_expires_at || 0;
        var seekTo = typeof targetTime === "number" ? targetTime : (audio.currentTime || 0);
        audio.src = streamUrl;
        audio.playbackRate = currentRate;
        var restore = function () {
          audio.removeEventListener("loadedmetadata", restore);
          if (seekTo > 0 && isFinite(audio.duration)) {
            try { audio.currentTime = Math.min(seekTo, audio.duration); } catch (_) {}
          }
          audio.playbackRate = currentRate;
          if (resumePlay) {
            audio.play().catch(function () {});
          }
        };
        audio.addEventListener("loadedmetadata", restore);
        audio.load();
        clearError();
        return true;
      })
      .catch(function () {
        showError("播放凭据续期失败，请检查网络后重试", true);
        statusEl.textContent = "等待重试";
        return false;
      })
      .finally(function () {
        refreshing = false;
      });
  }

  function ticketNearExpiry() {
    if (!ticketExp) return false;
    return (Date.now() / 1000) >= (ticketExp - 20);
  }

  function ensureFreshAndPlay() {
    if (isExpired) return;
    if (audio.canPlayType && audio.canPlayType(cfg.contentType) === "") {
      showError("当前浏览器不支持此音频编码，建议使用系统浏览器或换用 .m4a / .mp3", false);
      return;
    }
    clearError();
    if (!audio.getAttribute("src")) {
      audio.src = streamUrl;
    }
    if (ticketNearExpiry()) {
      refreshTicket(true, audio.currentTime || 0);
      return;
    }
    audio.playbackRate = currentRate;
    var p = audio.play();
    if (p && typeof p.catch === "function") {
      p.catch(function () {
        statusEl.textContent = "请点击播放按钮收听";
      });
    }
  }

  playBtn.addEventListener("click", function () {
    if (isExpired) return;
    if (audio.paused) {
      ensureFreshAndPlay();
    } else {
      audio.pause();
    }
  });

  function jumpBy(delta) {
    if (isExpired) return;
    var dur = audio.duration;
    var next = (audio.currentTime || 0) + delta;
    if (isFinite(dur) && dur > 0) {
      next = Math.max(0, Math.min(dur, next));
    } else {
      next = Math.max(0, next);
    }
    if (ticketNearExpiry()) {
      refreshTicket(!audio.paused, next);
      return;
    }
    audio.currentTime = next;
    updateProgressUI();
  }

  backBtn.addEventListener("click", function () { jumpBy(-15); });
  fwdBtn.addEventListener("click", function () { jumpBy(15); });

  seekInput.addEventListener("input", function () {
    seeking = true;
    var dur = audio.duration;
    var ratio = Number(seekInput.value) / 1000;
    playBar.style.width = (ratio * 100).toFixed(2) + "%";
    if (isFinite(dur) && dur > 0) {
      curTimeEl.textContent = fmtTime(ratio * dur);
    }
  });

  seekInput.addEventListener("change", function () {
    var dur = audio.duration;
    var ratio = Number(seekInput.value) / 1000;
    seeking = false;
    if (!isFinite(dur) || dur <= 0) return;
    var target = ratio * dur;
    if (ticketNearExpiry()) {
      refreshTicket(!audio.paused, target);
    } else {
      audio.currentTime = target;
    }
  });

  speedGroup.addEventListener("click", function (e) {
    var btn = e.target.closest("button[data-rate]");
    if (!btn) return;
    currentRate = Number(btn.getAttribute("data-rate")) || 1;
    audio.playbackRate = currentRate;
    var btns = speedGroup.querySelectorAll("button[data-rate]");
    for (var i = 0; i < btns.length; i++) {
      btns[i].classList.toggle("active", btns[i] === btn);
    }
  });

  muteBtn.addEventListener("click", function () {
    audio.muted = !audio.muted;
    muteBtn.textContent = audio.muted ? "已静音" : "音量";
  });

  volInput.addEventListener("input", function () {
    audio.volume = Number(volInput.value);
    if (audio.volume > 0 && audio.muted) {
      audio.muted = false;
      muteBtn.textContent = "音量";
    }
  });

  retryBtn.addEventListener("click", function () {
    retryCount = 0;
    clearError();
    refreshTicket(true, audio.currentTime || 0);
  });

  audio.addEventListener("loadstart", function () {
    if (!isExpired) statusEl.textContent = "正在缓冲音频…";
  });
  audio.addEventListener("loadedmetadata", function () {
    retryCount = 0;
    updateProgressUI();
    if (audio.paused) statusEl.textContent = "准备就绪";
  });
  audio.addEventListener("canplay", function () {
    retryCount = 0;
    if (!audio.paused) statusEl.textContent = "播放中";
  });
  audio.addEventListener("waiting", function () {
    if (!isExpired) statusEl.textContent = "缓冲中…";
  });
  audio.addEventListener("playing", function () {
    retryCount = 0;
    clearError();
    setPlayingIcon(true);
    statusEl.textContent = "播放中";
  });
  audio.addEventListener("pause", function () {
    setPlayingIcon(false);
    if (!audio.ended && !isExpired) statusEl.textContent = "已暂停";
  });
  audio.addEventListener("ended", function () {
    setPlayingIcon(false);
    statusEl.textContent = "播放完成";
  });
  audio.addEventListener("timeupdate", updateProgressUI);
  audio.addEventListener("progress", updateProgressUI);

  audio.addEventListener("error", function () {
    if (isExpired) return;
    setPlayingIcon(false);
    var errCode = audio.error ? audio.error.code : 0;
    var canPlay = audio.canPlayType ? audio.canPlayType(cfg.contentType) : "maybe";
    var unsupported = errCode === 4 && canPlay === "";
    if (unsupported) {
      showError("当前浏览器不支持此音频编码，请使用桌面浏览器或转码为 .m4a / .mp3", false);
      statusEl.textContent = "格式不支持";
      return;
    }
    if (retryCount < 2) {
      retryCount += 1;
      refreshTicket(true, audio.currentTime || 0);
      return;
    }
    showError("音频加载受阻，可点击重试恢复播放", true);
    statusEl.textContent = "加载异常";
  });

  if (shareExp) {
    var tick = function () {
      var remain = Math.floor(shareExp - Date.now() / 1000);
      if (remain <= 0) {
        switchToExpired();
        return;
      }
      countdownEl.textContent = "剩余 " + fmtTime(remain);
    };
    tick();
    countdownTimer = setInterval(tick, 1000);
  }

  audio.src = streamUrl;
})();
</script>
</body>
</html>
"""

_STATUS_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex, nofollow">
<title>__PAGE_TITLE__</title>
<style>__STYLES__</style>
</head>
<body>
<main class="panel __CARD_CLASS__">
  <div class="head">
    <span class="brand">transit · voice</span>
    <span class="pill">__STATUS_BADGE__</span>
  </div>
  <h1>__HEADING__</h1>
  <p class="state-desc">__DESCRIPTION__</p>
</main>
<footer class="foot">transit · 受保护语音分享</footer>
</body>
</html>
"""


def render_voice_player_page(
    *,
    display_title: str,
    content_type: str,
    file_size: int,
    stream_url: str,
    ticket_url: str,
    ticket_expires_at: int,
    expires_at: datetime | None,
    compatibility_warning: str | None,
) -> str:
    """渲染零构建语音播放页 HTML"""
    safe_title = html.escape(display_title, quote=True)
    safe_badge = html.escape(_format_mime_badge(content_type), quote=True)
    safe_size = html.escape(_format_size(file_size), quote=True)
    expiry_text = (
        f"有效期至 {expires_at.strftime('%Y-%m-%d %H:%M:%S')}" if expires_at else "长期有效"
    )
    compat_notice = (
        f'<div class="notice warn">{html.escape(compatibility_warning, quote=True)}</div>'
        if compatibility_warning
        else ""
    )
    config_payload = {
        "streamUrl": stream_url,
        "ticketUrl": ticket_url,
        "ticketExpiresAt": ticket_expires_at,
        "shareExpiresAt": int(expires_at.timestamp()) if expires_at else None,
        "contentType": content_type,
    }

    return _render_template(
        _PLAYER_TEMPLATE,
        {
            "__PAGE_TITLE__": f"{safe_title} · 语音播放",
            "__STYLES__": _BASE_STYLES,
            "__DISPLAY_TITLE__": safe_title,
            "__FORMAT_BADGE__": safe_badge,
            "__FILE_SIZE__": safe_size,
            "__EXPIRY_TEXT__": html.escape(expiry_text, quote=True),
            "__COMPAT_NOTICE__": compat_notice,
            "__CONFIG_JSON__": _safe_json_for_script(config_payload),
        },
    )


def render_voice_expired_page(display_title: str, expires_at: datetime | None = None) -> str:
    """渲染 410 已过期语音分享页面"""
    safe_title = html.escape(display_title, quote=True)
    time_note = f"（已于 {expires_at.strftime('%Y-%m-%d %H:%M:%S')} 失效）" if expires_at else ""
    desc = f"「{safe_title}」已超过分享有效期{html.escape(time_note, quote=True)}，链接已不可播放。"
    return _render_template(
        _STATUS_TEMPLATE,
        {
            "__PAGE_TITLE__": "分享已过期 · transit",
            "__STYLES__": _BASE_STYLES,
            "__CARD_CLASS__": "is-status",
            "__STATUS_BADGE__": "410 · 已过期",
            "__HEADING__": "语音分享已过期",
            "__DESCRIPTION__": desc,
        },
    )


def render_voice_not_found_page() -> str:
    """渲染 404 不存在语音分享页面"""
    return _render_template(
        _STATUS_TEMPLATE,
        {
            "__PAGE_TITLE__": "链接无效 · transit",
            "__STYLES__": _BASE_STYLES,
            "__CARD_CLASS__": "is-error",
            "__STATUS_BADGE__": "404 · 不存在",
            "__HEADING__": "语音分享不存在",
            "__DESCRIPTION__": "该语音链接无效或已被清理，请确认链接是否完整。",
        },
    )
