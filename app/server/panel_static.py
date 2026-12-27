# coding: utf-8
"""panel_static: panel.py 按职责拆出的部分。

函数的全局名一律经 _P（由 panel.py 注入的本实例模块）解析，
这样单元测试用 importlib 多次加载 panel.py 时，各实例互不串台；
测试对 panel.<name> 的 monkeypatch 也仍然生效。
"""

__all__ = ['PAGE', 'LOGIN_PAGE', 'FORCE_PWD_PAGE', '_render_page', '_login_html', '_force_pwd_html', '_inject_prefix']

PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>老米TV桌面</title>
<style>
*{box-sizing:border-box}
body{margin:0;font:14px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
 background:#f5f6f8;color:#222;padding:18px}
h1{font-size:19px;margin:0 0 4px}
.sub{color:#777;font-size:12px;margin-bottom:16px}
.card{background:#fff;border:1px solid #e3e5e8;border-radius:8px;padding:16px;margin-bottom:14px}
.card h2{font-size:15px;margin:0 0 12px;padding-left:8px;border-left:3px solid #2b7de9;cursor:pointer;
 user-select:none;-webkit-user-select:none;display:flex;align-items:center;gap:6px}
.card h2::before{content:"";width:0;height:0;flex:none;border-left:6px solid #2b7de9;
 border-top:4px solid transparent;border-bottom:4px solid transparent;transition:transform .15s}
.card:not(.collapsed) h2::before{transform:rotate(90deg)}
.card.collapsed{padding:12px 16px}
.card.collapsed h2{margin-bottom:0}
.card.collapsed>*:not(h2){display:none!important}
.card-tools{display:flex;justify-content:flex-end;gap:8px;margin:-8px 0 12px}
.card-tools button{padding:4px 12px;font-size:12px}
.row{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-bottom:10px}
.row:last-child{margin-bottom:0}
label{min-width:110px;color:#555}
select,input[type=text],input[type=password]{padding:6px 8px;border:1px solid #ccc;border-radius:4px;
 font-size:13px;min-width:190px;background:#fff}
button{padding:7px 16px;border:0;border-radius:4px;background:#2b7de9;color:#fff;
 font-size:13px;cursor:pointer}
button.ghost{background:#fff;color:#2b7de9;border:1px solid #2b7de9}
button.danger{background:#d9534f}
button:disabled{opacity:.5;cursor:not-allowed}
.badge{display:inline-block;padding:2px 10px;border-radius:10px;font-size:12px;color:#fff}
.b-on{background:#28a745}.b-off{background:#999}.b-busy{background:#f0ad4e}
table{width:100%;border-collapse:collapse;font-size:13px}
td{padding:5px 8px;border-bottom:1px solid #f0f0f0}
td:first-child{color:#777;width:170px}
pre{background:#1e1e1e;color:#d6d6d6;padding:12px;border-radius:6px;max-height:260px;
 overflow:auto;font-size:12px;white-space:pre-wrap;word-break:break-all;margin:0}
.bar{height:8px;background:#eee;border-radius:4px;overflow:hidden;flex:1;min-width:160px}
.bar>i{display:block;height:100%;background:#2b7de9;width:0;transition:width .3s}
.hint{color:#888;font-size:12px;margin-top:8px}
.warn{background:#fff8e1;border:1px solid #ffe08a;border-radius:6px;padding:10px;
 font-size:13px;margin-bottom:14px}
#msg{margin-top:10px;font-size:13px;min-height:20px}
.ok{color:#28a745}.er{color:#d9534f}
.chat{max-height:340px;overflow:auto;background:#fafbfc;border:1px solid #e8eaed;
 border-radius:6px;padding:10px;font-size:13px}
.chat .q{color:#2b7de9;font-weight:600;margin:8px 0 3px}
.chat .q:first-child{margin-top:0}
.chat .a{white-space:pre-wrap;margin:0 0 12px;color:#222}
.chat .meta{color:#999;font-size:11px;margin:-8px 0 12px}
.tabs{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 16px}
.tabs .tab{background:#fff;color:#444;border:1px solid #dcdfe3;border-radius:18px;padding:6px 16px}
.tabs .tab.on{background:#2b7de9;color:#fff;border-color:#2b7de9}
.card[data-tab]{display:none}
.card[data-tab].on{display:block}

/* 音频输出列表：设备名是 alsa_output.pci-... 这种机器名，一行放不下，
   描述又长——所以主标签用「HDMI 输出 / 3.5mm 模拟输出」这类人话，设备名
   压成第二行小字截断，按钮固定不换行，否则 flex 一折行按钮就跑到下一行去。 */
.au-item{display:flex;align-items:center;gap:10px;padding:9px 2px;
  border-bottom:1px solid #f0f0f0}
.au-item:last-child{border-bottom:0}
.au-main{flex:1;min-width:0}
.au-name{font-weight:600;color:#222;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.au-sub{color:#9aa0a6;font-size:11px;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.au-tags{color:#777;font-size:12px;white-space:nowrap}
.au-item button{flex:none}

/* 包用户模式（run-as=package）隐藏旧 root/X11 时代的配置项 */
.pkg .legacy-only{display:none!important}

/* 首页 5×4 网格（拖动摆放）：比例跟电视一样，拖完松手即存 */
.ly-grid{position:relative;width:100%;max-width:720px;aspect-ratio:5/4;margin:10px 0 4px;
  background:#0d1520;border:1px solid #2a3242;border-radius:14px;padding:8px;
  box-sizing:border-box;user-select:none;-webkit-user-select:none;touch-action:none;overflow:hidden}
.ly-cells{position:absolute;inset:8px;display:grid;grid-template-columns:repeat(5,1fr);
  grid-template-rows:repeat(4,1fr);gap:4px}
.ly-cell{background:rgba(255,255,255,.035);border:1px dashed rgba(255,255,255,.08);border-radius:9px}
.ly-tile{position:absolute;box-sizing:border-box;padding:3px;cursor:grab;transition:left .12s,top .12s}
.ly-tile.drag{cursor:grabbing;transition:none;z-index:5}
.ly-in{width:100%;height:100%;border-radius:11px;background:#26313f;border:1px solid #3a4658;
  display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;
  font-size:12px;color:#dfe6f0;text-align:center;overflow:hidden;padding:4px;box-sizing:border-box}
.ly-tile.plugin .ly-in{background:#1e2c3a;border-color:#3c6b86}
.ly-in b{font-weight:600;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ly-in span{color:#8aa0b6;font-size:11px}

/* 遥控器设备：别名作标题，点开再改权限/时段，不再一长条平铺 */
.rd-dev{border:1px solid #e5e7eb;border-radius:10px;margin:10px 0;background:#fff;overflow:hidden}
.rd-head{display:flex;align-items:center;gap:8px;padding:10px 12px;cursor:pointer;flex-wrap:wrap;
  user-select:none;-webkit-user-select:none}
.rd-head:hover{background:#f8fafc}
.rd-title{font-size:16px;font-weight:600;color:#222}
.rd-pencil{background:transparent;border:0;color:#2b7de9;padding:2px 4px;margin-left:-4px;line-height:0;
  cursor:pointer;flex:none;opacity:.75}
.rd-pencil:hover{opacity:1}
.rd-rename{display:none;gap:8px;align-items:center;padding:10px 12px;border-top:1px solid #f0f0f0;
  background:#f8fafc;flex-wrap:wrap}
.rd-dev.renaming .rd-rename{display:flex}
.rd-rename input{flex:1;min-width:130px}
.rd-rename button{padding:6px 14px;flex:none}
.rd-head .rd-ip{color:#999;font-size:12px}
.rd-caret{margin-left:auto;width:0;height:0;border-left:6px solid #999;border-top:4px solid transparent;
  border-bottom:4px solid transparent;transition:transform .15s}
.rd-dev.open .rd-caret{transform:rotate(90deg)}
.rd-body{display:none;padding:12px;border-top:1px solid #f0f0f0}
.rd-dev.open .rd-body{display:block}
.rd-group{border:1px solid #e5e7eb;border-radius:8px;padding:8px 10px;margin:8px 0;background:#fff}
.rd-group>summary{cursor:pointer;font-weight:600;color:#333}
.rd-group>summary .sub{font-weight:400;margin-left:6px}
.rd-gbody{margin-top:8px}
</style></head><body>
<h1>老米TV桌面</h1>

<div class="tabs" id="tabs">
  <button class="tab on" data-tab="basic">基础与桌面</button>
  <button class="tab" data-tab="media">影视 / 相册 / 音乐TV</button>
  <button class="tab" data-tab="apps">应用 / 直播 / 语音</button>
  <button class="tab" data-tab="plugins">插件</button>
  <button class="tab" data-tab="diag">诊断</button>
</div>
<div class="card-tools">
  <button class="ghost" id="cardsExpand">展开本页全部</button>
  <button class="ghost" id="cardsCollapse">收起本页全部</button>
</div>


<div class="card" data-tab="basic">
  <h2>桌面控制</h2>
  <div class="row">
    <label>当前状态</label><span id="st" class="badge b-off">读取中</span>
    <span id="auto" class="badge b-off">自启读取中</span>
    <span id="tgt" class="sub"></span>
  </div>
  <div class="row">
    <label>立即操作</label>
    <button id="btnDesktop">开启桌面</button>
    <button id="btnAuto" class="ghost">切换开机自启</button>
  </div>
  <div class="row">
    <label>当前会话</label><span id="sess" class="sub">-</span>
  </div>
  <div id="msg"></div>
  <div id="opsAlert"></div>
  <details id="opsBox" style="margin-top:8px">
    <summary class="sub" style="cursor:pointer">监控历史与最近事件</summary>
    <pre id="opsHist" class="sub" style="white-space:pre-wrap;max-height:240px;overflow:auto">-</pre>
  </details>
</div>

<div class="card" data-tab="basic">
  <h2>显示模式</h2>
  <div class="row">
    <label>当前</label><span id="dpCur" class="badge b-off">读取中</span>
    <span id="dpAuto" class="sub"></span>
  </div>
  <div class="row">
    <label>切到</label>
    <select id="dpMode" style="min-width:260px"></select>
    <button id="dpSave">应用</button>
    <span id="dpMsg" class="sub"></span>
  </div>
</div>

<div class="card" data-tab="basic">
  <h2>音频输出</h2>
  <div class="row">
    <label>当前</label><span id="auCur" class="badge b-off">读取中</span>
    <span id="auAutoTip" class="sub"></span>
  </div>
  <div id="auList" class="hint">读取中…</div>
  <p id="auMsg" class="sub"></p>
</div>

<div class="card" data-tab="apps">
  <h2>AI 助手</h2>
  <div class="row">
    <label>状态</label><span id="aiSt" class="badge b-off">读取中</span>
    <span id="aiNote" class="hint"></span>
  </div>
  <div class="row"><label>启用</label>
    <select id="aiEnabled" style="min-width:200px">
      <option value="1">开</option>
      <option value="0">关</option>
    </select>
    </div>
  <div class="row"><label>接口</label>
    <select id="aiMode" style="min-width:200px" onchange="aiModeToggle()">
      <option value="default">默认（Kilo 网关）</option>
      <option value="custom">自定义 API</option>
    </select>
    <span class="hint" id="aiModeHint"></span>
  </div>
  <div id="aiCustom">
  <div class="row"><label>接口地址</label>
    <input type="text" id="aiBase" placeholder="https://api.openai.com/v1"
           style="flex:1;min-width:280px">
    </div>
  <div class="row"><label>API 密钥</label>
    <input type="password" id="aiKey" placeholder="留空=不改" style="flex:1;min-width:280px">
    <span class="hint" id="aiKeyHint"></span></div>
  <div class="row"><label>模型</label>
    <input type="text" id="aiModel" placeholder="gpt-4o-mini / qwen-plus / qwen2.5:7b"
           style="flex:1;min-width:280px">
    <button id="aiProbe" class="ghost">测试连接</button>
    <button id="aiModels" class="ghost">获取模型</button>
    <span class="hint" id="aiProbeMsg"></span></div>
  <div class="row" id="aiModelRow" style="display:none"><label>可选模型</label>
    <input type="text" id="aiModelFilter" placeholder="筛选（模糊）"
           style="max-width:180px" oninput="aiFilterModels()">
    <select id="aiModelSel" style="flex:1;min-width:260px"></select>
    <span class="hint" id="aiModelCount"></span></div>
  </div>
  <div class="row"><label>思考强度</label>
    <select id="aiReasoning" style="min-width:170px">
      <option value="off">关闭（默认）</option>
      <option value="low">低</option>
      <option value="medium">中</option>
      <option value="high">高</option>
      <option value="auto">服务端默认</option>
    </select>
    </div>
  <div class="row"><label>联网搜索</label>
    <select id="aiSearchMode" style="min-width:220px">
      <option value="server">服务端搜索</option>
      <option value="local">本机检索</option>
      <option value="off">关闭</option>
    </select>
    <span class="hint" id="aiSearchMsg"></span></div>
  <div class="row"><label>本机检索源</label>
    <select id="aiSearchEngine" style="min-width:150px">
      <option value="auto">自动</option>
      <option value="tavily">Tavily</option>
      <option value="bocha">博查</option>
      <option value="searxng">SearXNG</option>
      <option value="so">360 搜索</option>
      <option value="baidu">百度</option>
    </select>
    </div>
  <div class="row"><label></label>
    <input type="text" id="aiSearchKey" placeholder="搜索 API 密钥（Tavily / 博查，留空=不改）"
           style="flex:1;min-width:280px">
    <span class="hint" id="aiSearchKeyHint"></span></div>
  <div class="row"><label></label>
    <input type="text" id="aiSearchBase" placeholder="SearXNG 实例地址（自建才填，如 http://127.0.0.1:8080）"
           style="flex:1;min-width:280px">
    <input type="text" id="aiCity" placeholder="问答默认城市（如 成都）" style="max-width:180px">
    </div>
  <div class="row"><label>系统提示</label>
    <input type="text" id="aiPrompt" placeholder="留空=默认（回答简短、适合电视一屏读完）"
           style="flex:1;min-width:280px"></div>
  <div class="row"><label></label>
    <button id="aiSave">保存</button>
    <span class="hint" id="aiSaveMsg"></span></div>
  <div id="aiLog" class="chat"></div>
  <div class="row" style="margin-top:10px">
    <label>提问</label>
    <input type="text" id="aiQ" placeholder="例如：帮我列三条本周要注意的备份事项"
           style="flex:1;min-width:240px" onkeydown="if(event.key==='Enter')aiSend()">
    <button id="aiSend">发送</button>
    <button id="aiClear" class="ghost">清空</button>
  </div>
  <div id="aiMsg" class="hint"></div>
</div>

<div class="card" data-tab="apps">
  <h2>回答语音</h2>
  <div class="row">
    <label>当前</label><span id="ttSt" class="badge b-off">读取中</span>
    <span class="hint" id="ttNote"></span>
  </div>
  <div class="row"><label>音色</label>
    <select id="ttVoice" style="flex:1;min-width:300px"></select>
    <button id="ttSave">保存</button>
    <button id="ttTest" class="ghost">在电视上试听</button>
    <span class="hint" id="ttMsg"></span></div>
</div>

<div class="card" data-tab="basic">
  <h2>安装配置</h2>
  <div class="row legacy-only"><label>登录用户名</label><input type="text" id="user" placeholder="留空=自动"></div>
  <div class="row legacy-only"><label>桌面声音</label><input type="checkbox" id="audio"></div>
  <div class="row legacy-only"><label>允许 root 登录</label><input type="checkbox" id="rootlogin"></div>
  <div class="row"><label>开机自启</label><input type="checkbox" id="autostart"></div>
  <div class="row">
    <label>桌面息屏</label>
    <select id="idleSec">
      <option value="0">不自动息屏</option>
      <option value="300">5 分钟</option>
      <option value="600">10 分钟（默认）</option>
      <option value="900">15 分钟</option>
      <option value="1200">20 分钟</option>
      <option value="1800">30 分钟</option>
      <option value="3600">60 分钟</option>
    </select>
    
  </div>
  <div class="row legacy-only"><label><input type="checkbox" id="stopdeps" style="width:auto"> 关闭桌面时停用依赖服务</label></div>
  <div class="row"><label>告警 Webhook</label><input type="text" id="opsWebhook" placeholder="https://…（留空=仅本地告警）"></div>
  <div class="row"><label></label><label style="min-width:auto"><input type="checkbox" id="opsWebhookClear" style="width:auto"> 清除已保存的 Webhook</label></div>
  <div class="row legacy-only"><label>自动回滚</label><input type="checkbox" id="opsAutoRb" style="width:auto"></div>
  <div class="row legacy-only"><label></label><label style="min-width:auto"><input type="checkbox" id="opsAutoRbConfirm" style="width:auto"> 确认开启自动回滚</label></div>
  <div class="row">
    <label>操作</label>
    <button id="btnSave">保存配置</button>
    <button id="btnInstall" class="ghost">开始安装 / 补装</button>
    <div class="bar"><i id="barfill"></i></div>
    <span id="pct" class="sub">0%</span>
  </div>
  <div id="msg2"></div>
</div>

<div class="card" data-tab="basic">
  <h2>修改面板密码</h2>
  <div class="row"><label>当前密码</label><input type="password" id="pwdOld" autocomplete="current-password" placeholder="请输入当前面板密码"></div>
  <div class="row"><label>新密码</label><input type="password" id="pwdNew" autocomplete="new-password" placeholder="8～64 位"></div>
  <div class="row"><label>确认新密码</label><input type="password" id="pwdNew2" autocomplete="new-password" placeholder="再输入一次新密码"></div>
  <div class="row"><label>操作</label><button id="btnPwdChange">修改密码</button>
    </div>
  <div id="pwdMsg"></div>
</div>

<div class="card" data-tab="basic">
  <h2>运行状态</h2>
  <table id="tbl"></table>
</div>

<div class="card" data-tab="basic">
  <h2>视频 / 音频驱动</h2>
  <div class="row">
    <label>视频硬解</label><span id="hwv" class="badge b-off">检测中</span>
    <label style="min-width:auto;margin-left:18px">音频驱动</label><span id="hwa" class="badge b-off">检测中</span>
    <span id="hwtime" class="sub"></span>
  </div>
  <table id="hwtbl" style="margin-top:6px"></table>
  <div id="hwraw" style="margin-top:10px;font-size:13px"></div>
  <div id="hwmsg" style="margin-top:10px;font-size:13px"></div>
  <div class="row" style="margin-top:10px">
    <label>操作</label>
    <button id="hwFix">检测并安装驱动</button>
    <button id="hwCheck" class="ghost">仅重新检测</button>
    <button id="hwRoll" class="ghost">回滚到上一个正常驱动</button>
    <span id="hwop" class="sub"></span>
  </div>
</div>


<div class="card" data-tab="media">
  <h2>相册</h2>
  <div class="row"><label>连接方式</label><span class="sub">本机 NAS（仅本地，固定不可改）</span></div>
  <div class="row"><label>账号</label><input type="text" id="nasUser" placeholder="飞牛 NAS 登录用户名"></div>
  <div class="row"><label>密码</label><input type="password" id="nasPass" placeholder="留空=保持原密码"></div>
  <div class="row">
    <label>操作</label><button id="btnNasSave">保存相册设置</button>
    <span class="hint" id="nasState" style="max-width:520px;line-height:1.6"></span>
  </div>
  <div id="nasMsg"></div>
</div>

<div class="card" data-tab="media">
  <h2>音乐TV 连接</h2>
  <div class="row">
    <label>当前状态</label><span id="muState" class="badge b-off">读取中</span>
    <span id="muWho" class="sub"></span>
  </div>
  <div class="row">
    <label>服务器地址</label>
    <input type="text" id="muServer" placeholder="填 IP，自动补全" style="min-width:320px">
    
  </div>
  <div class="row">
    <label>账号</label>
    <input type="text" id="muUser" placeholder="飞牛 NAS 用户名" style="width:200px">
    <label style="min-width:auto;margin-left:12px">密码</label>
    <input type="password" id="muPass" placeholder="留空 = 不修改" style="width:200px">
    <button id="muTest" class="ghost">测试连接</button>
  </div>
  <div class="row">
    <label>操作</label>
    <button id="muSave">保存并登录</button>
    
  </div>
  <div id="muMsg"></div>
</div>

<div class="card" data-tab="media">
  <h2>音乐TV 播放 / 音效</h2>
  <div class="row">
    <label>播放方式</label>
    <select id="muMode"></select>
    <label style="min-width:auto;margin-left:12px">外观</label>
    <select id="muStyle"></select>
    <label style="min-width:auto;margin-left:12px">歌词</label>
    <select id="muLyrics">
      <option value="1">显示</option>
      <option value="0">隐藏</option>
    </select>
  </div>
  <div class="row">
    <label>音量</label>
    <input type="number" id="muVol" min="0" max="150" style="width:90px">
    
  </div>
  <div class="row">
    <label>音效预设</label>
    <select id="muEq"></select>
    
  </div>
  <div class="row" id="muEqRow" style="display:none">
    <label>自定义曲线</label>
    <span id="muEqBands" style="display:inline-flex;gap:4px"></span>
  </div>
  <div class="row">
    <label>操作</label>
    <button id="muSettingsSave">保存播放设置</button>
    
  </div>
  <div id="muMsg2"></div>
</div>

<div class="card" data-tab="media">
  <h2>音乐TV 维护</h2>
  <div class="row">
    <label>曲库缓存</label>
    <span id="muCache" class="sub">-</span>
    <button id="muCacheBtn" class="ghost">清理缓存</button>
  </div>
  <div class="row">
    <label>电视端应用</label>
    <span id="muApp" class="badge b-off">-</span>
    <button id="muRestartBtn" class="ghost">重启音乐TV</button>
    
  </div>
  <div id="muMsg3"></div>
</div>

<div class="card" data-tab="media">
  <h2>影视TV 设置</h2>
  <div class="row">
    <label>当前状态</label><span id="tvState" class="badge b-off">读取中</span>
    <span id="tvWho" class="sub"></span>
  </div>
  <div class="row">
    <label>服务器地址</label>
    <input type="text" id="tvServer" placeholder="填 IP，自动补全" style="min-width:320px">
    
  </div>
  <div class="row">
    <label>账号</label>
    <input type="text" id="tvUser" placeholder="飞牛 NAS 用户名" style="width:200px">
    <label style="min-width:auto;margin-left:12px">密码</label>
    <input type="password" id="tvPass" placeholder="留空 = 不修改" style="width:200px">
    <button id="tvLogin" class="ghost">测试并登录</button>
  </div>
  <div class="row">
    <label>解码偏好</label>
    <select id="tvDecode">
      <option value="auto">自动</option>
      <option value="hw">强制硬解</option>
      <option value="sw">强制软解</option>
    </select>
    
  </div>
  <div class="row">
    <label>清晰度偏好</label>
    <select id="tvQuality">
      <option value="auto">自动 / 原画（推荐）</option>
      <option value="1080">1080p</option>
      <option value="720">720p</option>
      <option value="480">480p</option>
    </select>
    
  </div>
  <div class="row">
    <label>画面比例</label>
    <select id="tvAspect">
      <option value="default">跟随片源</option>
      <option value="16:9">强制 16:9</option>
      <option value="4:3">强制 4:3</option>
      <option value="21:9">强制 21:9</option>
    </select>
    <label style="min-width:auto;margin-left:12px">声道</label>
    <select id="tvChan">
      <option value="auto">自动</option>
      <option value="stereo">立体声</option>
      <option value="5.1">5.1 声道</option>
    </select>
  </div>
  <div class="row">
    <label>电影音频直通</label>
    <select id="tvSpdif">
      <option value="0">关</option>
      <option value="1">开（源码透传）</option>
    </select>
  </div>
  <div class="row">
    <label>图像模式</label>
    <select id="tvImage">
      <option value="auto">自动</option>
      <option value="sdr">SDR（亮度裁剪）</option>
      <option value="hdr">HDR（色调映射）</option>
    </select>
    <label style="min-width:auto;margin-left:12px">播放行为</label>
    <select id="tvNext">
      <option value="1">自动连播下一集</option>
      <option value="0">播完停下</option>
    </select>
    <label style="min-width:auto;margin-left:12px">播放信息</label>
    <select id="tvInfo">
      <option value="0">不显示</option>
      <option value="1">显示</option>
    </select>
  </div>
  <div class="row">
    <label>字幕语言</label>
    <input type="text" id="tvSubLang" placeholder="zh-CN、en，留空 = 自动" style="width:180px">
    <label style="min-width:auto;margin-left:12px">音轨语言</label>
    <input type="text" id="tvAudLang" placeholder="zh-CN、en，留空 = 自动" style="width:180px">
  </div>
  <div class="row">
    <label>操作</label>
    <button id="tvSave">保存影视TV设置</button>
    <button id="tvLogout" class="ghost">退出登录</button>
    
  </div>
  <div id="tvMsg"></div>
</div>
<div class="card" data-tab="apps">
  <h2>电视桌面应用</h2>
  <h3 style="margin:16px 0 8px;font-size:16px">首页（最多 5 个）</h3>
  <table id="homeSlots" style="margin-bottom:10px"></table>
  <div class="row" style="margin-bottom:6px">
    <button id="homeSave" class="ghost">保存首页设置</button>
    
  </div>
  <div id="homeMsg" style="margin-bottom:10px"></div>
  <h3 style="margin:16px 0 8px;font-size:16px">全部应用（电视上的第二页）</h3>
  <table id="listApps" style="margin-bottom:10px"></table>
  <div class="row">
    <label>添加已安装应用</label>
    <select id="addSel" style="min-width:220px"></select>
    <button id="tvAdd" class="ghost">加入列表</button>
    <button id="tvAppSave" class="ghost">保存</button>
  </div>
  <div class="row">
    <label>添加原生应用</label>
    <input type="text" id="natName" placeholder="名称" style="min-width:120px">
    <input type="text" id="natCmd" placeholder="启动命令，如 /usr/local/bin/my-tv-app" style="min-width:320px">
    <button id="natAdd" class="ghost">加入列表</button>
    
  </div>
  <div id="tvMsg"></div>
</div>
</div>

<div class="card" data-tab="apps">
  <h2>手机遥控</h2>
  <div class="row">
    <button id="pairOpen" class="ghost">允许新手机配对（2 分钟）</button>
    <span id="pairState" class="sub">读取中</span>
  </div>
  <div class="row"><label>配对码</label><span id="pairCode" style="font-size:26px;font-weight:700;letter-spacing:6px">—</span></div>
  <div id="pairMsg"></div>
  <hr style="border:0;border-top:1px solid #e5e7eb;margin:16px 0">
  <h3 style="margin:6px 0">遥控器设备</h3>
  <div id="rdGroups"></div>
  <div style="margin:10px 0"><button class="ghost" id="rdAddGroup">新增应用分组</button> <button class="ghost" id="rdRefresh">刷新设备</button></div>
  <div id="remoteDevices">读取中…</div>
  <div id="remoteDevMsg"></div>
</div>

<div class="card" data-tab="apps">
  <h2>直播源</h2>
  <div class="row">
    <label>聚合源地址</label>
    <input type="text" id="liveSrc" placeholder="http://example.com/iptv.m3u" style="min-width:420px">
    <button id="liveSave">保存并校验</button>
  </div>
  <div class="row"><label>当前状态</label><span id="liveState" class="sub">读取中</span></div>
  <div id="liveMsg"></div>
</div>

<div class="card" data-tab="apps">
  <h2>语音输入</h2>
  <div class="row">
    <label><input type="checkbox" id="voiceOn" style="width:auto"> 启用语音输入</label>
    <label>识别引擎</label>
    <select id="voiceEngine">
      <option value="auto">自动</option>
      <option value="sensevoice">SenseVoice 本机</option>
      <option value="http">HTTP 接口</option>
      <option value="command">本机命令</option>
      <option value="vosk">Vosk（仅唤醒）</option>
    </select>
  </div>
  <div class="row">
    <label>识别服务地址</label>
    <input type="text" id="voiceUrl" placeholder="http://192.168.1.12:8000/v1/audio/transcriptions" style="min-width:420px">
    <label>模型</label>
    <input type="text" id="voiceModel" placeholder="whisper-1" style="width:130px">
  </div>
  <div class="row">
    <label>API Key</label>
    <input type="password" id="voiceKey" placeholder="留空 = 不修改" style="min-width:240px">
    <label>语言</label>
    <input type="text" id="voiceLang" placeholder="zh" style="width:70px">
  </div>
  <div class="row">
    <label>本机命令</label>
    <input type="text" id="voiceCmd" placeholder="如 whisper-cli -f {wav} --language zh" style="min-width:420px">
  </div>
  <div class="row">
    <label>Vosk 模型目录</label>
    <input type="text" id="voiceVosk" placeholder="/usr/local/share/fnos-tv/vosk-model-small-cn-0.22" style="min-width:360px">
    
    <label>麦克风设备</label>
    <input type="text" id="voiceDevice" placeholder="留空 = 系统默认" style="min-width:220px">
  </div>
  <div class="row">
    <label>收音灵敏度</label>
    <input type="number" id="voiceThreshold" min="-80" max="0" step="1" value="-38" style="width:80px">
    
    <label>停顿结束</label>
    <select id="voiceSilence">
      <option value="900">0.9 秒</option>
      <option value="1200">1.2 秒（推荐）</option>
      <option value="1800">1.8 秒</option>
      <option value="3000">3 秒（唤醒默认）</option>
    </select>
    <button id="voiceSave">保存语音设置</button>
  </div>
  <div class="row"><label>当前状态</label><span id="voiceState" class="sub">读取中</span></div>
  <div id="voiceMsg"></div>
</div>

<div class="card" data-tab="apps">
  <h2>语音模型</h2>
  <div id="vmList"><div class="hint">读取中…</div></div>
  <div class="row" id="vmProgRow" style="display:none">
    <label>进度</label>
    <div class="bar"><i id="vmBar"></i></div>
    <span id="vmPct" class="sub">0%</span>
    <button id="vmCancel" class="ghost">取消</button>
  </div>
  <div id="vmMsg"></div>
  <div class="row">
    <label>推理线程</label>
    <input type="number" id="vmThreads" min="1" max="8" step="1" value="3" style="width:80px">
    
    <button id="vmSaveThreads" class="ghost">保存</button>
  </div>
</div>

<div class="card" data-tab="apps">
  <h2>语音唤醒</h2>
  <div class="row">
    <label><input type="checkbox" id="wakeOn" style="width:auto"> 启用语音唤醒</label>
    <label>唤醒词</label>
    <input type="text" id="wakeWord" placeholder="你好飞牛" style="width:180px">
    <label>唤醒回应</label>
    <input type="text" id="wakeReply" placeholder="主人我在" style="width:200px">
  </div>
  <div class="row">
    <label><input type="checkbox" id="wakeAec" style="width:auto"> 回声消除（推荐开）</label>
    
    <button id="wakeSave">保存唤醒设置</button>
  </div>
  <div class="row"><label>当前状态</label><span id="wakeState" class="sub">读取中</span></div>
  <div id="wakeMsg"></div>
</div>

<div class="card" data-tab="plugins">
  <h2>桌面插件</h2>
  <div class="row">
    <label>安装插件</label>
    <input type="file" id="plFile" accept=".py,.fntvp,.zip" style="width:auto">
    <button id="plUpload">上传并安装</button>
    
  </div>
  <div id="plMsg"></div>

  <h3 style="margin:18px 0 2px">已安装插件</h3>
  <div id="plList"><div class="hint">读取中…</div></div>

  <h3 style="margin:18px 0 2px">首页布局</h3>
  <div class="row" style="margin:8px 0 12px">
    <button class="ghost" onclick="lyReset()">恢复默认布局</button>
    
  </div>
  <div id="lyGrid" class="ly-grid"><div class="hint" style="padding:12px">读取中…</div></div>
  <div id="lyMsg"></div>
</div>

<div class="card" data-tab="diag">
  <h2>诊断日志</h2>
  <div id="warn"></div>
  <div class="row">
    <button id="btnDiag" class="ghost">刷新诊断日志</button>
    <button id="btnDiagCopy" class="ghost">复制全部日志</button>
    <span id="diagState" class="sub" style="margin:0">读取中…</span>
  </div>
  <pre id="diag" style="max-height:460px">-</pre>
  <div class="row" style="margin-top:12px"><label>安装 / 面板原始日志</label></div>
  <pre id="log">-</pre>
</div>

<script>
var PM=false;
var diagTimer=null, diagText='';
var DES=[["xfce","XFCE（轻量均衡，推荐）"],["gnome","GNOME（现代桌面，功能完整）"],
["tv","fnos TV 电视桌面（遥控器操作）"],
["none","暂不安装桌面"]];
function $(id){return document.getElementById(id);}
function esc(s){var d=document.createElement('div');d.textContent=(s==null?'':s);return d.innerHTML;}
function setIfChanged(el, html, isText){if(!el)return;var cur=isText?el.textContent:el.innerHTML;if(cur!==html){if(isText)el.textContent=html;else el.innerHTML=html;}}
function post(path,obj,cb){
  var x=new XMLHttpRequest();x.open('POST',path,true);
  x.setRequestHeader('Content-Type','application/json');
  x.onload=function(){var r={};try{r=JSON.parse(x.responseText);}catch(e){r={ok:false,error:'响应异常'};}
    if(r.auth_required){location.href=(window._ftvP||function(u){return u})('/login');return;}
    cb&&cb(r);};
  x.send(JSON.stringify(obj||{}));
}
function msg(id,text,ok){var e=$(id);if(e){e.innerHTML='<span class="'+(ok?'ok':'er')+'">'+esc(text)+'</span>';}}

// 安装 / 升级时面板自己会被应用中心停掉再拉起，页面这两三秒到几分钟里所有
// 请求都失败。以前一失败就写死一句红字「无法连接面板服务」，面板回来以后也
// 不重试——真机反馈：装完页面一直停在「桌面已关闭 / 无图形会话 / 无法连接
// 面板服务」，其实桌面早就起来了，得手动刷新才看得到。
var panelOffline=false, panelOfflineSince=0, panelFailStreak=0, panelLastErr='';
function panelOfflineTick(err){
  var now=Date.now();
  panelFailStreak++;
  if(err){panelLastErr=(err&&(err.message||err))||'请求失败';}
  if(!panelOffline){panelOffline=true;panelOfflineSince=now;}
  var secs=Math.round((now-panelOfflineSince)/1000);
  var st=$('st');
  if(st){st.textContent='面板重启中';st.className='badge b-busy';}
  setIfChanged($('sess'),'等待面板恢复（已 '+secs+' 秒）',true);
  // 真机上踩过：面板确实回来了，页面却一直停在「重启中」——它只是每 2 秒
  // 重试，会话/缓存里那份旧页面拿到的还是旧响应，永远翻不回来。所以连着失败
  // 5 次（约 10 秒）就自己强制重载一次；同时把最近一次错误原文写出来，
  // 下次再出问题能直接看出是超时，还是拿到了一段非 JSON（例如网关的
  // invalid token 页）。
  if(panelFailStreak>=5&&panelFailStreak%5===0){
    try{
      var last=parseInt(sessionStorage.getItem('fnosTvReloadAt')||'0',10);
      if(!last||now-last>15000){
        sessionStorage.setItem('fnosTvReloadAt',String(now));
        location.reload();
        return;
      }
    }catch(e){ location.reload(); return; }
  }
  setIfChanged($('msg'),'<span class="ok">面板正在重启，恢复后本页会自动更新，不用手动刷新</span>'
    +(panelLastErr?'<br><span class="hint">最近一次错误：'+esc(panelLastErr)+'</span>':''),false);
}
function panelOnline(){
  panelFailStreak=0;panelLastErr='';
  if(!panelOffline)return;
  panelOffline=false;panelOfflineSince=0;
  setIfChanged($('msg'),'<span class="ok">面板已恢复连接</span>',false);
}

function refresh(){
  fetch('/api/status',{credentials:'same-origin'}).then(function(r){
    return r.json();}).then(function(s){
    if(s.auth_required){location.href=(window._ftvP||function(u){return u})('/login');return;}
    panelOnline();
    // 这一段整块兜住异常：以前只因为页面里少了一个元素（历史遗留的
    // 环境状态小字 curDe 早被模板删掉，JS 还在给它赋值），每次 /api/status
    // 成功都在这里抛 TypeError，被末尾的 catch 当成「连不上面板」，于是面板
    // 明明好好的，页面却每一轮都闪回「面板重启中」——真机截图就是这么来的。
    try{
    PM=!!s.package_mode;
    document.body.classList.toggle('pkg',PM);
    var st=$('st');
    var LST={'active':'桌面运行中','inactive':'桌面已关闭',
             'deactivating':'正在关闭（卡住）','activating':'正在开启',
             'failed':'启动失败','unknown':'状态未知'};
    if(PM){
      st.textContent=s.desktop_running?'桌面运行中':(s.desktop_starting?'桌面启动中':'桌面已关闭');
      st.className='badge '+(s.desktop_running?'b-on':(s.desktop_starting?'b-busy':'b-off'));
      $('auto').textContent=s.autostart_enabled?'开机自启：开':'开机自启：关';
      $('auto').className='badge '+(s.autostart_enabled?'b-on':'b-off');
      $('tgt').textContent='运行方式：包用户 '+(s.desktop_user||'fnos-desktop')+
        '（uid '+(s.desktop_uid||'-')+'）· cage + XWayland';
      $('sess').textContent=s.desktop_running?
        ((s.desktop_user||'fnos-desktop')+'（包用户沙箱）'):
        (s.desktop_starting?'桌面启动中…':'桌面未运行');
    }else{
      st.textContent=LST[s.lightdm_state]||(s.lightdm_active?'桌面运行中':'桌面已关闭');
      st.className='badge '+(s.lightdm_active?'b-on':(s.lightdm_state==='deactivating'?'b-busy':'b-off'));
      var a=$('auto');
      a.textContent=s.lightdm_enabled?'开机自启：开':'开机自启：关';
      a.className='badge '+(s.lightdm_enabled?'b-on':'b-off');
      $('tgt').textContent='默认启动目标：'+(s.default_target||'-');
      $('sess').textContent=(s.sessions&&s.sessions.length)?
        s.sessions.map(function(x){return x.user+' (uid '+x.uid+')';}).join('、'):'无图形会话';
    }
    var w=[];
    if(s.panel_must_change===true) w.push('面板仍在用安装时的默认密码（admin / 123456789），打开面板首页会要求先改密码');
    if(!PM && s.systemd_ok===false) w.push('系统管理接口(systemd)无响应，无法执行启停操作，请重启 NAS 恢复');
    if(PM && !s.desktop_running && s.desktop_error && s.desktop_error!=='桌面启动中' &&
       !s.desktop_starting) w.push('桌面启动失败：'+s.desktop_error);
    if(s.stop_issue) w.push(s.stop_issue);
    if(!PM && !s.de_ready) w.push('所选桌面环境（'+s.de_label+'）尚未装齐');
    if(s.tv_launcher_ready===false) w.push(PM?
      '桌面运行文件未部署：请点「开始安装 / 补装」重新部署当前应用包':
      'fnos TV 启动器未部署：请点「开始安装 / 补装」，部署 /usr/local/bin/fnos-tv-launcher 与会话入口');
    if(!PM && s.de_mismatch){var curName=s.running_de;
      SW.forEach(function(x){if(x[0]===s.running_de)curName=x[1];});
      w.push('当前登录的是「'+curName+'」，但面板配置是「'+s.de_label+'」。注销后在登录界面选择对应会话，或点一键切换对齐');}
    if(!PM && s.de_session===false) w.push('桌面环境（'+s.de_label+'）缺少登录会话入口（'+
      (s.de_session_file||'未知')+
      '），现在登录会报「未能载入安全会话 / 未能确定安全会话名称」。请点「开始安装 / 补装」修复');
    if(!PM && s.de_files_missing&&s.de_files_missing.length)
      w.push('桌面关键文件在磁盘上缺失（'+s.de_files_missing.join('、')+
      '）。系统虽记录为已安装，但文件已不存在，此时登录必定失败。'+
      '请点「开始安装 / 补装」自动重装修复');
    if(!PM && s.session_runtime_missing&&s.session_runtime_missing.length)
      w.push('桌面会话缺少运行依赖：'+s.session_runtime_missing.join('、')+
      '，会导致 xfce4-session 启动失败并最终「未能载入安全会话」。'+
      '请点「开始安装 / 补装」修复');
    if(!PM && s.lightdm_pullers&&s.lightdm_pullers.length)
      w.push('以下服务依赖并会拉起桌面：'+s.lightdm_pullers.join('、')+
             '（桌面关不掉时开启上方「依赖服务」开关）');
    if(!s.audio_ready) w.push('桌面声音组件未就绪');
    // 声音这块要区分「没装」和「装了但没声」。实测 fnOS 上 pulseaudio 装好了
    // 却起不来，pactl 连不上，桌面里一点声音都没有——只显示一个音量图标
    // 会让用户以为「声音装好了」，实际是完全没输出。
    if(s.audio_state){
      var a=s.audio_state;
      if(!a.running) w.push('声音服务未运行：'+(a.note||'')+
        '。点「开始安装 / 补装」可自动修复');
      else if(a.sinks&&a.sinks.length===0)
        w.push('声音服务在运行但没有输出设备：'+(a.note||''));
    }
    if(s.deps&&s.deps.ok===false&&s.deps.missing&&s.deps.missing.length)
      w.push('缺少必要依赖：'+s.deps.missing.join('、')+
        '，对应功能不可用（请重新安装当前应用包修复）');
    renderAudio(s.audio_state||{});
    // 驱动是「静默坏」的典型：播放器不报错，只是悄悄改用软解。必须在这里
    // 主动提示，否则用户永远只会觉得「这台 NAS 播 1080p 有点卡」。
    if(s.hw_last&&s.hw_last.video&&s.hw_last.video.ok===false){
      if(s.hw_last.video.software_only)
        w.push('视频解码：'+s.hw_last.video.reason);
      else
        w.push('视频硬解不可用：'+s.hw_last.video.reason+
          '。见下方「视频 / 音频驱动」，点「检测并安装驱动」可自动修复');
    }
    if(s.hw_last&&s.hw_last.audio&&s.hw_last.audio.ok===false)
      w.push('音频驱动异常：'+s.hw_last.audio.reason);
    if(!PM && s.conf.root_login==='1'&&!s.root_has_password) w.push('已允许 root 登录但 root 未设置密码，登录会失败');
    if(!PM && !s.locale_ok) w.push('zh_CN.UTF-8 locale 未生成');
    if(!PM && s.home_ok===false) w.push('登录用户「'+(s.conf.user||'未设置')+
      '」的家目录不属于他本人，lightdm 无法写入 ~/.Xauthority，'+
      '会导致「登录后黑屏弹回登录界面」。请点「开始安装 / 补装」自动修复');
    if(!PM && s.apt_issue&&s.apt_issue.length)
      w.push('上次安装失败原因：'+s.apt_issue.join(' '));
    setIfChanged($('warn'),w.length?('<div class="warn">提示：'+w.map(esc).join('；')+'</div>'):'',false);
    // 运维监控告警条/历史（monitor 以 root 跑，经公开摘要文件提供给面板）
    var om=s.ops_monitor||{};
    var oa='';
    if(om.alerts_active&&om.alerts_active.length){
      oa='<div class="warn" style="background:#fdecea;border-color:#f5c2c0"><b>当前告警：</b>'+
        om.alerts_active.map(esc).join('、')+'（最近检测 '+esc(om.time||'')+'）</div>';
    }else if(om.ts){
      oa='<div class="hint" style="color:#1a8f4a">本地监控正常（最近检测 '+esc(om.time||'')+'）</div>';
    }
    if(om.maintenance&&om.maintenance.active)
      oa+='<div class="hint">维护窗口：'+esc((om.maintenance.info||{}).reason||'进行中')+'（期间抑制预期重启告警）</div>';
    setIfChanged($('opsAlert'),oa,false);
    var hist=[];
    if(om.ts){
      var cnt=om.counters||{};
      hist.push('版本 '+(om.version||'-')+'，累计告警 '+(cnt.alerts_total||0)+
        '，恢复 '+(cnt.recoveries_total||0)+'，launcher 重启 '+(cnt.launcher_restarts_total||0)+
        '，语音失败 '+(cnt.voice_failures_total||0)+'，安装失败 '+(cnt.install_failed_total||0)+
        '，会话丢失 '+(cnt.session_lost_total||0));
      (om.recent_alerts||[]).slice(-8).reverse().forEach(function(e){
        hist.push((e.time||'')+' ['+((e.kind==='alert')?'告警':(e.kind==='recovery'?'恢复':(e.kind==='rollback'?'回滚':'事件')))+'] '+
          (e.severity||'')+' '+(e.title||e.rule||'')+'：'+(e.message||''));
      });
      if(om.webhook&&om.webhook.last&&om.webhook.last.last_ts)
        hist.push('Webhook 最近发送：'+(om.webhook.last.last_ok?'成功':'失败 '+(om.webhook.last.last_error||'')));
    }
    var steps=s.install_steps||[];
    if(steps.length){
      hist.push(''); hist.push('最近安装/升级步骤：');
      steps.slice(-8).forEach(function(x){
        hist.push((x.time||'')+' ['+(x.ok?'OK':'FAIL')+'] '+(x.stage||'')+' / '+(x.step||'')+
          (x.detail?(' — '+x.detail):''));
      });
    }
    setIfChanged($('opsHist'),hist.length?hist.join('\\n'):'-',true);

    var t;
    var audioTxt=(s.audio_ready?'PulseAudio 已就绪':'未就绪（缺 PulseAudio 或未配置完成）')+
      (s.audio_sinks&&s.audio_sinks.length?('，输出设备 '+s.audio_sinks.length+' 个'):'');
    var depsTxt=!s.deps?'未检测':(s.deps.ok?(s.deps.soft&&s.deps.soft.length?('硬依赖已就绪（软依赖缺 '+s.deps.soft.length+' 项，有降级路径）'):'硬依赖已就绪'):('缺少 '+s.deps.missing.join('、')));
    if(PM){
      t=[['运行方式','包用户 '+(s.desktop_user||'fnos-desktop')+'（uid '+(s.desktop_uid||'-')+
          '）· cage + XWayland'],
        ['桌面状态',s.desktop_running?'运行中':'已关闭'],
        ['开机自启',s.autostart_enabled?'已开启':'已关闭'],
        ['桌面声音',audioTxt],
        ['运行时依赖',depsTxt],
        ['应用版本',s.version]];
    }else{
      var deTxt=s.de_label+(s.de_ready?'（已就绪）':'（未装齐）');
      if(s.de_files_missing&&s.de_files_missing.length)
        deTxt=s.de_label+'（文件缺失 '+s.de_files_missing.length+' 项，无法登录）';
      t=[['桌面环境',deTxt],
        ['X 与 LightDM',s.base_ready?'已就绪':'未安装'],
        ['开机自启',s.lightdm_enabled?'已开启':'已关闭'],
        ['桌面声音',audioTxt],
        ['运行时依赖',depsTxt],
        ['依赖服务的服务',(s.lightdm_pullers&&s.lightdm_pullers.length)?s.lightdm_pullers.join('、'):'无'],
        ['默认启动目标',s.default_target||'-'],
        ['图形会话',(s.sessions&&s.sessions.length)?s.sessions.map(function(x){return x.user;}).join('、'):'无'],
        ['应用版本',s.version]];
    }
    setIfChanged($('tbl'),t.map(function(r){return '<tr><td>'+esc(r[0])+'</td><td>'+esc(r[1])+'</td></tr>';}).join(''),false);

    var ops=s.ops||{};
    if(ops.action&&!ops.running&&ops.ok===false){
      msg('msg',ops.action==='stop'?'桌面未能关闭：':'桌面未能开启：'+ops.error,false);
    }else if(ops.action&&!ops.running&&ops.ok===true){
      msg('msg',ops.action==='stop'?'桌面已关闭':'桌面已开启',true);
    }
    setDesktopRunning(!!s.desktop_running);
    if(ops.running){doing(true);}else{doing(false);}

    var ins=s.install||{};
    $('barfill').style.width=(ins.progress||0)+'%';
    $('pct').textContent=(ins.progress||0)+'% '+(ins.step||'');
    setIfChanged($('log'),s.log||'-',true);
    if(ins.state==='running'){$('btnInstall').disabled=true;}
    else $('btnInstall').disabled=false;
    if(ins.state==='running'&&!ops.running&&!panelOffline&&!$('msg').textContent)
      msg('msg','正在安装：桌面会在安装完成后自动启动',true);
    if(ins.state==='done'&&$('msg').textContent.indexOf('正在启动安装任务')>=0)
      msg('msg','安装完成（100%），桌面正在接管显示器',true);
    }catch(err){
      console.error('refresh:',err);
      setIfChanged($('warn'),'<div class="warn">页面渲染报错（面板本身是好的）：'+esc(err&&err.message||err)+'</div>',false);
    }
    }).catch(function(e){panelOfflineTick(e);});
}

function loadConf(){
  fetch('/api/config',{credentials:'same-origin'}).then(function(r){return r.json();})
  .then(function(c){
    if(c.auth_required){location.href=(window._ftvP||function(u){return u})('/login');return;}
    $('user').value=c.user||'';
    $('audio').checked=c.audio==='1';$('rootlogin').checked=c.root_login==='1';
    $('autostart').checked=c.autostart==='1';
    // 息屏时间：配置值可能不在预设选项里（手工改过 conf），先补一个选项再选上，
    // 否则 select 会变成空白，用户以为没存住。
    if($('idleSec')){
      var iv=String(c.screen_idle_sec==null?'600':c.screen_idle_sec), sel=$('idleSec');
      if(!Array.prototype.some.call(sel.options,function(o){return o.value===iv;})){
        var op=document.createElement('option');op.value=iv;op.text=iv+' 秒';sel.add(op);
      }
      sel.value=iv;
    }
    // NAS 账号/密码必须回填：以前完全没回填，保存完再刷新表单是空的，
    // 用户根本看不出到底存没存进去（现象就是「我明明存了，怎么还是打不开应用」）。
    // 账号是用户名，可以明文回填；密码服务端只告诉我们「有没有」，不回传明文。
    if($('nasUser')) $('nasUser').value=c.nas_user||'';
    if($('nasPass')) $('nasPass').placeholder=c.nas_pass_set?'已保存，留空=不修改':'尚未保存';
    if($('opsWebhook')){
      $('opsWebhook').value='';
      $('opsWebhook').placeholder=c.ops_webhook_url_set?'已保存（含密钥），留空=不修改':'https://…（留空=仅本地告警）';
      $('opsWebhookClear').checked=false;
    }
    if($('opsAutoRb')) $('opsAutoRb').checked=c.ops_auto_rollback==='1';
    if($('opsAutoRbConfirm')) $('opsAutoRbConfirm').checked=c.ops_auto_rollback_confirm==='1';
    applyNasState(c.nas_user||'',!!c.nas_pass_set);
    // 依赖服务开关同样要从配置回填：此前只在保存时收集、加载时不回填，
    // 导致复选框恒为未勾选，点一次「保存配置」就把已开启的设置覆盖成 0。
    $('stopdeps').checked=c.stop_deps==='1';});
}

function applyNasState(user,hasPass){
  var el=$('nasState');
  if(!el) return;
  if(!user&&!hasPass){
    el.textContent='尚未保存相册账号密码：相册无法自动登录。';
    el.style.color='#c4342b';
  }else if(user&&!hasPass){
    el.textContent='已保存账号 '+user+'，但没有保存密码：请把密码一起填上再保存。';
    el.style.color='#c4342b';
  }else if(user){
    el.textContent='已保存账号：'+user+'（密码已保存，仅相册使用）';
    el.style.color='#1a8f4a';
  }else{
    el.textContent='已保存密码，但没有账号：请把账号一起填上再保存。';
    el.style.color='#c4342b';
  }
}
function collect(){return {de:'tv',user:$('user').value.trim(),
  audio:$('audio').checked,root_login:$('rootlogin').checked,
  autostart:$('autostart').checked,stop_deps:$('stopdeps').checked,
  ops_webhook_url:($('opsWebhook')||{value:''}).value.trim(),
  ops_webhook_clear:!!($('opsWebhookClear')&&$('opsWebhookClear').checked),
  ops_auto_rollback:!!($('opsAutoRb')&&$('opsAutoRb').checked),
  ops_auto_rollback_confirm:!!($('opsAutoRbConfirm')&&$('opsAutoRbConfirm').checked),
  screen_idle_sec:($('idleSec')||{value:'600'}).value};}

var desktopRunning=false,desktopBusy=false;
function renderDesktopBtn(){
  var b=$('btnDesktop');if(!b)return;
  b.disabled=desktopBusy;
  b.textContent=desktopRunning?'关闭桌面':'开启桌面';
  b.className=desktopRunning?'ghost':'';
}
function doing(on){desktopBusy=!!on;renderDesktopBtn();}
function setDesktopRunning(on){desktopRunning=!!on;renderDesktopBtn();}
$('btnDesktop').onclick=function(){
  if(desktopBusy)return;
  var action=desktopRunning?'stop':'start';
  msg('msg',action==='start'?'正在开启桌面，请稍候（最长约 2 分钟）...':'正在关闭桌面，请稍候（最长约 2 分钟）...',true);
  doing(true);
  post('/api/desktop',{action:action},function(r){
    if(!r.ok){msg('msg',r.error,r.ok);doing(false);}
    setTimeout(refresh,1200);});};
$('btnAuto').onclick=function(){post('/api/autostart',{},function(r){
  msg('msg',r.ok?'开机自启已切换为 '+r.enabled:(r.error),r.ok);setTimeout(refresh,800);});};
// ---- 电视桌面应用：首页固定 5 格 + 全部应用（第二页）----
var tvApps=[], tvHome=[], tvInstalled=[];
function tvInstByName(n){for(var i=0;i<tvInstalled.length;i++){if(tvInstalled[i].name===n)return tvInstalled[i];}return null;}
function tvInHome(n){return tvHome.indexOf(n)>=0;}
function renderHome(){
  var tb=$('homeSlots'); if(!tb) return; tb.innerHTML='';
  for(var i=0;i<5;i++){
    var tr=document.createElement('tr');
    var td1=document.createElement('td'); td1.textContent='格子 '+(i+1); tr.appendChild(td1);
    var td2=document.createElement('td');
    var sel=document.createElement('select'); sel.style.minWidth='200px';
    var o0=document.createElement('option'); o0.value=''; o0.textContent='（空）'; sel.appendChild(o0);
    tvApps.forEach(function(a){
      var o=document.createElement('option'); o.value=a.name;
      o.textContent=a.name+(a.available===false?'（未安装）':'');
      if(tvHome[i]===a.name) o.selected=true;
      sel.appendChild(o);
    });
    (function(idx){
      sel.onchange=function(){
        var nv=this.value||'', old=tvHome[idx]||'';
        // 选到一个已经占着别的格子的应用 → 两个格子对调，而不是产生重复
        // （后端会去重，重复会导致首页少一格）
        if(nv){
          for(var j=0;j<tvHome.length;j++){
            if(j!==idx && tvHome[j]===nv){ tvHome[j]=old; break; }
          }
        }
        tvHome[idx]=nv;
        renderHome(); renderList(); tvAutoSave();
      };
    })(i);
    td2.appendChild(sel); tr.appendChild(td2);
    tb.appendChild(tr);
  }
}
// ---- 音频输出：自动 / 手动指定 ----
// 手动值存在服务端 audio.json，桌面那边（ensure_audio）每轮巡检都读同一份，
// 所以这里切完不用管后续，插拔也不会被自动规则抢回去。
function auLabel(d){
  // 给人看的名，不是 PAC 里那串名字：用户只关心「走 HDMI 还是 3.5mm」
  var n=(d.name||'').toLowerCase(), s=d.desc||d.name||'', p=(d.props||{});
  var prof=((p['device.profile.name']||'')+'').toLowerCase();
  var bus=((p['device.bus']||'')+'').toLowerCase();
  var icon=((p['device.icon_name']||'')+'').toLowerCase();
  if(n.indexOf('echo-cancel')>=0) return '回声消除（虚拟，别选）';
  if(n.indexOf('pcspkr')>=0||n.indexOf('snd_pcsp')>=0) return '机箱蜂鸣器';
  if(prof.indexOf('hdmi')>=0||n.indexOf('hdmi')>=0) return 'HDMI 输出（显示器/电视）';
  if(bus==='usb'||icon==='audio-card-usb'||n.indexOf('usb')>=0) return 'USB 声卡';
  if(bus==='bluetooth'||icon==='audio-card-bluetooth'||n.indexOf('bluez')>=0) return '蓝牙音频';
  if(prof.indexOf('analog')>=0||n.indexOf('analog')>=0) return '3.5mm 模拟输出（耳机/音箱）';
  return s.length>22?(s.slice(0,22)+'…'):s;
}
function auSet(sink){
  msg('auMsg', sink ? '正在切换…' : '正在恢复自动…', true);
  post('/api/audio/sink',{sink:sink},function(r){
    if(r.ok){
      msg('auMsg', sink?('已切到该输出，正在生效'):'已恢复自动选择', true);
      setTimeout(refresh, 800);
    }else{
      msg('auMsg', r.error||'切换失败', false);
    }
  });
}
function renderAudio(a){
  var box=$('auList'); if(!box) return;
  a=a||{};
  var detail=a.sink_detail||[], cur=a.default_sink||'', manual=a.manual_sink||'';
  var curItem=null;
  for(var i=0;i<detail.length;i++){ if(detail[i].name===cur) curItem=detail[i]; }
  var lbl=$('auCur');
  if(lbl){
    lbl.textContent = a.running ? (curItem?auLabel(curItem):(cur||'未设置')) : '声音服务未运行';
    lbl.className='badge '+((a.running&&cur)?'b-on':'b-off');
  }
  var tip=$('auAutoTip');
  if(tip) tip.textContent = manual ? '手动指定中' : '自动（按优先级）';
  var rows=[];
  rows.push('<div class="row" style="margin-bottom:6px"><label style="min-width:auto">模式</label>'+
    '<span class="hint" style="margin:0">'+
      (manual?'手动：'+(manual===cur?'':'（已指定，等设备接上）'):'自动：3.5mm 插着 &gt; HDMI &gt; 其他可用输出')+
    '</span>'+
    (manual?'<button class="ghost" data-s="" onclick="auSet(this.dataset.s)">恢复自动</button>':'')+'</div>');
  if(!detail.length){
    rows.push('<div class="hint">没有识别到输出设备（声音服务没在跑或声卡未接）</div>');
  }
  rows.push('<div class="au-list">');
  detail.forEach(function(d){
    var isCur=(d.name===cur), isMan=(d.name===manual), tags=[];
    if(isMan) tags.push('已手动指定');
    if(isCur) tags.push('正在用');
    if(d.available===false) tags.push('端口没接设备');
    if(d.junk) tags.push('别选');
    tags.push('音量 '+(d.volume==null?0:d.volume)+'%');
    if(d.mute) tags.push('已静音');
    rows.push('<div class="au-item">'+
      '<div class="au-main">'+
        '<div class="au-name">'+(isCur?'● ':'')+esc(auLabel(d))+'</div>'+
        '<div class="au-sub">'+esc(d.name)+'</div>'+
      '</div>'+
      '<span class="au-tags">'+esc(tags.join(' · '))+'</span>'+
      (isMan?'<button class="ghost" disabled>已手动</button>'
        :(d.junk?'<button class="ghost" disabled>不能选</button>'
          :'<button data-s="'+esc(d.name)+'" onclick="auSet(this.dataset.s)">'+
           (isCur?'锁定为手动':'设为输出')+'</button>'))+
      '</div>');
  });
  rows.push('</div>');
  setIfChanged(box, rows.join(''), false);
}

function renderList(){
  var tb=$('listApps'); if(!tb) return; tb.innerHTML='';
  if(!tvApps.length){
    var tr=document.createElement('tr'); var td=document.createElement('td');
    td.textContent='（还没有应用，从下面选一个加入）'; tr.appendChild(td); tb.appendChild(tr);
    return;
  }
  tvApps.forEach(function(a,i){
    var tr=document.createElement('tr');
    var td1=document.createElement('td'); td1.textContent=a.name; tr.appendChild(td1);
    var td2=document.createElement('td'); td2.className='hint';
    td2.textContent = (a.type === 'native' ? '原生' : '') +
      (tvInHome(a.name) ? (a.type === 'native' ? ' / 首页' : '首页') : '') +
      (a.available === false ? ' · 应用未安装，桌面暂不显示' : '');
    tr.appendChild(td2);
    var td3=document.createElement('td');
    var del=document.createElement('button'); del.className='danger'; del.textContent='删除';
    (function(idx, nm){
      del.onclick=function(){
        tvHome=tvHome.map(function(n){return n===nm?'':n;});
        tvApps.splice(idx,1);
        renderHome(); renderList(); tvAutoSave();
      };
    })(i, a.name);
    td3.appendChild(del); tr.appendChild(td3);
    tb.appendChild(tr);
  });
}
function tvAddNative(name, cmd){
  name = (name || '').trim(); cmd = (cmd || '').trim();
  if(!name || !cmd) return;
  for(var i=0;i<tvApps.length;i++){ if(tvApps[i].name===name) return; }
  tvApps.push({name:name, type:'native', cmd:cmd});
  renderList(); tvAutoSave();
}
if($('natAdd')){
  $('natAdd').onclick=function(){
    tvAddNative($('natName').value, $('natCmd').value);
    if($('natName')) $('natName').value='';
    if($('natCmd')) $('natCmd').value='';
    if($('tvMsg')) msg('tvMsg','已加入列表，点「保存」生效',true);
  };
}
function tvAddByName(name){
  if(!name) return;
  for(var i=0;i<tvApps.length;i++){ if(tvApps[i].name===name) return; }
  var it=tvInstByName(name);
  if(!it) return;
  // 候选是原生应用时只拷 name 就会丢 type/cmd，后端 normalize 直接当废条丢掉，
  // 面板这边却显示「已加入」——真机加红果TV 就卡在这（2026-12-08）。
  var e={name:it.name, icon:it.icon||'', icon_src:it.icon_src||''};
  if(it.type==='native' && it.cmd){ e.type='native'; e.cmd=it.cmd; }
  else { e.url=it.url; }
  tvApps.push(e);
}
if($('tvAdd')) $('tvAdd').onclick=function(){
  var sel=$('addSel'); if(!sel) return;
  tvAddByName(sel.value); renderHome(); renderList();
};
var _tvSaveTimer=null;
function tvAutoSave(){
  if(_tvSaveTimer) clearTimeout(_tvSaveTimer);
  _tvSaveTimer=setTimeout(function(){ tvSave(true); }, 600);
}
function tvSave(silent){
  var home=tvHome.filter(function(n){return !!n;});
  // 防御：历史上闭包 bug 可能把数组写成 6 个，这里裁到 5 格
  home=home.slice(0,5);
  post('/api/tv-apps',{home:home,apps:tvApps},function(r){
    // 用服务端真正写进去的条数：以前显示的是本地数组长度，后端丢掉条目
    // （例如原生候选没了 cmd）时页面仍报「全部应用 7 个」，纯属假成功。
    var saved=(r && typeof r.count==='number')?r.count:tvApps.length;
    var drop=(r.ok && saved!==tvApps.length)?('（提交 '+tvApps.length+' 条，后端只收下 '+saved+' 条）'):'';
    var text=r.ok?('已保存：首页 '+home.length+' 个，全部应用 '+saved+' 个'+drop+(silent?'（电视 3 秒内自动刷新）':'')):(r.error||'保存失败');
    msg('tvMsg', text, r.ok);
    msg('homeMsg', text, r.ok);
  });
}
if($('tvAppSave')) $('tvAppSave').onclick=function(){ tvSave(false); };
if($('homeSave')) $('homeSave').onclick=function(){ tvSave(false); };
function loadInstalled(){
  return fetch('/api/installed-apps',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      if(!d||!d.ok) return;
      tvInstalled=d.apps||[];
      var sel=$('addSel'); if(!sel) return;
      sel.innerHTML='';
      var known={}; tvApps.forEach(function(a){known[a.name]=1;});
      tvInstalled.forEach(function(a){
        if(known[a.name]) return;
        var o=document.createElement('option'); o.value=a.name;
        o.textContent=a.name+(a.source?('（'+a.source+'）'):'');
        sel.appendChild(o);
      });
    });
}
function loadApps(){
  fetch('/api/tv-apps',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      if(!d||!d.ok) return;
      tvApps=d.apps||[];
      tvHome=(d.home||[]).slice(0,5);
      while(tvHome.length<5) tvHome.push('');
      renderHome(); renderList();
      return loadInstalled();
    });
}
function loadLive(){
  fetch('/api/live-source',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      if(!d||!d.ok) return;
      if($('liveSrc')) $('liveSrc').value=d.m3u||'';
      var st;
      if(!d.m3u){ st='未设置（电视上打开「直播」会提示输入源）'; }
      else { st='已保存：'+(d.channels||0)+' 个频道'+(d.updated?('，更新于 '+d.updated):''); }
      if($('liveState')) $('liveState').textContent=st;
    }).catch(function(){});
}
if($('liveSave')){
  $('liveSave').onclick=function(){
    msg('liveMsg','正在拉取校验…',true);
    post('/api/live-source',{m3u:($('liveSrc').value||'').trim()},function(r){
      msg('liveMsg', r.ok?('已保存：'+(r.channels||0)+' 个频道。电视上重新打开「直播」即生效'):r.error, r.ok);
      loadLive();
    });
  };
}
function loadVoice(){
  fetch('/api/voice',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      if(!d||!d.ok) return;
      if($('voiceOn')) $('voiceOn').checked=!!d.enabled;
      if($('voiceEngine')) $('voiceEngine').value=d.engine||'auto';
      if($('voiceUrl')) $('voiceUrl').value=d.http_url||'';
      if($('voiceModel')) $('voiceModel').value=d.http_model||'';
      if($('voiceLang')) $('voiceLang').value=d.http_language||'';
      if($('voiceCmd')) $('voiceCmd').value=d.command||'';
      if($('voiceVosk')) $('voiceVosk').value=d.vosk_model||'';
      if($('voiceDevice')) $('voiceDevice').value=d.device||'';
      if($('voiceThreshold')) $('voiceThreshold').value=String(d.threshold_db||-38);
      if($('voiceSilence')) $('voiceSilence').value=String(d.silence_ms||1200);
      if($('wakeOn')) $('wakeOn').checked=!!d.wake_enabled;
      if($('wakeWord')) $('wakeWord').value=d.wake_word||'';
      if($('wakeReply')) $('wakeReply').value=d.wake_reply||'';
      if($('wakeAec')) $('wakeAec').checked=d.aec!==false;
      if($('wakeState')) $('wakeState').textContent=d.wake_enabled
        ? ('监听中：说「'+(d.wake_word||'你好飞牛')+'」唤醒' + (d.wake_reply?('，回应「'+d.wake_reply+'」'):'，不回应'))
        : '已关闭';
      if($('voiceKey')) $('voiceKey').placeholder=d.api_key_set?'已保存，留空不修改':'留空 = 不修改';
      var st='未启用';
      if(d.enabled){
        var e=d.engine||'auto';
        var sense='本机 SenseVoice'+(d.sense_ready?'（已下载）':'（未下载）');
        if(e==='http'||(e==='auto'&&d.http_url)) st='HTTP 识别：'+(d.http_url||'未填地址');
        else if(e==='command'&&d.command) st='本机命令识别';
        else if(e==='sensevoice') st=sense;
        else if(e==='auto'&&d.sense_ready) st=sense;
        else if(e==='auto') st='语音指令未配置：请到「语音模型」下载 SenseVoice（Vosk 只用于唤醒）';
        else if(e==='vosk'&&d.vosk_model) st='Vosk 本地模型（仅排障，单句约 7 秒）';
        else st='还没配识别引擎（按语音键会提示未配置）';
      }
      if($('voiceState')) $('voiceState').textContent=st;
      if($('voiceKey')) $('voiceKey').value='';
    }).catch(function(){});
}
function vmMb(n){
  n=Number(n)||0;
  return n>=1024 ? (n/1024).toFixed(1)+'GB' : Math.round(n)+'MB';
}
var VM_TIMER=null, VM_LAST_STATE='';
function vmEngineName(e){
  return ({'http':'HTTP 接口','command':'本机命令','vosk':'Vosk',
    'sensevoice':'SenseVoice','auto':'自动','mock':'联调',
    'none':'未配置'})[e]||(e||'-');
}

function vmRender(d){
  var items=d.items||[], html='';
  items.forEach(function(it){
    var tags=[], acts='';
    if(it.in_use) tags.push('<span class="badge" style="background:#2b7de9">当前使用</span>');
    if(it.installed){
      if(it.resident) tags.push('<span class="badge b-on">常驻内存</span>');
      else tags.push('<span class="badge b-off">未常驻内存</span>');
      if(it.id==='vosk'&&it.resident_by==='wake'&&!it.in_use) tags.push('<span class="badge b-busy">唤醒监听</span>');
      if(!it.verified) tags.push('<span class="badge b-busy">待校验</span>');
    }else{
      tags.push('<span class="badge b-off">未安装</span>');
    }
    if(it.id==='vosk'){
      if(!it.installed) acts+='<button onclick="vmDownload(&#39;vosk&#39;)">重试下载 '+vmMb(it.download_mb)+'</button>';
      else if(d.engine!=='vosk') acts+='<button class="ghost" onclick="vmUse(&#39;vosk&#39;)">切到 Vosk</button>';
    }else{
      if(!it.installed){
        acts+='<button onclick="vmDownload(&#39;sensevoice&#39;)">下载 '+vmMb(it.download_mb)+'</button>';
      }else{
        if(d.engine!=='sensevoice') acts+='<button onclick="vmUse(&#39;sensevoice&#39;)">切到 SenseVoice</button>';
        acts+='<button class="ghost" onclick="vmVerify(&#39;sensevoice&#39;)">重新校验</button>';
        acts+='<button class="ghost" onclick="vmDelete(&#39;sensevoice&#39;)">删除</button>';
      }
    }
    html+='<div style="border-bottom:1px solid #eee;padding:12px 0">'
      +'<div style="margin-bottom:8px"><b>'+esc(it.name)+'</b>'
      +' <span class="sub">'+vmMb(it.size_mb)+'</span></div>'
      +'<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">'
      +tags.join('')+'<span style="flex:1"></span>'+acts+'</div></div>';
  });
  var kw = d.keep_warm !== false;
  html+='<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px">'
       +'<span class="sub">当前使用：<b>'+esc(vmEngineName(d.effective))+'</b></span>'
       +'<span style="flex:1"></span>'
       +(kw ? '<button class="ghost" onclick="vmKeepWarm(false)">切到冷启动</button>'
            : '<button class="ghost" onclick="vmKeepWarm(true)">切到常驻内存</button>')
       +'</div>';
  if($('vmList')) $('vmList').innerHTML=html;
  if($('vmThreads')&&d.threads) $('vmThreads').value=String(d.threads);
}
function loadModels(){
  fetch('/api/voice-models',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      if(!d||!d.ok){ return; }
      vmRender(d);
      if(d.job&&d.job.running) vmPollStart();
    }).catch(function(){});
}
function vmAct(path,body){
  post(path,body||{},function(r){
    if(!r.ok){ msg('vmMsg', r.error||'操作失败', false); loadModels(); return; }
    msg('vmMsg','任务已开始…',true); loadModels(); vmPollStart();
  });
}
function vmDownload(id){
  if(id==='vosk'){
    if(!confirm('下载 Vosk 模型约 52MB？')) return;
  }else if(!confirm('下载 SenseVoice 约 253MB？下载期间语音指令暂不可用。')){ return; }
  vmAct('/api/voice-models/download',{id:id});
}
function vmVerify(id){ vmAct('/api/voice-models/verify',{id:id}); }
function vmDelete(id){
  if(!confirm('删除 SenseVoice 模型？')) return;
  vmAct('/api/voice-models/delete',{id:id});
}
function vmUse(engine){
  if(engine==='vosk'&&!confirm('切换到 Vosk？单句识别约 7 秒。')) return;
  vmAct('/api/voice-models/use',{engine:engine});
}
function vmKeepWarm(keep){
  post('/api/voice-models/keep-warm',{keep_warm:!!keep},function(r){
    if(!r||!r.ok){ msg('vmMsg',(r&&r.error)||'操作失败',false); loadModels(); return; }
    msg('vmMsg',keep?'已切到常驻内存':'已切到冷启动',true); loadModels();
  });
}
function vmPollStart(){
  if(VM_TIMER) return;
  vmPoll();
  VM_TIMER=setInterval(vmPoll,1000);
}
function vmPollStop(){ if(VM_TIMER){clearInterval(VM_TIMER);VM_TIMER=null;} }
function vmPoll(){
  fetch('/api/voice-models/progress',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      var j=(d&&d.job)||{};
      if(j.running){
        VM_LAST_STATE=j.state;
        if($('vmProgRow')) $('vmProgRow').style.display='flex';
        if($('vmBar')) $('vmBar').style.width=(j.pct||0)+'%';
        var sp=j.speed?((j.speed/1048576).toFixed(2)+' MB/s'):'';
        if($('vmPct')) $('vmPct').textContent=(j.pct||0)+'%　'+(j.step||'')+(sp?('　'+sp):'');
        return;
      }
      vmPollStop();
      if($('vmProgRow')) $('vmProgRow').style.display='none';
      if(j.state==='done'&&VM_LAST_STATE!=='done'){
        msg('vmMsg', j.step||'完成', true); loadModels(); loadVoice();
      }else if(j.state==='error'&&VM_LAST_STATE!=='error'){
        msg('vmMsg', j.error||'失败', false); loadModels();
      }else if(j.state==='cancelled'&&VM_LAST_STATE!=='cancelled'){
        msg('vmMsg','已取消', false); loadModels();
      }
      VM_LAST_STATE=j.state;
    }).catch(function(){});
}
if($('vmCancel')){
  $('vmCancel').onclick=function(){ post('/api/voice-models/cancel',{},function(){ loadModels(); }); };
}
if($('vmSaveThreads')){
  $('vmSaveThreads').onclick=function(){
    var n=parseInt($('vmThreads').value,10);
    if(!n||n<1||n>8){ msg('vmMsg','线程数要在 1~8 之间', false); return; }
    post('/api/voice',{sense_threads:n},function(r){
      msg('vmMsg', r.ok?'已保存，下一次识别生效':'保存失败：'+(r.error||''), r.ok);
    });
  };
}
if($('voiceSave')){
  $('voiceSave').onclick=function(){
    var body={enabled:!!$('voiceOn').checked, engine:$('voiceEngine').value,
      http_url:($('voiceUrl').value||'').trim(), http_model:($('voiceModel').value||'').trim(),
      http_language:($('voiceLang').value||'').trim(), command:($('voiceCmd').value||'').trim(),
      vosk_model:($('voiceVosk').value||'').trim(), device:($('voiceDevice').value||'').trim(),
      threshold_db:parseInt($('voiceThreshold').value,10), silence_ms:parseInt($('voiceSilence').value,10)};
    var key=($('voiceKey').value||'').trim();
    if(key) body.http_api_key=key;
    msg('voiceMsg','正在保存…',true);
    post('/api/voice',body,function(r){
      msg('voiceMsg', r.ok?'语音设置已保存，电视上按语音键即生效。':r.error, r.ok);
      if(r.ok) loadVoice();
    });
  };
}
if($('wakeSave')){
  $('wakeSave').onclick=function(){
    var body={wake_enabled:!!$('wakeOn').checked,
      wake_word:($('wakeWord').value||'').trim(),
      wake_reply:($('wakeReply').value||'').trim(),
      aec:!!$('wakeAec').checked};
    msg('wakeMsg','正在保存…',true);
    post('/api/voice',body,function(r){
      msg('wakeMsg', r.ok?'唤醒设置已保存，15 秒内电视端自动生效（不用重启桌面）。':r.error, r.ok);
      if(r.ok) loadVoice();
    });
  };
}
function dpFill(d){
  var cur=$('dpCur'), sel=$('dpMode');
  if(!d||!d.ok){
    if(cur){cur.className='badge b-off';cur.textContent=d&&d.error?d.error:'不可用';}
    if(sel) sel.innerHTML='';
    return;
  }
  var curTxt=(d.current?d.current:'-')+(d.rate?('@'+d.rate+'Hz'):'');
  if(cur){cur.className='badge b-on';cur.textContent=curTxt;}
  if($('dpAuto')) $('dpAuto').textContent='自动会选：'+(d.auto||'（无合适档位）')+'　输出 '+d.output;
  if(!sel) return;
  var opts=[['auto','自动（推荐）']];
  (d.modes||[]).forEach(function(m){
    if(!m.wide) return;                       // 4:3 档位不列，选了会变形
    var rs=(m.rates||[]).filter(function(h){return h>=50;});
    if(!rs.length) rs=m.rates||[];
    rs.forEach(function(h){opts.push([m.res+'@'+h, m.res+' @ '+h+'Hz']);});
  });
  opts.push(['off','不调整（保持当前）']);
  var keep=d.want||'auto';
  var html='';
  var hit=false;
  opts.forEach(function(o){
    var selAttr='';
    if(String(o[0])===String(keep)){selAttr=' selected';hit=true;}
    html+='<option value="'+esc(o[0])+'"'+selAttr+'>'+esc(o[1])+'</option>';
  });
  if(!hit) html='<option value="'+esc(keep)+'">当前设置：'+esc(keep)+'</option>'+html;
  sel.innerHTML=html;
}
function loadDisplay(){
  fetch('/api/display',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(dpFill).catch(function(){});
}
if($('dpSave')){
  $('dpSave').onclick=function(){
    var v=$('dpMode')?$('dpMode').value:'auto';
    msg('dpMsg','正在切换…',true);
    post('/api/display',{mode:v},function(r){
      if(!r.ok){ msg('dpMsg', r.error||'切换失败', false); return; }
      dpFill(r);
      if(r.warn){ msg('dpMsg', r.warn, false); return; }
      msg('dpMsg','已切到 '+(r.current||'?')+(r.rate?('@'+r.rate+'Hz'):'')+'，下次启动桌面仍按这个设置。',true);
    });
  };
}
// ---------------- 插件 ----------------
function plState(st){
  var box=$('plList'); if(!box) return;
  if(!st || !st.ok){
    box.innerHTML='<div class="warn">'+(st&&st.error?esc(st.error):'插件不可用')+'</div>';
    return;
  }
  var ps=st.plugins||[];
  // 2.7.83：没有插件隔离（bwrap）就不允许启用/安装。这里把原因写在页面上，
  // 否则用户只会看到「已启用」的插件在电视上永远不出现。
  var warn='';
  if(st.sandbox && st.sandbox.ok===false){
    warn='<div class="warn">这台机器不支持插件隔离（'+
      esc(st.sandbox.reason||'bwrap 不可用')+
      '），插件已停用：启用和上传都会被拒绝。需要系统允许非特权用户命名空间（bwrap）。</div>';
  }
  if(!ps.length){
    box.innerHTML=warn+'<div class="hint">还没装插件</div>';
    return;
  }
  var html=warn+'<table style="width:100%;border-collapse:collapse">'+
    '<tr><th align="left">插件</th><th align="left">版本</th><th align="left">磁贴</th><th align="left">状态</th><th align="left">操作</th></tr>';
  ps.forEach(function(p){
    var sz=(p.size&&p.size.length===2)?(p.size[0]+'×'+p.size[1]):'1×1';
    // 宠物不占首页格子：别再显示「1×1 格」，不然面板看着像装了个坏磁贴
    var tile=(p.kind==='pet')?'桌面宠物 · 不占格':(sz+' 格 · '+p.layout);
    // 内置插件不给「卸载」：源码在包里，卸载下次升级又会被补回来，只会让
    // 面板和用户在「删了怎么又有了」上绕圈。要它不上桌面就「停用」。
    var ops='<button class="ghost" data-pl="'+(p.enabled?'disable':'enable')+'" data-id="'+esc(p.id)+'">'+
        (p.enabled?'停用':'启用')+'</button>';
    if(!p.builtin){
      ops+=' <button class="ghost" data-pl="uninstall" data-id="'+esc(p.id)+'">卸载</button>';
    }
    html+='<tr style="border-top:1px solid #2a3242">'+
      '<td><b>'+esc(p.name)+'</b>'+(p.builtin?' <span class="hint">内置</span>':'')+
        '<br><span class="hint">'+esc(p.desc||p.id)+'</span></td>'+
      '<td>'+esc(p.version||'-')+'</td>'+
      '<td>'+esc(tile)+(p.has_pages?'<br><span class="hint">带页面</span>':'')+'</td>'+
      '<td>'+(p.enabled?'<span class="ok">已启用</span>':'<span class="hint">已关闭</span>')+'</td>'+
      '<td>'+ops+'</td>'+
      '</tr>';
  });
  html+='</table>';
  box.innerHTML=html;
  var bs=box.querySelectorAll('button[data-pl]');
  for(var i=0;i<bs.length;i++){
    bs[i].onclick=function(){
      var act=this.getAttribute('data-pl'), id=this.getAttribute('data-id');
      if(act==='uninstall' && !confirm('确定卸载 '+id+'？')) return;
      msg('plMsg','正在'+({enable:'启用',disable:'停用',uninstall:'卸载'}[act]||act)+'…',true);
      post('/api/tv-plugins',{action:act,id:id},function(r){
        msg('plMsg', r.ok?('已'+({enable:'启用',disable:'停用',uninstall:'卸载'}[act]||act)):r.error, r.ok);
        if(r.ok && r.state) plState(r.state); else loadPlugins();
        if(r.ok) loadApps();
      });
    };
  }
}
function loadPlugins(){
  // 以前 catch 里什么都不做：接口一挂，列表就永远停在那句静态「读取中…」，
  // 用户分不清是没插件还是坏了（真机反馈过）。现在超时/失败都给可见文案。
  var box=$('plList');
  var settled=false;
  var timer=setTimeout(function(){
    if(settled) return;
    settled=true;
    if(box) box.innerHTML='<div class="warn">插件列表读取超时（8 秒没响应），刷新页面重试；仍不行看面板日志</div>';
  },8000);
  fetch('/api/tv-plugins',{credentials:'same-origin'}).then(function(r){
    if(!r.ok) throw new Error('HTTP '+r.status);
    return r.json();
  }).then(function(d){
    if(settled) return;
    settled=true; clearTimeout(timer); plState(d);
  }).catch(function(e){
    if(settled) return;
    settled=true; clearTimeout(timer);
    if(box) box.innerHTML='<div class="warn">插件列表读取失败：'+
      esc((e&&e.message)?e.message:e)+'</div>';
  });
}
if($('plUpload')){
  $('plUpload').onclick=function(){
    var f=$('plFile').files[0];
    if(!f){ msg('plMsg','先选一个插件包',false); return; }
    if(f.size>16*1024*1024){ msg('plMsg','包太大（上限 16MB）',false); return; }
    msg('plMsg','上传中：'+f.name+'（'+Math.round(f.size/1024)+' KB）',true);
    var ct=/\\.py$/i.test(f.name)?'application/octet-stream':'application/zip';
    fetch('/api/tv-plugins/upload',{method:'POST',credentials:'same-origin',
      headers:{'Content-Type':ct},body:f})
      .then(function(r){return r.json();})
      .then(function(r){
        msg('plMsg', r.ok?('安装成功'+(r.output?('：'+r.output):'')):('安装失败：'+(r.error||'')), r.ok);
        if(r.ok){ $('plFile').value=''; plState(r.state); loadApps(); }
      })
      .catch(function(e){ msg('plMsg','上传失败：'+e,false); });
  };
}

// ---------------- 首页 5×4 网格：拖动摆位置 ----------------
var LAYOUT=null;
function lyRender(st){
  var box=$('lyGrid'); if(!box) return;
  box.setAttribute('data-rendered','1');
  LAYOUT=st||null;
  if(!st||!st.ok){
    box.innerHTML='<div class="hint" style="padding:12px">'+(st&&st.error?esc(st.error):'布局不可用')+'</div>';
    return;
  }
  var cols=st.cols||5, rows=st.rows||4;
  var html='<div class="ly-cells">';
  for(var i=0;i<cols*rows;i++) html+='<div class="ly-cell"></div>';
  html+='</div>';
  box.innerHTML=html;
  (st.items||[]).forEach(function(it){ box.appendChild(lyTile(it,cols,rows)); });
}
function lyReset(){
  if(!confirm('把所有卡片恢复成默认排法？钉住的位置会全部清掉。')) return;
  msg('lyMsg','正在恢复默认布局…',true);
  post('/api/tv-layout',{reset:true},function(r){
    if(r.ok){
      msg('lyMsg','已恢复默认布局'+(r.cleared?('（清掉 '+r.cleared+' 个钉住的位置）'):'')+'，电视端 3 秒内跟随',true);
      lyRender(r.state);
    }else{
      msg('lyMsg',(r.error||'恢复失败'),false);
      lyRender(r.state||LAYOUT);
    }
  });
}
function lyTile(it,cols,rows){
  var d=document.createElement('div');
  d.className='ly-tile'+(it.type==='plugin'?' plugin':'');
  d.setAttribute('data-key',it.key);
  d.style.left=(it.pos[0]/cols*100)+'%';
  d.style.top=(it.pos[1]/rows*100)+'%';
  d.style.width=(it.size[0]/cols*100)+'%';
  d.style.height=(it.size[1]/rows*100)+'%';
  d.innerHTML='<div class="ly-in"><b>'+esc(it.name)+'</b><span>'+it.size[0]+'×'+it.size[1]+
    (it.type==='plugin'?' 格 · 插件':' 格')+'</span></div>';
  d.addEventListener('pointerdown',function(ev){ lyDrag(ev,d,it,cols,rows); });
  return d;
}
function lyDrag(ev,tile,it,cols,rows){
  if(ev.button!==undefined && ev.button!==0) return;
  ev.preventDefault();
  var box=$('lyGrid'), rect=box.getBoundingClientRect();
  var startX=ev.clientX, startY=ev.clientY, moved=false;
  var baseL=it.pos[0]/cols*100, baseT=it.pos[1]/rows*100;
  tile.classList.add('drag');
  try{ tile.setPointerCapture(ev.pointerId); }catch(e){}
  function onMove(e){
    if(Math.abs(e.clientX-startX)>3||Math.abs(e.clientY-startY)>3) moved=true;
    tile.style.left=(baseL+(e.clientX-startX)/rect.width*100)+'%';
    tile.style.top=(baseT+(e.clientY-startY)/rect.height*100)+'%';
  }
  function onUp(){
    tile.removeEventListener('pointermove',onMove);
    tile.removeEventListener('pointerup',onUp);
    tile.removeEventListener('pointercancel',onUp);
    tile.classList.remove('drag');
    var px=parseFloat(tile.style.left)/100*cols, py=parseFloat(tile.style.top)/100*rows;
    var nx=Math.max(0,Math.min(cols-it.size[0],Math.round(px)));
    var ny=Math.max(0,Math.min(rows-it.size[1],Math.round(py)));
    tile.style.left=(nx/cols*100)+'%'; tile.style.top=(ny/rows*100)+'%';
    if(!moved || (nx===it.pos[0]&&ny===it.pos[1])) return;
    msg('lyMsg','正在保存位置…',true);
    post('/api/tv-layout',{key:it.key,pos:[nx,ny]},function(r){
      if(r.ok){
        msg('lyMsg','已保存：'+it.name+' → 第 '+(ny+1)+' 排 第 '+(nx+1)+' 列（电视 3 秒内跟随）',true);
        lyRender(r.state);
      }else{
        msg('lyMsg',(r.error||'不能放在这里'),false);
        lyRender(r.state||LAYOUT);      // 回滚成服务端的真实位置
      }
    });
  }
  tile.addEventListener('pointermove',onMove);
  tile.addEventListener('pointerup',onUp);
  tile.addEventListener('pointercancel',onUp);
}
function loadLayout(){
  // 首次装机时面板可能先于应用清单就绪：/api/tv-layout 会老实回
  // {ok:true, items:[]}，既没 error 也没异常，所以以前既不重试也不报错——
  // 网格永远是 20 个空格子，用户以为「首页布局卡在读取中」（真机反馈过）。
  // 现在空数据也退避重试，最多 5 次；仍空就给明确文案，不再装作正常。
  var settled=false, tries=0, MAX=5;
  var timer=setTimeout(function(){
    if(settled) return;
    settled=true;
    lyRender({ok:false,error:'布局读取超时（8 秒没响应），请刷新页面；仍不行就看面板日志'});
  },8000);
  function done(st){ settled=true; clearTimeout(timer); lyRender(st); }
  function again(delay){
    if(settled) return;
    setTimeout(function(){ if(!settled) attempt(); }, delay);
  }
  function attempt(){
    tries++;
    fetch('/api/tv-layout',{credentials:'same-origin'}).then(function(r){
      if(!r.ok) throw new Error('HTTP '+r.status);
      return r.json();
    }).then(function(st){
      if(settled) return;
      if(st && st.ok && (st.items||[]).length){ done(st); return; }
      if(tries<MAX){ again(300*tries); return; }
      if(st && st.ok){
        done({ok:true,cols:st.cols,rows:st.rows,items:st.items||[]});
        msg('lyMsg','首页还是空的：应用清单没读到，点上面「恢复默认布局」重建一下',false);
        return;
      }
      done({ok:false,error:(st&&st.error)?st.error:'布局不可用'});
    }).catch(function(e){
      if(settled) return;
      if(tries<MAX){ again(300*tries); return; }
      done({ok:false,error:'布局读取失败：'+((e&&e.message)?e.message:e)});
    });
  }
  attempt();
}
loadLayout();
// 插件列表以前只在「启用/停用/上传插件之后」才拉一次，页面首次加载根本不调它，
// 于是 #plList 里那句静态占位「读取中…」永远是它自己的最后一句——接口明明
// 3 毫秒就回了 {ok:true,plugins:[]}，用户看到的却是一行转不完的字。
loadPlugins();

loadLive();
loadVoice();
loadDisplay();
loadModels();
loadApps();

$('btnPwdChange').onclick=function(){
  var oldv=$('pwdOld').value, n1=$('pwdNew').value, n2=$('pwdNew2').value;
  if(!oldv){msg('pwdMsg','请输入当前密码',false);return;}
  if(!n1){msg('pwdMsg','请输入新密码',false);return;}
  if(n1!==n2){msg('pwdMsg','两次输入的新密码不一致',false);return;}
  msg('pwdMsg','正在修改面板密码…',true);
  post('/api/panel/change-password',{old:oldv,new:n1},function(r){
    if(r&&r.ok){
      msg('pwdMsg','面板密码已修改，请使用新密码重新登录',true);
      $('pwdOld').value='';$('pwdNew').value='';$('pwdNew2').value='';
      setTimeout(function(){
        location.href=(window._ftvP||function(u){return u})('/login');
      },400);
    }else{
      msg('pwdMsg','修改失败：'+((r&&r.error)||'未知原因'),false);
    }
  });
};
$('btnSave').onclick=function(){
  // 顶部「保存配置」也把电视首页设置一起存：很多人只会按这个按钮
  try{ tvSave(true); }catch(e){}
  post('/api/config',collect(),function(r){
  msg('msg2',r.ok?'配置已保存。':r.error,r.ok);
  if(r.ok) loadConf();
  setTimeout(refresh,800);});};
if($('btnNasSave')) $('btnNasSave').onclick=function(){
  msg('nasMsg','正在保存相册设置…',true);
  post('/api/config',{
    nas_user:($('nasUser')||{value:''}).value.trim(),
    nas_pass:($('nasPass')||{value:''}).value
  },function(r){
    msg('nasMsg',r.ok?'相册设置已保存。':r.error,r.ok);
    if(r.ok){ if($('nasPass')) $('nasPass').value=''; loadConf(); }
  });};
$('btnInstall').onclick=function(){msg('msg2','正在启动安装任务...',true);
  post('/api/install',{},function(r){msg('msg2',r.ok?'安装任务已启动，可在下方日志查看进度':r.error,r.ok);
    setTimeout(refresh,800);});};
function loadDiag(){
  var st=$('diagState');
  fetch('/api/diag-log?lines=300',{credentials:'same-origin'})
    .then(function(r){return r.json();})
    .then(function(r){
      if(r.auth_required){location.href=(window._ftvP||function(u){return u})('/login');return;}
      var lines=r.lines||[];
      var text=lines.length?lines.join('\\n'):'暂无操作记录。执行面板操作后，这里会记录：操作内容、执行的命令/接口、成功或失败、失败原因、耗时和关键输出。';
      if(r.login_diag&&r.login_diag.length)
        text+='\\n\\n── 当前环境诊断 ──\\n'+r.login_diag.join('\\n');
      diagText=text;
      if($('diag').textContent!==text) $('diag').textContent=text;
      if(st) st.textContent=lines.length?('最近 '+lines.length+' 条 · '+(r.path||'')):'暂无记录';
      if(r.log) setIfChanged($('log'),r.log,true);
    }).catch(function(){
      if(st) st.textContent='读取失败';
      if($('diag').textContent==='-'||!diagText) $('diag').textContent='读取诊断日志失败，请检查面板服务是否运行';
    });
}
function copyDiagText(){
  var full=diagText||($('diag').textContent||'');
  var raw=($('log')&&$('log').textContent)?$('log').textContent:'';
  if(raw&&raw!=='-') full+='\\n\\n── 安装 / 面板原始日志 ──\\n'+raw;
  var done=function(ok){
    var st=$('diagState');
    if(st) st.textContent=ok?'已复制全部日志，可直接粘贴':'复制失败，请长按日志手动全选复制';
  };
  if(navigator.clipboard&&window.isSecureContext){
    navigator.clipboard.writeText(full).then(function(){done(true);},function(){done(false);});
    return;
  }
  try{
    var ta=document.createElement('textarea');
    ta.value=full; ta.style.position='fixed'; ta.style.left='-9999px';
    document.body.appendChild(ta); ta.focus(); ta.select();
    done(document.execCommand('copy'));
    document.body.removeChild(ta);
  }catch(e){done(false);}
}
$('btnDiag').onclick=function(){loadDiag();};
$('btnDiagCopy').onclick=function(){copyDiagText();};

// ---- 视频 / 音频驱动 ----
var HWBUSY=false;
function hwBadge(id,ok,txt){var e=$(id);if(!e)return;e.textContent=txt;
  e.className='badge '+(ok?'b-on':'b-off');}
function hwMB(n){return n?(n>1048576?(n/1048576).toFixed(1)+'MB':Math.round(n/1024)+'KB'):'';}
function hwRender(d){
  var v=d.video||{}, a=d.audio||{};
  hwBadge('hwv',!!v.ok,v.ok?'硬解正常':(v.software_only?'软件解码':'硬解不可用'));
  var fixBtn=$('hwFix'), rollBtn=$('hwRoll');
  if(fixBtn) fixBtn.style.display=v.software_only?'none':'';
  if(rollBtn) rollBtn.style.display=v.software_only?'none':'';
  hwBadge('hwa',!!a.ok,a.ok?'正常':'异常');
  if($('hwtime')) $('hwtime').textContent=d.ts?('检测于 '+(new Date(d.ts*1000)).toLocaleTimeString()+(d.cached?'（缓存）':'')):'';
  var used=null;
  (v.entrypoints||[]).forEach(function(x){if(x.used)used=x;});
  if(!used&&(v.entrypoints||[]).length) used=v.entrypoints[0];
  var drv='—';
  if(used){
    drv=used.name+'（'+hwMB(used.size)+'，入口点 '+
      ((used.entrypoints||[]).map(function(e){return '__vaDriverInit_'+e;}).join('、')||'无')+'）';
    if(used.compatible===false) drv+=' ← 与系统 libva 不兼容';
    else if(used.compatible===true) drv+=' ← 与系统 libva 兼容';
  } else if(v.driver) drv=v.driver.split('/').pop();
  var pk=[];
  Object.keys(v.pkgs||{}).forEach(function(k){pk.push(k+' '+v.pkgs[k]);});
  var tamper=(v.tampered||{})[v.pkg]||[];
  var pkgTxt=(pk.join('；')||'—');
  if(!v.software_only) pkgTxt+='；文件校验：'+(tamper.length?'被第三方替换':'与系统软件包一致');
  var audioTxt=(a.reason||'—')+((a.modules&&a.modules.length)?('（内核模块：'+a.modules.join('、')+'）'):'');
  var good=(v.backups||[]).filter(function(b){return b.tag==='ok'&&b.files_ok;});
  var bkTxt=good.length?(good.length+' 份，最近 '+good[0].time):'暂无（检测到正常时会自动建立）';
  var gpuTxt=(v.gpus||[]).map(function(g){
    var txt=g.label||g.name||g.card||'未知显卡';
    if(g.connected&&g.connected.length) txt+='（'+g.connected.join('、')+' 已连接）';
    else txt+='（未接显示器）';
    if(g.is_active) txt+=' ← 当前显示';
    return txt;
  }).join('；')||'—';
  var rows=[['显示输出',gpuTxt],[v.software_only?'视频解码':'视频硬解',v.reason||'—'],['驱动文件',drv],['驱动包',pkgTxt],
            ['音频驱动',audioTxt],['可用备份',bkTxt]];
  var working=v.working_gpu||{}, active=v.active_gpu||{};
  if(working.label&&active.label&&working.pci!==active.pci){
    rows.splice(1,0,['硬解显卡',working.label+'（回退到可用 GPU；显示仍由 '+active.label+' 输出）']);
  }
  setIfChanged($('hwtbl'),rows.map(function(r){
    return '<tr><td>'+esc(r[0])+'</td><td>'+esc(r[1])+'</td></tr>';}).join(''),false);
  // 失败时把 libva 的原话也贴出来：只说「初始化失败」等于让用户去猜。
  // 注意这里必须用**独立节点** #hwraw，不能和 #hwmsg 抢：hwLoad 里
  // hwRender 之后紧跟 hwAction，而 hwAction 会把「上一次操作结果」写进
  // #hwmsg——同节点的话，每次渲染失败证据都会被那条旧提示覆盖掉。
  var raw=$('hwraw');
  if(raw){
    if(!v.ok&&(v.key_lines||[]).length)
      raw.innerHTML='<div class="warn"><b>libva 报错：</b><br>'+
        v.key_lines.map(function(x){return esc(x);}).join('<br>')+'</div>';
    else setIfChanged(raw,'',false);
  }
}
function hwAction(st){
  if(!st) return;
  HWBUSY=!!st.running;
  ['hwFix','hwCheck','hwRoll'].forEach(function(id){var b=$(id);if(b)b.disabled=HWBUSY;});
  if($('hwop')) $('hwop').textContent=HWBUSY?
    ('正在'+(st.action==='install'?'检测并安装驱动':(st.action==='rollback'?'回滚驱动':'重新检测'))+'…'):'';
  if(!HWBUSY&&st.action&&st.msg){
    // 这条是「上一次操作的结果」，和上面的实时检测结论未必同一时刻（比如
    // 手动把驱动改坏之后，徽章已经变红，这条还留着上次修好的字样）。带上
    // 时间戳，它才读得出是历史记录，而不是「现在其实已经修好了」。
    var when=st.ts?('['+(new Date(st.ts*1000)).toLocaleTimeString()+'] '):'';
    msg('hwmsg',when+st.msg,st.ok===true);
  }
}
function hwLoad(force){
  fetch('/api/hw-drivers'+(force?'?force=1':''),{credentials:'same-origin'})
  .then(function(r){return r.json();}).then(function(d){
    if(d.auth_required){location.href=(window._ftvP||function(u){return u})('/login');return;}
    if(d.available===false){msg('hwmsg',d.error||'驱动检测模块未加载',false);return;}
    if(!d.ok){msg('hwmsg',d.error||'检测失败',false);return;}
    hwRender(d.hw||{}); hwAction(d.action||{});
  }).catch(function(){msg('hwmsg','无法读取驱动状态',false);});
}
function hwDo(action,ask){
  if(ask&&!confirm(ask)) return;
  msg('hwmsg','已提交，正在'+(action==='install'?'检测并安装驱动':(action==='rollback'?'回滚驱动':'重新检测'))+'…',true);
  post('/api/hw-drivers',{action:action,confirm:true},function(r){
    if(!r.ok){msg('hwmsg',r.error||'操作被拒绝',false);return;}
    setTimeout(function(){hwLoad(true);},1500);
  });
}
if($('hwCheck')) $('hwCheck').onclick=function(){hwLoad(true);};
if($('hwFix')) $('hwFix').onclick=function(){hwDo('install');};
if($('hwRoll')) $('hwRoll').onclick=function(){
  hwDo('rollback','回滚会用本地备份的驱动覆盖当前驱动文件（/usr/lib/.../dri 下）。确定继续？');};
hwLoad(true);
setInterval(function(){hwLoad(false);},6000);

// ---- AI 助手（外部 OpenAI 兼容接口）
var AIBUSY=false, AIHIST=[];
function aiPaint(){
  var box=$('aiLog'); if(!box) return;
  if(!AIHIST.length){
    box.innerHTML='<span class="hint">还没有对话</span>';
    return;
  }
  var h='';
  AIHIST.forEach(function(it){
    h+='<div class="q">'+esc(it.q)+'</div>';
    h+= it.a ? ('<div class="a">'+esc(it.a)+'</div>')
             : '<div class="a hint">思考中…</div>';
    if(it.meta) h+='<div class="meta">'+esc(it.meta)+'</div>';
  });
  box.innerHTML=h;
  box.scrollTop=box.scrollHeight;
}
var AISTATUS=null, AIPOLL=null;
function aiMode(){
  var m=$('aiMode'); return m?m.value:'default';
}
function aiModeToggle(){
  if($('aiCustom')) $('aiCustom').style.display=aiMode()==='custom'?'':'none';
  aiModeHint();
}
function aiModeHint(){
  var h=$('aiModeHint'); if(!h) return;
  var d=AISTATUS||{};
  if(aiMode()!=='default' || d.enabled===false){ h.textContent=''; return; }
  if(d.api_mode==='default' && d.default_model){
    h.textContent='当前：'+d.default_model+(d.default_ms?(' · '+d.default_ms+' ms'):'');
  }else if(d.api_mode==='default' && d.default_testing){
    h.textContent='正在测速选模型…';
  }else{
    h.textContent='';
  }
}
function aiFill(d){
  if(!d) return;
  if(d.auth_required){location.href=(window._ftvP||function(u){return u})('/login');return;}
  AISTATUS=d;
  var mode=d.api_mode||'default';
  if($('aiMode')) $('aiMode').value=mode;
  aiModeToggle();
  var b=$('aiSt'), note=$('aiNote');
  if(b){
    if(d.enabled===false){
      b.className='badge b-off'; b.textContent='已关闭';
      if(note) note.textContent='';
      if($('aiSend')) $('aiSend').disabled=true;
    }else if(d.configured){
      b.className='badge b-on'; b.textContent='就绪';
      if(note) note.textContent=(d.model||'—')+(mode==='default'?' · Kilo 网关':(d.base?(' · '+d.base):''));
      if($('aiSend')) $('aiSend').disabled=false;
    }else{
      b.className='badge b-off';
      b.textContent=(mode==='default'&&d.default_testing)?'测速中':'未配置';
      if(note) note.textContent=d.error||'';
      if($('aiSend')) $('aiSend').disabled=true;
    }
  }
  // 只在输入框还空着时回填，别把用户正在改的内容冲掉；自定义字段单独存。
  if($('aiBase') && !$('aiBase').value) $('aiBase').value=d.custom_base||'';
  if($('aiModel') && !$('aiModel').value) $('aiModel').value=d.custom_model||'';
  if($('aiPrompt') && !$('aiPrompt').value) $('aiPrompt').value=d.prompt||'';
  if($('aiEnabled')) $('aiEnabled').value=d.enabled===false?'0':'1';
  if($('aiSearchMode')) $('aiSearchMode').value=d.search_mode||(mode==='default'?'local':'server');
  if($('aiReasoning')) $('aiReasoning').value=d.reasoning||'off';
  if($('aiSearchEngine') && d.search_engine) $('aiSearchEngine').value=d.search_engine;
  if($('aiSearchBase') && !$('aiSearchBase').value) $('aiSearchBase').value=d.search_base||'';
  if($('aiCity') && !$('aiCity').value) $('aiCity').value=d.weather_city||'';
  if($('aiSearchKeyHint')) $('aiSearchKeyHint').textContent=d.has_search_key
    ? ('已保存 '+d.search_key+'（留空不改）') : '没填就用免 key 的 360 搜索';
  if($('aiKeyHint')) $('aiKeyHint').textContent=d.has_key
    ? ('已保存 '+d.key+'（留空不改）') : '尚未保存密钥（本地模型可留空）';
  if($('aiSend') && !d.configured) $('aiSend').disabled=true;
  if(AIPOLL){ clearTimeout(AIPOLL); AIPOLL=null; }
  if(mode==='default' && d.enabled!==false && !d.configured
     && (!d.default_tested_at || d.default_testing)){
    AIPOLL=setTimeout(aiLoad, 2000);
  }
}
function aiLoad(){
  fetch('/api/ai/status',{credentials:'same-origin'}).then(function(r){return r.json();})
  .then(aiFill)
  .catch(function(){
    var b=$('aiSt');
    if(b){ b.className='badge b-off'; b.textContent='读取失败'; }
  });
}
var AIMODELS=[];
function aiFilterModels(){
  var sel=$('aiModelSel'); if(!sel) return;
  var f=$('aiModelFilter');
  var kw=(f?f.value:'').trim().toLowerCase();
  var cur=($('aiModel')?$('aiModel').value:'');
  var items=AIMODELS.filter(function(x){return !kw||x.toLowerCase().indexOf(kw)>=0;});
  sel.innerHTML=items.map(function(x){
    return '<option'+(x===cur?' selected':'')+'>'+esc(x)+'</option>';}).join('');
  if($('aiModelCount'))
    $('aiModelCount').textContent=items.length+' / '+AIMODELS.length+' 个';
}
function aiProbeList(fill){
  var base=($('aiBase')?$('aiBase').value:'').trim();
  var key=($('aiKey')?$('aiKey').value:'').trim();
  msg('aiProbeMsg', fill?'获取模型中（首次拉列表可能几秒）…':'正在连接…', true);
  post('/api/ai/probe',{base:base,key:key,cache:fill?1:0},function(r){
    if(!r||r.ok===false){ msg('aiProbeMsg',(r&&r.error)||'连接失败',false); return; }
    var ms=r.models||[];
    msg('aiProbeMsg','连接成功：'+(r.ms!=null?(r.ms+' ms，'):'')+ms.length+' 个模型',true);
    if(fill){
      AIMODELS=ms.slice();
      if($('aiModelRow')) $('aiModelRow').style.display=ms.length?'':'none';
      aiFilterModels();
    }
  });
}
function aiSave(){
  var mode=aiMode();
  var body={
    api_mode:mode,
    prompt:($('aiPrompt')?$('aiPrompt').value:''),
    enabled:($('aiEnabled')?$('aiEnabled').value:'1'),
    search_mode:($('aiSearchMode')?$('aiSearchMode').value:'server'),
    search:(($('aiSearchMode')?$('aiSearchMode').value:'server')==='off'?'0':'1'),
    search_engine:($('aiSearchEngine')?$('aiSearchEngine').value:'auto'),
    search_key:($('aiSearchKey')?$('aiSearchKey').value:''),
    search_base:($('aiSearchBase')?$('aiSearchBase').value:''),
    weather_city:($('aiCity')?$('aiCity').value:''),
    reasoning:($('aiReasoning')?$('aiReasoning').value:'off')
  };
  if(mode==='custom'){
    body.base=($('aiBase')?$('aiBase').value:'');
    body.key=($('aiKey')?$('aiKey').value:'');
    body.model=($('aiModel')?$('aiModel').value:'');
  }
  msg('aiSaveMsg','保存中…',true);
  post('/api/ai/config',body,function(r){
    if(!r||r.ok===false){ msg('aiSaveMsg',(r&&r.error)||'保存失败',false); return; }
    msg('aiSaveMsg','已保存',true);
    if($('aiKey')) $('aiKey').value='';
    if($('aiSearchKey')) $('aiSearchKey').value='';
    aiFill(r.status||{});
    aiLoad();
  });
}
function aiSend(){
  if(AIBUSY) return;
  var inp=$('aiQ'), q=(inp?inp.value:'').trim();
  if(!q) return;
  var item={q:q,a:''};
  AIHIST.push(item); aiPaint();
  if(inp) inp.value='';
  AIBUSY=true;
  if($('aiSend')) $('aiSend').disabled=true;
  msg('aiMsg','已提交，等接口返回…',true);
  var t0=Date.now();
  post('/api/ai/chat',{q:q},function(r){
    AIBUSY=false;
    if($('aiSend')) $('aiSend').disabled=false;
    if(!r||r.ok===false){
      AIHIST.pop(); aiPaint();
      msg('aiMsg',(r&&r.error)||'请求失败',false);
      return;
    }
    item.a=r.answer||'';
    var m=r.meta||{};
    item.meta=((Date.now()-t0)/1000).toFixed(1)+' 秒'+(m.chars?('，'+m.chars+' 字'):'');
    aiPaint();
    msg('aiMsg','完成',true);
  });
}
if($('aiSave')) $('aiSave').onclick=aiSave;
if($('aiProbe')) $('aiProbe').onclick=function(){aiProbeList(false);};
if($('aiModels')) $('aiModels').onclick=function(){aiProbeList(true);};
if($('aiModelSel')) $('aiModelSel').onchange=function(){
  if($('aiModel')) $('aiModel').value=this.value;};
if($('aiSend')) $('aiSend').onclick=aiSend;
if($('aiClear')) $('aiClear').onclick=function(){
  post('/api/ai/clear',{},function(r){
    if(!r||r.ok===false){msg('aiMsg',(r&&r.error)||'清空失败',false);return;}
    AIHIST=[]; aiPaint(); msg('aiMsg','已清空',true);
  });};
aiLoad();

// ---------------- 回答语音（播音腔音色） ----------------
function ttFill(d){
  if(!d) return;
  var b=$('ttSt'), note=$('ttNote');
  if(b){
    if(d.available && d.engine){
      b.className='badge b-on';
      b.textContent = d.engine==='edge-tts' ? '播音腔'
                    : (d.engine==='espeak-ng' ? '机械音' : (d.engine||'未知'));
      if(note) note.textContent = d.engine==='edge-tts'
        ? ('微软神经语音 · ' + (d.voice||''))
        : (d.available ? '克隆/机械音（断网时的兜底）' : '模块未加载');
    }else{
      b.className='badge b-off'; b.textContent='不可用';
      if(note) note.textContent=d.error||'';
    }
  }
  var sel=$('ttVoice');
  if(sel && d.voices && d.voices.length){
    var cur=d.voice||'';
    var h='';
    d.voices.forEach(function(v){
      h+='<option value="'+esc(v.id)+'"'+(v.id===cur?' selected':'')+'>'+esc(v.label)+'</option>';
    });
    sel.innerHTML=h;
  }
}
function ttLoad(){
  fetch('/api/tts/status',{credentials:'same-origin'}).then(function(r){return r.json();})
  .then(ttFill)
  .catch(function(){
    var b=$('ttSt');
    if(b){ b.className='badge b-off'; b.textContent='读取失败'; }
  });
}
if($('ttSave')) $('ttSave').onclick=function(){
  var sel=$('ttVoice'); if(!sel) return;
  msg('ttMsg','保存中…',null);
  post('/api/tts/config',{voice:sel.value},function(r){
    if(r && r.ok){ msg('ttMsg','已保存：'+sel.options[sel.selectedIndex].text,true); ttFill(r.status); }
    else msg('ttMsg','保存失败：'+((r&&r.error)||'未知原因'),false);
  });
};
if($('ttTest')) $('ttTest').onclick=function(){
  msg('ttMsg','让电视念一句…',null);
  post('/api/tts/test',{},function(r){
    if(r && r.ok) msg('ttMsg','已经让电视开口了，注意听',true);
    else msg('ttMsg','试听失败：'+((r&&r.error)||'未知原因'),false);
  });
};
ttLoad();

// ---------------- 卡片折叠（避免整页平铺太长） ----------------
var CARD_OPEN={};
try{CARD_OPEN=JSON.parse(localStorage.getItem('fnTvCards')||'{}')||{};}catch(e){}
function cardKey(c){
  var h=c.querySelector('h2');
  return c.getAttribute('data-tab')+'|'+(h?h.textContent.trim():'');
}
function setCardOpen(c,open){
  if(open) c.classList.remove('collapsed'); else c.classList.add('collapsed');
  CARD_OPEN[cardKey(c)]=!!open;
  try{localStorage.setItem('fnTvCards',JSON.stringify(CARD_OPEN));}catch(e){}
}
(function(){
  var cs=document.querySelectorAll('.card[data-tab]');
  for(var i=0;i<cs.length;i++){
    (function(c){
      var h=c.querySelector('h2');
      setCardOpen(c, !!CARD_OPEN[cardKey(c)]);
      if(h) h.onclick=function(){ setCardOpen(c, c.classList.contains('collapsed')); };
    })(cs[i]);
  }
  if($('cardsExpand')) $('cardsExpand').onclick=function(){
    var cs=document.querySelectorAll('.card[data-tab]');
    for(var i=0;i<cs.length;i++) if(cs[i].style.display!=='none') setCardOpen(cs[i],true);
  };
  if($('cardsCollapse')) $('cardsCollapse').onclick=function(){
    var cs=document.querySelectorAll('.card[data-tab]');
    for(var i=0;i<cs.length;i++) if(cs[i].style.display!=='none') setCardOpen(cs[i],false);
  };
})();

// ---------------- 分类标签 ----------------
function showTab(name){
  var cs=document.querySelectorAll('.card[data-tab]');
  for(var i=0;i<cs.length;i++){
    var t=cs[i].getAttribute('data-tab');
    cs[i].style.display=(t===name)?'block':'none';
  }
  var bs=document.querySelectorAll('.tabs .tab');
  for(var k=0;k<bs.length;k++){
    bs[k].className='tab'+(bs[k].getAttribute('data-tab')===name?' on':'');
  }
  try{localStorage.setItem('fnTvTab',name);}catch(e){}
  if(name==='diag'){
    loadDiag();
    if(!diagTimer) diagTimer=setInterval(loadDiag,3000);
  }else if(diagTimer){
    clearInterval(diagTimer); diagTimer=null;
  }
}
(function(){
  var bs=document.querySelectorAll('.tabs .tab');
  for(var i=0;i<bs.length;i++){
    (function(b){b.onclick=function(){showTab(b.getAttribute('data-tab'));};})(bs[i]);
  }
  var last='basic';
  try{last=localStorage.getItem('fnTvTab')||'basic';}catch(e){}
  showTab(last);
})();

// ---------------- 影视TV 设置 ----------------
function autoServer(raw, kind){
  raw=(raw||'').trim();
  if(!raw) return '';
  var scheme='http://', rest=raw;
  var i=raw.indexOf('://');
  if(i>=0){ scheme=raw.slice(0,i+3); rest=raw.slice(i+3); }
  var slash=rest.indexOf('/');
  var hostport=slash>=0?rest.slice(0,slash):rest;
  var path=slash>=0?rest.slice(slash):'';
  if(hostport && scheme==='http://'){
    var hasPort=hostport.charAt(0)==='['?hostport.indexOf(']:')>=0:hostport.indexOf(':')>=0;
    if(!hasPort){
      if(hostport.charAt(0)!=='[' && hostport.split(':').length>2) hostport='['+hostport+']';
      hostport+=':5666';
    }
  }
  while(path.length>1 && path.charAt(path.length-1)==='/') path=path.slice(0,-1);
  if(kind==='media'){
    if(path.slice(-2)==='/v'){
      path=path.slice(0,-2);
      while(path.length>1 && path.charAt(path.length-1)==='/') path=path.slice(0,-1);
    }
  } else if(kind==='music'){
    if(!path || path==='/') path='/music';
  }
  if(path==='/') path='';
  return scheme+hostport+path;
}
function autoServerInput(id, kind){
  var el=$(id);
  if(!el) return '';
  el.value=autoServer(el.value, kind);
  return el.value;
}
if($('tvServer')) $('tvServer').addEventListener('blur', function(){ autoServerInput('tvServer','media'); });
if($('muServer')) $('muServer').addEventListener('blur', function(){ autoServerInput('muServer','music'); });
function tvMsg(text, ok){
  var el=$('tvMsg');
  if(!el) return;
  el.textContent=text||'';
  el.className=ok?'ok':'er';
}
function loadMediaTv(){
  fetch('/api/mediatv',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      if(!d||d.ok===false) return;
      if($('tvServer')) $('tvServer').value=d.server||'';
      if($('tvUser')) $('tvUser').value=d.username||'';
      if($('tvDecode')) $('tvDecode').value=d.decode_mode||'auto';
      if($('tvQuality')) $('tvQuality').value=d.quality||'auto';
      if($('tvAspect')) $('tvAspect').value=d.aspect||'default';
      if($('tvChan')) $('tvChan').value=d.audio_channels||'auto';
      if($('tvImage')) $('tvImage').value=d.image_mode||'auto';
      if($('tvSpdif')) $('tvSpdif').value=d.audio_spdif?'1':'0';
      if($('tvNext')) $('tvNext').value=d.auto_next?'1':'0';
      if($('tvInfo')) $('tvInfo').value=d.show_play_info?'1':'0';
      if($('tvSubLang')) $('tvSubLang').value=d.subtitle_language||'';
      if($('tvAudLang')) $('tvAudLang').value=d.audio_language||'';
      if($('tvPass')){ $('tvPass').value='';
        $('tvPass').placeholder=d.has_password?'已保存，留空不修改':'留空 = 不修改'; }
      var st=$('tvState');
      if(st){
        if(d.has_token){ st.textContent='已登录'; st.className='badge b-on'; }
        else { st.textContent=d.has_password?'有账号未登录':'未配置'; st.className='badge b-off'; }
      }
      if($('tvWho')) $('tvWho').textContent=(d.username?('账号 '+d.username+' · '):'')+
        (d.server?('服务器 '+d.server):'还没填服务器');
    }).catch(function(){});
}
if($('pairOpen')){
  $('pairOpen').onclick=function(){
    post('/api/remote/pair', {seconds:120}, function(r){
      if(!r||r.ok===false){ msg('pairMsg',(r&&r.error)||'打开失败',false); return; }
      msg('pairMsg','已打开，配对码 '+(r.pair_code||'')+'，请在手机端「扫描局域网」后输入配对码',true);
      loadPair();
    });
  };
}
function loadPair(){
  fetch('/api/remote/ping',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(r){
      var st=$('pairState'); if(!st) return;
      var cd=$('pairCode');
      if(r&&r.pair_left>0){
        st.textContent='配对窗口开放中，还剩 '+r.pair_left+' 秒';
        if(cd) cd.textContent=(r.pair_code&&/^[0-9]{4}$/.test(r.pair_code))?r.pair_code:'—';
      } else {
        st.textContent='配对窗口已关闭（已配对的手机不受影响）';
        if(cd) cd.textContent='—';
      }
    }).catch(function(){});
}
loadPair();
setInterval(loadPair, 3000);
// ---------------- 遥控器设备 / 应用分组 / 权限 / 时段 ----------------
var RD={devices:[],groups:[],apps:[]};
var RD_DAYS=['一','二','三','四','五','六','日'];
var RD_OPEN={};
try{RD_OPEN=JSON.parse(localStorage.getItem('fnTvRdOpen')||'{}')||{};}catch(e){}
function rdDevTitle(d){
  var a=(d.alias||'').trim();
  return a?a:('设备 #'+String(d.num||0));
}
function toggleRdDev(id){
  var card=document.querySelector('[data-rddev="'+id+'"]'); if(!card) return;
  var open=!card.classList.contains('open');
  if(open) card.classList.add('open'); else card.classList.remove('open');
  RD_OPEN[id]=open;
  try{localStorage.setItem('fnTvRdOpen',JSON.stringify(RD_OPEN));}catch(e){}
}
function rdNames(){return RD.apps.length?RD.apps:[];}
function rdAppBoxes(prefix,selected,onchange){
  selected=selected||[];
  if(!rdNames().length) return '<span class="sub">（还没读取到应用列表）</span>';
  var h='';
  for(var i=0;i<RD.apps.length;i++){
    var n=RD.apps[i];
    h+='<label style="display:inline-block;min-width:120px;margin:2px 8px 2px 0">'+
      '<input type="checkbox" class="'+prefix+'" value="'+esc(n)+'"'+(selected.indexOf(n)>=0?' checked':'')+'> '+esc(n)+'</label>';
  }
  return h;
}
function rdGroupBoxes(selected){
  selected=selected||[];
  if(!RD.groups.length) return '<span class="sub">（还没有分组）</span>';
  var h='';
  for(var i=0;i<RD.groups.length;i++){
    var g=RD.groups[i];
    h+='<label style="margin-right:12px"><input type="checkbox" class="rdBlkGroup" value="'+esc(g.id)+'"'+(selected.indexOf(g.id)>=0?' checked':'')+'> '+esc(g.name)+'</label>';
  }
  return h;
}
function renderRd(){
  var gs=$('rdGroups');
  if(gs){
    var gh='<h3 style="margin:12px 0 4px">应用分组</h3>';
    if(!RD.groups.length) gh+='<div class="sub" style="margin-bottom:6px">还没有分组</div>';
    for(var i=0;i<RD.groups.length;i++){
      var g=RD.groups[i];
      gh+='<details class="rd-group" data-rgroup="'+esc(g.id)+'"'+(!g.id?' open':'')+'><summary>'+esc(g.name||'新分组')+'<span class="sub">'+((g.apps||[]).length)+' 个应用</span></summary>'+
        '<div class="rd-gbody"><div class="row"><label>分组名称</label><input type="text" class="rdGName" value="'+esc(g.name||'')+'" style="width:180px">'+
        '<button class="ghost" onclick="saveRdGroup(&#39;'+esc(g.id)+'&#39;)">保存分组</button>'+
        ' <button class="ghost" onclick="delRdGroup(&#39;'+esc(g.id)+'&#39;)">删除</button></div>'+
        '<div class="row" style="align-items:flex-start"><label>包含应用</label><div>'+rdAppBoxes('rdGApp',g.apps||[])+'</div></div></div></details>';
    }
    gs.innerHTML=gh;
  }
  var box=$('remoteDevices'); if(!box) return;
  if(!RD.devices.length){ box.innerHTML='<div class="sub">还没有已配对的遥控器</div>'; return; }
  var list=RD.devices.slice().sort(function(a,b){
    var aa=(a.alias||'').trim(), bb=(b.alias||'').trim();
    if(aa&&!bb) return -1;
    if(!aa&&bb) return 1;
    if(aa&&bb) return aa.localeCompare(bb,'zh-CN',{numeric:true});
    return (parseInt(a.num||0,10)||0)-(parseInt(b.num||0,10)||0);
  });
  var h='';
  for(var k=0;k<list.length;k++){
    var d=list[k], sc=d.schedule||{};
    var days=sc.days||[1,2,3,4,5,6,7];
    var alias=(d.alias||'').trim(), num=String(d.num||0);
    h+='<div class="rd-dev'+(RD_OPEN[d.id]?' open':'')+'" data-rddev="'+esc(d.id)+'">'+
      '<div class="rd-head" onclick="toggleRdDev(&#39;'+esc(d.id)+'&#39;)">'+
      '<span class="rd-title">'+esc(alias||('设备 #'+num))+'</span>'+
      '<button class="rd-pencil" title="重命名" aria-label="重命名" onclick="event.stopPropagation();openRdRename(&#39;'+esc(d.id)+'&#39;)">'+
      '<svg viewBox="0 0 24 24" width="15" height="15"><path fill="currentColor" d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 0 0 0-1.41l-2.34-2.34a1 1 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"/></svg></button>'+
      '<span class="badge '+(d.online?'b-on':'b-off')+'">'+(d.online?'在线':'离线')+'</span>'+
      '<span class="rd-ip">'+esc(d.ip||'')+'</span>'+
      '<span class="rd-caret"></span></div>'+
      '<div class="rd-rename" onclick="event.stopPropagation()">'+
      '<input type="text" class="rdAlias" value="'+esc(d.alias||'')+'" placeholder="输入名称，留空恢复系统命名" maxlength="60">'+
      '<button class="ghost" onclick="saveRdRename(&#39;'+esc(d.id)+'&#39;)">保存</button>'+
      '<button class="ghost" onclick="closeRdRename(&#39;'+esc(d.id)+'&#39;)">取消</button></div>'+
      '<div class="rd-body">'+
      '<div class="row"><label><input type="checkbox" class="rdShow" style="width:auto"'+(d.show_status?' checked':'')+'> 允许查看电视当前应用和播放内容</label></div>'+
      '<div class="row" style="align-items:flex-start"><label>禁止打开的分组</label><div>'+rdGroupBoxes(d.blocked_groups||[])+'</div></div>'+
      '<details style="margin:6px 0"><summary>单独禁止的应用（'+((d.blocked_apps||[]).length)+' 个）</summary><div style="margin-top:6px">'+rdAppBoxes('rdBlkApp',d.blocked_apps||[])+'</div></details>'+
      '<div class="row" style="align-items:center;flex-wrap:wrap"><label><input type="checkbox" class="rdSchedOn" style="width:auto"'+(sc.enabled?' checked':'')+'> 限制使用时段</label>'+
      '<span class="rdDays">';
    for(var di=1;di<=7;di++){
      h+='<label style="margin-right:6px"><input type="checkbox" class="rdDay rdDay'+di+'" style="width:auto" value="'+di+'"'+(days.indexOf(di)>=0?' checked':'')+'> 周'+RD_DAYS[di-1]+'</label>';
    }
    h+='<input type="time" class="rdStart" value="'+esc(sc.start||'08:00')+'"> 至 <input type="time" class="rdEnd" value="'+esc(sc.end||'22:00')+'"></span></div>'+
      '<div class="row"><button class="ghost" onclick="saveRdDev(&#39;'+esc(d.id)+'&#39;)">保存该设备</button>'+
      ' <button class="ghost" onclick="delRdDev(&#39;'+esc(d.id)+'&#39;)">移除此设备</button></div></div></div>';
  }
  box.innerHTML=h;
}
function loadRdApps(cb){
  fetch('/api/tv-apps',{credentials:'same-origin'}).then(function(r){return r.json();}).then(function(d){
    var names=[];
    var arr=(d&&d.apps)||[];
    for(var i=0;i<arr.length;i++){ if(arr[i]&&arr[i].name) names.push(String(arr[i].name)); }
    RD.apps=names;
    if(cb) cb();
  }).catch(function(){ if(cb) cb(); });
}
function loadRd(){
  loadRdApps(function(){
    fetch('/api/remote/devices',{credentials:'same-origin'}).then(function(r){return r.json();}).then(function(d){
      if(!d||d.ok===false){ msg('remoteDevMsg',(d&&d.error)||'读取设备失败',false); return; }
      RD.devices=d.devices||[]; RD.groups=d.groups||[];
      renderRd();
    }).catch(function(){ msg('remoteDevMsg','读取设备失败',false); });
  });
}
function rdBlkBox(dev){ return dev.querySelectorAll? dev.querySelectorAll('.rdBlkGroup:checked'):[]; }
function openRdRename(id){
  var card=document.querySelector('[data-rddev="'+id+'"]'); if(!card) return;
  card.classList.add('renaming');
  var inp=card.querySelector('.rdAlias'); if(inp){ inp.focus(); inp.select(); }
}
function closeRdRename(id){
  var card=document.querySelector('[data-rddev="'+id+'"]'); if(card) card.classList.remove('renaming');
}
function saveRdRename(id){
  var card=document.querySelector('[data-rddev="'+id+'"]'); if(!card) return;
  var alias=card.querySelector('.rdAlias').value||'';
  post('/api/remote/devices',{action:'update_device',id:id,alias:alias},function(r){
      if(!r||r.ok===false){ msg('remoteDevMsg',(r&&r.error)||'重命名失败',false); return; }
      var nm=alias.trim();
      msg('remoteDevMsg',nm?('已重命名为「'+nm+'」'):'已恢复系统命名',true); loadRd();
  });
}
function saveRdDev(id){
  var card=document.querySelector('[data-rddev="'+id+'"]'); if(!card) return;
  var show=card.querySelector('.rdShow').checked;
  var bg=[],ba=[],days=[];
  var cg=card.querySelectorAll('.rdBlkGroup'); for(var i=0;i<cg.length;i++) if(cg[i].checked) bg.push(cg[i].value);
  var ca=card.querySelectorAll('.rdBlkApp'); for(var j=0;j<ca.length;j++) if(ca[j].checked) ba.push(ca[j].value);
  for(var di=1;di<=7;di++){
    var el=card.querySelector('.rdDay'+di); if(el&&el.checked) days.push(di);
  }
  if(!days.length) days=[1,2,3,4,5,6,7];
  var sched={enabled:card.querySelector('.rdSchedOn').checked,days:days,
    start:card.querySelector('.rdStart').value||'08:00',end:card.querySelector('.rdEnd').value||'22:00'};
  post('/api/remote/devices',{action:'update_device',id:id,show_status:show,
    blocked_groups:bg,blocked_apps:ba,schedule:sched},function(r){
      if(!r||r.ok===false){ msg('remoteDevMsg',(r&&r.error)||'保存失败',false); return; }
      msg('remoteDevMsg','已保存',true); loadRd();
  });
}
function delRdDev(id){
  if(!confirm('移除后这台遥控器需要重新配对才能使用。确定移除？')) return;
  post('/api/remote/devices',{action:'delete_device',id:id},function(r){
    if(!r||r.ok===false){ msg('remoteDevMsg',(r&&r.error)||'移除失败',false); return; }
    msg('remoteDevMsg','已移除',true); loadRd();
  });
}
function saveRdGroup(id){
  var card=document.querySelector('[data-rgroup="'+id+'"]'); if(!card) return;
  var name=card.querySelector('.rdGName').value||'';
  var apps=[],els=card.querySelectorAll('.rdGApp');
  for(var i=0;i<els.length;i++) if(els[i].checked) apps.push(els[i].value);
  post('/api/remote/devices',{action:'save_group',id:id,name:name,apps:apps},function(r){
    if(!r||r.ok===false){ msg('remoteDevMsg',(r&&r.error)||'保存分组失败',false); return; }
    msg('remoteDevMsg','分组已保存',true); loadRd();
  });
}
function delRdGroup(id){
  if(!confirm('删除分组？设备上对该分组的禁用也会一并移除。')) return;
  post('/api/remote/devices',{action:'delete_group',id:id},function(r){
    if(!r||r.ok===false){ msg('remoteDevMsg',(r&&r.error)||'删除分组失败',false); return; }
    msg('remoteDevMsg','分组已删除',true); loadRd();
  });
}
if($('rdAddGroup')){
  $('rdAddGroup').onclick=function(){
    RD.groups.push({id:'',name:'新分组',apps:[]});
    renderRd();
  };
}
if($('rdRefresh')) $('rdRefresh').onclick=loadRd;
loadRd();

if($('tvSave')){
  $('tvSave').onclick=function(){
    var body={server:autoServerInput('tvServer','media'), username:($('tvUser').value||'').trim(),
      password:($('tvPass').value||''),
      decode_mode:$('tvDecode').value, quality:$('tvQuality').value,
      aspect:$('tvAspect').value, audio_channels:$('tvChan').value,
      image_mode:$('tvImage').value, audio_spdif:$('tvSpdif').value,
      auto_next:$('tvNext').value, show_play_info:$('tvInfo').value,
      subtitle_language:($('tvSubLang').value||'').trim(),
      audio_language:($('tvAudLang').value||'').trim()};
    tvMsg('正在保存…', true);
    post('/api/mediatv/save', body, function(r){
      if(!r||r.ok===false){ tvMsg((r&&r.error)||'保存失败', false); return; }
      tvMsg('已保存。到电视上重开一次「影视TV」生效；改了账号/服务器记得点「测试并登录」。', true);
      loadMediaTv();
    });
  };
}
if($('tvLogout')){
  $('tvLogout').onclick=function(){
    if(!confirm('退出登录会清掉电视端保存的 token，电视上要重新登录。继续？')) return;
    tvMsg('正在退出…', true);
    post('/api/mediatv/logout', {}, function(r){
      if(!r||r.ok===false){ tvMsg((r&&r.error)||'退出失败', false); return; }
      tvMsg('已退出登录。', true);
      loadMediaTv();
    });
  };
}
if($('tvLogin')){
  $('tvLogin').onclick=function(){
    var body={server:autoServerInput('tvServer','media'), username:($('tvUser').value||'').trim(),
      password:($('tvPass').value||'')};
    tvMsg('正在登录…', true);
    post('/api/mediatv/login', body, function(r){
      if(!r||r.ok===false){ tvMsg((r&&r.error)||'登录失败', false); return; }
      tvMsg('登录成功，token 已写入电视配置。到电视上重开一次「影视TV」即可。', true);
      loadMediaTv();
    });
  };
}
loadMediaTv();

// ---------------- 音乐TV 设置（原生卡片，数据来自 /api/music/state） ----------------
function muMsg(n, text, ok){
  var el=$('muMsg'+n);
  if(el){ el.innerHTML='<span class="'+(ok?'ok':'er')+'">'+esc(text)+'</span>'; }
}
function loadMusic(){
  fetch('/api/music/state',{credentials:'same-origin'}).then(function(r){return r.json();})
    .then(function(d){
      var st=$('muState');
      if(!d||d.ok===false||d._code===503){
        if(st){ st.textContent='未部署'; st.className='badge b-off'; }
        if($('muWho')) $('muWho').textContent=(d&&d.error)||'';
        return;
      }
      if($('muServer')) $('muServer').value=d.server||'';
      if($('muUser')) $('muUser').value=d.username||'';
      if($('muPass')){ $('muPass').value='';
        $('muPass').placeholder=d.has_password?'已保存，留空不修改':'留空 = 不修改'; }
      if(st){
        if(d.online){ st.textContent='已连接'; st.className='badge b-on'; }
        else if(d.server){ st.textContent='未登录'; st.className='badge b-off'; }
        else { st.textContent='未配置'; st.className='badge b-off'; }
      }
      if($('muWho')) $('muWho').textContent=(d.server_name?('已连接 '+d.server_name+
        (d.server_version?(' · v'+d.server_version):'')):'' )+
        (d.user_name?(' · 账号 '+d.user_name):'')+
        (d.error?(' · '+d.error):'');
      var s=d.settings||{};
      var mk=function(sel, obj, cur){
        var el=$(sel); if(!el) return;
        var html='';
        for(var k in obj){ if(Object.prototype.hasOwnProperty.call(obj,k)){
          html+='<option value="'+esc(k)+'">'+esc(obj[k])+'</option>'; } }
        el.innerHTML=html;
        if(cur) el.value=cur;
      };
      mk('muMode', d.play_modes||{}, s.play_mode);
      mk('muStyle', d.player_styles||{}, s.player_style);
      // EQ 预设：eq_presets 是 [{key,label}] 数组
      var eq=$( 'muEq');
      if(eq){
        var html='';
        (d.eq_presets||[]).forEach(function(p){
          html+='<option value="'+esc(p.key)+'">'+esc(p.label)+'</option>'; });
        eq.innerHTML=html;
        eq.value=s.eq_preset||'off';
      }
      renderEqBands(d.bands||[], s.eq_custom||[], s.eq_preset);
      lastMusicBands=d.bands||[]; lastMusicGains=s.eq_custom||[];
      if($('muVol')){ $('muVol').value=(s.volume!=null?s.volume:100);
        $('muVol').max=(d.limits&&d.limits.volume_max)||150; }
      if($('muLyrics')) $('muLyrics').value=s.show_lyrics?'1':'0';
      if($('muCache')) $('muCache').textContent=(d.cache?
        (((d.cache.count||0)+' 个文件 · ')+Math.round((d.cache.bytes||0)/1048576)+' MB'):'-');
      var app=$('muApp');
      if(app){
        if(d.app_running){ app.textContent='运行中'; app.className='badge b-on'; }
        else { app.textContent='未运行'; app.className='badge b-off'; }
      }
    }).catch(function(){
      var st=$('muState');
      if(st){ st.textContent='读取失败'; st.className='badge b-off'; }
    });
}
function renderEqBands(bands, gains, preset){
  var row=$('muEqRow'), box=$('muEqBands');
  if(!row||!box) return;
  var custom=(preset==='custom');
  row.style.display=custom?'':'none';
  if(!custom) return;
  var html='';
  for(var i=0;i<10;i++){
    html+='<span style="display:inline-flex;flex-direction:column;align-items:center;font-size:11px">'
      +'<input type="number" class="muEqG" data-i="'+i+'" min="-12" max="12" step="0.5" '
      +'value="'+(gains[i]!=null?gains[i]:0)+'" style="width:52px">'
      +'<span>'+esc(bands[i]||('段'+(i+1)))+'</span></span>';
  }
  box.innerHTML=html;
}
if($('muEq')){
  $('muEq').onchange=function(){ renderEqBands(lastMusicBands, lastMusicGains, this.value); };
}
var lastMusicBands=[], lastMusicGains=[];
if($('muTest')){
  $('muTest').onclick=function(){
    var body={server:autoServerInput('muServer','music'), username:($('muUser').value||'').trim(),
      password:($('muPass').value||'')};
    muMsg(1,'正在测试…',true);
    post('/api/music/test', body, function(r){
      if(!r||r.ok===false){ muMsg(1,(r&&r.error)||'测试失败',false); return; }
      muMsg(1,'连接成功：'+(r.server_name||'服务器')+' v'+(r.server_version||'')+
        '，账号 '+(r.user_name||body.username),true);
    });
  };
}
if($('muSave')){
  $('muSave').onclick=function(){
    var body={server:autoServerInput('muServer','music'), username:($('muUser').value||'').trim(),
      password:($('muPass').value||'')};
    muMsg(1,'正在验证并保存…',true);
    post('/api/music/save', body, function(r){
      if(!r||r.ok===false){ muMsg(1,(r&&r.error)||'保存失败',false); return; }
      muMsg(1,'已保存并登录。电视端重开一次「音乐TV」生效。',true);
      loadMusic();
    });
  };
}
if($('muSettingsSave')){
  $('muSettingsSave').onclick=function(){
    var gs=[];
    var inputs=document.querySelectorAll('.muEqG');
    for(var i=0;i<inputs.length;i++){ gs.push(parseFloat(inputs[i].value)||0); }
    var body={play_mode:$('muMode').value, player_style:$('muStyle').value,
      volume:parseInt($('muVol').value,10)||0,
      show_lyrics:$('muLyrics').value==='1',
      eq_preset:$('muEq').value};
    if(body.eq_preset==='custom'){ body.eq_custom=gs; }
    muMsg(2,'正在保存…',true);
    post('/api/music/settings', body, function(r){
      if(!r||r.ok===false){ muMsg(2,(r&&r.error)||'保存失败',false); return; }
      muMsg(2,'已保存。改动在电视端下次打开「音乐TV」时生效。',true);
      loadMusic();
    });
  };
}
if($('muCacheBtn')){
  $('muCacheBtn').onclick=function(){
    muMsg(3,'正在清理…',true);
    post('/api/music/cache-clear', {}, function(r){
      if(!r||r.ok===false){ muMsg(3,(r&&r.error)||'清理失败',false); return; }
      muMsg(3,'已清理。',true);
      loadMusic();
    });
  };
}
if($('muRestartBtn')){
  $('muRestartBtn').onclick=function(){
    muMsg(3,'正在重启…',true);
    post('/api/music/restart', {}, function(r){
      if(!r||r.ok===false){ muMsg(3,(r&&r.error)||'重启失败',false); return; }
      muMsg(3,r.was_running?'已重启。':'应用本来没在跑，已拉起新配置。',true);
      loadMusic();
    });
  };
}
loadMusic();

loadConf();refresh();setInterval(refresh,2000);
</script><script>
/* 「首页布局」兜底：主脚本只要有一行在 loadLayout() 之前抛错，lyGrid 就会
   永远停在静态占位「读取中…」，用户什么也看不到（真机反馈过）。这段独立
   执行，9 秒后没渲染出内容就换成可操作提示。 */
setTimeout(function(){
  var b=document.getElementById('lyGrid');
  if(!b||b.getAttribute('data-rendered')==='1') return;
  b.innerHTML='<div class="hint" style="padding:12px">布局没加载出来：'
    +'页面脚本可能报错了。刷新一次；仍不行就按 F12 看 Console 第一行红字，'
    +'把那条发我。</div>';
},9000);
</script>
</body></html>"""


LOGIN_PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>老米TV桌面 - 访问验证</title><style>
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;min-height:100vh;padding:16px;display:flex;align-items:center;justify-content:center;
 background:#f5f6f8;font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
.box{background:#fff;border:1px solid #e3e5e8;border-radius:10px;padding:24px;
 width:min(360px,100%);max-width:100%}
h1{font-size:18px;margin:0 0 18px}
label{display:block;color:#666;font-size:13px;margin:0 0 6px}
input{display:block;width:100%;padding:11px 12px;border:1px solid #ccc;border-radius:6px;
 margin-bottom:14px;font-size:16px;min-height:44px}
button{display:block;width:100%;padding:12px;border:0;border-radius:6px;background:#2b7de9;
 color:#fff;cursor:pointer;font-size:16px;min-height:44px}
p{color:#888;font-size:13px;margin:12px 0 0}
</style></head><body><form class="box" method="post" action="/login">
<h1>登录「老米TV桌面」面板</h1>
<label>账号</label><input type="text" name="u" value="__USER__" autocomplete="username" autofocus>
<label>密码</label><input type="password" name="p" placeholder="面板密码" autocomplete="current-password">
<button type="submit">进入</button>
<p id="e" style="color:#d9534f">__ERROR__</p>
<p>首次安装默认账号 <code>admin</code>、密码 <code>123456789</code>，登录后必须改掉默认密码。</p>
</form></body></html>"""


FORCE_PWD_PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>老米TV桌面 - 必须先修改默认密码</title><style>
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;min-height:100vh;padding:16px;display:flex;align-items:center;justify-content:center;
 background:#f5f6f8;font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
.box{background:#fff;border:1px solid #e3e5e8;border-radius:10px;padding:24px;
 width:min(420px,100%);max-width:100%}
h1{font-size:18px;margin:0 0 8px}
.tip{color:#8a6d3b;background:#fcf8e3;border:1px solid #faebcc;border-radius:6px;
 padding:10px 12px;font-size:13px;margin:0 0 16px}
label{display:block;color:#666;font-size:13px;margin:0 0 6px}
input{display:block;width:100%;padding:11px 12px;border:1px solid #ccc;border-radius:6px;
 margin-bottom:14px;font-size:16px;min-height:44px}
button{display:block;width:100%;padding:12px;border:0;border-radius:6px;background:#2b7de9;
 color:#fff;cursor:pointer;font-size:16px;min-height:44px}
button[disabled]{background:#9bbef0}
p.msg{font-size:13px;margin:12px 0 0;color:#d9534f;min-height:18px}
</style></head><body><form class="box" id="f">
<h1>请先修改默认密码</h1>
<div class="tip">面板当前用的是安装时的默认密码（<code>123456789</code>）。
为了避免把它带到公网上，改密之前面板只开放这一个页面。</div>
<label>当前密码</label><input type="password" id="old" autocomplete="current-password" value="">
<label>新密码（至少 8 位，不能是默认密码）</label><input type="password" id="new" autocomplete="new-password">
<label>确认新密码</label><input type="password" id="new2" autocomplete="new-password">
<button type="submit" id="b">保存并重新登录</button>
<p class="msg" id="m"></p>
</form><script>
(function(){
  var PFX="__PFX__";
  var m=document.getElementById('m'),b=document.getElementById('b');
  document.getElementById('f').addEventListener('submit',function(ev){
    ev.preventDefault();
    var o=document.getElementById('old').value,
        n=document.getElementById('new').value,
        n2=document.getElementById('new2').value;
    if(!o){m.textContent='请输入当前密码';return;}
    if(n.length<8){m.textContent='新密码至少 8 位';return;}
    if(n==='123456789'){m.textContent='新密码不能还是默认密码';return;}
    if(n!==n2){m.textContent='两次输入的新密码不一致';return;}
    b.disabled=true;m.style.color='#888';m.textContent='正在保存…';
    fetch(PFX+'/api/panel/change-password',{method:'POST',
      credentials:'same-origin',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({old:o,new:n})})
    .then(function(r){return r.json();})
    .then(function(d){
      if(d&&d.ok){m.style.color='#3c763d';m.textContent='已保存，请用新密码登录…';
        location.href=PFX+'/login';return;}
      b.disabled=false;m.style.color='#d9534f';
      m.textContent=(d&&d.error)||'保存失败';
    })
    .catch(function(e){b.disabled=false;m.style.color='#d9534f';
      m.textContent='网络错误：'+e;});
  });
})();
</script></body></html>"""


def _render_page(page, pfx=None):
    """把整页里的 __PFX__ / action="/login" 换成「本次请求」的挂载前缀。

    走统一网关时页面在 /app/fnos-desktop/ 下，写死站根路径的 POST/跳转会
    打到站根（网关回 405）。局域直接连时前缀为空，行为不变。
    """
    pfx = _P._path_prefix() if pfx is None else pfx
    if pfx:
        page = page.replace("__PFX__", pfx)
        page = page.replace('action="/login"', 'action="%s/login"' % pfx)
    else:
        page = page.replace("__PFX__", "")
    return page


def _login_html(error="", pfx=None, user=None):
    """渲染登录页，表单 action 跟着「本次请求」的挂载前缀走。

    走统一网关时页面在 /app/fnos-desktop/ 下，action 若写死 "/login"，
    POST 会打到站根 —— 网关对站根的 POST 回 405（这就是「设了密码就变
    405 白页」的直接原因）。前缀取当前请求的（panel 进程同时还活着
    18620 直连那条路，不能拿环境变量一刀切），局域网直连时为空、
    表单仍是 /login。
    """
    page = _P.LOGIN_PAGE.replace("__ERROR__", error)
    page = page.replace("__USER__", _P._htmllib.escape(user or _P.DEFAULT_PANEL_USER))
    return _P._render_page(page, pfx)


def _force_pwd_html(pfx=None):
    """首登强制改密页（带挂载前缀）。"""
    return _P._render_page(_P.FORCE_PWD_PAGE, pfx)


def _inject_prefix(html, pfx):
    """把前缀劫持脚本插到页面最前面（<head> 之后）。"""
    tag = _P._PFX_JS % pfx
    i = html.find("<head>")
    if i >= 0:
        return html[:i + 6] + tag + html[i + 6:]
    i = html.find("<html")
    if i >= 0:
        j = html.find(">", i)
        if j >= 0:
            return html[:j + 1] + tag + html[j + 1:]
    return tag + html
