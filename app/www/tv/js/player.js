/* ==========================================================================
   飞牛TV 播放器 - 播放页逻辑
   ========================================================================== */

// 解析URL参数
function getUrlParam(name) {
    const urlParams = new URLSearchParams(window.location.search);
    return urlParams.get(name);
}

// 播放器状态
const playerState = {
    channelId: null,
    channelName: "",
    channelUrl: "",
    channelCategory: "",
    isPlaying: false,
    isMuted: false,
    volume: 0.8,
    channels: [],
    currentTime: 0,
    duration: 0,
    isLive: false,
    controlsVisible: true,
    hideTimer: null,
    seekTimer: null,
    // 播放失败自动换台用：本会话里已经失败的频道 id
    failedChannels: [],
    // 「已经请求播放、但还没真正出画面」：卡顿看门狗据此判定（video.paused 为
    // true 时旧逻辑认为没卡，导致拉流成功但解不出来时永远停在 00:00 黑屏）
    wantsPlay: false,
    hlsRetries: 0,
};

// DOM 元素
const els = {
    video: document.getElementById("mainVideo"),
    videoContainer: document.getElementById("videoContainer"),
    videoOverlay: document.getElementById("videoOverlay"),
    videoLoading: document.getElementById("videoLoading"),
    videoError: document.getElementById("videoError"),
    overlayChannelName: document.getElementById("overlayChannelName"),
    overlayChannelTime: document.getElementById("overlayChannelTime"),
    overlayPlayIcon: document.getElementById("overlayPlayIcon"),
    btnOverlayPlay: document.getElementById("btnOverlayPlay"),
    btnRetry: document.getElementById("btnRetry"),
    playerTopBar: document.getElementById("playerTopBar"),
    playerBottomBar: document.getElementById("playerBottomBar"),
    btnPlayerBack: document.getElementById("btnPlayerBack"),
    playerChannelName: document.getElementById("playerChannelName"),
    playerChannelCategory: document.getElementById("playerChannelCategory"),
    btnSource: document.getElementById("btnSource"),
    btnFullscreen: document.getElementById("btnFullscreen"),
    btnPlayPause: document.getElementById("btnPlayPause"),
    playIcon: document.getElementById("playIcon"),
    btnPrev: document.getElementById("btnPrev"),
    btnNext: document.getElementById("btnNext"),
    btnVolume: document.getElementById("btnVolume"),
    volumeIcon: document.getElementById("volumeIcon"),
    volumeSlider: document.getElementById("volumeSlider"),
    volumeFilled: document.getElementById("volumeFilled"),
    volumeHandle: document.getElementById("volumeHandle"),
    btnSettingsPlayer: document.getElementById("btnSettingsPlayer"),
    btnChannels: document.getElementById("btnChannels"),
    btnCloseSidebar: document.getElementById("btnCloseSidebar"),
    sidebarOverlay: document.getElementById("sidebarOverlay"),
    channelSidebar: document.getElementById("channelSidebar"),
    sidebarChannels: document.getElementById("sidebarChannels"),
    settingsSidebar: document.getElementById("settingsSidebar"),
    settingsBody: document.getElementById("settingsBody"),
    btnCloseSettingsSidebar: document.getElementById("btnCloseSettingsSidebar"),
    playerClock: document.getElementById("playerClock"),
    currentTimeDisplay: document.getElementById("currentTime"),
    durationTimeDisplay: document.getElementById("durationTime"),
    progressBar: document.getElementById("progressBar"),
    progressFilled: document.getElementById("progressFilled"),
    progressHandle: document.getElementById("progressHandle"),
};

// 播放设置（右键侧栏可改）
const PLAYER_SETTINGS_KEY = "fnos_tv_player_settings";
const DEFAULT_PLAYER_SETTINGS = {
    switchTimeout: 10,      // 换台超时：卡住多久自动换下一个频道（秒）
    sourceTimeout: 5,       // 换源超时：同一频道多源时，卡住多久换下一个源（秒）
    bufferAhead: 20,        // 提前缓冲：直播流预先缓冲的秒数
    showClock: true,        // 显示当前时间
    scaleMode: "adaptive",  // adaptive=自适应（保持比例） / fill=强制全屏（铺满）
};

const playerSettings = loadPlayerSettings();

const SETTING_ROWS = [
    { key: "switchTimeout", label: "换台超时", hint: "卡住这么久自动换下一个频道", unit: "秒", min: 3, max: 60, step: 1 },
    { key: "sourceTimeout", label: "换源超时", hint: "同一频道多源时，卡住这么久换下一个源", unit: "秒", min: 2, max: 30, step: 1 },
    { key: "bufferAhead", label: "提前缓冲", hint: "直播流预先缓冲的秒数", unit: "秒", min: 5, max: 60, step: 5 },
    { key: "showClock", label: "当前时间", hint: "右下角显示系统时间" },
    { key: "scaleMode", label: "画面模式", hint: "自适应保持比例，强制全屏铺满" },
];

function loadPlayerSettings() {
    let saved = {};
    try {
        saved = JSON.parse(localStorage.getItem(PLAYER_SETTINGS_KEY) || "{}") || {};
    } catch (e) {
        saved = {};
    }
    return Object.assign({}, DEFAULT_PLAYER_SETTINGS, saved);
}

