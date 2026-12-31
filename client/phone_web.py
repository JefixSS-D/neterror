"""Phone screen page (chat list) served to the embedded WebView2 by the GUI.

Everything is local: inline CSS/JS, bundled Roboto, avatars/photos under the
media.local virtual host. Nothing loads from the internet. State arrives via
window.chrome.webview.postMessage JSON pushed from Python.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from core.paths import resource_path

PHONE_HTML = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Telegram</title>
<style>
@font-face{font-family:Roboto;src:url(fonts/Roboto-Regular.ttf) format('truetype');font-weight:400}
@font-face{font-family:Roboto;src:url(fonts/Roboto-Medium.ttf) format('truetype');font-weight:500}
@font-face{font-family:Roboto;src:url(fonts/Roboto-Bold.ttf) format('truetype');font-weight:700}
*{margin:0;padding:0;box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{height:100%}
body{background:#1a1a1a;color:#fff;font-family:Roboto,'Segoe UI',sans-serif;overflow:hidden;user-select:none}
#phone{position:relative;width:100%;height:100vh;display:flex;flex-direction:column;background:#1a1a1a}
#cam{position:absolute;top:7px;left:50%;transform:translateX(-50%);width:11px;height:11px;border-radius:50%;background:#000;border:1px solid #242428;z-index:30;display:flex;align-items:center;justify-content:center}
#cam i{width:4px;height:4px;border-radius:50%;background:#22303f;display:block}
#status{height:26px;flex:none;display:flex;align-items:center;justify-content:space-between;padding:0 14px;position:relative;z-index:20}
#clock{font-size:13px;font-weight:500;letter-spacing:.2px}
#sicons{display:flex;align-items:center;gap:5px;color:#fff}
#sicons svg{display:block}
#header{flex:none;padding:8px 16px 4px;display:flex;align-items:flex-start}
#header h1{font-size:21px;font-weight:500;flex:1}
#header .hicons{display:flex;gap:14px;color:#fff;padding-top:3px}
#search{flex:none;margin:8px 12px 6px;height:38px;border-radius:999px;background:#2b2b2d;display:flex;align-items:center;padding:0 14px;gap:9px;color:#8a8a8e}
#search span{font-size:15px}
#list{flex:1;overflow-y:auto;overflow-x:hidden;padding-bottom:84px;scrollbar-width:none}
#list::-webkit-scrollbar{display:none}
.row{display:flex;align-items:center;gap:11px;padding:7px 12px;cursor:pointer;transition:background .18s}
.row.pressed{background:#2c2c2e}
.avatar{width:48px;height:48px;border-radius:50%;flex:none;position:relative;display:flex;align-items:center;justify-content:center;font-size:17px;font-weight:500;color:#fff;overflow:hidden}
.avatar img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.main{flex:1;min-width:0}
.line1{display:flex;align-items:baseline;gap:5px}
.name{font-size:15px;font-weight:500;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.line1 svg{flex:none;align-self:center}
.line1 .sp{flex:1}
.ticks{font-size:12px;line-height:1;letter-spacing:-2px}
.ticks.sent{color:#8a8a8e}
.ticks.read{color:#aeb9c6}
.time{font-size:12px;color:#8a8a8e;white-space:nowrap}
.preview{font-size:14px;color:#8a8a8e;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}
.unread{flex:none;min-width:23px;height:23px;border-radius:12px;background:#434347;color:#fff;font-size:12.5px;font-weight:500;display:flex;align-items:center;justify-content:center;padding:0 7px}
.unread.muted{background:#333336}
#empty{padding:48px 30px;text-align:center;color:#8a8a8e;font-size:14px;line-height:1.5;display:none}
#nav{position:absolute;left:8px;right:8px;bottom:15px;height:58px;border-radius:29px;background:rgba(36,36,38,.94);display:flex;align-items:center;box-shadow:0 4px 18px rgba(0,0,0,.45);z-index:20}
.nav-item{flex:1;display:flex;flex-direction:column;align-items:center;gap:1px;color:#9a9aa0;font-size:10.5px}
.nav-item .ico{display:flex;align-items:center;justify-content:center;width:38px;height:26px;border-radius:13px}
.nav-item.active{color:#fff}
.nav-item.active .ico{background:#45454a}
#home{position:absolute;bottom:4px;left:50%;transform:translateX(-50%);width:132px;height:4px;border-radius:2px;background:#6e6e73;z-index:25}
#demo-badge{position:absolute;top:32px;right:10px;background:#b45309;color:#fff;font-size:11px;font-weight:700;border-radius:999px;padding:4px 11px;z-index:40;display:none}
body.demo #demo-badge{display:block}
</style>
</head>
<body>
<div id="phone">
  <div id="cam"><i></i></div>
  <div id="status">
    <div id="clock">--:--</div>
    <div id="sicons">
      <svg width="16" height="12" viewBox="0 0 24 18" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round"><path d="M3 7a14 14 0 0 1 18 0"/><path d="M6.4 10.8a9 9 0 0 1 11.2 0"/><circle cx="12" cy="15" r="1.7" fill="#fff" stroke="none"/></svg>
      <svg width="17" height="12" viewBox="0 0 17 12" fill="#fff"><rect x="0" y="8" width="3" height="4" rx="1"/><rect x="4.5" y="5.5" width="3" height="6.5" rx="1"/><rect x="9" y="3" width="3" height="9" rx="1"/><rect x="13.5" y="0.5" width="3" height="11.5" rx="1"/></svg>
      <svg width="25" height="12" viewBox="0 0 27 12"><rect x="0.7" y="0.7" width="21" height="10.6" rx="3" fill="none" stroke="#8a8a8e" stroke-width="1.2"/><rect x="2.4" y="2.4" width="13" height="7.2" rx="1.8" fill="#fff"/><rect x="23.2" y="3.6" width="2.6" height="4.8" rx="1.2" fill="#8a8a8e"/></svg>
    </div>
  </div>
  <div id="header">
    <h1>Telegram</h1>
    <div class="hicons">
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="1.9"><rect x="5" y="10.5" width="14" height="9.5" rx="2.4"/><path d="M8 10.5V7.8a4 4 0 0 1 8 0v2.7"/></svg>
      <svg width="20" height="20" viewBox="0 0 24 24" fill="#fff"><circle cx="12" cy="5" r="1.9"/><circle cx="12" cy="12" r="1.9"/><circle cx="12" cy="19" r="1.9"/></svg>
    </div>
  </div>
  <div id="search">
    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="#8a8a8e" stroke-width="2.2" stroke-linecap="round"><circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21"/></svg>
    <span>Поиск</span>
  </div>
  <div id="list"></div>
  <div id="empty">Список чатов пуст.<br>Запустите прогрев — здесь появятся настоящие чаты аккаунта.</div>
  <div id="nav">
    <div class="nav-item active"><div class="ico"><svg width="21" height="21" viewBox="0 0 24 24" fill="#fff"><path d="M4 4h16a1.5 1.5 0 0 1 1.5 1.5v9A1.5 1.5 0 0 1 20 16H9.5L4 20.5V5.5A1.5 1.5 0 0 1 4 4z" transform="translate(-.5 0)"/></svg></div>Чаты</div>
    <div class="nav-item"><div class="ico"><svg width="21" height="21" viewBox="0 0 24 24" fill="#9a9aa0"><circle cx="12" cy="8" r="3.7"/><path d="M4.8 20.4c1.2-3.8 3.9-5.7 7.2-5.7s6 1.9 7.2 5.7z"/></svg></div>Контакты</div>
    <div class="nav-item"><div class="ico"><svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="#9a9aa0" stroke-width="2.1" stroke-linecap="round"><circle cx="12" cy="12" r="3.3"/><path d="M12 2.8v2.6M12 18.6v2.6M2.8 12h2.6M18.6 12h2.6M5.3 5.3l1.9 1.9M16.8 16.8l1.9 1.9M18.7 5.3l-1.9 1.9M7.2 16.8l-1.9 1.9"/></svg></div>Настройки</div>
    <div class="nav-item"><div class="ico"><svg width="21" height="21" viewBox="0 0 24 24" fill="#9a9aa0"><circle cx="12" cy="8" r="3.7"/><path d="M4.8 20.4c1.2-3.8 3.9-5.7 7.2-5.7s6 1.9 7.2 5.7z"/></svg></div>Профиль</div>
  </div>
  <div id="home"></div>
  <div id="demo-badge">ДЕМО</div>
</div>
<script>
(function(){
  var COLORS=['#e17076','#eda12f','#8e81cb','#64b35c','#2aabee','#d672c8','#5ca9e6','#e67e22'];
  var SVG_MUTE='<svg width="13" height="13" viewBox="0 0 24 24" fill="#8a8a8e"><path d="M12 3a5 5 0 0 1 5 5v4.2l1.6 2.8H5.4L7 12.2V8a5 5 0 0 1 5-5zM9.4 17h5.2a2.6 2.6 0 0 1-5.2 0z"/><path d="M4 3.5L20.5 20" stroke="#8a8a8e" stroke-width="2.2" stroke-linecap="round" fill="none"/></svg>';
  var SVG_VER='<svg width="14" height="14" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" fill="#8a8f98"/><path d="M8 12.6l2.6 2.6L16.2 9.6" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  var SVG_PIN='<svg width="12" height="12" viewBox="0 0 24 24" fill="#8a8a8e"><path d="M14.5 2.5l7 7-3.2 1.2-3.4 5.6-2.5-2.5-5.8 5.8-1.4-1.4 5.8-5.8L8.5 9.9l5.6-3.4z" transform="rotate(8 12 12)"/></svg>';
  var listEl=document.getElementById('list');
  var emptyEl=document.getElementById('empty');
  function initialsOf(d){
    if(d.initials) return String(d.initials).slice(0,2);
    var w=String(d.title||'?').replace('@',' ').split(/\s+/).filter(Boolean);
    return w.slice(0,2).map(function(x){return x.charAt(0).toUpperCase();}).join('')||'?';
  }
  function buildAvatar(d){
    var a=document.createElement('div'); a.className='avatar';
    a.style.background=COLORS[Math.abs(parseInt(d.id||0,10))%COLORS.length];
    a.textContent=initialsOf(d);
    if(d.photo){
      var img=document.createElement('img');
      img.alt='';
      img.onerror=function(){img.remove();};
      img.src='https://media.local/'+String(d.photo).replace(/^\\/+/, '');
      a.appendChild(img);
    }
    return a;
  }
  function render(data){
    if(!data || data.kind!=='list') return;
    document.body.classList.toggle('demo', !!data.demo);
    var dialogs=data.dialogs||[];
    var sc=listEl.scrollTop;
    listEl.innerHTML='';
    dialogs.forEach(function(d, idx){
      var row=document.createElement('div'); row.className='row';
      row.appendChild(buildAvatar(d));
      var main=document.createElement('div'); main.className='main';
      var line1=document.createElement('div'); line1.className='line1';
      var nm=document.createElement('div'); nm.className='name'; nm.textContent=d.title||''; line1.appendChild(nm);
      if(d.muted) line1.innerHTML+=SVG_MUTE;
      if(d.verified) line1.innerHTML+=SVG_VER;
      var sp=document.createElement('div'); sp.className='sp'; line1.appendChild(sp);
      if(d.last_out){
        var tk=document.createElement('span'); tk.className='ticks '+(d.last_read?'read':'sent');
        tk.textContent=d.last_read?'\\u2713\\u2713':'\\u2713'; line1.appendChild(tk);
      }
      var tm=document.createElement('span'); tm.className='time'; tm.textContent=d.last_time||''; line1.appendChild(tm);
      main.appendChild(line1);
      var line2=document.createElement('div'); line2.className='line2';
      var pv=document.createElement('div'); pv.className='preview'; pv.textContent=d.last_text||''; line2.appendChild(pv);
      main.appendChild(line2);
      row.appendChild(main);
      var un=parseInt(d.unread||0,10);
      if(un>0){
        var pill=document.createElement('div'); pill.className='unread'+(d.muted?' muted':''); pill.textContent=un>999?'999+':String(un);
        row.appendChild(pill);
      } else if(d.pinned){
        var pin=document.createElement('div'); pin.innerHTML=SVG_PIN; row.appendChild(pin);
      }
      row.addEventListener('click', function(){
        row.classList.add('pressed');
        setTimeout(function(){row.classList.remove('pressed');}, 220);
        try{ window.chrome.webview.postMessage(JSON.stringify({type:'tap', id:d.id})); }catch(e){}
      });
      listEl.appendChild(row);
    });
    emptyEl.style.display=dialogs.length?'none':'block';
    listEl.scrollTop=sc;
    if(data.tap!=null && listEl.children[data.tap]){
      var r=listEl.children[data.tap];
      r.classList.add('pressed');
      setTimeout(function(){r.classList.remove('pressed');}, 650);
    }
  }
  if(window.chrome && chrome.webview){
    chrome.webview.addEventListener('message', function(e){
      try{ render(JSON.parse(e.data)); }catch(err){}
    });
  }
  function tickClock(){
    var d=new Date();
    var p=function(n){return (n<10?'0':'')+n;};
    document.getElementById('clock').textContent=p(d.getHours())+':'+p(d.getMinutes());
  }
  tickClock(); setInterval(tickClock, 10000);
})();
</script>
</body>
</html>
"""


