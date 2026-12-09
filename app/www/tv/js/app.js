/* ==========================================================================
   飞牛TV 直播 - 首页逻辑（增强版 L3-B）
   ========================================================================== */

// 配置
const CONFIG = {
    channelsApi: "/api/channels",
    // M3U 直播源地址（空 = 后端默认的本机 1905）
    sourceKey: "fnos_tv_source",
    // 频道列表快照：播放页读它做侧栏/上下换台
    snapshotKey: "fnos_tv_channels",
    // 用户改动（改过的频道 + 隐藏的频道 id），叠加在直播源之上
    overlayKey: "fnos_tv_overrides",
};

// 频道分类配置
const CATEGORIES = [
    { id: "all", name: "全部", icon: "fas fa-tv", color: "#3b82f6" },
    { id: "news", name: "新闻", icon: "fas fa-newspaper", color: "#ef4444" },
    { id: "sports", name: "体育", icon: "fas fa-futbol", color: "#22c55e" },
    { id: "movie", name: "电影", icon: "fas fa-film", color: "#a855f7" },
    { id: "music", name: "音乐", icon: "fas fa-music", color: "#ec4899" },
    { id: "kids", name: "少儿", icon: "fas fa-child", color: "#f59e0b" },
    { id: "other", name: "其他", icon: "fas fa-layer-group", color: "#64748b" },
];
const CATEGORY_NAMES = Object.fromEntries(CATEGORIES.map(c => [c.id, c.name]));

// 应用状态
const state = {
    channels: [],
    filteredChannels: [],
    currentCategory: "all",
    searchQuery: "",
    currentChannel: null,
    isLoading: false,
    isSearchOpen: false,
    isSettingsOpen: false,
};

// DOM 元素
const els = {
    channelsGrid: document.getElementById("channelsGrid"),
    categoryTabs: document.querySelectorAll(".tab-btn"),
    searchInput: document.getElementById("searchInput"),
    searchOverlay: document.getElementById("searchOverlay"),
    btnBack: document.getElementById("btnBack"),
    btnSearch: document.getElementById("btnSearch"),
    btnSettings: document.getElementById("btnSettings"),
    btnClearSearch: document.getElementById("btnClearSearch"),
    emptyState: document.getElementById("emptyState"),
    loadingOverlay: document.getElementById("loadingOverlay"),
    // 设置面板
    settingsOverlay: document.getElementById("settingsOverlay"),
    btnCloseSettings: document.getElementById("btnCloseSettings"),
    settingsList: document.getElementById("settingsList"),
    btnSaveSettings: document.getElementById("btnSaveSettings"),
    btnResetSettings: document.getElementById("btnResetSettings"),
    btnRefreshChannels: document.getElementById("btnRefreshChannels"),
    btnLoadSource: document.getElementById("btnLoadSource"),
    sourceUrl: document.getElementById("sourceUrl"),
};

// ============================================================================
// 初始化：TV 逻辑 —— 有源直接开播，没源才弹地址输入
// ============================================================================
const SETTINGS_MODE = new URLSearchParams(window.location.search).get("settings") === "1";
// 从播放页按返回回来时带 list=1：停在频道列表，不要又自动开播（否则返回像没反应）
const LIST_MODE = new URLSearchParams(window.location.search).get("list") === "1";

async function init() {
    bindEvents();
    bindKeyboard();
    bindTvNav();
    renderCategories();
    await loadChannels();

    // 默认不进海报墙：有源直接开播，没源直接弹地址输入
    if (LIST_MODE) {
        // 从播放页返回：停在频道列表并把频道渲染出来（之前频道网格只在
        // 「自动开播失败」时才被渲染，直接进列表会是空白页）
        renderChannels();
        focusFirstCard();
    }
    if (!SETTINGS_MODE && !LIST_MODE) {
        const startChannel = pickStartChannel();
        if (startChannel) {
            playChannel(startChannel);
            return;
        }
    }
    // LIST_MODE（从播放页按返回进来）：停在频道列表，不要弹设置面板
    if (!LIST_MODE) {
        openSettings();
    }
}

// 开播用哪个台：上次看的，没有就第一个
function pickStartChannel() {
    if (state.channels.length === 0) return null;
    const lastId = localStorage.getItem("fnos_tv_current_channel");
    return state.channels.find(ch => ch.id === lastId) || state.channels[0];
}