function savePlayerSettings() {
    localStorage.setItem(PLAYER_SETTINGS_KEY, JSON.stringify(playerSettings));
    applyPlayerSettings();
}

function applyPlayerSettings() {
    if (els.video) {
        els.video.style.objectFit = playerSettings.scaleMode === "fill" ? "cover" : "contain";
    }
    if (els.playerClock) {
        els.playerClock.style.display = playerSettings.showClock ? "" : "none";
    }
    if (hls) {
        hls.config.maxBufferLength = playerSettings.bufferAhead;
    }
    updateSettingRows();
}

function formatSettingValue(row) {
    const value = playerSettings[row.key];
    if (row.key === "showClock") return value ? "显示" : "隐藏";
    if (row.key === "scaleMode") return value === "fill" ? "强制全屏" : "自适应";
    return `${value} ${row.unit}`;
}

function renderSettingRows() {
    if (!els.settingsBody) return;
    els.settingsBody.innerHTML = "";
    SETTING_ROWS.forEach(row => {
        els.settingsBody.appendChild(createSettingRow(row.key, row.label, row.hint));
    });
    // 遥控器能走到的关闭入口（Escape 在启动器里是返回上一页，不经过网页）
    els.settingsBody.appendChild(createSettingRow("source", "直播源设置", "更换 M3U 地址、重新拉取频道"));
    els.settingsBody.appendChild(createSettingRow("close", "关闭设置", "返回播放画面"));
    updateSettingRows();
}

function createSettingRow(key, label, hint) {
    const el = document.createElement("div");
    el.className = "settings-row";
    el.dataset.key = key;
    el.setAttribute("tabindex", "0");
    el.innerHTML = `
        <div class="settings-row-head">
            <div class="settings-label">${label}</div>
            <div class="settings-value"></div>
        </div>
        <div class="settings-hint">${hint}</div>
    `;
    el.addEventListener("click", () => {
        el.focus({ preventScroll: true });
        activateSetting(key);
    });
    return el;
}

function updateSettingRows() {
    if (!els.settingsBody) return;
    els.settingsBody.querySelectorAll(".settings-row").forEach(el => {
        const row = SETTING_ROWS.find(r => r.key === el.dataset.key);
        const valueEl = el.querySelector(".settings-value");
        if (valueEl) valueEl.textContent = row ? formatSettingValue(row) : "";
    });
}

function adjustSetting(key, direction) {
    const row = SETTING_ROWS.find(r => r.key === key);
    if (!row) return;
    const value = playerSettings[key];

    if (key === "showClock") {
        playerSettings.showClock = !value;
    } else if (key === "scaleMode") {
        playerSettings.scaleMode = value === "fill" ? "adaptive" : "fill";
    } else {
        const next = value + direction * row.step;
        playerSettings[key] = Math.max(row.min, Math.min(row.max, next));
    }
    savePlayerSettings();
}

function activateSetting(key) {
    if (key === "close") {
        closeSettingsSidebar();
        return;
    }
    if (key === "source") {
        openSourceSettings();
        return;
    }
    adjustSetting(key, 1);
}

// 进直播源设置页，关闭后回到当前播放页
function openSourceSettings() {
    stop();
    sessionStorage.setItem("fnos_tv_settings_back", window.location.href);
    window.location.href = "index.html?settings=1";
}

function focusedSettingKey() {
    const el = document.activeElement;
    if (!el || !el.classList || !el.classList.contains("settings-row")) return null;
    return el.dataset.key;
}

function moveSettingsFocus(direction) {
    const rows = [...els.settingsBody.querySelectorAll(".settings-row")];
    if (rows.length === 0) return;
    const current = rows.indexOf(document.activeElement);
    let next = current < 0 ? 0 : current + direction;
    next = Math.max(0, Math.min(rows.length - 1, next));
    rows[next].focus({ preventScroll: true });
    rows[next].scrollIntoView({ block: "nearest" });
}

// 初始化
function init() {
    applyPlayerSettings();
    renderSettingRows();
    loadChannelFromURL();
    bindEvents();
    bindKeyboard();
    startControlsTimer();
    loadSidebarChannels();
    startClock();
    startStallWatchdog();
}

// 右上角当前时间
function startClock() {
    const tick = () => {
        const d = new Date();
        const hh = String(d.getHours()).padStart(2, "0");
        const mm = String(d.getMinutes()).padStart(2, "0");
        els.playerClock.textContent = `${hh}:${mm}`;
    };
    tick();
    setInterval(tick, 1000);
}

// 卡顿看门狗：先换同频道其它源，再换下一个频道
let stallSince = 0;
let triedSourceIds = new Set();

function sameNameChannels() {
    const name = playerState.channelName;
    return (playerState.channels || []).filter(ch => ch.name === name);
}

function switchToNextSource() {
    const list = sameNameChannels();
    if (list.length < 2) return false;

    const currentIndex = list.findIndex(ch => ch.id === playerState.channelId);
    if (currentIndex < 0) return false;
    triedSourceIds.add(playerState.channelId);

    for (let i = 1; i <= list.length; i++) {
        const candidate = list[(currentIndex + i) % list.length];
        if (!triedSourceIds.has(candidate.id)) {
            switchChannel(candidate);
            return true;
        }
    }
    return false;
}