TEST_HTML = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WebView2 test</title>
<style>
body{background:#0b3d91;color:#fff;font-family:Roboto,'Segoe UI',sans-serif;margin:0;height:100vh;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:24px;box-sizing:border-box}
h1{font-size:36px;font-weight:700;margin:0 0 14px}
p{font-size:16px;line-height:1.55;opacity:.95}
</style>
</head>
<body>
<h1>WEBVIEW OK</h1>
<p>Тестовая страница внутри Tk-слота загрузилась локально.<br>Если ты видишь этот текст — контроллер WebView2 работает и рисует страницу.</p>
<script>try{window.chrome.webview.postMessage(JSON.stringify({type:'hello', page:'test'}));}catch(e){}</script>
</body>
</html>
"""


def ensure_webroot(data_dir=None) -> Path:
    """Write phone.html + copy Roboto into DATA_DIR/cache/warm_phone/webroot (idempotent)."""
    if data_dir is None:
        from core.paths import DATA_DIR

        data_dir = DATA_DIR
    root = Path(data_dir) / "cache" / "warm_phone" / "webroot"
    (root / "fonts").mkdir(parents=True, exist_ok=True)
    html_path = root / "phone.html"
    try:
        current = html_path.read_text(encoding="utf-8") if html_path.exists() else None
    except Exception:
        current = None
    if current != PHONE_HTML:
        html_path.write_text(PHONE_HTML, encoding="utf-8")
    test_path = root / "test.html"
    try:
        current_test = test_path.read_text(encoding="utf-8") if test_path.exists() else None
    except Exception:
        current_test = None
    if current_test != TEST_HTML:
        test_path.write_text(TEST_HTML, encoding="utf-8")
    for name in ("Roboto-Regular.ttf", "Roboto-Medium.ttf", "Roboto-Bold.ttf"):
        src = resource_path(f"assets/fonts/{name}")
        dst = root / "fonts" / name
        try:
            if src.exists() and (not dst.exists() or dst.stat().st_size != src.stat().st_size):
                shutil.copyfile(src, dst)
        except Exception:
            pass
    return root


def state_for_js(screen_state) -> dict:
    """Backend screen-state -> webview payload (chat-list slice: list only)."""
    scr = screen_state or {}
    return {"kind": "list", "dialogs": scr.get("dialogs") or []}