// 加载频道：拉直播源 -> 叠加本地改动 -> 存快照给播放页
// 取「当前应该用的源」：面板里设置过就以面板为准（面板是唯一的手输入口），
// 面板没设置才用电视本地存的。这样面板改源后无需在电视上再操作。
async function resolveSource() {
    const local = getSourceUrl();
    try {
        const res = await fetch("/api/config", { cache: "no-store" });
        if (res.ok) {
            const data = await res.json();
            const m3u = ((data && data.m3u) || "").trim();
            if (m3u && m3u !== local) {
                console.log("[live] 采用面板直播源:", m3u, "旧:", local || "无");
                localStorage.setItem(CONFIG.sourceKey, m3u);
                localStorage.removeItem(CONFIG.overlayKey);
                if (els && els.sourceUrl) els.sourceUrl.value = m3u;
                return m3u;
            }
            if (m3u) return m3u;
        }
    } catch (e) {
        /* 后端不可达：沿用本地 */
    }
    if (els && els.sourceUrl && local) els.sourceUrl.value = local;
    return local;
}

async function loadChannels() {
    showLoading(true);
    state.effectiveSource = await resolveSource();
    let channels = [];
    let error = null;
    try {
        channels = await fetchChannels();
    } catch (e) {
        console.warn("直播源获取失败:", e);
        error = e;
    }
    showLoading(false);

    if (channels.length === 0 && error) {
        // 直播源不可用时用上次的快照，至少能继续看
        channels = readSnapshot();
        if (channels.length === 0) {
            showEmpty("频道加载失败：" + (error.message || error));
            // 没有任何可用源：自动弹出「请输入直播源地址」面板（遥控器直达，
            // 焦点已在输入框，QtWebEngine 会弹系统软键盘），不用键盘按 S
            openSettings();
            return;
        }
    }

    state.channels = applyOverlay(channels);
    writeSnapshot(state.channels);
    if (state.channels.length === 0) {
        showEmpty("直播源里没有频道");
        // 源拉通了但一个频道都没有：多半是源地址不对，同样自动进输入面板
        openSettings();
    }
}

// 当前直播源地址（空 = 后端默认的本机 1905）
function getSourceUrl() {
    return (localStorage.getItem(CONFIG.sourceKey) || "").trim();
}

// 拉取源里的频道（server.py 负责把 M3U 转 JSON）
async function fetchChannels(src) {
    if (src === undefined) src = (state && state.effectiveSource) || getSourceUrl();
    const url = src ? `${CONFIG.channelsApi}?src=${encodeURIComponent(src)}` : CONFIG.channelsApi;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 20000);
    try {
        const res = await fetch(url, { signal: controller.signal });
        const data = await res.json().catch(() => null);
        if (!res.ok) throw new Error((data && data.error) || "HTTP " + res.status);
        if (!Array.isArray(data)) throw new Error("直播源返回格式不对");
        return data;
    } catch (e) {
        if (e.name === "AbortError") throw new Error("拉取超时");
        throw e;
    } finally {
        clearTimeout(timer);
    }
}

// 本地改动：新增/改过的频道 + 隐藏的频道 id
function readOverlay() {
    try {
        const parsed = JSON.parse(localStorage.getItem(CONFIG.overlayKey) || "{}");
        return {
            custom: Array.isArray(parsed.custom) ? parsed.custom : [],
            hidden: Array.isArray(parsed.hidden) ? parsed.hidden : [],
        };
    } catch (e) {
        return { custom: [], hidden: [] };
    }
}

function writeOverlay(overlay) {
    localStorage.setItem(CONFIG.overlayKey, JSON.stringify(overlay));
}

// 把用户改动叠加到直播源列表上
function applyOverlay(channels) {
    const overlay = readOverlay();
    const map = new Map(channels.map(ch => [ch.id, ch]));
    overlay.custom.forEach(ch => map.set(ch.id, ch));
    overlay.hidden.forEach(id => map.delete(id));
    return [...map.values()];
}

// 记录/取消用户改动
function upsertCustom(ch) {
    const overlay = readOverlay();
    overlay.custom = overlay.custom.filter(c => c.id !== ch.id);
    overlay.custom.push({ ...ch, custom: true });
    overlay.hidden = overlay.hidden.filter(id => id !== ch.id);
    writeOverlay(overlay);
}

