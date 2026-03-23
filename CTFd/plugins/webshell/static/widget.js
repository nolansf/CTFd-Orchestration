/**
 * CTFd WebShell Widget
 * Loaded on every player page via register_plugin_script().
 *
 * Flow:
 *  1. On DOMContentLoaded, call /api/v1/users/me to check if the visitor
 *     is a logged-in, non-admin player.
 *  2. If yes, inject the XTerm/Socket.IO dependencies and show the tab.
 *  3. Tab click → lazy-init terminal + connect to /ws/socket.io on /shell namespace.
 *  4. sessionStorage remembers open/closed state across page navigations.
 */
(function () {
'use strict';

/* ── Auth check — runs before anything else ──────────────────────────────── */
function init() {
  fetch('/api/v1/users/me', { credentials: 'same-origin' })
    .then(function(r){ return r.ok ? r.json() : null; })
    .then(function(data){
      if (!data || !data.data) return;           // not logged in
      var user = data.data;
      if (user.type === 'admin') return;         // skip for admins
      if (!user.team_id && !user.id) return;     // no account
      buildWidget();
    })
    .catch(function(){});                        // silently skip on error
}

/* ── Build DOM ───────────────────────────────────────────────────────────── */
function buildWidget() {
  // Tab
  var tab = document.createElement('div');
  tab.id = 'ws-tab';
  tab.innerHTML =
    '<span class="ws-dot connecting" id="ws-dot"></span>' +
    '<span class="ws-tab-lbl">Terminal</span>' +
    '<span class="ws-new-badge" id="ws-badge">NEW</span>';
  tab.title = 'Open / close your CTF terminal';
  tab.onclick = wsToggle;
  tab.classList.add('ws-visible');

  // Window
  var win = document.createElement('div');
  win.id = 'ws-win';
  win.innerHTML =
    '<div id="ws-rz"></div>' +
    '<div id="ws-bar">' +
      '<div class="ws-lights">' +
        '<span id="ws-lc" title="Close"></span>' +
        '<span id="ws-lm" title="Minimize"></span>' +
        '<span id="ws-lf" title="Fullscreen"></span>' +
      '</div>' +
      '<span class="ws-title">🐚 CTF Terminal</span>' +
      '<span class="ws-pill connecting" id="ws-pill">–</span>' +
    '</div>' +
    '<div id="ws-body">' +
      '<div id="ws-term"></div>' +
      '<div id="ws-ov">' +
        '<div class="ws-spin" id="ws-spin"></div>' +
        '<h4 id="ws-ov-h">Click the tab to open your shell</h4>' +
        '<p id="ws-ov-p">Persistent CTF terminal — survives page navigation</p>' +
        '<button id="ws-ov-btn" style="display:none">▶ Reconnect</button>' +
      '</div>' +
    '</div>';

  document.body.appendChild(tab);
  document.body.appendChild(win);

  // Button wiring
  document.getElementById('ws-lc').onclick = wsClose;
  document.getElementById('ws-lm').onclick = wsToggle;
  document.getElementById('ws-lf').onclick  = wsFull;
  document.getElementById('ws-ov-btn').onclick = wsStart;

  setupDrag();
  setupResize();

  // Restore open state across navigations
  if (sessionStorage.getItem('ws_open') === '1') {
    setTimeout(wsOpen, 700);
  }
}

/* ── State ───────────────────────────────────────────────────────────────── */
var socket=null, term=null, fit=null;
var isOpen=false, isConn=false, inited=false, isFull=false;

/* ── Public handlers ─────────────────────────────────────────────────────── */
function wsToggle(){ isOpen ? wsMin() : wsOpen(); }

function wsOpen(){
  if (!inited) wsInit();
  isOpen = true;
  document.getElementById('ws-win').classList.add('open');
  document.getElementById('ws-tab').classList.remove('activity');
  document.getElementById('ws-badge').classList.remove('on');
  sessionStorage.setItem('ws_open','1');
  setTimeout(function(){ if(fit) fit.fit(); }, 260);
}

function wsMin(){
  isOpen = false;
  document.getElementById('ws-win').classList.remove('open');
  if (isFull){ document.getElementById('ws-win').removeAttribute('style'); isFull=false; }
  sessionStorage.setItem('ws_open','0');
}

function wsClose(){
  wsMin();
  if (socket){ socket.disconnect(); socket=null; }
  isConn=false; inited=false; term=null; fit=null;
  var t = document.getElementById('ws-term');
  if (t) t.innerHTML='';
  pill('disconnected','Closed');
}

function wsFull(){
  var w = document.getElementById('ws-win');
  if (!isFull){
    w.style.cssText='position:fixed;inset:0;width:100vw;height:100vh;max-width:none;max-height:none;border-radius:0;right:0;bottom:0;';
    isFull=true;
  } else {
    w.removeAttribute('style'); isFull=false;
  }
  setTimeout(function(){ if(fit) fit.fit(); },100);
}

function wsStart(){
  if (!socket) return;
  ov('Starting…','Creating your container');
  socket.emit('shell_start',{ cols: term?term.cols:80, rows: term?term.rows:24 });
}

/* ── Lazy init — only runs on first open ────────────────────────────────── */
function wsInit(){
  inited = true;
  loadDeps(function(){
    term = new Terminal({
      cursorBlink:true, cursorStyle:'block', fontSize:13,
      fontFamily:'"Cascadia Code","Fira Code","SF Mono",Consolas,monospace',
      theme:{
        background:'#0d1117',foreground:'#c9d1d9',cursor:'#c9d1d9',
        selectionBackground:'#264f78',
        black:'#000',red:'#ff7b72',green:'#3fb950',yellow:'#d29922',
        blue:'#58a6ff',magenta:'#bc8cff',cyan:'#39c5cf',white:'#b1bac4',
        brightBlack:'#6e7681',brightRed:'#ffa198',brightGreen:'#56d364',
        brightYellow:'#e3b341',brightBlue:'#79c0ff',brightMagenta:'#d2a8ff',
        brightCyan:'#56d4dd',brightWhite:'#f0f6fc',
      },
      scrollback:5000, allowProposedApi:true,
    });
    fit = new FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open(document.getElementById('ws-term'));
    fit.fit();
    term.onData(function(d){ if(socket&&isConn) socket.emit('shell_input',{data:d}); });
    window.addEventListener('resize', function(){
      if (fit&&isOpen){ fit.fit(); if(socket&&isConn) socket.emit('shell_resize',{cols:term.cols,rows:term.rows}); }
    });
    wsConnect();
  });
}

/* ── Load XTerm + Socket.IO dynamically (only when needed) ──────────────── */
function loadDeps(cb){
  var deps = [
    'https://cdn.socket.io/4.5.4/socket.io.min.js',
    'https://cdn.jsdelivr.net/npm/xterm@5.3.0/css/xterm.css',
    'https://cdn.jsdelivr.net/npm/xterm@5.3.0/lib/xterm.min.js',
    'https://cdn.jsdelivr.net/npm/xterm-addon-fit@0.8.0/lib/xterm-addon-fit.min.js',
  ];
  var loaded = 0;
  deps.forEach(function(url){
    var el;
    if (url.endsWith('.css')){
      el = document.createElement('link');
      el.rel='stylesheet'; el.href=url;
      el.onload=function(){ if(++loaded===deps.length) cb(); };
    } else {
      el = document.createElement('script');
      el.src=url;
      el.onload=function(){ if(++loaded===deps.length) cb(); };
    }
    document.head.appendChild(el);
  });
}

/* ── Socket.IO connection ────────────────────────────────────────────────── */
function wsConnect(){
  pill('connecting','Connecting…');
  ov('Connecting…','Establishing connection to your container');

  socket = io('/shell', { path:'/socket.io', transports:['websocket','polling'] });

  socket.on('connect',        function(){   pill('connecting','Starting…'); wsStart(); });
  socket.on('disconnect',     function(){   isConn=false; pill('disconnected','Disconnected'); ov('Disconnected','Connection lost.',true); notify(); });
  socket.on('connect_error',  function(e){
    pill('disconnected','Offline');
    ov('Shell Unavailable',
       'No container backend is reachable yet. You can still browse the CTF — click Retry when ready.',
       true);
    var btn = document.getElementById('ws-ov-btn');
    btn.textContent = '↺ Retry';
    btn.onclick = function(){ wsClose(); wsInit(); };
  });
  socket.on('shell_ready',    function(d){  isConn=true; hideOv(); pill('connected','Connected as '+d.user); term.focus(); });
  socket.on('shell_output',   function(d){  if(d.data){ term.write(atob(d.data)); if(!isOpen) notify(); } });
  socket.on('shell_closed',   function(d){  isConn=false; if(term) term.write('\r\n\x1b[33m[Session ended: '+d.message+']\x1b[0m\r\n'); pill('disconnected','Session ended'); ov('Session Ended',d.message,true); });
  socket.on('error',          function(d){  if(term) term.write('\r\n\x1b[31m[Error: '+d.message+']\x1b[0m\r\n'); });
}

/* ── UI helpers ──────────────────────────────────────────────────────────── */
function pill(cls,txt){
  var d=document.getElementById('ws-dot');
  var p=document.getElementById('ws-pill');
  if(d) d.className='ws-dot '+cls;
  if(p){ p.className='ws-pill '+cls; p.textContent=txt; }
}
function ov(h,p,btn){
  document.getElementById('ws-ov-h').textContent=h;
  document.getElementById('ws-ov-p').textContent=p;
  document.getElementById('ws-spin').style.display=btn?'none':'block';
  document.getElementById('ws-ov-btn').style.display=btn?'block':'none';
  document.getElementById('ws-ov').classList.remove('off');
}
function hideOv(){ document.getElementById('ws-ov').classList.add('off'); }
function notify(){
  document.getElementById('ws-tab').classList.add('activity');
  document.getElementById('ws-badge').classList.add('on');
}

/* ── Drag ────────────────────────────────────────────────────────────────── */
function setupDrag(){
  var bar=document.getElementById('ws-bar');
  var win=document.getElementById('ws-win');
  var d=false,sx,sy,or_,ob_;
  bar.addEventListener('mousedown',function(e){
    if(e.target.closest&&e.target.closest('.ws-lights'))return;
    d=true;sx=e.clientX;sy=e.clientY;
    var r=win.getBoundingClientRect();
    or_=window.innerWidth-r.right;ob_=window.innerHeight-r.bottom;
    e.preventDefault();
  });
  document.addEventListener('mousemove',function(e){
    if(!d)return;
    win.style.right=Math.max(0,or_-(e.clientX-sx))+'px';
    win.style.bottom=Math.max(0,ob_-(e.clientY-sy))+'px';
    win.style.left='auto';win.style.top='auto';
  });
  document.addEventListener('mouseup',function(){d=false;});
}

/* ── Resize ──────────────────────────────────────────────────────────────── */
function setupResize(){
  var h=document.getElementById('ws-rz');
  var w=document.getElementById('ws-win');
  var r=false,sx,sy,sw,sh;
  h.addEventListener('mousedown',function(e){
    r=true;sx=e.clientX;sy=e.clientY;sw=w.offsetWidth;sh=w.offsetHeight;
    e.preventDefault();e.stopPropagation();
  });
  document.addEventListener('mousemove',function(e){
    if(!r)return;
    w.style.width=Math.max(300,sw+(sx-e.clientX))+'px';
    w.style.height=Math.max(160,sh+(sy-e.clientY))+'px';
    if(fit)fit.fit();
  });
  document.addEventListener('mouseup',function(){ if(r){r=false;if(fit)fit.fit();} });
}

/* ── Kick off auth check after DOM is ready ──────────────────────────────── */
if (document.readyState==='loading'){
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}

}());