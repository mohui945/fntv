-- 飞牛TV桌面：原生播放器（mpv）的电视风格控制条。
--
-- 为什么自己做：mpv 自带的 OSC 在 10-foot 场景下只剩底部一条细线（没有鼠标
-- 不会展开），真机反馈「菜单这么简陋吗，只有一个很丑的进度条」。
--
-- 实现路线（踩过坑，别改）：这台设备的 mpv 0.35.1 里 osd-overlay 的
-- format=ass-events 不按事件表解析，而是把整行 "Dialogue: ..." 当正文画出来
-- （mp.set_osd_ass 走同一路径，连 ass 头都会铺满屏）。所以改用**字幕轨**：
-- 把控制条写成一份 ass 文件，sub-add 挂成字幕，更新时重写文件 + sub-reload。
-- libass 解析 ass 文件是稳的（实测中文/描边/\pos/\p1 全部正常）。
--
-- 按任意遥控器键（input.conf 里的 script-message fnos-osc-poke）显示 4 秒后隐藏。

local mp = require "mp"
local msg = require "mp.msg"

local FONT = "Droid Sans Fallback"     -- 设备上唯一带中文字形的字体
local SHOW_SEC = 4.0
local ASS_PATH = "/tmp/fnos_osc_runtime.ass"

local visible = false
local hide_timer = nil
local sub_added = false

local function out_size()
    local p = mp.get_property_native("video-out-params")
    local dw, dh = 1920, 1080
    if p and p.dw and p.dh and p.dw > 0 and p.dh > 0 then
        dw, dh = p.dw, p.dh
    end
    return math.floor(dw + 0.5), math.floor(dh + 0.5)
end

local function fmt_time(sec)
    if not sec or sec ~= sec or sec < 0 then return "--:--" end
    sec = math.floor(sec + 0.5)
    local h = math.floor(sec / 3600)
    local m = math.floor((sec % 3600) / 60)
    local s = sec % 60
    if h > 0 then return string.format("%d:%02d:%02d", h, m, s) end
    return string.format("%02d:%02d", m, s)
end

local function rect(x, y, w, h)
    if w < 1 then w = 1 end
    if h < 1 then h = 1 end
    return string.format("{\\an7\\pos(%.0f,%.0f)\\p1}m 0 0 l %.0f 0 l %.0f %.0f l 0 %.0f{\\p0}",
        x, y, w, w, h, h)
end