function hideChannel(id) {
    const overlay = readOverlay();
    overlay.custom = overlay.custom.filter(c => c.id !== id);
    if (!overlay.hidden.includes(id)) overlay.hidden.push(id);
    writeOverlay(overlay);
}

function readSnapshot() {
    try {
        const parsed = JSON.parse(localStorage.getItem(CONFIG.snapshotKey) || "[]");
        return Array.isArray(parsed) ? parsed : [];
    } catch (e) {
        return [];
    }
}

function writeSnapshot(channels) {
    localStorage.setItem(CONFIG.snapshotKey, JSON.stringify(channels));
}

function showLoading(visible) {
    state.isLoading = visible;
    els.loadingOverlay.style.display = visible ? "flex" : "none";
}

function showEmpty(message) {
    els.emptyState.style.display = "flex";
    const text = els.emptyState.querySelector("p");
    if (text) text.textContent = message;
}

// 渲染分类标签
function renderCategories() {
    els.categoryTabs.forEach(tab => {
        const isActive = tab.dataset.tab === state.currentCategory;
        tab.classList.toggle("active", isActive);
        // 分类标签是 div（不是 button），没有 tabindex 就永远接不到焦点：
        // 遥控器从网格第一行按「上」本该落到这里，实际焦点原地不动。
        if (!tab.hasAttribute("tabindex")) tab.setAttribute("tabindex", "0");
        if (!tab.hasAttribute("role")) tab.setAttribute("role", "tab");
    });
}

// 渲染频道列表
function renderChannels() {
    els.channelsGrid.innerHTML = "";

    // 过滤频道
    const keyword = state.searchQuery.trim().toLowerCase();
    let filtered = state.channels.filter(ch => {
        const matchCategory = state.currentCategory === "all" || ch.category === state.currentCategory;
        const matchSearch = !keyword ||
            (ch.name || "").toLowerCase().includes(keyword) ||
            (ch.desc || "").toLowerCase().includes(keyword);
        return matchCategory && matchSearch;
    });

    state.filteredChannels = filtered;

    if (filtered.length === 0) {
        showEmpty(state.channels.length === 0 ? "暂无频道" : "未找到频道");
        return;
    }
    els.emptyState.style.display = "none";

    filtered.forEach((ch) => {
        const card = document.createElement("div");
        card.className = "channel-card";
        card.setAttribute("tabindex", "0");
        card.setAttribute("role", "button");
        card.setAttribute("aria-label", ch.name);
        card.dataset.channelId = ch.id;
        card.dataset.channelUrl = ch.url;
        card.dataset.channelName = ch.name;
        card.dataset.channelCategory = ch.category;

        // 直播源里的 logo 是图片地址，本地频道用的是 emoji
        const logo = /^https?:\/\//.test(ch.logo || "")
            ? `<img src="${escapeHtml(ch.logo)}" alt="" loading="lazy" onerror="this.remove()">`
            : `<i class="fas fa-tv placeholder-icon"></i>`;

        card.innerHTML = `
            <div class="channel-thumbnail">
                ${logo}
                ${ch.hd ? `<span class="badge-hd">HD</span>` : ""}
                <span class="badge-live"><i class="fas fa-circle"></i> 直播</span>
            </div>
            <div class="channel-info">
                <div class="channel-name">${escapeHtml(ch.name)}</div>
                <div class="channel-desc">${escapeHtml(ch.desc || categoryName(ch.category))}</div>
                <div class="channel-meta">
                    <span class="dot"></span>
                    <span>${escapeHtml(categoryName(ch.category))}</span>
                </div>
            </div>
        `;

        // 点击播放
        card.addEventListener("click", () => {
            playChannel(ch);
        });

        // 键盘Enter播放
        card.addEventListener("keydown", (e) => {
            if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                playChannel(ch);
            }
        });

        els.channelsGrid.appendChild(card);
    });
}