function startStallWatchdog() {
    setInterval(() => {
        const video = els.video;
        // 关键：video.paused 为 true（还没播起来）时也必须算「没出画面」，
        // 否则上游 403/空流会永远卡在 00:00 黑屏，看门狗永远不动（真机踩过）。
        const stalled = !video.ended && video.readyState < 3 &&
            (playerState.wantsPlay || !video.paused);

        if (!stalled) {
            stallSince = 0;
            triedSourceIds.clear();
            return;
        }
        if (!stallSince) {
            stallSince = Date.now();
            return;
        }

        const seconds = (Date.now() - stallSince) / 1000;
        if (seconds >= playerSettings.sourceTimeout && switchToNextSource()) {
            stallSince = 0;
            return;
        }
        if (seconds >= playerSettings.switchTimeout) {
            stallSince = 0;
            triedSourceIds.clear();
            navigateChannel(1);
        }
    }, 1000);
}

// 从URL加载频道信息
function loadChannelFromURL() {
    // URLSearchParams 已经解码，不要再 decodeURIComponent 一次
    const id = getUrlParam("id");
    const name = getUrlParam("name");
    const url = getUrlParam("url");
    const category = getUrlParam("category");

    if (!id) {
        // 没有频道参数（例如从空白历史退回）→ 直接回频道列表，别停在空白播放器
        window.location.replace("index.html?list=1");
        return;
    }
    playerState.channelId = id;
    playerState.channelName = name || "";
    playerState.channelUrl = url || "";
    playerState.channelCategory = categoryName(category || "");

    // 更新UI
    els.playerChannelName.textContent = playerState.channelName;
    els.playerChannelCategory.textContent = playerState.channelCategory;
    els.overlayChannelName.textContent = playerState.channelName;

    // 加载视频
    if (playerState.channelUrl) {
        loadVideo(playerState.channelUrl);
    } else {
        showError("没有可用的视频源");
    }
}

// 加载视频源：.m3u8 优先交给 hls.js（桌面 Chromium 不原生支持 HLS）
let hls = null;

function loadVideo(url) {
    els.videoLoading.style.display = "flex";
    els.videoError.style.display = "none";
    els.videoOverlay.classList.remove("hidden");
    playerState.isPlaying = false;
    playerState.isLive = false;
    playerState.wantsPlay = true;
    playerState.hlsRetries = 0;
    hideFatal();
    updatePlayIcon();

    destroyHls();

    const isHls = /\.m3u8(\?|$)/i.test(url);

    // 优先 hls.js：Chrome 152 会声称 canPlayType 返回 "maybe"，实际播放报 MEDIA_ERR_SRC_NOT_SUPPORTED
    if (isHls && window.Hls && window.Hls.isSupported()) {
        hls = new Hls({ enableWorker: true, maxBufferLength: playerSettings.bufferAhead });
        hls.loadSource(url);
        hls.attachMedia(els.video);
        hls.on(Hls.Events.MANIFEST_PARSED, () => {
            tryPlay();
        });
        hls.on(Hls.Events.LEVEL_LOADED, (event, data) => {
            playerState.isLive = !!(data.details && data.details.live);
        });
        hls.on(Hls.Events.ERROR, (event, data) => {
            if (!data.fatal) return;
            console.error("HLS 播放错误:", data.type, data.details);
            if (data.type === Hls.ErrorTypes.NETWORK_ERROR) {
                playerState.hlsRetries = (playerState.hlsRetries || 0) + 1;
                if (playerState.hlsRetries <= 2) {
                    hls.startLoad();
                } else {
                    showError("直播源连不上（网络错误）");
                }
            } else if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
                hls.recoverMediaError();
            } else {
                showError("直播源无法播放（" + data.details + "）");
            }
        });
        return;
    }

    els.video.src = url;
    els.video.load();
    tryPlay();
}

function tryPlay() {
    const playPromise = els.video.play();
    if (playPromise === undefined) return;
    playPromise.then(() => {
        playerState.isPlaying = true;
        // 播起来了就清空失败名单：用户手动换到别的台后仍能自动兜底
        playerState.failedChannels = [];
        updatePlayIcon();
        els.videoLoading.style.display = "none";
    }).catch(error => {
        els.videoLoading.style.display = "none";
        if (error.name === "NotAllowedError") {
            // 浏览器拦截了自动播放，等用户按 OK 键
            showControls();
            return;
        }
        console.error("播放失败:", error);
        showError("无法播放此视频源");
    });
}

function destroyHls() {
    if (hls) {
        hls.destroy();
        hls = null;
    }
}

// 轻提示：播不出来时只在底部飘一行字，不打断观看
function toast(msg, ms) {
    let el = document.getElementById("fnosToast");
    if (!el) {
        el = document.createElement("div");
        el.id = "fnosToast";
        el.style.cssText = "position:fixed;left:50%;bottom:8%;transform:translateX(-50%);" +
            "background:rgba(20,21,24,.92);color:#fff;padding:14px 26px;border-radius:12px;" +
            "font-size:26px;z-index:99999;pointer-events:none;opacity:0;" +
            "transition:opacity .25s;max-width:80%;text-align:center;";
        document.body.appendChild(el);
    }
    el.textContent = msg;
    el.style.opacity = "1";
    clearTimeout(el._t);
    el._t = setTimeout(() => { el.style.opacity = "0"; }, ms || 2600);
}