local function build(W, H)
    local u = H / 1080.0

    local pad_x = 70 * u
    local bar_h = 7 * u
    local bar_y = H - 104 * u
    local bar_w = W - pad_x * 2
    local panel_top = H - 168 * u
    local panel_h = H - panel_top

    local pos = mp.get_property_number("time-pos") or 0
    local dur = mp.get_property_number("duration") or 0
    local paused = mp.get_property_native("pause")
    local title = mp.get_property("media-title") or ""
    title = title:gsub("%.[%w]+$", "")
    if #title > 40 then title = title:sub(1, 40) .. "…" end

    local frac = 0.0
    if dur > 0 then
        frac = math.max(0, math.min(1, pos / dur))
    end

    local ev = {}
    local function push(text)
        ev[#ev + 1] = "Dialogue: 0,0:00:00.00,9:59:59.00,Default,,0,0,0,," .. text
    end

    push("{\\1c&H000000&\\1a&H70&\\bord0\\shad0}" .. rect(0, panel_top, W, panel_h))
    push("{\\1c&HFFFFFF&\\1a&HC8&\\bord0\\shad0}" .. rect(0, panel_top, W, 2 * u))
    push("{\\1c&HFFFFFF&\\1a&H60&\\bord0\\shad0}" .. rect(pad_x, bar_y, bar_w, bar_h))
    if frac > 0 then
        push("{\\1c&H9BC937&\\1a&H00&\\bord0\\shad0}" .. rect(pad_x, bar_y, bar_w * frac, bar_h))
        local r = 10 * u
        local kx = pad_x + bar_w * frac
        push(string.format("{\\an5\\pos(%.0f,%.0f)\\p1\\bord0\\shad0\\1c&HFFFFFF&\\1a&H00&}" ..
            "m -%.0f -%.0f l %.0f -%.0f l %.0f %.0f l -%.0f %.0f{\\p0}",
            kx, bar_y + bar_h / 2, r, r, r, r, r, r, r, r))
    end
    push(string.format("{\\an7\\pos(%.0f,%.0f)\\fs%.0f\\bord2\\3c&H000000&\\1c&H00E8E8E8&}%s",
        pad_x, bar_y + bar_h + 13 * u, 30 * u, fmt_time(pos)))
    push(string.format("{\\an9\\pos(%.0f,%.0f)\\fs%.0f\\bord2\\3c&H000000&\\1c&H00E8E8E8&}%s",
        W - pad_x, bar_y + bar_h + 13 * u, 30 * u, fmt_time(dur)))
    if paused then
        push(string.format("{\\an7\\pos(%.0f,%.0f)\\fs%.0f\\b1\\bord2\\3c&H000000&\\1c&H9BC937&}❚❚ 已暂停",
            pad_x, panel_top + 20 * u, 36 * u))
    end
    push(string.format("{\\an7\\pos(%.0f,%.0f)\\fs%.0f\\b1\\bord2\\3c&H000000&\\1c&HFFFFFF&}%s",
        pad_x, panel_top - 62 * u, 42 * u, title))

    return string.format([[
[Script Info]
ScriptType: v4.00+
PlayResX: %d
PlayResY: %d
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,%s,46,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
%s
]], W, H, FONT, table.concat(ev, "\n"))
end

local function write_file(text)
    local f = io.open(ASS_PATH, "w")
    if not f then
        msg.error("写不了 " .. ASS_PATH)
        return false
    end
    f:write(text)
    f:close()
    return true
end

local function commit()
    local W, H = out_size()
    if not write_file(build(W, H)) then return end
    if sub_added then
        mp.commandv("sub-reload")
    else
        mp.commandv("sub-add", ASS_PATH, "select")
        sub_added = true
    end
    -- 隐藏期间把字幕轨关了，回来要重新打开（见 hide 的注释）
    if not mp.get_property_native("sub-visibility") then
        mp.set_property_native("sub-visibility", true)
    end
end

local function hide()
    visible = false
    if hide_timer then
        hide_timer:kill()
        hide_timer = nil
    end
    -- 关闭字幕轨来隐藏。写空文件 + sub-reload 在 0.35 上是单向的：
    -- 空文件会把轨道判死，之后再 reload 也回不来（实测隐藏后再 poke 全黑）。
    if sub_added then
        mp.set_property_native("sub-visibility", false)
    end
end

local function poke()
    visible = true
    commit()
    if hide_timer then hide_timer:kill() end
    hide_timer = mp.add_timeout(SHOW_SEC, hide)
end

-- 常驻 0.25s 心跳：可见时刷新进度；顺带盯 pause（0.35 的 observe_property
-- 在暂停时拿不到回调，实测按暂停画面不弹控制条，只能自己轮询）。
local last_paused = false
mp.add_periodic_timer(0.25, function()
    local paused = mp.get_property_native("pause") and true or false
    if paused ~= last_paused then
        last_paused = paused
        if paused then
            poke()
        elseif visible then
            -- 继续播放：重新计时隐藏，别让控制条一直挂着
            if hide_timer then hide_timer:kill() end
            hide_timer = mp.add_timeout(SHOW_SEC, hide)
        end
    end
    if visible then commit() end
end)

mp.register_script_message("fnos-osc-poke", poke)
mp.register_script_message("fnos-osc-hide", hide)

mp.register_event("file-loaded", function()
    sub_added = false
    poke()
end)

mp.register_event("end-file", function()
    hide()
end)