// 转义HTML
// 注意：不能再用 div.innerHTML —— 它只转义 & < >，**不转义引号**。
// 本文件把结果拼进 src="${...}" 这类属性上下文，logo/url 里带一个
// 双引号就能逃出属性、注入 onerror=... 执行任意脚本（XSS）。
function escapeHtml(text) {
    return String(text == null ? "" : text)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

function categoryName(id) {
    return CATEGORY_NAMES[id] || id || "其他";
}

// 播放频道（replace：返回键直接退出直播，不会回到启动页再跳一次）
function playChannel(ch) {
    state.currentChannel = ch;
    localStorage.setItem("fnos_tv_current_channel", ch.id);
    window.location.replace(`player.html?id=${encodeURIComponent(ch.id)}&name=${encodeURIComponent(ch.name)}&url=${encodeURIComponent(ch.url)}&category=${ch.category}`);
}

// 绑定事件
function bindEvents() {
    // 返回按钮
    els.btnBack.addEventListener("click", () => {
        window.history.back();
    });

    // 搜索按钮
    els.btnSearch.addEventListener("click", () => {
        openSearch();
    });

    // 设置按钮
    els.btnSettings.addEventListener("click", () => {
        openSettings();
    });

    // 分类标签点击
    els.categoryTabs.forEach(tab => {
        tab.addEventListener("click", () => {
            state.currentCategory = tab.dataset.tab;
            renderCategories();
            renderChannels();
        });
        tab.addEventListener("keydown", (e) => {
            if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                state.currentCategory = tab.dataset.tab;
                renderCategories();
                renderChannels();
            }
        });
    });

    // 搜索输入
    els.searchInput.addEventListener("input", (e) => {
        state.searchQuery = e.target.value;
        renderChannels();
    });

    // 清除搜索
    els.btnClearSearch.addEventListener("click", () => {
        els.searchInput.value = "";
        state.searchQuery = "";
        renderChannels();
    });

    // 搜索遮罩层点击关闭
    els.searchOverlay.addEventListener("click", (e) => {
        if (e.target === els.searchOverlay) {
            closeSearch();
        }
    });

    // 设置面板事件
    els.btnCloseSettings.addEventListener("click", closeSettings);
    els.settingsOverlay.addEventListener("click", (e) => {
        if (e.target === els.settingsOverlay) {
            closeSettings();
        }
    });
    els.btnLoadSource.addEventListener("click", () => loadSource(false));
    els.btnSaveSettings.addEventListener("click", () => loadSource(true));
    els.btnResetSettings.addEventListener("click", resetSettings);
    els.btnRefreshChannels.addEventListener("click", refreshChannels);

    // 源地址回车 = 拉取导入
    els.sourceUrl.addEventListener("keypress", (e) => {
        if (e.key === "Enter") {
            e.preventDefault();
            loadSource(false);
        }
    });
}

// 打开搜索
function openSearch() {
    state.isSearchOpen = true;
    els.searchOverlay.style.display = "flex";
    els.searchInput.focus();
    syncNativeUi();
}

// 关闭搜索
function closeSearch() {
    state.isSearchOpen = false;
    els.searchOverlay.style.display = "none";
    els.searchInput.value = "";
    state.searchQuery = "";
    renderChannels();
    syncNativeUi();
}

// 打开设置
// 通知外壳：页面上有菜单/浮层需要完整可见。
// 原生播放接管时 mpv 盖在视频区域上方，不告诉它就会把菜单遮住。
function syncNativeUi() {
    try {
        var open = false;
        if (els && els.settingsOverlay) {
            open = open || getComputedStyle(els.settingsOverlay).display !== "none";
        }
        if (els && els.searchOverlay) {
            open = open || getComputedStyle(els.searchOverlay).display !== "none";
        }
        var root = document.documentElement;
        if (open) {
            root.setAttribute("data-fnos-ui", "1");
        } else {
            root.removeAttribute("data-fnos-ui");
        }
    } catch (e) {}
}

function openSettings() {
    state.isSettingsOpen = true;
    syncNativeUi();
    els.sourceUrl.value = getSourceUrl();
    const title = els.settingsOverlay.querySelector(".settings-header h2");
    if (title) title.textContent = state.channels.length ? "频道设置" : "请输入直播源地址";
    els.settingsOverlay.style.display = "flex";
    const body = els.settingsOverlay.querySelector(".settings-body");
    if (body) body.scrollTop = 0;
    renderSettingsList();
    // 遥控器没有鼠标，打开面板就把焦点放到源地址并全选，系统软键盘会跟着弹出；
    // 直接输入即替换，想微调可以用方向键/退格
    els.sourceUrl.focus({ preventScroll: true });
    els.sourceUrl.select();
}

// 关闭设置（设置页是从播放页进来的，关掉就退回播放页）
let leavingSettings = false;