// 致命错误：居中常驻提示（不能只飘一行——用户会以为只是没反应）
function hideFatal() {
    const el = document.getElementById("fnosFatal");
    if (el) el.remove();
}

function showFatal(msg) {
    hideFatal();
    const el = document.createElement("div");
    el.id = "fnosFatal";
    el.style.cssText = "position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);" +
        "background:rgba(0,0,0,.82);color:#fff;padding:28px 44px;border-radius:16px;" +
        "font-size:26px;line-height:1.6;text-align:center;z-index:99998;max-width:70%;";
    el.innerHTML = "<div>" + msg + "</div>" +
        "<div style='margin-top:14px;font-size:20px;color:#9aa0a6'>" +
        "按【返回】键回到频道列表，或按【OK】键重试</div>";
    document.body.appendChild(el);
    toast("播放失败", 2000);

    function retryOnce(ev) {
        if (ev && ev.key && ev.key !== "Enter" && ev.key !== " ") return;
        hideFatal();
        loadVideo(playerState.channelUrl);
    }
    document.addEventListener("keydown", retryOnce, { once: true });
}

function channelList() {
    let list = playerState.channels;
    if (!Array.isArray(list) || list.length === 0) {
        try {
            list = JSON.parse(localStorage.getItem("fnos_tv_channels") || "[]");
        } catch (e) {
            list = [];
        }
    }
    return Array.isArray(list) ? list : [];
}

// 播放失败：自动切到下一个能用的频道（不弹窗、不打断）
function showError(message) {
    try { els.videoError.style.display = "none"; } catch (e) {}
    try { els.videoLoading.style.display = "none"; } catch (e) {}

    const list = channelList();
    const curId = playerState.channelId;
    if (curId && playerState.failedChannels.indexOf(curId) < 0) {
        playerState.failedChannels.push(curId);
    }
    if (!list.length) {
        toast("无法播放：" + message);
        return;
    }
    const cur = list.findIndex(function (c) { return c.id === curId; });
    for (let step = 1; step <= list.length; step++) {
        const cand = list[((cur < 0 ? 0 : cur) + step) % list.length];
        if (!cand || !cand.url) continue;
        if (playerState.failedChannels.indexOf(cand.id) >= 0) continue;
        toast("「" + (playerState.channelName || "当前频道") + "」播放失败，已切到「" +
              cand.name + "」");
        switchChannel(cand);
        return;
    }
    showFatal("所有频道都播不出来，请检查面板里的直播源地址");
}

// 重试
function retry() {
    if (playerState.channelUrl) {
        loadVideo(playerState.channelUrl);
    }
}

// 播放/暂停
function togglePlay() {
    if (els.video.paused || els.video.ended) {
        playerState.wantsPlay = true;
        stallSince = 0;      // 恢复播放：看门狗从这一刻重新计时
        els.video.play().then(() => {
            playerState.isPlaying = true;
            updatePlayIcon();
        }).catch(e => console.error("播放失败:", e));
    } else {
        els.video.pause();
        playerState.isPlaying = false;
        // 用户主动暂停必须复位播放意愿，否则看门狗仍按 wantsPlay=true
        // 判定「卡住」，到点自动切下一个源/换台——用户明明只是按了暂停。
        playerState.wantsPlay = false;
        stallSince = 0;
        updatePlayIcon();
    }
    showControls();
}

// 更新播放按钮图标
function updatePlayIcon() {
    const icon = playerState.isPlaying ? "fa-pause" : "fa-play";
    els.playIcon.className = `fas ${icon}`;
    els.overlayPlayIcon.className = `fas ${icon}`;
}

// 停止
function stop() {
    try { els.video.pause(); } catch (e) {}
    destroyHls();
    try { els.video.removeAttribute("src"); } catch (e) {}
    try { els.video.load(); } catch (e) {}
    playerState.isPlaying = false;
    playerState.wantsPlay = false;
    updatePlayIcon();
    els.videoLoading.style.display = "flex";
    els.videoError.style.display = "none";
}

// 格式化时间（直播流的 duration 是 Infinity，显示 LIVE）
function formatTime(seconds) {
    if (!isFinite(seconds) || seconds < 0) return "LIVE";
    const m = Math.floor(seconds / 60);
    const s = Math.floor(seconds % 60);
    return `${m.toString().padStart(2, "0")}:${s.toString().padStart(2, "0")}`;
}

// 更新进度条（直播流显示 LIVE，只给出已播时长）
function updateProgress() {
    const current = els.video.currentTime || 0;
    const duration = els.video.duration;
    const live = playerState.isLive || !isFinite(duration);

    playerState.currentTime = current;
    playerState.duration = duration;

    els.currentTimeDisplay.textContent = formatTime(current);

    if (!live && duration > 0) {
        const percent = (current / duration) * 100;
        els.durationTimeDisplay.textContent = formatTime(duration);
        els.progressFilled.style.width = `${percent}%`;
        els.progressHandle.style.left = `${percent}%`;
        els.overlayChannelTime.textContent = `${formatTime(current)} / ${formatTime(duration)}`;
    } else {
        els.durationTimeDisplay.textContent = "LIVE";
        els.progressFilled.style.width = "100%";
        els.progressHandle.style.left = "100%";
        els.overlayChannelTime.textContent = `直播 ${formatTime(current)}`;
    }
}

