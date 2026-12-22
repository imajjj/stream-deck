/* ==========================================================================
   Custom Stream Deck - Zero-Latency WebSocket Client + Instant Wake Auto-Reconnect
   ========================================================================== */
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);

  const S = {
    token: localStorage.getItem('sd_token') || '',
    buttons: [],
    settings: {},
    toggles: {},
    tunnel: { status: 'stopped', public_url: '' },
    lanUrl: location.origin,
    qrMode: 'auto',
    editMode: false,
    ws: null,
    reconnTimer: null,
    pingTimer: null,
    pongWatch: null,
    backoffMs: 250,
    pinBuf: '',
    editId: null,
    editIsNew: false,
    editType: 'open_url',
    editSteps: [],
    dragId: null,
    recHotkey: false,
    discovered: null,
    audioCtx: null
  };

  // ==================== Instant Feedback ====================
  function beep(err = false) {
    if (!S.settings.sound_feedback) return;
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!S.audioCtx && AC) S.audioCtx = new AC();
      if (!S.audioCtx) return;
      if (S.audioCtx.state === 'suspended') S.audioCtx.resume();
      const o = S.audioCtx.createOscillator();
      const g = S.audioCtx.createGain();
      o.connect(g);
      g.connect(S.audioCtx.destination);
      const t = S.audioCtx.currentTime;
      o.frequency.setValueAtTime(err ? 180 : 660, t);
      o.frequency.exponentialRampToValueAtTime(err ? 100 : 340, t + 0.045);
      g.gain.setValueAtTime(0.055, t);
      g.gain.exponentialRampToValueAtTime(0.001, t + 0.05);
      o.start(t);
      o.stop(t + 0.05);
    } catch (_) {}
  }

  function vibe(p = 15) {
    if (S.settings.haptic_feedback && navigator.vibrate) {
      try { navigator.vibrate(p); } catch (_) {}
    }
  }

  let toastT = null;
  function toast(msg, err = false) {
    const el = $('toast');
    el.textContent = msg;
    el.className = err ? 'toast err' : 'toast';
    clearTimeout(toastT);
    toastT = setTimeout(() => el.classList.add('hidden'), err ? 3200 : 1900);
  }

  // ==================== Auth & Boot ====================
  async function boot() {
    const params = new URLSearchParams(location.search);
    const urlTok = params.get('token');
    const openQr = params.get('qr') === '1';
    if (urlTok) {
      S.token = urlTok;
      localStorage.setItem('sd_token', urlTok);
      history.replaceState({}, '', '/');
    }
    if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});

    try {
      const r = await fetch('/api/auth/status', { headers: S.token ? { 'X-Deck-Token': S.token } : {} });
      const info = await r.json();
      if (!info.authorized && info.local_token) {
        S.token = info.local_token;
        localStorage.setItem('sd_token', S.token);
        info.authorized = true;
      }
      S.lanUrl = info.lan_url || location.origin;
      S.tunnel = info.tunnel || S.tunnel;
      $('pinTitle').textContent = info.title || 'CUSTOM STREAM DECK';

      if (info.authorized) {
        $('pinScreen').classList.add('hidden');
        connectWS(true);
        if (openQr) setTimeout(() => { updateQrUI(); openModal('qrModal'); }, 200);
      } else {
        showPin();
      }
    } catch (_) {
      setConn(false, 'إعادة الاتصال...');
      setTimeout(boot, 1200);
    }
  }

  function showPin() {
    S.pinBuf = '';
    renderPinDots();
    $('pinMsg').textContent = '';
    $('pinScreen').classList.remove('hidden');
  }

  function renderPinDots() {
    $('pinDots').querySelectorAll('span').forEach((sp, i) => sp.classList.toggle('on', i < S.pinBuf.length));
  }

  async function submitPin() {
    if (!S.pinBuf) return;
    try {
      const r = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pin: S.pinBuf })
      });
      const d = await r.json();
      if (!r.ok || !d.ok) {
        $('pinMsg').textContent = d.error || 'رمز خاطئ';
        $('pinDots').classList.remove('shake');
        void $('pinDots').offsetWidth;
        $('pinDots').classList.add('shake');
        S.pinBuf = '';
        renderPinDots();
        return;
      }
      S.token = d.token;
      localStorage.setItem('sd_token', S.token);
      $('pinScreen').classList.add('hidden');
      connectWS(true);
    } catch (_) {
      $('pinMsg').textContent = 'تعذر الاتصال بالسيرفر';
    }
  }

  // ==================== Zero-Latency WebSocket + Instant Wake Auto-Reconnect ====================
  function setConn(on, text) {
    const p = $('connPill');
    p.classList.toggle('on', on);
    p.classList.toggle('off', !on);
    $('connTxt').textContent = text;
  }

  function connectWS(immediate = false) {
    clearTimeout(S.reconnTimer);
    clearInterval(S.pingTimer);
    clearTimeout(S.pongWatch);

    if (S.ws) {
      try { S.ws.onclose = null; S.ws.close(); } catch (_) {}
      S.ws = null;
    }

    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${proto}//${location.host}/ws?token=${encodeURIComponent(S.token)}`);
    S.ws = ws;
    if (immediate) setConn(false, 'جاري الاتصال...');

    ws.onopen = () => {
      S.backoffMs = 250;
      setConn(true, 'متصل');
      startHeartbeat();
    };

    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }

      if (msg.type === 'pong') {
        clearTimeout(S.pongWatch);
        if (msg.ts) {
          const rtt = Math.max(1, Math.round(performance.now() - msg.ts));
          $('latPill').textContent = `⚡ ${rtt}ms`;
        }
        return;
      }
      if (msg.type === 'state') {
        S.buttons = msg.buttons || [];
        S.settings = msg.settings || {};
        S.toggles = msg.toggles || {};
        S.tunnel = msg.tunnel || S.tunnel;
        S.lanUrl = msg.lan_url || S.lanUrl;
        applySettings();
        renderDeck();
        updateQrUI();
        return;
      }
      if (msg.type === 'toggles') {
        S.toggles = msg.toggles || {};
        renderDeck();
        return;
      }
      if (msg.type === 'tunnel') {
        S.tunnel = msg.tunnel || S.tunnel;
        updateQrUI();
        return;
      }
      if (msg.type === 'result') {
        const el = document.querySelector(`[data-id="${msg.button_id}"]`);
        if (msg.ok) {
          if (el) { el.classList.add('ok-flash'); setTimeout(() => el.classList.remove('ok-flash'), 260); }
          $('latPill').textContent = `⚡ ${msg.exec_ms}ms`;
          toast(`✓ ${msg.message} (${msg.exec_ms}ms)`);
        } else {
          beep(true);
          vibe([30, 25, 30]);
          if (el) { el.classList.add('err-flash'); setTimeout(() => el.classList.remove('err-flash'), 350); }
          toast(`❌ ${msg.error || 'فشل التنفيذ'}`, true);
        }
      }
    };

    ws.onclose = (ev) => {
      clearInterval(S.pingTimer);
      clearTimeout(S.pongWatch);
      if (ev.code === 4401) {
        showPin();
        return;
      }
      setConn(false, 'إعادة الاتصال...');
      scheduleReconnect();
    };

    ws.onerror = () => {
      try { ws.close(); } catch (_) {}
    };
  }

  function scheduleReconnect() {
    clearTimeout(S.reconnTimer);
    const delay = S.backoffMs;
    S.backoffMs = Math.min(3000, Math.round(S.backoffMs * 1.5));
    S.reconnTimer = setTimeout(() => connectWS(false), delay);
  }

  function startHeartbeat() {
    clearInterval(S.pingTimer);
    const sendPing = () => {
      if (!S.ws || S.ws.readyState !== WebSocket.OPEN) return;
      S.ws.send(JSON.stringify({ type: 'ping', ts: performance.now() }));
      clearTimeout(S.pongWatch);
      // If no pong within 3s (stale socket after iPhone sleep), force instant reconnect!
      S.pongWatch = setTimeout(() => {
        setConn(false, 'تحديث الاتصال...');
        connectWS(true);
      }, 3000);
    };
    sendPing();
    S.pingTimer = setInterval(sendPing, 10000);
  }

  // Instant Auto-Reconnect when iPhone/iPad unlocks screen or switches back to Safari PWA!
  function wakeReconnect() {
    if (!$('pinScreen').classList.contains('hidden')) return;
    if (!S.ws || S.ws.readyState !== WebSocket.OPEN) {
      S.backoffMs = 250;
      connectWS(true);
    } else {
      // Probe immediately to verify socket didn't silently die during iOS sleep
      S.ws.send(JSON.stringify({ type: 'ping', ts: performance.now() }));
      clearTimeout(S.pongWatch);
      S.pongWatch = setTimeout(() => connectWS(true), 1500);
    }
  }

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') wakeReconnect();
  });
  window.addEventListener('focus', wakeReconnect);
  window.addEventListener('pageshow', wakeReconnect);
  window.addEventListener('online', wakeReconnect);

  function wsSend(obj) {
    if (S.ws && S.ws.readyState === WebSocket.OPEN) {
      S.ws.send(JSON.stringify(obj));
      return true;
    }
    toast('⏳ جاري إعادة الاتصال بالسيرفر...', true);
    wakeReconnect();
    return false;
  }

  // ==================== Render Deck ====================
  function applyBgVisual(bgImage, bgDim, bgBlur) {
    const layer = $('bgLayer');
    const dim = $('bgDim');
    const url = String(bgImage || '').trim();
    const dimVal = Math.max(0, Math.min(90, Number(bgDim ?? 55)));
    const blurVal = Math.max(0, Math.min(20, Number(bgBlur ?? 0)));
    if (layer) {
      if (url) {
        const safeCssUrl = url.replace(/"/g, '\\"').replace(/\)/g, '\\)');
        layer.style.backgroundImage = `url("${safeCssUrl}")`;
        layer.style.opacity = '1';
      } else {
        layer.style.backgroundImage = 'none';
        layer.style.opacity = '0';
      }
      layer.style.filter = blurVal > 0 ? `blur(${blurVal}px)` : 'none';
      layer.style.transform = blurVal > 0 ? 'scale(1.06)' : 'none';
    }
    if (dim) {
      dim.style.setProperty('--bg-dim', String(url ? dimVal / 100 : 0));
    }
  }

  function applySettings() {
    const s = S.settings || {};
    const accent = s.accent || '#ef4444';
    document.documentElement.style.setProperty('--accent', accent);
    document.documentElement.style.setProperty('--accent-dark', shade(accent, -55));
    const grid = $('deckGrid');
    grid.style.setProperty('--cols', String(s.cols_tablet || 5));
    grid.style.setProperty('--cols-mobile', String(s.cols_mobile || 3));
    $('brandName').textContent = s.title || 'STREAM DECK';
    document.title = s.title || 'Custom Stream Deck';
    applyBgVisual(s.bg_image, s.bg_dim, s.bg_blur);
  }

  function renderDeck() {
    const grid = $('deckGrid');
    grid.innerHTML = '';

    S.buttons.forEach((btn) => {
      const isOn = Boolean(btn.toggle && S.toggles[btn.id]);
      const label = isOn && btn.active_label ? btn.active_label : btn.label;
      const icon = isOn && btn.active_icon ? btn.active_icon : btn.icon;
      const color = isOn && btn.active_color ? btn.active_color : (btn.color || S.settings.accent || '#ef4444');
      const isCover = Boolean(btn.icon_fill && window.isImageIcon && window.isImageIcon(icon));

      const tile = document.createElement('div');
      tile.className = `tile ${isOn ? 'toggle-on' : ''} ${S.editMode ? 'editing' : ''} ${isCover ? 'cover-mode' : ''}`;
      tile.dataset.id = btn.id;
      tile.style.setProperty('--c', color);

      let extra = '';
      if (btn.toggle) extra += `<span class="tile-dot"></span>`;
      if (btn.action_type === 'multi_action') extra += `<span class="tile-tag">×${(btn.steps || []).length}</span>`;

      tile.innerHTML = `${extra}<div class="tile-icon">${window.renderIconHtml(icon)}</div><div class="tile-label">${esc(label)}</div>`;

      if (S.editMode) {
        tile.draggable = true;
        tile.addEventListener('dragstart', () => { S.dragId = btn.id; tile.classList.add('dragging'); });
        tile.addEventListener('dragend', () => { tile.classList.remove('dragging'); S.dragId = null; });
        tile.addEventListener('dragover', (e) => { e.preventDefault(); tile.classList.add('drag-over'); });
        tile.addEventListener('dragleave', () => tile.classList.remove('drag-over'));
        tile.addEventListener('drop', (e) => {
          e.preventDefault();
          tile.classList.remove('drag-over');
          if (S.dragId && S.dragId !== btn.id) reorder(S.dragId, btn.id);
        });
        tile.onclick = () => openBtnModal(btn);
      } else {
        tile.onclick = () => {
          beep(false);
          vibe(15);
          tile.classList.add('tap');
          setTimeout(() => tile.classList.remove('tap'), 120);
          wsSend({ type: 'press', button_id: btn.id, req_id: Date.now() });
        };
      }
      grid.appendChild(tile);
    });

    if (S.editMode) {
      const add = document.createElement('div');
      add.className = 'tile add-card';
      add.innerHTML = `<div class="tile-icon"><span class="icon-emoji">➕</span></div><div class="tile-label">إضافة زر</div>`;
      add.onclick = () => openBtnModal(null);
      grid.appendChild(add);
    }
  }

  function reorder(fromId, toId) {
    const arr = [...S.buttons];
    const a = arr.findIndex((b) => b.id === fromId);
    const b = arr.findIndex((b) => b.id === toId);
    if (a < 0 || b < 0) return;
    const [m] = arr.splice(a, 1);
    arr.splice(b, 0, m);
    wsSend({ type: 'save_buttons', buttons: arr });
  }

  // ==================== Button Customizer Modal ====================
  function buildIconGallery() {
    const g = $('iconGallery');
    g.innerHTML = '';
    Object.entries(window.DECK_ICONS).forEach(([k, svg]) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'ico-pick';
      b.dataset.val = `svg:${k}`;
      b.innerHTML = svg;
      b.onclick = () => { $('fIcon').value = `svg:${k}`; syncPreview(); };
      g.appendChild(b);
    });
  }

  function syncPreview() {
    const icon = $('fIcon').value.trim() || 'svg:rocket';
    const isCover = Boolean($('fIconFill')?.checked && window.isImageIcon && window.isImageIcon(icon));
    $('previewIcon').innerHTML = window.renderIconHtml(icon);
    $('previewLabel').textContent = $('fLabel').value.trim() || 'زر جديد';
    $('previewTile').style.setProperty('--c', $('fColor').value || '#ef4444');
    $('previewTile').classList.toggle('cover-mode', isCover);
    document.querySelectorAll('.ico-pick').forEach((x) => x.classList.toggle('sel', x.dataset.val === icon));
  }

  async function uploadImageFile(endpoint, file) {
    if (!file) return null;
    if (file.size > 10 * 1024 * 1024) {
      toast('❌ حجم الصورة يجب أن يكون أقل من 10MB', true);
      return null;
    }
    try {
      const r = await fetch(endpoint, {
        method: 'POST',
        headers: {
          'X-Deck-Token': S.token,
          'X-Filename': encodeURIComponent(file.name || 'image.png'),
          'Content-Type': file.type || 'application/octet-stream'
        },
        body: file
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || !d.ok) {
        toast(`❌ ${d.detail || d.error || 'فشل رفع الصورة'}`, true);
        return null;
      }
      return d.url;
    } catch (_) {
      toast('❌ تعذر رفع الصورة', true);
      return null;
    }
  }

  function setActionType(type, sourceObj = {}) {
    S.editType = type;
    S.recHotkey = false;
    document.querySelectorAll('#typeGrid .type-btn').forEach((b) => b.classList.toggle('active', b.dataset.type === type));
    const box = $('actionFields');
    box.innerHTML = '';

    if (type === 'open_url') {
      const br = sourceObj.browser || 'brave';
      box.innerHTML = `
        <div class="field"><label>الرابط (URL)</label><input type="url" id="aUrl" value="${escA(sourceObj.url || '')}" placeholder="https://www.youtube.com" dir="ltr" /></div>
        <div class="field"><label>المتصفح على البي سي</label>
          <select id="aBrowser">
            <option value="brave" ${br === 'brave' ? 'selected' : ''}>Brave (أو المتصفح الافتراضي تلقائياً)</option>
            <option value="chrome" ${br === 'chrome' ? 'selected' : ''}>Google Chrome</option>
            <option value="edge" ${br === 'edge' ? 'selected' : ''}>Microsoft Edge</option>
            <option value="default" ${br === 'default' ? 'selected' : ''}>المتصفح الافتراضي في ويندوز</option>
          </select>
        </div>`;
    } else if (type === 'launch_app') {
      box.innerHTML = `
        <div class="field"><label>مسار البرنامج (.exe / .lnk / steam://)</label><input type="text" id="aPath" value="${escA(sourceObj.path || '')}" placeholder="C:\\Program Files\\... أو steam://rungameid/381210" dir="ltr" /></div>
        <div class="field"><label>معاملات إضافية (اختياري)</label><input type="text" id="aArgs" value="${escA(sourceObj.args || '')}" dir="ltr" /></div>
        <div class="field"><label>🔍 اختيار سريع من برامج وألعاب جهازك:</label><div id="discBox" class="disc-list">جاري الفحص...</div></div>`;
      loadDiscovered();
    } else if (type === 'hotkey') {
      box.innerHTML = `
        <div class="field"><label>اختصار الكيبورد</label>
          <div class="hk-row">
            <input type="text" id="aKeys" value="${escA(sourceObj.keys || '')}" placeholder="ctrl+shift+m أو alt+s" dir="ltr" />
            <button type="button" id="recBtn" class="btn-small btn-neon rec-btn">🎙️ تسجيل</button>
          </div>
        </div>`;
      $('recBtn').onclick = () => {
        S.recHotkey = !S.recHotkey;
        $('recBtn').classList.toggle('on', S.recHotkey);
        $('recBtn').textContent = S.recHotkey ? '⏺️ اضغط المفاتيح...' : '🎙️ تسجيل';
      };
    } else if (type === 'multi_action') {
      box.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
          <span style="font-size:12px;color:#a1a1aa;">الخطوات تُنفّذ بالترتيب:</span>
          <button type="button" id="addStepBtn" class="btn-small btn-neon">➕ خطوة</button>
        </div>
        <div id="stepsWrap"></div>`;
      $('addStepBtn').onclick = () => {
        S.editSteps.push({ action_type: 'open_url', url: '', browser: 'brave', delay_ms: 300 });
        renderSteps();
      };
      renderSteps();
    }
  }

  function renderSteps() {
    const wrap = $('stepsWrap');
    if (!wrap) return;
    wrap.innerHTML = '';
    if (!S.editSteps.length) {
      wrap.innerHTML = `<div style="font-size:11px;color:#a1a1aa;">اضغط "➕ خطوة" لإضافة أوامر متتالية.</div>`;
      return;
    }
    S.editSteps.forEach((st, i) => {
      const val = st.url || st.path || st.keys || '';
      const c = document.createElement('div');
      c.className = 'step-card';
      c.innerHTML = `
        <div class="step-head"><span>خطوة ${i + 1}</span><button type="button" class="btn-small" data-rm="${i}">حذف</button></div>
        <div class="row">
          <div class="field f1"><label>تأخير (ms)</label><input type="number" min="0" step="100" value="${st.delay_ms || 0}" data-sd="${i}" /></div>
          <div class="field f2"><label>نوع الخطوة</label>
            <select data-st="${i}">
              <option value="open_url" ${st.action_type === 'open_url' ? 'selected' : ''}>🌐 فتح رابط</option>
              <option value="launch_app" ${st.action_type === 'launch_app' ? 'selected' : ''}>🚀 تشغيل برنامج</option>
              <option value="hotkey" ${st.action_type === 'hotkey' ? 'selected' : ''}>⌨️ اختصار كيبورد</option>
            </select>
          </div>
        </div>
        <div class="field" style="margin:0"><label>الرابط / المسار / الاختصار</label><input type="text" value="${escA(val)}" data-sv="${i}" dir="ltr" /></div>`;
      wrap.appendChild(c);
    });
    wrap.querySelectorAll('[data-rm]').forEach((b) => b.onclick = () => { S.editSteps.splice(+b.dataset.rm, 1); renderSteps(); });
    wrap.querySelectorAll('[data-sd]').forEach((el) => el.onchange = () => { S.editSteps[+el.dataset.sd].delay_ms = +el.value || 0; });
    wrap.querySelectorAll('[data-st]').forEach((el) => el.onchange = () => {
      const i = +el.dataset.st;
      S.editSteps[i] = { action_type: el.value, delay_ms: S.editSteps[i].delay_ms || 0, browser: 'brave' };
      renderSteps();
    });
    wrap.querySelectorAll('[data-sv]').forEach((el) => el.onchange = () => {
      const i = +el.dataset.sv;
      const t = S.editSteps[i].action_type;
      const v = el.value.trim();
      if (t === 'open_url') S.editSteps[i].url = v;
      else if (t === 'launch_app') S.editSteps[i].path = v;
      else S.editSteps[i].keys = v;
    });
  }

  async function loadDiscovered() {
    const box = $('discBox');
    if (!box) return;
    try {
      if (!S.discovered) {
        const r = await fetch('/api/discover', { headers: { 'X-Deck-Token': S.token } });
        S.discovered = await r.json();
      }
      const list = [...(S.discovered.games || []), ...(S.discovered.apps || [])];
      if (!list.length) { box.textContent = 'اكتب المسار يدوياً بالأعلى.'; return; }
      box.innerHTML = '';
      list.forEach((it) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'disc-item';
        b.textContent = it.name;
        b.onclick = () => {
          if ($('aPath')) $('aPath').value = it.path;
          if ($('aArgs')) $('aArgs').value = it.args || '';
          if (!$('fLabel').value.trim() || $('fLabel').value === 'زر جديد') $('fLabel').value = it.name;
          if (it.icon) $('fIcon').value = it.icon;
          syncPreview();
        };
        box.appendChild(b);
      });
    } catch (_) {
      box.textContent = 'تعذر الفحص التلقائي.';
    }
  }

  function openBtnModal(btn) {
    S.editIsNew = !btn;
    const b = btn || { id: `btn_${Date.now()}`, label: 'زر جديد', icon: 'svg:rocket', color: '#ef4444', action_type: 'open_url', url: '', browser: 'brave', toggle: false, steps: [] };
    S.editId = b.id;
    S.editSteps = JSON.parse(JSON.stringify(b.steps || []));

    $('btnModalTitle').textContent = S.editIsNew ? '➕ إضافة زر جديد' : `✏️ تعديل: ${b.label}`;
    $('fLabel').value = b.label || '';
    $('fIcon').value = b.icon || 'svg:rocket';
    if ($('fIconFill')) $('fIconFill').checked = Boolean(b.icon_fill);
    $('fColor').value = b.color || '#ef4444';
    $('fToggle').checked = Boolean(b.toggle);
    $('toggleFields').classList.toggle('hidden', !b.toggle);
    $('fActiveLabel').value = b.active_label || '';
    $('fActiveIcon').value = b.active_icon || 'svg:mic_off';
    $('fActiveColor').value = b.active_color || '#dc2626';

    $('deleteBtn').classList.toggle('hidden', S.editIsNew);
    $('orderRow').classList.toggle('hidden', S.editIsNew);

    setActionType(b.action_type || 'open_url', b);
    syncPreview();
    openModal('btnModal');
  }

  function saveBtn() {
    const obj = {
      id: S.editId,
      label: $('fLabel').value.trim() || 'زر',
      icon: $('fIcon').value.trim() || 'svg:rocket',
      icon_fill: Boolean($('fIconFill')?.checked),
      color: $('fColor').value || '#ef4444',
      action_type: S.editType,
      toggle: Boolean($('fToggle').checked)
    };
    if (obj.toggle) {
      obj.active_label = $('fActiveLabel').value.trim() || obj.label;
      obj.active_icon = $('fActiveIcon').value.trim() || obj.icon;
      obj.active_color = $('fActiveColor').value || '#dc2626';
    }
    if (S.editType === 'open_url') {
      obj.url = $('aUrl')?.value.trim() || '';
      obj.browser = $('aBrowser')?.value || 'brave';
    } else if (S.editType === 'launch_app') {
      obj.path = $('aPath')?.value.trim() || '';
      obj.args = $('aArgs')?.value.trim() || '';
    } else if (S.editType === 'hotkey') {
      obj.keys = $('aKeys')?.value.trim() || '';
    } else if (S.editType === 'multi_action') {
      obj.steps = S.editSteps;
    }

    const next = [...S.buttons];
    if (S.editIsNew) next.push(obj);
    else {
      const idx = next.findIndex((x) => x.id === S.editId);
      if (idx >= 0) next[idx] = obj;
    }
    closeModal('btnModal');
    if (wsSend({ type: 'save_buttons', buttons: next })) toast('💾 تم الحفظ والمزامنة فوراً');
  }

  function moveEditBtn(delta) {
    const arr = [...S.buttons];
    const i = arr.findIndex((b) => b.id === S.editId);
    const j = i + delta;
    if (i < 0 || j < 0 || j >= arr.length) return;
    const [m] = arr.splice(i, 1);
    arr.splice(j, 0, m);
    wsSend({ type: 'save_buttons', buttons: arr });
  }

  // ==================== QR & Settings ====================
  function updateQrUI() {
    const t = S.tunnel || {};
    $('qrAutoBtn').classList.toggle('active', S.qrMode === 'auto');
    $('qrLanBtn').classList.toggle('active', S.qrMode === 'lan');
    if (S.qrMode === 'auto' && t.status === 'connected' && t.public_url) {
      $('qrStatus').textContent = '🟢 جاهز للربط الفوري المشفر (واي فاي / 5G)';
      $('qrStatus').className = 'qr-status ok';
      $('qrUrl').textContent = t.public_url;
      $('qrImg').src = `/api/qr.png?mode=auto&t=${encodeURIComponent(t.public_url)}`;
    } else if (S.qrMode === 'auto' && t.status === 'starting') {
      $('qrStatus').textContent = '⏳ جاري تجهيز رابط HTTPS الفوري...';
      $('qrStatus').className = 'qr-status';
      $('qrUrl').textContent = 'جاري التجهيز...';
    } else {
      $('qrStatus').textContent = '🏠 رابط الشبكة المحلية (نفس الواي فاي)';
      $('qrStatus').className = 'qr-status ok';
      $('qrUrl').textContent = S.lanUrl;
      $('qrImg').src = `/api/qr.png?mode=lan&t=${Date.now()}`;
    }
  }

  function openSettings() {
    const s = S.settings || {};
    if ($('sBgUrl')) $('sBgUrl').value = s.bg_image || '';
    const dim = s.bg_dim != null ? Number(s.bg_dim) : 55;
    const blur = s.bg_blur != null ? Number(s.bg_blur) : 0;
    if ($('sBgDim')) { $('sBgDim').value = String(dim); $('sBgDimVal').textContent = `${dim}%`; }
    if ($('sBgBlur')) { $('sBgBlur').value = String(blur); $('sBgBlurVal').textContent = `${blur}px`; }
    $('sTitle').value = s.title || 'CUSTOM STREAM DECK';
    $('sAccent').value = s.accent || '#ef4444';
    $('sColsTablet').value = String(s.cols_tablet || 5);
    $('sColsMobile').value = String(s.cols_mobile || 3);
    $('sPinEnabled').checked = s.pin_enabled !== false;
    $('sPinCode').value = s.pin_code || '1234';
    $('sInstantHttps').checked = s.instant_https !== false;
    $('sSound').checked = s.sound_feedback !== false;
    $('sHaptic').checked = s.haptic_feedback !== false;
    openModal('settingsModal');
  }

  function saveSettings() {
    const s = {
      title: $('sTitle').value.trim() || 'CUSTOM STREAM DECK',
      accent: $('sAccent').value || '#ef4444',
      bg_image: $('sBgUrl')?.value.trim() || '',
      bg_dim: Number($('sBgDim')?.value ?? 55),
      bg_blur: Number($('sBgBlur')?.value ?? 0),
      cols_tablet: Number($('sColsTablet').value || 5),
      cols_mobile: Number($('sColsMobile').value || 3),
      pin_enabled: Boolean($('sPinEnabled').checked),
      pin_code: $('sPinCode').value.trim() || '1234',
      instant_https: Boolean($('sInstantHttps').checked),
      sound_feedback: Boolean($('sSound').checked),
      haptic_feedback: Boolean($('sHaptic').checked)
    };
    closeModal('settingsModal');
    if (wsSend({ type: 'save_settings', settings: s })) toast('✓ تم حفظ الإعدادات');
  }

  // ==================== Helpers & Events ====================
  function openModal(id) { $(id).classList.remove('hidden'); }
  function closeModal(id) {
    S.recHotkey = false;
    if (id === 'settingsModal') applySettings();
    $(id).classList.add('hidden');
  }
  function esc(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  function escA(s) { return esc(s).replace(/"/g, '&quot;'); }
  function shade(hex, d) {
    try {
      const n = parseInt(hex.replace('#', ''), 16);
      const r = Math.max(0, Math.min(255, (n >> 16) + d));
      const g = Math.max(0, Math.min(255, ((n >> 8) & 255) + d));
      const b = Math.max(0, Math.min(255, (n & 255) + d));
      return `#${((1 << 24) + (r << 16) + (g << 8) + b).toString(16).slice(1)}`;
    } catch { return hex; }
  }

  function bind() {
    document.querySelectorAll('.pin-pad button[data-n]').forEach((b) => {
      b.onclick = () => {
        if (S.pinBuf.length >= 6) return;
        S.pinBuf += b.dataset.n;
        renderPinDots();
        if (S.pinBuf.length === 4) setTimeout(submitPin, 100);
      };
    });
    $('pinClr').onclick = () => { S.pinBuf = ''; renderPinDots(); };
    $('pinDel').onclick = () => { S.pinBuf = S.pinBuf.slice(0, -1); renderPinDots(); };
    $('pinGo').onclick = submitPin;

    function keyFromEvent(e) {
      const code = e.code || '';
      const codeMap = {
        Backslash: '\\', Delete: 'delete', Backspace: 'backspace', Insert: 'insert',
        Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown',
        Space: 'space', Enter: 'enter', Tab: 'tab', Escape: 'esc',
        ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right',
        Minus: '-', Equal: '=', BracketLeft: '[', BracketRight: ']',
        Semicolon: ';', Quote: "'", Comma: ',', Period: '.', Slash: '/', Backquote: '`',
        PrintScreen: 'prtsc', Pause: 'pause',
        NumpadMultiply: 'num_mul', NumpadAdd: 'num_add', NumpadSubtract: 'num_sub',
        NumpadDecimal: 'num_dec', NumpadDivide: 'num_div', NumpadEnter: 'enter'
      };
      if (codeMap[code]) return codeMap[code];
      if (/^Key[A-Z]$/.test(code)) return code.slice(3).toLowerCase();
      if (/^Digit[0-9]$/.test(code)) return code.slice(5);
      if (/^Numpad[0-9]$/.test(code)) return 'num' + code.slice(6);
      if (/^F([1-9]|1[0-9]|2[0-4])$/.test(code)) return code.toLowerCase();
      return (e.key || '').toLowerCase();
    }

    window.addEventListener('keydown', (e) => {
      if (S.recHotkey) {
        e.preventDefault();
        const code = e.code || '';
        if (['ControlLeft', 'ControlRight', 'ShiftLeft', 'ShiftRight', 'AltLeft', 'AltRight', 'MetaLeft', 'MetaRight'].includes(code)) return;
        const k = (e.key || '').toLowerCase();
        if (['control', 'shift', 'alt', 'meta'].includes(k)) return;
        const mods = [];
        if (e.ctrlKey) mods.push('ctrl');
        if (e.shiftKey) mods.push('shift');
        if (e.altKey) mods.push('alt');
        if (e.metaKey) mods.push('win');
        const combo = [...mods, keyFromEvent(e)].join('+');
        if ($('aKeys')) $('aKeys').value = combo;
        S.recHotkey = false;
        if ($('recBtn')) { $('recBtn').classList.remove('on'); $('recBtn').textContent = '🎙️ تسجيل'; }
        toast(`⌨️ تم تسجيل: ${combo}`);
        return;
      }
      if (!$('pinScreen').classList.contains('hidden')) {
        if (/^[0-9]$/.test(e.key) && S.pinBuf.length < 6) { S.pinBuf += e.key; renderPinDots(); }
        else if (e.key === 'Backspace') { S.pinBuf = S.pinBuf.slice(0, -1); renderPinDots(); }
        else if (e.key === 'Enter') submitPin();
      }
    });

    $('addBtnTop').onclick = () => openBtnModal(null);
    $('editToggleBtn').onclick = () => {
      S.editMode = !S.editMode;
      $('editToggleBtn').classList.toggle('active', S.editMode);
      $('editBar').classList.toggle('hidden', !S.editMode);
      renderDeck();
    };
    $('editDoneBtn').onclick = () => {
      S.editMode = false;
      $('editToggleBtn').classList.remove('active');
      $('editBar').classList.add('hidden');
      renderDeck();
    };

    $('fLabel').oninput = syncPreview;
    $('fIcon').oninput = syncPreview;
    if ($('fIconFill')) $('fIconFill').onchange = syncPreview;
    $('fColor').oninput = syncPreview;

    // Custom button icon uploads
    if ($('fIconUploadBtn') && $('fIconFile')) {
      $('fIconUploadBtn').onclick = () => $('fIconFile').click();
      $('fIconFile').onchange = async (e) => {
        const file = e.target.files?.[0];
        e.target.value = '';
        if (!file) return;
        toast('⏳ جاري رفع الأيقونة...');
        const url = await uploadImageFile('/api/upload/icon', file);
        if (url) {
          $('fIcon').value = url;
          syncPreview();
          toast('✓ تم رفع الأيقونة بنجاح');
        }
      };
    }
    if ($('fActiveIconUploadBtn') && $('fActiveIconFile')) {
      $('fActiveIconUploadBtn').onclick = () => $('fActiveIconFile').click();
      $('fActiveIconFile').onchange = async (e) => {
        const file = e.target.files?.[0];
        e.target.value = '';
        if (!file) return;
        toast('⏳ جاري رفع الأيقونة...');
        const url = await uploadImageFile('/api/upload/icon', file);
        if (url) {
          $('fActiveIcon').value = url;
          toast('✓ تم رفع أيقونة التفعيل');
        }
      };
    }

    // Custom wallpaper upload, clear, and live sliders
    if ($('sBgUploadBtn') && $('sBgFile')) {
      $('sBgUploadBtn').onclick = () => $('sBgFile').click();
      $('sBgFile').onchange = async (e) => {
        const file = e.target.files?.[0];
        e.target.value = '';
        if (!file) return;
        toast('⏳ جاري رفع الخلفية...');
        const url = await uploadImageFile('/api/upload/bg', file);
        if (url) {
          $('sBgUrl').value = url;
          applyBgVisual(url, $('sBgDim').value, $('sBgBlur').value);
          toast('✓ تم تطبيق الخلفية الجديدة على كل الأجهزة');
        }
      };
    }
    if ($('sBgClearBtn')) {
      $('sBgClearBtn').onclick = async () => {
        try {
          const r = await fetch('/api/upload/bg', { method: 'DELETE', headers: { 'X-Deck-Token': S.token } });
          if (r.ok) {
            if ($('sBgUrl')) $('sBgUrl').value = '';
            applyBgVisual('', $('sBgDim')?.value ?? 55, $('sBgBlur')?.value ?? 0);
            toast('✓ تمت إزالة الخلفية');
          }
        } catch (_) {
          toast('❌ تعذر إزالة الخلفية', true);
        }
      };
    }
    const previewBg = () => {
      const dim = Number($('sBgDim')?.value ?? 55);
      const blur = Number($('sBgBlur')?.value ?? 0);
      if ($('sBgDimVal')) $('sBgDimVal').textContent = `${dim}%`;
      if ($('sBgBlurVal')) $('sBgBlurVal').textContent = `${blur}px`;
      applyBgVisual($('sBgUrl')?.value.trim() || '', dim, blur);
    };
    ['sBgDim', 'sBgBlur', 'sBgUrl'].forEach((id) => {
      $(id)?.addEventListener('input', previewBg);
    });
    $('fToggle').onchange = (e) => $('toggleFields').classList.toggle('hidden', !e.target.checked);
    document.querySelectorAll('#typeGrid .type-btn').forEach((b) => b.onclick = () => setActionType(b.dataset.type, {}));
    $('saveBtn').onclick = saveBtn;
    $('deleteBtn').onclick = () => {
      const next = S.buttons.filter((b) => b.id !== S.editId);
      closeModal('btnModal');
      wsSend({ type: 'save_buttons', buttons: next });
      toast('🗑️ تم حذف الزر');
    };
    $('moveLeftBtn').onclick = () => moveEditBtn(-1);
    $('moveRightBtn').onclick = () => moveEditBtn(1);

    $('qrOpenBtn').onclick = () => { updateQrUI(); openModal('qrModal'); };
    $('qrAutoBtn').onclick = () => { S.qrMode = 'auto'; updateQrUI(); };
    $('qrLanBtn').onclick = () => { S.qrMode = 'lan'; updateQrUI(); };
    $('qrCopyBtn').onclick = async () => {
      const u = $('qrUrl').textContent;
      try { await navigator.clipboard.writeText(u); toast('✓ تم نسخ الرابط'); } catch { toast(u); }
    };
    $('qrRestartBtn').onclick = async () => {
      S.qrMode = 'auto';
      S.tunnel = { status: 'starting', public_url: '' };
      updateQrUI();
      await fetch('/api/tunnel/restart', { method: 'POST', headers: { 'X-Deck-Token': S.token } });
    };

    $('settingsOpenBtn').onclick = openSettings;
    $('saveSettingsBtn').onclick = saveSettings;

    document.querySelectorAll('[data-close]').forEach((b) => b.onclick = () => closeModal(b.dataset.close));
    document.querySelectorAll('.backdrop').forEach((bd) => bd.addEventListener('click', (e) => { if (e.target === bd) closeModal(bd.id); }));
  }

  buildIconGallery();
  bind();
  boot();
})();