function closeSettings() {
    state.isSettingsOpen = false;
    syncNativeUi();
    els.settingsOverlay.style.display = "none";
    if (!SETTINGS_MODE || leavingSettings) return;

    const back = sessionStorage.getItem("fnos_tv_settings_back");
    sessionStorage.removeItem("fnos_tv_settings_back");
    leavingSettings = true;
    if (back) {
        // replace：来回进设置不会堆积历史
        window.location.replace(back);
    } else {
        window.history.back();
    }
}

// 渲染设置面板的频道列表：DocumentFragment 批量插入（1 次 reflow 而非 722 次），
// 事件统一委托到容器（从 ~2900 个独立监听器降到 2 个）。
function renderSettingsList() {
    const container = els.settingsList;
    container.innerHTML = "";

    const fragment = document.createDocumentFragment();
    state.channels.forEach((ch, index) => {
        const item = document.createElement("div");
        item.className = "setting-item";
        item.setAttribute("tabindex", "0");
        item.dataset.index = index;

        item.innerHTML = `
            <div class="item-info">
                <div class="item-name">${escapeHtml(ch.name)}</div>
                <div class="item-url">${escapeHtml(ch.url)}</div>
                <span class="item-category">${escapeHtml(categoryName(ch.category))}${ch.custom ? " · 自定义" : ""}</span>
            </div>
            <div class="item-actions">
                <button class="btn-edit" title="编辑" data-index="${index}">
                    <i class="fas fa-pencil-alt"></i>
                </button>
                <button class="btn-delete" title="删除" data-index="${index}">
                    <i class="fas fa-trash-alt"></i>
                </button>
            </div>
        `;
        fragment.appendChild(item);
    });
    container.appendChild(fragment);
}

// 设置列表事件委托
els.settingsList.addEventListener("click", (e) => {
    const edit = e.target.closest(".btn-edit");
    const del = e.target.closest(".btn-delete");
    if (edit) {
        e.stopPropagation();
        editChannel(Number(edit.dataset.index));
        return;
    }
    if (del) {
        e.stopPropagation();
        deleteChannel(Number(del.dataset.index));
        return;
    }
    const item = e.target.closest(".setting-item");
    if (item && item.parentElement === els.settingsList) {
        document.querySelectorAll(".setting-item").forEach(el => el.classList.remove("selected"));
        item.classList.add("selected");
    }
});

els.settingsList.addEventListener("keydown", (e) => {
    const item = e.target.closest(".setting-item");
    if (!item || item.parentElement !== els.settingsList) return;
    const index = Number(item.dataset.index);
    if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        document.querySelectorAll(".setting-item").forEach(el => el.classList.remove("selected"));
        item.classList.add("selected");
    }
    if (e.key === "Delete") {
        deleteChannel(index);
    }
});

// 保存直播源地址并批量导入（closeAfter=true 用于"保存"按钮）

// 抽验频道流可达性：用隐藏 video 实际加载 8 秒，能出画面/时长/进度即算可达。
// 不用 fetch（m3u8 跨源无 CORS 头会被拦），video 元素加载不受限。
function probeChannel(url) {
    return new Promise(function (resolve) {
        var v = document.createElement("video");
        v.muted = true;
        v.style.cssText = "position:fixed;width:2px;height:2px;opacity:0;pointer-events:none;";
        (document.body || document.documentElement).appendChild(v);
        var done = false;
        var finish = function (ok) {
            if (done) return;
            done = true;
            clearTimeout(timer);
            v.remove();
            resolve(ok);
        };
        // 能播放 / 拿到时长 / 收到数据 都算源可用
        v.addEventListener("loadedmetadata", function () { finish(true); });
        v.addEventListener("canplay", function () { finish(true); });
        v.addEventListener("playing", function () { finish(true); });
        v.addEventListener("error", function () { finish(false); });
        var timer = setTimeout(function () { finish(false); }, 8000);
        v.src = url;
        v.play().catch(function () { /* 自动播放被拦不影响 metadata 判定 */ });
    });
}