// 显示控制条
function showControls() {
    playerState.controlsVisible = true;
    els.playerTopBar.style.opacity = "1";
    els.playerBottomBar.style.opacity = "1";
    els.videoOverlay.classList.remove("hidden");

    resetHideTimer();
}

// 隐藏控制条
function hideControls() {
    playerState.controlsVisible = false;
    els.playerTopBar.style.opacity = "0";
    els.playerBottomBar.style.opacity = "0";
    els.videoOverlay.classList.add("hidden");
}

// 换台等"提示性反馈"：短暂显示后自动消失（比常规控制条更短）。
// 电视标准：换台只闪一下频道名，不让用户等 5 秒。
function showBrief(ms) {
    showControls();
    if (playerState.hideTimer) clearTimeout(playerState.hideTimer);
    playerState.hideTimer = setTimeout(() => {
        if (!els.video.paused) hideControls();
    }, ms || 2500);
}

// 重置隐藏计时器
function resetHideTimer() {
    if (playerState.hideTimer) {
        clearTimeout(playerState.hideTimer);
    }
    // 5秒后自动隐藏控制条
    playerState.hideTimer = setTimeout(() => {
        if (!els.video.paused) {
            hideControls();
        }
    }, 5000);
}

// 开始控制条计时器
function startControlsTimer() {
    // 视频播放中，5秒后隐藏控制条
    els.video.addEventListener("playing", () => {
        resetHideTimer();
    });
    // 播放中不允许任何常驻 OSD：每 1.5 秒自检，发现控制条可见且在播放就压回去。
    // （换台反馈由 showBrief 自己的定时器收尾；这里兜底防第三方逻辑反复拉起。）
    setInterval(function () {
        if (!els.video.paused && playerState.controlsVisible === false &&
            !els.videoOverlay.classList.contains("hidden")) {
            els.videoOverlay.classList.add("hidden");
            els.playerTopBar.style.opacity = "0";
            els.playerBottomBar.style.opacity = "0";
        }
    }, 1500);

    // 鼠标/触摸移动显示控制条
    els.videoContainer.addEventListener("mousemove", showControls);
    els.videoContainer.addEventListener("touchmove", showControls);

    // 点击视频切换控制条显示/隐藏
    els.videoContainer.addEventListener("click", (e) => {
        // 如果点击的是按钮，不触发切换
        if (e.target.closest("button")) return;
        if (playerState.controlsVisible) {
            hideControls();
        } else {
            showControls();
        }
    });
}

// 进度条交互
function bindProgressEvents() {
    let isDragging = false;

    els.progressBar.addEventListener("mousedown", (e) => {
        isDragging = true;
        updateSeekFromEvent(e);
    });

    window.addEventListener("mousemove", (e) => {
        if (isDragging) {
            updateSeekFromEvent(e);
        }
    });

    window.addEventListener("mouseup", () => {
        isDragging = false;
    });

    // 触摸支持
    els.progressBar.addEventListener("touchstart", (e) => {
        isDragging = true;
        updateSeekFromTouch(e);
    }, { passive: false });

    window.addEventListener("touchmove", (e) => {
        if (isDragging) {
            updateSeekFromTouch(e);
            e.preventDefault();
        }
    }, { passive: false });

    window.addEventListener("touchend", () => {
        isDragging = false;
    });
}

function updateSeekFromEvent(e) {
    seekToRatio(e.clientX);
}

function updateSeekFromTouch(e) {
    seekToRatio(e.touches[0].clientX);
}

function seekToRatio(clientX) {
    const duration = els.video.duration;
    // 直播流没有可跳转的时长
    if (!isFinite(duration) || duration <= 0) return;
    const rect = els.progressBar.getBoundingClientRect();
    const percent = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    els.video.currentTime = duration * percent;
    updateProgress();
}

// 音量控制
function toggleMute() {
    if (playerState.isMuted) {
        els.video.muted = false;
        playerState.isMuted = false;
        els.volumeIcon.className = "fas fa-volume-up";
    } else {
        els.video.muted = true;
        playerState.isMuted = true;
        els.volumeIcon.className = "fas fa-volume-mute";
    }
    updateVolumeUI();
}

function setVolume(volume) {
    els.video.volume = volume;
    els.video.muted = volume === 0;
    playerState.volume = volume;
    playerState.isMuted = volume === 0;
    updateVolumeUI();
}

function updateVolumeUI() {
    const percent = (els.video.volume || 0) * 100;
    els.volumeFilled.style.width = `${percent}%`;
    els.volumeHandle.style.left = `${percent}%`;

    if (els.video.muted || els.video.volume === 0) {
        els.volumeIcon.className = "fas fa-volume-mute";
    } else if (els.video.volume < 0.5) {
        els.volumeIcon.className = "fas fa-volume-down";
    } else {
        els.volumeIcon.className = "fas fa-volume-up";
    }
}

function bindVolumeEvents() {
    let isDragging = false;

    els.volumeSlider.addEventListener("mousedown", (e) => {
        isDragging = true;
        updateVolumeFromEvent(e);
    });

    window.addEventListener("mousemove", (e) => {
        if (isDragging) {
            updateVolumeFromEvent(e);
        }
    });

    window.addEventListener("mouseup", () => {
        isDragging = false;
    });
}

function updateVolumeFromEvent(e) {
    const rect = els.volumeSlider.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const percent = Math.max(0, Math.min(1, x / rect.width));
    setVolume(percent);
}

