(function initBoardPorts(){
  const slot = document.getElementById('ports-slot');
  if (!slot) return;
  const I18N = (typeof window !== 'undefined' && window.__BOARD_I18N__) || null;
  const isEn = () => Boolean(I18N && I18N.isEn());
  const T = (ko, en) => (isEn() ? en : ko);
  const trRole = r => (I18N && I18N.trPortRole ? I18N.trPortRole(r) : String(r || ''));

  const STYLE_ID = 'ports-style';
  if (!document.getElementById(STYLE_ID)) {
    const st = document.createElement('style');
    st.id = STYLE_ID;
    st.textContent = [
      '.ports-slot{position:relative;flex:none;display:inline-flex;align-items:center;margin-left:6px}',
      '.ports-btn{font:inherit;font-size:12.5px;font-weight:600;line-height:1;color:#c9dcf8;background:#13233fcc;border:1px solid #8fb6ff36;border-radius:999px;padding:6px 10px;min-width:68px;text-align:center;font-variant-numeric:tabular-nums;cursor:pointer;white-space:nowrap;transition:background .15s,border-color .15s,color .15s}',
      '.ports-btn:hover,.ports-btn[aria-expanded=true]{background:#1e355ee6;border-color:#8fd0ff80;color:#fff}',
      '.ports-btn:focus-visible{outline:2px solid var(--sky);outline-offset:2px}',
      '.ports-pop{position:fixed;top:56px;right:16px;z-index:20;width:min(380px,calc(100vw - 24px));max-height:min(72vh,520px);display:flex;flex-direction:column;border-radius:14px;background:linear-gradient(160deg,#131d31f8,#0e1626fb);border:1px solid #354769d9;box-shadow:0 14px 36px #030712a8,0 2px 8px #03071277;backdrop-filter:blur(12px);color:var(--d);font-size:13px;overflow:hidden}',
      '.ports-pop[hidden]{display:none}',
      '.ports-hd{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 12px;border-bottom:1px solid #2b375099;flex:none}',
      '.ports-hd strong{font-size:13.5px;color:var(--t)}',
      '.ports-hd-act{display:inline-flex;align-items:center;gap:4px}',
      '.ports-ico-btn{font:inherit;font-size:12px;color:#b8cbe8;background:#1a2b49;border:1px solid #354c7388;border-radius:8px;padding:3px 8px;cursor:pointer}',
      '.ports-ico-btn:hover{background:#243a61;color:#fff}',
      '.ports-list{flex:1 1 auto;min-height:0;overflow-y:auto;padding:6px 10px;display:grid;gap:6px;scrollbar-width:thin;scrollbar-color:#3a5278aa transparent}',
      '.ports-row{display:flex;flex-direction:column;gap:4px;padding:8px 10px;border-radius:10px;background:#16243eb0;border:1px solid #2c416688}',
      '.ports-row.is-prot{border-color:#ffd08a55;background:#24201899}',
      '.ports-top{display:flex;align-items:center;gap:6px;flex-wrap:wrap}',
      '.ports-num{font-variant-numeric:tabular-nums;font-weight:700;font-size:13px;color:var(--sky);background:#8fd0ff18;border:1px solid #8fd0ff40;border-radius:999px;padding:1px 8px}',
      '.ports-role{font-weight:600;color:var(--t);flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.ports-badge{font-size:10.5px;font-weight:600;padding:1px 6px;border-radius:999px;border:1px solid #8fb6ff36;color:#c9dcf8;background:#8fb6ff12;white-space:nowrap}',
      '.ports-badge.self{color:#8be9d0;border-color:#72e2bf4d;background:#72e2bf14}',
      '.ports-badge.prot{color:#ffd08a;border-color:#ffd08a55;background:#ffd08a18}',
      '.ports-badge.ts{color:#d0b3ff;border-color:#b388ff55;background:#b388ff16}',
      '.ports-badge.lan{color:#ffb4b8;border-color:#ff9c9f55;background:#ff9c9f16}',
      '.ports-sub{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11.5px;color:#9eb2d4}',
      '.ports-repo{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.ports-actions{display:inline-flex;align-items:center;gap:5px;flex:none}',
      '.ports-act{font:inherit;font-size:11.5px;color:#d6e6ff;background:#1e3357;border:1px solid #3f5d8f88;border-radius:7px;padding:2px 8px;text-decoration:none;cursor:pointer;line-height:1.4}',
      '.ports-act:hover{background:#294575;color:#fff}',
      '.ports-empty{padding:18px 8px;text-align:center;color:#9eb2d4;font-size:12.5px}',
      '.ports-ft{padding:8px 12px;border-top:1px solid #2b375088;font-size:11.5px;color:#8fa6c9;flex:none}',
      '@media(max-width:720px){.ports-slot{margin-left:auto}.ports-pop{top:auto;bottom:12px;left:12px;right:12px;width:auto;max-height:min(68vh,calc(100vh - 24px))}}',
    ].join('');
    document.head.appendChild(st);
  }

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.id = 'ports-btn';
  btn.className = 'ports-btn';
  btn.setAttribute('aria-haspopup', 'dialog');
  btn.setAttribute('aria-expanded', 'false');
  btn.textContent = T('포트', 'Ports');

  const pop = document.createElement('div');
  pop.id = 'ports-pop';
  pop.className = 'ports-pop';
  pop.setAttribute('role', 'dialog');
  pop.setAttribute('aria-label', T('열린 포트 목록', 'Open ports list'));
  pop.hidden = true;

  slot.appendChild(btn);
  slot.appendChild(pop);

  const esc = s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const scopeBadge = scope => scope === 'tailscale'
    ? '<span class="ports-badge ts">Tailscale</span>'
    : scope === 'lan'
      ? '<span class="ports-badge lan">' + T('외부', 'LAN') + '</span>'
      : '<span class="ports-badge">' + T('로컬', 'Local') + '</span>';

  function formatCopyText(item) {
    const repoPart = item.repo ? (item.repo + (item.branch ? '/' + item.branch : '')) : T('저장소 미확인', 'unknown repo');
    return T('포트 ', 'Port ') + item.port + ' (PID ' + item.pid + ' · ' + trRole(item.role) + ' · ' + repoPart + ')';
  }

  function positionPopover() {
    if (pop.hidden) return;
    if (innerWidth <= 720) {
      pop.style.top = '';
      pop.style.right = '';
      pop.style.maxHeight = '';
      return;
    }
    const r = btn.getBoundingClientRect();
    const topPx = Math.round(r.bottom + 8);
    pop.style.top = topPx + 'px';
    pop.style.right = Math.max(12, Math.round((document.documentElement.clientWidth || innerWidth) - r.right)) + 'px';
    pop.style.maxHeight = Math.max(120, Math.floor((typeof innerHeight === 'number' ? innerHeight : 720) - topPx - 12)) + 'px';
  }

  let loading = false;
  let lastData = null;

  function renderPorts(data) {
    lastData = data;
    const ports = Array.isArray(data?.ports) ? data.ports : [];
    const disabled = Boolean(data?.disabled);
    btn.textContent = disabled ? T('포트', 'Ports') : (T('포트 ', 'Ports ') + ports.length);
    pop.setAttribute('aria-label', T('열린 포트 목록', 'Open ports list'));

    let bodyHtml = '';
    if (disabled) {
      bodyHtml = '<div class="ports-empty">' + T('포트 보기가 비활성화되어 있어요.', 'Port viewer is disabled.') + '</div>';
    } else if (!ports.length) {
      bodyHtml = '<div class="ports-empty">' + T('감지된 개발 포트가 없어요.', 'No listening dev ports detected.') + '</div>';
    } else {
      bodyHtml = ports.map((p, idx) => {
        const repoTxt = p.repo ? (p.repo + (p.branch ? ' (' + p.branch + ')' : '')) : (p.process || 'PID ' + p.pid);
        const badges = (p.is_self ? '<span class="ports-badge self">' + T('현재 창', 'This tab') + '</span>' : '')
          + (p.protected ? '<span class="ports-badge prot">' + T('보호됨', 'Protected') + '</span>' : '')
          + scopeBadge(p.bind_scope);
        const openLink = p.url
          ? '<a class="ports-act" href="' + esc(p.url) + '" target="_blank" rel="noopener noreferrer">' + T('열기 ↗', 'Open ↗') + '</a>'
          : '';
        return '<div class="ports-row' + (p.protected ? ' is-prot' : '') + '">'
          + '<div class="ports-top"><span class="ports-num">:' + esc(p.port) + '</span>'
          + '<span class="ports-role">' + esc(trRole(p.role)) + '</span>' + badges + '</div>'
          + '<div class="ports-sub"><span class="ports-repo" title="' + esc(repoTxt) + '">' + esc(repoTxt) + '</span>'
          + '<span class="ports-actions">' + openLink
          + '<button type="button" class="ports-act" data-copy-idx="' + idx + '">' + T('복사', 'Copy') + '</button></span></div></div>';
      }).join('');
    }

    pop.innerHTML = '<div class="ports-hd"><strong>' + T('열린 포트', 'Open Ports') + ' (' + ports.length + ')</strong>'
      + '<span class="ports-hd-act">'
      + '<button type="button" class="ports-ico-btn" data-ports-refresh="1">' + T('↻ 새로고침', '↻ Refresh') + '</button>'
      + '<button type="button" class="ports-ico-btn" data-ports-close="1" aria-label="' + T('닫기', 'Close') + '">×</button>'
      + '</span></div>'
      + '<div class="ports-list">' + bodyHtml + '</div>'
      + '<div class="ports-ft">' + T('읽기 전용 · 끄기·켜기는 AI에게 지시하거나 터미널 도구를 쓰세요', 'Read-only · ask your AI or use terminal tools to start/stop') + '</div>';

    pop._items = ports;
  }

  async function loadPorts(keepRefreshFocus = false) {
    if (loading) return;
    loading = true;
    if (!pop._items) {
      pop.innerHTML = '<div class="ports-hd"><strong>' + T('열린 포트', 'Open Ports') + '</strong>'
        + '<span class="ports-hd-act"><button type="button" class="ports-ico-btn" data-ports-close="1" aria-label="' + T('닫기', 'Close') + '">×</button></span></div>'
        + '<div class="ports-list"><div class="ports-empty">' + T('포트 목록 불러오는 중…', 'Loading ports…') + '</div></div>'
        + '<div class="ports-ft">' + T('읽기 전용 · 끄기·켜기는 AI에게 지시하거나 터미널 도구를 쓰세요', 'Read-only · ask your AI or use terminal tools to start/stop') + '</div>';
    }
    try {
      const res = await fetch('/ports.json', { cache: 'no-store' });
      if (res.ok) {
        const data = await res.json();
        renderPorts(data);
        if (keepRefreshFocus) {
          const rf = pop.querySelector('[data-ports-refresh]');
          if (rf && typeof rf.focus === 'function') rf.focus({ preventScroll: true });
        }
      } else {
        const list = pop.querySelector('.ports-list');
        if (list) list.innerHTML = '<div class="ports-empty">' + T('포트 목록을 읽지 못했어요.', 'Could not load ports.') + '</div>';
      }
    } catch (_err) {
      const list = pop.querySelector('.ports-list');
      if (list) list.innerHTML = '<div class="ports-empty">' + T('포트 목록을 읽지 못했어요.', 'Could not load ports.') + '</div>';
    } finally {
      loading = false;
    }
  }

  function closePop(restoreFocus) {
    if (pop.hidden) return;
    pop.hidden = true;
    btn.setAttribute('aria-expanded', 'false');
    if (restoreFocus) btn.focus({ preventScroll: true });
  }

  slot.addEventListener('click', e => {
    if (e && typeof e.stopPropagation === 'function') e.stopPropagation();
  });

  btn.addEventListener('click', () => {
    const willOpen = pop.hidden;
    if (willOpen) {
      pop.hidden = false;
      btn.setAttribute('aria-expanded', 'true');
      positionPopover();
      loadPorts(false);
    } else {
      closePop(false);
    }
  });

  pop.addEventListener('click', e => {
    const target = e.target instanceof Element ? e.target : null;
    if (!target) return;
    if (target.closest('[data-ports-close]')) {
      closePop(true);
      return;
    }
    if (target.closest('[data-ports-refresh]')) {
      loadPorts(true);
      return;
    }
    const copyBtn = target.closest('[data-copy-idx]');
    if (copyBtn && Array.isArray(pop._items)) {
      const item = pop._items[Number(copyBtn.dataset.copyIdx)];
      if (!item) return;
      const text = formatCopyText(item);
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(() => { copyBtn.textContent = T('복사됨', 'Copied'); setTimeout(() => { copyBtn.textContent = T('복사', 'Copy'); }, 1200); }).catch(() => {});
      }
    }
  });

  document.addEventListener('click', e => {
    if (pop.hidden) return;
    const target = e.target instanceof Node ? e.target : null;
    if (target && slot.contains(target)) return;
    closePop(false);
  });

  addEventListener('keydown', e => {
    if (e.key === 'Escape' && !pop.hidden) {
      e.preventDefault();
      if (typeof e.stopImmediatePropagation === 'function') e.stopImmediatePropagation();
      closePop(true);
    }
  }, true);

  addEventListener('resize', positionPopover, { passive: true });
  if (typeof window !== 'undefined' && window.addEventListener) {
    window.addEventListener('board-lang-change', () => {
      pop.setAttribute('aria-label', T('열린 포트 목록', 'Open ports list'));
      if (lastData) renderPorts(lastData);
      else btn.textContent = T('포트', 'Ports');
    });
  }
})();