async function loadSource(closeAfter) {
    const src = els.sourceUrl.value.trim();
    if (src) {
        let parsed;
        try {
            parsed = new URL(src);
        } catch (e) {
            alert("直播源地址无效，需要 http/https 的 M3U 地址");
            return;
        }
        if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
            alert("直播源只支持 http/https 地址");
            return;
        }
    }

    els.btnLoadSource.disabled = true;
    try {
        // 先拉成功再落盘，坏地址不会覆盖掉能用的配置
        const channels = await fetchChannels(src);
        // 防"假有效"源：聚合服务可能对任意路径回退默认列表（频道 URL 带坏前缀，
        // 全部不可播）。抽验首个频道的流地址，不可达视为坏源，拒绝落盘。
        if (channels.length > 0 && !(await probeChannel(channels[0].url))) {
            throw new Error("源里的频道流不可达（抽验 " + channels[0].name + " 失败）" +
                "，已拒绝保存。请确认源地址是否有效");
        }
        if (src !== getSourceUrl()) {
            // 换源后旧的隐藏记录不再适用
            localStorage.removeItem(CONFIG.overlayKey);
        }
        if (src) {
            localStorage.setItem(CONFIG.sourceKey, src);
        } else {
            localStorage.removeItem(CONFIG.sourceKey);
        }

        state.channels = applyOverlay(channels);
        writeSnapshot(state.channels);
        renderChannels();
        renderSettingsList();

        if (!SETTINGS_MODE) {
            // TV 逻辑：源一可用就开播，不停在设置界面
            const startChannel = pickStartChannel();
            if (startChannel) {
                playChannel(startChannel);
                return;
            }
        }
        if (closeAfter) closeSettings();
    } catch (e) {
        alert("拉取失败：" + (e.message || e));
    } finally {
        els.btnLoadSource.disabled = false;
    }
}

// 编辑频道（改过的频道记为自定义，下次加载时覆盖直播源里的同名频道）
function editChannel(index) {
    const ch = state.channels[index];
    const newName = prompt("编辑频道名称", ch.name);
    if (newName === null || !newName.trim()) return;
    const newUrl = prompt("编辑直播地址", ch.url);
    if (newUrl === null || !newUrl.trim()) return;
    try {
        new URL(newUrl);
    } catch (e) {
        alert("URL格式无效");
        return;
    }
    const newCategory = prompt("编辑分类 (news/sports/movie/music/kids/other)", ch.category);
    if (newCategory === null) return;
    if (!CATEGORY_NAMES[newCategory]) {
        alert("分类无效，可选：" + Object.keys(CATEGORY_NAMES).filter(k => k !== "all").join(" / "));
        return;
    }

    ch.name = newName.trim();
    ch.url = newUrl.trim();
    ch.category = newCategory;
    ch.custom = true;

    upsertCustom(ch);
    writeSnapshot(state.channels);
    renderChannels();
    renderSettingsList();
}

// 删除频道（直播源里的频道只隐藏，自定义频道直接删除）
function deleteChannel(index) {
    const ch = state.channels[index];
    if (!confirm(`确定删除频道 "${ch.name}" 吗？`)) return;

    state.channels.splice(index, 1);
    hideChannel(ch.id);
    writeSnapshot(state.channels);
    renderChannels();
    renderSettingsList();
}

// 重新拉取当前直播源（保留自定义改动）
async function refreshChannels() {
    await loadChannels();
    renderChannels();
    renderSettingsList();
}

// 重置：清掉本地改动和自定义源，回到本机默认直播源
async function resetSettings() {
    if (!confirm("确定重置吗？自定义源地址和频道改动都会被清除。")) return;

    localStorage.removeItem(CONFIG.overlayKey);
    localStorage.removeItem(CONFIG.sourceKey);
    els.sourceUrl.value = "";
    await loadChannels();
    renderChannels();
    renderSettingsList();
}

// 遥控器「☰」菜单键：外壳（启动器）通过 window.__fnosTvMenu 调进来。
// 与 S 键语义一致：有设置面板就收起，没有就打开。
window.__fnosTvMenu = function () {
    if (state.isSettingsOpen) {
        closeSettings();
    } else {
        openSettings();
    }
    return true;
};


// 返回键语义（逐级）：搜索 → 设置 → （交给启动器）确认退出到桌面
window.__fnosTvBack = function () {
    if (state.isSearchOpen) { closeSearch(); return true; }
    if (state.isSettingsOpen) { closeSettings(); return true; }
    return false;
};
// 声明自己是「应用首页」：启动器不要再 web.back()（历史里是空白页，会黑屏）
window.__fnosTvRoot = true;