// 加载侧边栏频道列表：优先首页存的快照，没有就直接问后端
async function loadSidebarChannels() {
    let channels = [];
    try {
        const saved = localStorage.getItem("fnos_tv_channels");
        if (saved) channels = JSON.parse(saved) || [];
    } catch (e) {
        channels = [];
    }

    if (!Array.isArray(channels) || channels.length === 0) {
        try {
            // 后端只接受面板里配置的那一个源（带错的 src 会 403），
            // 所以带 src 拿不到就退回「不带 src」再问一次。
            const src = (localStorage.getItem("fnos_tv_source") || "").trim();
            let url = src ? "/api/channels?src=" + encodeURIComponent(src) : "/api/channels";
            let res = await fetch(url);
            if (!res.ok && src) {
                res = await fetch("/api/channels");
            }
            if (res.ok) channels = await res.json();
        } catch (e) {
            console.warn("获取频道列表失败:", e);
            channels = [];
        }
    }

    renderSidebarChannels(Array.isArray(channels) ? channels : []);
}

function renderSidebarChannels(channels) {
    playerState.channels = channels;
    els.sidebarChannels.innerHTML = "";

    if (channels.length === 0) {
        els.sidebarChannels.innerHTML = `<div class="sidebar-empty">暂无频道</div>`;
        return;
    }

    const fragment = document.createDocumentFragment();
    channels.forEach((ch, index) => {
        const item = document.createElement("div");
        item.className = `sidebar-channel ${ch.id === playerState.channelId ? "active" : ""}`;
        item.setAttribute("tabindex", "0");
        item.setAttribute("role", "button");
        item.dataset.channelId = ch.id;
        item.dataset.channelUrl = ch.url;
        item.dataset.channelName = ch.name;

        const thumb = /^https?:\/\//.test(ch.logo || "")
            ? `<img src="${escapeHtml(ch.logo)}" alt="" loading="lazy" onerror="this.remove()">`
            : "";
        item.innerHTML = `
            <div class="sidebar-channel-index">${index + 1}</div>
            <div class="sidebar-channel-thumb">
                ${thumb}
                <span class="badge-live"><i class="fas fa-circle"></i></span>
            </div>
            <div class="sidebar-channel-info">
                <div class="sidebar-channel-name">${escapeHtml(ch.name)}</div>
                <div class="sidebar-channel-desc">${escapeHtml(categoryName(ch.category))}</div>
            </div>
        `;

        item.addEventListener("click", () => {
            switchChannel(ch);
        });

        item.addEventListener("keydown", (e) => {
            if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                switchChannel(ch);
            }
        });

        fragment.appendChild(item);
    });
    els.sidebarChannels.appendChild(fragment);
}