// 绑定键盘（作为TV_INJECT_JS的补充）
function toastRootBack() {
    let el = document.getElementById("rootBackHint");
    if (!el) {
        el = document.createElement("div");
        el.id = "rootBackHint";
        el.style.cssText = "position:fixed;left:50%;bottom:12%;" +
            "transform:translateX(-50%);background:rgba(0,0,0,.82);color:#fff;" +
            "padding:14px 28px;border-radius:12px;font-size:24px;z-index:99999;";
        document.body.appendChild(el);
    }
    el.textContent = "再按一次返回键退出到桌面";
    el.style.display = "block";
    clearTimeout(el._t);
    el._t = setTimeout(() => { el.style.display = "none"; }, 2200);
}

function bindKeyboard() {
    document.addEventListener("keydown", (e) => {
        // 输入框里打字时不要抢按键（设置面板的 s 键、退格键等），但返回键要放行
        const tag = (e.target.tagName || "").toLowerCase();
        const typing = tag === "input" || tag === "select" || tag === "textarea";
        if (typing && e.key !== "Escape") return;

        // 返回键（逐级）：关搜索 → 关设置 → 频道列表是应用首页，2 秒内再按回桌面
        if (e.key === "Escape" || e.key === "Backspace") {
            if (state.isSearchOpen) {
                e.preventDefault();
                closeSearch();
            } else if (state.isSettingsOpen) {
                e.preventDefault();
                closeSettings();
            } else {
                e.preventDefault();
                const now = Date.now();
                if (now - (window.__rootBackAt || 0) < 2000) {
                    // 回桌面：用启动器注册的自定义协议，不依赖 JS 回桥
                    window.location.href = "fnosnative://exit";
                    return;
                }
                window.__rootBackAt = now;
                toastRootBack();
            }
        }

        // 搜索键（/ 键）
        if (e.key === "/" && !state.isSearchOpen) {
            e.preventDefault();
            openSearch();
        }

        // 设置键（s 键 / 遥控器 ☰ → ContextMenu）
        if (e.key === "s" || e.key === "S"
                || e.key === "ContextMenu" || e.key === "Menu") {
            e.preventDefault();
            if (state.isSettingsOpen) { closeSettings(); } else { openSettings(); }
        }
    });
}

// ---------------------------------------------------------------------------
// 遥控焦点导航（网格 + 分类标签）
//
// 为什么必须自己写：启动器的 tv_inject.js 对 127.0.0.1:8765 是**整体让路**的
// （见 tv_inject.js 第 433/784/821 行，理由是「直播页自己管理焦点」），而这一页
// 之前只给卡片加了 tabindex、没有任何方向键处理 —— 真机表现就是进列表后焦点
// 停在 body：上下左右全没反应，屏幕上看不到任何焦点框，只剩分类标签的
// .active 蓝底孤零零亮着（用户看到的就是「两个高亮/按键没用」）。
// 这里补一套最朴素的「行优先」网格导航，和播放页的按键语义保持一致。
// ---------------------------------------------------------------------------
function cardGrid() {
    return [...els.channelsGrid.querySelectorAll(".channel-card")];
}

// 把卡片按 offsetTop 分行（自适应列数，不写死每行几个）
function cardRows() {
    const rows = [];
    cardGrid().forEach(card => {
        const top = card.offsetTop;
        const row = rows.find(r => Math.abs(r.top - top) < 8);
        if (row) row.cards.push(card);
        else rows.push({ top: top, cards: [card] });
    });
    rows.sort((a, b) => a.top - b.top);
    return rows;
}

function focusFirstCard() {
    const cards = cardGrid();
    if (!cards.length) return;
    const lastId = localStorage.getItem("fnos_tv_current_channel");
    const prefer = cards.find(c => c.dataset.channelId === lastId) || cards[0];
    prefer.focus({ preventScroll: true });
    prefer.scrollIntoView({ block: "nearest" });
}

function focusActiveTab() {
    const tabs = [...els.categoryTabs];
    const cur = tabs.find(t => t.dataset.tab === state.currentCategory) || tabs[0];
    if (cur) cur.focus({ preventScroll: true });
}

function focusSiblingTab(direction) {
    const tabs = [...els.categoryTabs];
    const i = tabs.indexOf(document.activeElement);
    const next = tabs[Math.max(0, Math.min(tabs.length - 1, (i < 0 ? 0 : i) + direction))];
    if (next) next.focus({ preventScroll: true });
}