// 转义HTML
// 同 app.js：结果会拼进 src="${...}" 属性上下文，必须连引号一起转义，
// 否则 logo 里的双引号可逃出属性注入事件处理器（XSS）。
function escapeHtml(text) {
    return String(text == null ? "" : text)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

const CATEGORY_NAMES = {
    news: "新闻", sports: "体育", movie: "电影",
    music: "音乐", kids: "少儿", other: "其他",
};

function categoryName(id) {
    return CATEGORY_NAMES[id] || id || "其他";
}

// 切换频道
function switchChannel(ch) {
    playerState.channelId = ch.id;
    playerState.channelName = ch.name;
    playerState.channelUrl = ch.url;
    playerState.channelCategory = ch.category;
    localStorage.setItem("fnos_tv_current_channel", ch.id);

    // URL 跟着换台走：去设置页再返回时还是这个台
    const url = new URL(window.location.href);
    url.searchParams.set("id", ch.id);
    url.searchParams.set("name", ch.name);
    url.searchParams.set("url", ch.url);
    url.searchParams.set("category", ch.category);
    window.history.replaceState(null, "", url);

    // 更新UI
    els.playerChannelName.textContent = ch.name;
    els.playerChannelCategory.textContent = categoryName(ch.category);
    els.overlayChannelName.textContent = ch.name;

    // 更新侧边栏选中状态（只改两个元素，不遍历全部）
    const prevActive = els.sidebarChannels.querySelector(".sidebar-channel.active");
    if (prevActive) prevActive.classList.remove("active");
    const nextActive = els.sidebarChannels.querySelector(`[data-channel-id="${ch.id}"]`);
    if (nextActive) nextActive.classList.add("active");

    // 加载新视频
    if (ch.url) {
        loadVideo(ch.url);
    } else {
        showError("该频道暂无视频源");
    }

    // 关闭频道侧栏
    closeChannelSidebar();
}

// 打开频道侧栏（左键）
function openChannelSidebar() {
    closeSettingsSidebar();
    els.channelSidebar.classList.add("open");
    updateSidebarOverlay();
    // 遥控器/键盘：焦点落在当前频道上，上下键换台
    const items = els.sidebarChannels.querySelectorAll(".sidebar-channel");
    const current = [...items].find(el => el.classList.contains("active")) || items[0];
    if (current) {
        current.focus({ preventScroll: true });
        current.scrollIntoView({ block: "center" });
    }
}

// 关闭频道侧栏
function closeChannelSidebar() {
    els.channelSidebar.classList.remove("open");
    updateSidebarOverlay();
}

// 打开播放设置侧栏（右键）
function openSettingsSidebar() {
    closeChannelSidebar();
    renderSettingRows();
    els.settingsSidebar.classList.add("open");
    updateSidebarOverlay();
    const first = els.settingsBody.querySelector(".settings-row");
    if (first) first.focus({ preventScroll: true });
}

// 关闭播放设置侧栏
function closeSettingsSidebar() {
    els.settingsSidebar.classList.remove("open");
    updateSidebarOverlay();
}

function updateSidebarOverlay() {
    const open = els.channelSidebar.classList.contains("open") || els.settingsSidebar.classList.contains("open");
    els.sidebarOverlay.classList.toggle("visible", open);
    els.sidebarOverlay.style.display = open ? "block" : "none";
}

function closeAllSidebars() {
    els.channelSidebar.classList.remove("open");
    els.settingsSidebar.classList.remove("open");
    updateSidebarOverlay();
}

// 全屏
function toggleFullscreen() {
    if (!document.fullscreenElement) {
        document.documentElement.requestFullscreen().catch(e => {
            console.log("全屏失败:", e);
        });
    } else {
        document.exitFullscreen();
    }
}

// 绑定所有事件
function bindEvents() {
    // 返回按钮
    els.btnPlayerBack.addEventListener("click", () => {
        stop();
        window.history.back();
    });

    // 播放/暂停按钮
    els.btnPlayPause.addEventListener("click", togglePlay);
    els.btnOverlayPlay.addEventListener("click", togglePlay);

    // 上一频道/下一频道（在侧边栏中实现）
    els.btnPrev.addEventListener("click", () => {
        navigateChannel(-1);
    });
    els.btnNext.addEventListener("click", () => {
        navigateChannel(1);
    });

    // 音量
    els.btnVolume.addEventListener("click", toggleMute);
    bindVolumeEvents();

    // 进度条
    bindProgressEvents();

    // 视频事件
    els.video.addEventListener("timeupdate", updateProgress);
    els.video.addEventListener("loadedmetadata", updateProgress);
    els.video.addEventListener("playing", () => {
        playerState.isPlaying = true;
        updatePlayIcon();
        els.videoLoading.style.display = "none";
    });
    els.video.addEventListener("pause", () => {
        playerState.isPlaying = false;
        updatePlayIcon();
    });
    els.video.addEventListener("ended", () => {
        playerState.isPlaying = false;
        updatePlayIcon();
    });
    els.video.addEventListener("error", () => {
        // hls.js 走的是自己的错误回调，这里只管原生 video 的报错
        if (hls) return;
        els.videoLoading.style.display = "none";
        showError("视频加载错误");
    });

    // 重试按钮
    els.btnRetry.addEventListener("click", retry);

    // 频道列表（左键） / 播放设置（右键）
    els.btnChannels.addEventListener("click", openChannelSidebar);
    els.btnSettingsPlayer.addEventListener("click", openSettingsSidebar);

    // 切换线路：只有一条源，等价于重新连接
    els.btnSource.addEventListener("click", retry);

    // 全屏
    els.btnFullscreen.addEventListener("click", toggleFullscreen);

    // 侧边栏
    els.btnCloseSidebar.addEventListener("click", closeChannelSidebar);
    els.btnCloseSettingsSidebar.addEventListener("click", closeSettingsSidebar);
    els.sidebarOverlay.addEventListener("click", closeAllSidebars);

    // 键盘ESC关闭侧边栏
    document.addEventListener("keydown", (e) => {
        if (e.key === "Escape") {
            closeAllSidebars();
        }
    });
}

// 导航频道（上一/下一）
function navigateChannel(direction) {
    let channels = playerState.channels;
    if (!Array.isArray(channels) || channels.length === 0) {
        try {
            channels = JSON.parse(localStorage.getItem("fnos_tv_channels") || "[]");
        } catch (e) {
            channels = [];
        }
    }
    if (!Array.isArray(channels) || channels.length === 0) return;

    const currentIndex = channels.findIndex(ch => ch.id === playerState.channelId);
    let nextIndex = currentIndex + direction;

    if (nextIndex < 0) nextIndex = channels.length - 1;
    if (nextIndex >= channels.length) nextIndex = 0;

    switchChannel(channels[nextIndex]);
}

// 侧栏里上下键移动焦点
function moveChannelFocus(direction) {
    const items = [...els.sidebarChannels.querySelectorAll(".sidebar-channel")];
    if (items.length === 0) return;
    const current = items.indexOf(document.activeElement);
    let next = current < 0 ? 0 : current + direction;
    next = Math.max(0, Math.min(items.length - 1, next));
    items[next].focus({ preventScroll: true });
    items[next].scrollIntoView({ block: "nearest" });
}

// 侧栏打开时接管按键；返回 true 表示已处理
function handleSidebarKey(key) {
    if (els.channelSidebar.classList.contains("open")) {
        if (key === "ArrowUp" || key === "ArrowDown") {
            moveChannelFocus(key === "ArrowDown" ? 1 : -1);
        } else if (key === "Enter" || key === " ") {
            const active = document.activeElement;
            if (active && active.classList.contains("sidebar-channel")) active.click();
        } else if (key === "ArrowRight") {
            openSettingsSidebar();
        } else if (key === "ArrowLeft" || key === "Escape" || key === "Backspace") {
            closeChannelSidebar();
        }
        return true;
    }

    if (els.settingsSidebar.classList.contains("open")) {
        if (key === "ArrowUp" || key === "ArrowDown") {
            moveSettingsFocus(key === "ArrowDown" ? 1 : -1);
        } else if (key === "ArrowLeft" || key === "ArrowRight") {
            const settingKey = focusedSettingKey();
            if (settingKey) adjustSetting(settingKey, key === "ArrowRight" ? 1 : -1);
        } else if (key === "Enter" || key === " ") {
            const settingKey = focusedSettingKey();
            if (settingKey) activateSetting(settingKey);
        } else if (key === "Escape" || key === "Backspace") {
            closeSettingsSidebar();
        }
        return true;
    }

    return false;
}

// 绑定键盘（作为TV_INJECT_JS的补充）
function bindKeyboard() {
    let exitConfirmTimer = null;
    // 侧栏优先：capture 拦截，避免启动器注入的“OK=播放/暂停”也响应
    document.addEventListener("keydown", (e) => {
        if (!handleSidebarKey(e.key)) return;
        e.preventDefault();
        e.stopImmediatePropagation();
    }, true);

    document.addEventListener("keydown", (e) => {
        // 返回键：有历史则回退；无历史则双击退出直播
        if (e.key === "Escape" || e.key === "Backspace") {
            if (window.__fnosTvBack) window.__fnosTvBack();
            return;
        }

        // 上下键：上一个 / 下一个频道（换台反馈用短 OSD，2.5 秒自动消失）
        if (e.key === "ArrowUp") {
            e.preventDefault();
            navigateChannel(-1);
            showBrief(2500);
        }
        if (e.key === "ArrowDown") {
            e.preventDefault();
            navigateChannel(1);
            showBrief(2500);
        }

        // 左右键：唤出频道列表 / 播放设置（直播不做快进快退）
        if (e.key === "ArrowLeft") {
            e.preventDefault();
            openChannelSidebar();
        }
        if (e.key === "ArrowRight") {
            e.preventDefault();
            openSettingsSidebar();
        }

        // 遥控器音量键：launcher 已转成系统全局音量（pactl set-sink-volume，
        // 由 PulseAudio 持久保存），页面不再劫持，video.volume 恒 1.0 直通

        // OK键：播放/暂停
        if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            togglePlay();
        }
        // 遥控器「☰」菜单键（Chromium 派发为 ContextMenu）
        if (e.key === "ContextMenu" || e.key === "Menu") {
            e.preventDefault();
            if (els.settingsSidebar.classList.contains("open")) {
                closeSettingsSidebar();
            } else {
                openSettingsSidebar();
            }
        }
    });
}