// 在网格里按方向移动；返回 true 表示已处理
function moveInGrid(key) {
    const cards = cardGrid();
    if (!cards.length) return false;
    const act = document.activeElement;
    const idx = cards.indexOf(act);
    const rows = cardRows();
    const rowIdx = rows.findIndex(r => r.cards.indexOf(act) >= 0);
    const colIdx = rowIdx >= 0 ? rows[rowIdx].cards.indexOf(act) : 0;

    if (idx < 0) {                       // 焦点不在卡片上：先落回网格
        focusFirstCard();
        return true;
    }
    if (key === "ArrowRight" || key === "ArrowLeft") {
        const row = rows[rowIdx];
        const c = colIdx + (key === "ArrowRight" ? 1 : -1);
        if (c < 0 || c >= row.cards.length) return true;   // 到行首/行尾就停住
        row.cards[c].focus({ preventScroll: true });
        row.cards[c].scrollIntoView({ block: "nearest" });
        return true;
    }
    if (key === "ArrowUp") {
        if (rowIdx <= 0) {               // 第一行再往上：回分类标签
            focusActiveTab();
            return true;
        }
        const above = rows[rowIdx - 1].cards;
        const target = above[Math.min(colIdx, above.length - 1)];
        target.focus({ preventScroll: true });
        target.scrollIntoView({ block: "nearest" });
        return true;
    }
    if (key === "ArrowDown") {
        if (rowIdx >= rows.length - 1) return true;
        const below = rows[rowIdx + 1].cards;
        const target = below[Math.min(colIdx, below.length - 1)];
        target.focus({ preventScroll: true });
        target.scrollIntoView({ block: "nearest" });
        return true;
    }
    return false;
}

// 页面级导航：设置面板/搜索框打开时完全让路（它们自己有焦点逻辑）
function bindTvNav() {
    document.addEventListener("keydown", (e) => {
        if (state.isSearchOpen || state.isSettingsOpen) return;
        const key = e.key;
        if (!["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(key)) return;
        const act = document.activeElement;
        const onCard = act && act.classList && act.classList.contains("channel-card");
        const onTab = act && act.classList && act.classList.contains("tab-btn");
        const onBody = !act || act === document.body || act === document.documentElement;

        if (key === "ArrowLeft" || key === "ArrowRight") {
            if (onTab) { e.preventDefault(); focusSiblingTab(key === "ArrowRight" ? 1 : -1); }
            else if (onCard) { e.preventDefault(); moveInGrid(key); }
            else if (onBody) { e.preventDefault(); focusFirstCard(); }
            return;
        }
        // 上下
        if (onTab) {
            e.preventDefault();
            if (key === "ArrowDown") focusFirstCard();
            return;
        }
        if (onCard) { e.preventDefault(); moveInGrid(key); return; }
        if (onBody) {
            e.preventDefault();
            if (key === "ArrowDown") focusFirstCard();
            else focusActiveTab();
        }
    }, true);
}

// 面板「直播源」里保存的地址：本机 localStorage 没设置过时自动采用。
// 电视上用遥控器输入 M3U 地址很难，改在管理后台填一次即可。
async function adoptPanelSource() {
    let m3u = "";
    try {
        const res = await fetch("/api/config");
        if (!res.ok) return;
        const data = await res.json();
        m3u = ((data && data.m3u) || "").trim();
    } catch (e) {
        return;                     // 面板没设置或后端不可达
    }
    if (!m3u) return;
    // 面板是权威来源：面板里换了源，电视端本地存的旧源必须被顶掉。
    // 先写 localStorage（不依赖 UI 控件是否就绪），再让界面跟着走。
    const local = getSourceUrl();
    if (local === m3u) return;
    console.log("[live] 采用面板直播源:", m3u, "(本地旧源:", local || "无", ")");
    localStorage.setItem(CONFIG.sourceKey, m3u);
    localStorage.removeItem(CONFIG.overlayKey);
    try {
        if (els && els.sourceUrl) els.sourceUrl.value = m3u;
    } catch (e) { /* 控件还没就绪不影响 */ }
    try {
        await loadSource(true);
    } catch (e) {
        console.warn("[live] 用面板源加载失败，稍后再试:", e && e.message);
        setTimeout(function () { loadSource(true).catch(function () {}); }, 1500);
    }
}

// 页面加载完成后初始化
document.addEventListener("DOMContentLoaded", async function () {
    try {
        await init();
    } catch (e) {
        console.warn("[live] init 失败:", e && e.message);
    }
});

// 暴露给全局供其他页面调用
window.fnosTvLive = {
    playChannel,
    refreshChannels,
    state,
};