// 返回键（逐级）：侧栏 → 控制条 → 回频道列表。
// player.html 是用 location.replace 进来的，history.back() 会退到空白页（黑屏），
// 所以这里显式回 index.html。返回 true 表示已处理，启动器不再兜底。
window.__fnosTvBack = function () {
    if (els.channelSidebar && els.channelSidebar.classList.contains("open")) {
        closeChannelSidebar();
        return true;
    }
    if (els.settingsSidebar && els.settingsSidebar.classList.contains("open")) {
        closeSettingsSidebar();
        return true;
    }
    if (playerState.controlsVisible) {
        hideControls();
        return true;
    }
    stop();
    hideFatal();
    window.location.href = "index.html?list=1";
    return true;
};

// 暴露给启动器：遥控器方向键走这里（左右开侧栏，上下换台）
window.fnosTvPlayer = {
    navigate(direction) {
        if (els.channelSidebar.classList.contains("open")) {
            if (direction === "ArrowUp" || direction === "ArrowDown") {
                moveChannelFocus(direction === "ArrowDown" ? 1 : -1);
            } else if (direction === "ArrowRight") {
                openSettingsSidebar();
            } else if (direction === "ArrowLeft") {
                closeChannelSidebar();
            }
            return true;
        }

        if (els.settingsSidebar.classList.contains("open")) {
            if (direction === "ArrowUp" || direction === "ArrowDown") {
                moveSettingsFocus(direction === "ArrowDown" ? 1 : -1);
            } else if (direction === "ArrowLeft" || direction === "ArrowRight") {
                const settingKey = focusedSettingKey();
                if (settingKey) adjustSetting(settingKey, direction === "ArrowRight" ? 1 : -1);
            }
            return true;
        }

        if (direction === "ArrowLeft") {
            openChannelSidebar();
            return true;
        }
        if (direction === "ArrowRight") {
            openSettingsSidebar();
            return true;
        }
        if (direction === "ArrowUp") {
            navigateChannel(-1);
            return true;
        }
        if (direction === "ArrowDown") {
            navigateChannel(1);
            return true;
        }
        return false;
    },
    volumeUp() {
        setVolume(Math.min(1, els.video.volume + 0.1));
    },
    volumeDown() {
        setVolume(Math.max(0, els.video.volume - 0.1));
    },
    closeSidebars() {
        const open = els.channelSidebar.classList.contains("open")
            || els.settingsSidebar.classList.contains("open");
        if (!open) return false;
        closeAllSidebars();
        return true;
    },
};

// 页面加载完成后初始化
document.addEventListener("DOMContentLoaded", init);

// 页面卸载时清理
window.addEventListener("beforeunload", () => {
    stop();
});
