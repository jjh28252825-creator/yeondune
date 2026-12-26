/* ═══════════════════════════════════════════════════════════════
   연두네 AI 오피스 — 프론트엔드 로직 (순수 Vanilla JS, 빌드 없음)
   - 대표님 로그인(서버 주소 + 비밀번호) → 토큰 localStorage 보관
   - 4개 탭: 채팅 / 조직도 / 공유 지식 / 전자결재
   - 5초 폴링으로 채팅·대기열 반영, 10초 폴링으로 결재함 갱신
   ═══════════════════════════════════════════════════════════════ */

(() => {
  'use strict';

  // ───────────────────────── 상수 / 상태 ─────────────────────────

  const LS_SERVER = 'yeondune_server_url';
  const LS_TOKEN = 'yeondune_ceo_token';

  const IS_LOCAL = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname) || location.protocol === 'file:';
  const DEFAULT_SERVER_URL = IS_LOCAL ? 'http://localhost:8000' : 'https://yeondune-relay.onrender.com';

  const APPROVAL_LABELS = {
    draft: '기안',
    team_review: '팀 합의',
    lead_approved: '부서장 승인',
    approved: '승인',
    rejected: '반려',
    hold: '보류',
    conditional: '조건부 승인',
  };
  const CEO_DECISION_STATES = ['lead_approved', 'hold', 'conditional'];

  const state = {
    serverUrl: '',
    token: '',
    me: null,
    company: null,
    employees: [],
    rooms: [],
    currentRoomId: null,
    messages: [],
    messageSig: '',
    roomFilter: 'all',
    knowledge: [],
    knowledgeCategory: 'all',
    knowledgeQuery: '',
    currentKnowledgeId: null,
    approvals: [],
    approvalFilter: 'all',
    currentApprovalId: null,
    approvalDetail: null,
    approvalDetailSig: '',
    approvalDraftComment: '',
    currentTab: 'chat',
    timers: [],
    unauthorizedHandled: false,
  };

  // ───────────────────────── DOM 헬퍼 ─────────────────────────

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k === 'dataset') Object.assign(node.dataset, v);
      else if (k === 'style' && typeof v === 'object') Object.assign(node.style, v);
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'value') node.value = v;
      else if (k === 'checked') node.checked = Boolean(v);
      else if (v === true) node.setAttribute(k, '');
      else node.setAttribute(k, v);
    }
    const append = (child) => {
      if (child === null || child === undefined || child === false) return;
      if (Array.isArray(child)) { child.forEach(append); return; }
      node.appendChild(typeof child === 'string' || typeof child === 'number' ? document.createTextNode(String(child)) : child);
    };
    children.forEach(append);
    return node;
  }

  function formField(labelText, inputNode, hintText = null) {
    return el('div', { class: 'field' },
      el('label', { text: labelText }),
      inputNode,
      hintText ? el('span', { class: 'hint', text: hintText }) : null);
  }

  function pad2(n) { return String(n).padStart(2, '0'); }
  function parseDate(iso) { const d = new Date(iso); return isNaN(d.getTime()) ? null : d; }
  function fmtTime(iso) { const d = parseDate(iso); return d ? `${pad2(d.getHours())}:${pad2(d.getMinutes())}` : ''; }
  function fmtDateTime(iso) {
    const d = parseDate(iso);
    if (!d) return '-';
    return `${d.getFullYear()}.${pad2(d.getMonth() + 1)}.${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }
  function fmtShort(iso) {
    const d = parseDate(iso);
    if (!d) return '';
    const now = new Date();
    if (d.toDateString() === now.toDateString()) return fmtTime(iso);
    const y = new Date(now); y.setDate(now.getDate() - 1);
    if (d.toDateString() === y.toDateString()) return '어제';
    return `${pad2(d.getMonth() + 1)}.${pad2(d.getDate())}`;
  }
  function dateKey(d) { return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`; }
  function fmtDateDivider(iso) {
    const d = parseDate(iso);
    if (!d) return '';
    const days = ['일', '월', '화', '수', '목', '금', '토'];
    return `${d.getFullYear()}년 ${d.getMonth() + 1}월 ${d.getDate()}일 ${days[d.getDay()]}요일`;
  }

  // ───────────────────────── API ─────────────────────────

  async function api(path, { method = 'GET', body = null, useAuth = true, baseUrl = null, quiet401 = false } = {}) {
    const base = (baseUrl ?? state.serverUrl).replace(/\/+$/, '');
    const headers = {};
    if (body !== null && body !== undefined) headers['Content-Type'] = 'application/json';
    if (useAuth && state.token) headers['Authorization'] = `Bearer ${state.token}`;

    let res;
    try {
      res = await fetch(base + path, {
        method,
        headers,
        body: body !== null && body !== undefined ? JSON.stringify(body) : undefined,
      });
    } catch (e) {
      const err = new Error('서버에 연결할 수 없습니다. 서버 주소와 네트워크를 확인해 주세요.');
      err.network = true;
      throw err;
    }

    let data = null;
    try {
      const text = await res.text();
      data = text ? JSON.parse(text) : null;
    } catch (e) { data = null; }

    if (!res.ok) {
      let detail = data && data.detail !== undefined ? data.detail : null;
      if (Array.isArray(detail)) {
        detail = detail.map((d) => `${(d.loc || []).slice(-1)[0] || ''}: ${d.msg || ''}`).join(', ');
      }
      const err = new Error(typeof detail === 'string' && detail ? detail : `요청을 처리하지 못했습니다 (${res.status})`);
      err.status = res.status;
      err.data = data;
      if (res.status === 401 && useAuth && !quiet401) handleUnauthorized();
      throw err;
    }
    return data;
  }

  // ───────────────────────── 토스트 / 모달 ─────────────────────────

  let toastTimer = null;
  function toast(message, kind = 'info') {
    const t = $('#toast');
    t.textContent = message;
    t.className = `toast ${kind}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.add('hidden'), 2600);
  }

  function openModal({ title, body, submitLabel = '저장', onSubmit = null, wide = false, onClose = null }) {
    const root = $('#modal-root');
    root.innerHTML = '';
    root.classList.remove('hidden');
    let closed = false;

    function onKey(e) { if (e.key === 'Escape') close(true); }
    function close(fireOnClose = true) {
      if (closed) return;
      closed = true;
      root.classList.add('hidden');
      root.innerHTML = '';
      document.removeEventListener('keydown', onKey);
      if (fireOnClose && onClose) onClose();
    }

    document.addEventListener('keydown', onKey);
    const errorEl = el('p', { class: 'form-error hidden' });
    const submitBtn = submitLabel ? el('button', { type: 'submit', class: 'primary-btn', text: submitLabel }) : null;

    const form = el('form', { class: 'modal-card' + (wide ? ' wide' : ''), novalidate: true },
      el('div', { class: 'modal-head' },
        el('h2', { text: title }),
        el('button', { type: 'button', class: 'icon-btn', text: '✕', 'aria-label': '닫기', onClick: () => close(true) })),
      el('div', { class: 'modal-body' }, ...(Array.isArray(body) ? body : [body])),
      errorEl,
      el('div', { class: 'modal-foot' },
        el('button', { type: 'button', class: 'ghost-btn', text: '취소', onClick: () => close(true) }),
        submitBtn));

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      errorEl.classList.add('hidden');
      if (!onSubmit) { close(true); return; }
      if (submitBtn) submitBtn.disabled = true;
      try {
        const ok = await onSubmit(form);
        if (ok !== false) {
          close(false);
          if (onClose) onClose();
        }
      } catch (err) {
        errorEl.textContent = err.message || '처리 중 오류가 발생했습니다.';
        errorEl.classList.remove('hidden');
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });

    root.appendChild(form);
    root.onclick = (e) => { if (e.target === root) close(true); };
    const firstInput = form.querySelector('input:not([type=hidden]), textarea, select');
    if (firstInput) setTimeout(() => firstInput.focus(), 30);
    return { close, form };
  }

  function closeModal() {
    const root = $('#modal-root');
    if (!root) return;
    root.classList.add('hidden');
    root.innerHTML = '';
  }

  function confirmDialog(message, { title = '확인', confirmLabel = '확인' } = {}) {
    return new Promise((resolve) => {
      let decided = false;
      openModal({
        title,
        body: el('p', { class: 'confirm-text', text: message }),
        submitLabel: confirmLabel,
        onClose: () => { if (!decided) resolve(false); },
        onSubmit: async () => { decided = true; resolve(true); },
      });
    });
  }

  // ───────────────────────── 세션 / 로그인 ─────────────────────────

  function handleUnauthorized() {
    if (state.unauthorizedHandled) return;
    state.unauthorizedHandled = true;
    clearSession();
    showLogin('세션이 만료되었습니다. 다시 로그인해 주세요.');
    setTimeout(() => { state.unauthorizedHandled = false; }, 1200);
  }

  function clearSession() {
    stopPolling();
    localStorage.removeItem(LS_TOKEN);
    state.token = '';
    state.me = null;
    state.company = null;
    state.employees = [];
    state.rooms = [];
    state.currentRoomId = null;
    state.messages = [];
    state.messageSig = '';
    state.knowledge = [];
    state.currentKnowledgeId = null;
    state.approvals = [];
    state.currentApprovalId = null;
    state.approvalDetail = null;
    state.approvalDetailSig = '';
    state.approvalDraftComment = '';
    closeModal();
    const chat = $('#tab-chat');
    if (chat) chat.classList.remove('mobile-chat-open');
  }

  function showLogin(message) {
    stopPolling();
    $('#app-screen').classList.add('hidden');
    $('#login-screen').classList.remove('hidden');
    const errEl = $('#login-error');
    if (message) {
      errEl.textContent = message;
      errEl.classList.remove('hidden');
    } else {
      errEl.classList.add('hidden');
    }
    $('#login-password').value = '';
    const savedServer = localStorage.getItem(LS_SERVER);
    if (savedServer) $('#login-server').value = savedServer;
  }

  async function handleLogin(e) {
    e.preventDefault();
    const url = $('#login-server').value.trim().replace(/\/+$/, '');
    const pw = $('#login-password').value;
    const errEl = $('#login-error');
    const err = (msg) => { errEl.textContent = msg; errEl.classList.remove('hidden'); };
    errEl.classList.add('hidden');

    if (!/^https?:\/\//i.test(url)) { err('서버 주소는 http:// 또는 https:// 로 시작해야 합니다.'); return; }
    if (!pw) { err('대표님 비밀번호를 입력해 주세요.'); return; }

    const btn = $('#login-submit');
    btn.disabled = true;
    btn.textContent = '연결 중…';
    try {
      const data = await api('/api/auth/login', { method: 'POST', body: { password: pw }, useAuth: false, baseUrl: url, quiet401: true });
      localStorage.setItem(LS_SERVER, url);
      localStorage.setItem(LS_TOKEN, data.access_token);
      state.serverUrl = url;
      state.token = data.access_token;
      state.unauthorizedHandled = false;
      await enterApp();
    } catch (e2) {
      if (e2.status === 401) err('비밀번호가 올바르지 않습니다.');
      else if (e2.status === 429) err(e2.message || '로그인 시도가 너무 많습니다. 잠시 후 다시 시도해 주세요.');
      else err(e2.message || '서버에 연결할 수 없습니다.');
    } finally {
      btn.disabled = false;
      btn.textContent = '연두네 오피스 입장';
    }
  }

  async function handleLogout() {
    try { await api('/api/auth/logout', { method: 'POST', quiet401: true }); } catch (e) { /* 무시 */ }
    clearSession();
    showLogin();
    toast('로그아웃되었습니다.');
  }

  async function enterApp() {
    const [me, company] = await Promise.all([api('/api/auth/me'), api('/api/company')]);
    state.me = me;
    state.company = company;

    $('#login-screen').classList.add('hidden');
    $('#app-screen').classList.remove('hidden');
    $('#topbar-sub').textContent = company.business || 'AI 회사 오피스';
    $('#user-chip').textContent = `👔 ${company.ceo?.name || '정호'} 대표`;

    await Promise.all([refreshEmployees(), refreshRooms({ silent: true }), refreshKnowledge(), refreshApprovals()]);
    setTab('chat');
    renderOrg();
    renderKnowledgeViewer();
    startPolling();
  }

  // ───────────────────────── 폴링 ─────────────────────────

  function stopPolling() {
    state.timers.forEach((t) => clearInterval(t));
    state.timers = [];
  }

  function startPolling() {
    stopPolling();
    // 5초마다 채팅방 목록 + 현재 방 메시지 갱신
    state.timers.push(setInterval(async () => {
      if (document.hidden || !state.token) return;
      try {
        await refreshRooms({ silent: true });
        if (state.currentRoomId) await refreshMessages();
      } catch (err) { /* 401 은 api() 에서 처리 */ }
    }, 5000));
    // 10초마다 전자결재함 갱신 (대표 결재 대기 배지 포함)
    state.timers.push(setInterval(async () => {
      if (document.hidden || !state.token) return;
      try { await refreshApprovals(); } catch (err) { /* ignore */ }
    }, 10000));
  }

  // ───────────────────────── 탭 전환 ─────────────────────────

  function setTab(tab) {
    state.currentTab = tab;
    $$('.tab-panel').forEach((p) => p.classList.remove('active'));
    const panel = document.getElementById(`tab-${tab}`);
    if (panel) panel.classList.add('active');
    $$('.nav-btn, .bnav-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));

    if (tab === 'org') renderOrg();
    if (tab === 'knowledge') {
      renderKnowledgeCategories();
      renderKnowledgeList();
      renderKnowledgeViewer();
      refreshKnowledge().catch(() => {});
    }
    if (tab === 'approvals') {
      renderApprovalFilters();
      renderApprovalList();
      renderApprovalDetail();
      refreshApprovals({ forceDetail: true }).catch(() => {});
    }
  }

  // ═════════════════════════ 1. 채팅 ═════════════════════════

  function roomAvatar(room) {
    if (room.type === 'feed') return '📢';
    if (room.type === 'dept') return '👥';
    if (room.type === 'meeting') return '🗓️';
    const emp = (room.participants || [])[0];
    return emp ? emp.emoji : '💬';
  }

  async function refreshEmployees() {
    const data = await api('/api/employees?status=all');
    state.employees = data.employees || [];
    renderOrg();
    if (state.currentRoomId) renderMentionChips();
  }

  async function refreshRooms({ silent = false } = {}) {
    const data = await api('/api/rooms');
    state.rooms = data.rooms || [];
    if (state.currentRoomId && !state.rooms.some((r) => r.id === state.currentRoomId)) {
      state.currentRoomId = null;
      state.messages = [];
      state.messageSig = '';
      $('#chat-active').classList.add('hidden');
      $('#chat-empty').classList.remove('hidden');
    }
    renderRoomList();
    if (state.currentRoomId) updateChatHeader();
  }

  function renderRoomList() {
    const list = $('#room-list');
    if (!list) return;
    list.innerHTML = '';
    const rooms = state.rooms.filter((r) => state.roomFilter === 'all' || r.type === state.roomFilter);
    if (!rooms.length) {
      list.appendChild(el('div', { class: 'empty-msg', text: '표시할 채팅방이 없습니다.\n[＋ 새 방]으로 만들어 보세요.' }));
      return;
    }
    for (const room of rooms) {
      const last = room.last_message;
      const preview = last ? `${last.sender_name}: ${String(last.content).replace(/\s+/g, ' ')}` : '아직 메시지가 없습니다.';
      const item = el('button', {
        type: 'button',
        class: 'room-item' + (room.id === state.currentRoomId ? ' active' : ''),
        onclick: () => openRoom(room.id),
      },
        el('span', { class: `room-avatar ${room.type}`, text: roomAvatar(room) }),
        el('span', { class: 'room-main' },
          el('span', { class: 'room-top' },
            el('span', { class: 'room-name', text: room.name }),
            room.status === 'closed' ? el('span', { class: 'room-tag', text: '종료' }) : null,
            el('span', { class: 'room-time', text: last ? fmtShort(last.created_at) : '' })),
          el('span', { class: 'room-preview', text: preview })));
      list.appendChild(item);
    }
  }

  function updateChatHeader() {
    const room = state.rooms.find((r) => r.id === state.currentRoomId);
    if (!room) return;
    const av = $('#chat-head-avatar');
    av.textContent = roomAvatar(room);
    av.className = `chat-head-avatar ${room.type}`;
    $('#chat-room-name').textContent = room.name;
    $('#chat-room-type').textContent = room.type_label || '';
    $('#chat-room-topic').textContent = room.topic || '';
    $('#chat-room-closed').classList.toggle('hidden', room.status !== 'closed');

    const members = $('#chat-room-members');
    members.innerHTML = '';
    (room.participants || []).slice(0, 8).forEach((p) => {
      members.appendChild(el('span', {
        class: 'member-chip' + (p.status === 'inactive' ? ' inactive' : ''),
        text: `${p.emoji || ''} ${p.name}`.trim(),
      }));
    });

    const closed = room.status === 'closed';
    const input = $('#message-input');
    input.disabled = closed;
    $('#send-btn').disabled = closed;
    input.placeholder = closed ? '종료된 방입니다.' : '메시지를 입력하세요…';
  }

  function renderMentionChips() {
    const wrap = $('#mention-chips');
    const hint = $('#composer-hint');
    if (!wrap || !hint) return;
    wrap.innerHTML = '';
    const room = state.rooms.find((r) => r.id === state.currentRoomId);
    if (!room) return;

    if (room.type === 'dm') {
      const partner = (room.participants || [])[0];
      hint.textContent = `1:1 방은 ${partner ? partner.name : '상대 직원'} 의 대기열로 자동 전달됩니다.`;
      return;
    }
    if (room.type === 'dept') {
      hint.textContent = `${room.department || ''} 부서의 활성 직원 대기열로 자동 전달됩니다. 특정 직원만 부르려면 @이름 을 붙여 주세요.`;
      return;
    }
    if (room.type === 'meeting') {
      hint.textContent = '회의 참석자 대기열로 자동 전달됩니다. @이름 으로 특정 직원만 호출할 수 있어요.';
    } else {
      hint.textContent = '전체 피드 메시지는 활성 직원 전체 대기열로 전달됩니다. @이름 으로 특정 직원만 호출할 수 있어요.';
    }

    if (room.status === 'closed') return;
    const active = state.employees.filter((e) => e.status === 'active');
    active.forEach((e) => {
      wrap.appendChild(el('button', {
        type: 'button',
        class: 'mention-chip',
        text: `@${e.name}`,
        onclick: () => insertMention(e.name),
      }));
    });
    wrap.appendChild(el('button', {
      type: 'button',
      class: 'mention-chip everyone',
      text: '@전체',
      onclick: () => insertMention('전체'),
    }));
  }

  function insertMention(name) {
    const ta = $('#message-input');
    if (!ta || ta.disabled) return;
    const token = `@${name} `;
    const start = ta.selectionStart ?? ta.value.length;
    const end = ta.selectionEnd ?? ta.value.length;
    ta.value = ta.value.slice(0, start) + token + ta.value.slice(end);
    const pos = start + token.length;
    ta.focus();
    ta.setSelectionRange(pos, pos);
    autoGrowTextarea();
  }

  async function openRoom(roomId) {
    state.currentRoomId = roomId;
    state.messages = [];
    state.messageSig = '';
    $('#tab-chat').classList.add('mobile-chat-open');
    renderRoomList();
    updateChatHeader();
    $('#chat-empty').classList.add('hidden');
    $('#chat-active').classList.remove('hidden');
    renderMentionChips();
    $('#message-list').innerHTML = '';
    try {
      await refreshMessages({ force: true });
    } catch (e) {
      toast(e.message, 'error');
    }
    const input = $('#message-input');
    if (input && !input.disabled && window.innerWidth > 860) input.focus();
  }

  async function refreshMessages({ force = false } = {}) {
    const roomId = state.currentRoomId;
    if (!roomId) return;
    const data = await api(`/api/rooms/${roomId}/messages?limit=200`);
    if (state.currentRoomId !== roomId) return;
    const msgs = data.messages || [];
    const sig = msgs.map((m) => `${m.id}:${m.sender_type}:${m.content.length}:${String(m.content).slice(0, 20)}`).join('|');
    if (!force && sig === state.messageSig) return;

    const listEl = $('#message-list');
    const prevLastId = state.messages.length ? state.messages[state.messages.length - 1].id : 0;
    const nearBottom = listEl.scrollHeight - listEl.scrollTop - listEl.clientHeight < 140;

    state.messages = msgs;
    state.messageSig = sig;
    renderMessages();

    const lastMsg = msgs[msgs.length - 1];
    const hasNew = lastMsg && lastMsg.id !== prevLastId;
    if (force || nearBottom || (hasNew && lastMsg.sender_type !== 'ceo')) {
      scrollMessagesToBottom();
    }
  }

  function scrollMessagesToBottom() {
    const listEl = $('#message-list');
    requestAnimationFrame(() => { listEl.scrollTop = listEl.scrollHeight; });
  }

  function quoteNode(parent) {
    const text = String(parent.content).replace(/\s+/g, ' ').slice(0, 60);
    return el('div', { class: 'msg-quote', text: `↩ ${parent.sender_name}: ${text}` });
  }

  function renderContentNodes(text) {
    const names = new Set(state.employees.map((e) => e.name));
    const everyone = new Set(['전체', '모두', 'all', 'everyone']);
    const parts = String(text).split(/(@[가-힣A-Za-z0-9_]+)/g);
    const nodes = [];
    for (const part of parts) {
      if (part.startsWith('@')) {
        const token = part.slice(1);
        if (names.has(token) || everyone.has(token)) {
          nodes.push(el('span', { class: 'mention', text: part }));
          continue;
        }
      }
      if (part) nodes.push(document.createTextNode(part));
    }
    return nodes;
  }

  function renderMessages() {
    const listEl = $('#message-list');
    listEl.innerHTML = '';
    if (!state.messages.length) {
      listEl.appendChild(el('div', { class: 'empty-msg', text: '첫 메시지를 보내 대화를 시작해 보세요.' }));
      return;
    }
    const byId = new Map(state.messages.map((m) => [m.id, m]));
    let lastDateKey = null;

    for (const m of state.messages) {
      const d = parseDate(m.created_at);
      const dk = d ? dateKey(d) : null;
      if (dk && dk !== lastDateKey) {
        listEl.appendChild(el('div', { class: 'date-divider', text: fmtDateDivider(m.created_at) }));
        lastDateKey = dk;
      }
      if (m.sender_type === 'system') {
        listEl.appendChild(el('div', { class: 'msg-system', text: m.content }));
        continue;
      }
      const own = m.sender_type === 'ceo';
      const parent = m.parent_id ? byId.get(m.parent_id) : null;
      const bubble = el('div', { class: 'msg-bubble' }, ...renderContentNodes(m.content));
      const meta = el('div', { class: 'msg-meta' }, el('span', { text: fmtTime(m.created_at) }));

      let row;
      if (own) {
        row = el('div', { class: 'msg-row own' },
          meta,
          el('div', { class: 'msg-body' },
            parent ? quoteNode(parent) : null,
            bubble));
      } else {
        row = el('div', { class: 'msg-row others' },
          el('div', { class: 'msg-avatar', text: m.sender_emoji || '🤖' }),
          el('div', { class: 'msg-body' },
            el('div', { class: 'msg-sender', text: m.sender_name }),
            parent ? quoteNode(parent) : null,
            bubble),
          meta);
      }
      listEl.appendChild(row);
    }
  }

  function autoGrowTextarea() {
    const ta = $('#message-input');
    if (!ta) return;
    ta.style.height = 'auto';
    ta.style.height = `${Math.min(ta.scrollHeight, 132)}px`;
  }

  async function sendMessage() {
    const ta = $('#message-input');
    const content = ta.value.trim();
    const roomId = state.currentRoomId;
    if (!content || !roomId || ta.disabled) return;
    const btn = $('#send-btn');
    btn.disabled = true;
    try {
      const res = await api('/api/messages', { method: 'POST', body: { room_id: roomId, content } });
      ta.value = '';
      autoGrowTextarea();
      await refreshMessages({ force: true });
      scrollMessagesToBottom();
      await refreshRooms({ silent: true });
      const q = res.queued_for || [];
      if (q.length) toast(`대기열 전달 → ${q.map((x) => x.employee_name).join(', ')}`, 'success');
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      btn.disabled = ta.disabled;
      ta.focus();
    }
  }

  function openRoomModal() {
    const typeSelect = el('select', { name: 'type' },
      el('option', { value: 'meeting', text: '회의실 (안건별 회의)' }),
      el('option', { value: 'dept', text: '부서 단톡방' }),
      el('option', { value: 'dm', text: '직원 1:1 방' }));
    const nameInput = el('input', { name: 'name', type: 'text', maxlength: '80', placeholder: '예) 12월 4주 콘텐츠 회의' });
    const topicInput = el('input', { name: 'topic', type: 'text', maxlength: '300', placeholder: '예) 블로그·숏폼 주간 기획 확정' });
    const deptInput = el('input', { name: 'department', type: 'text', maxlength: '40', list: 'room-dept-list', placeholder: '예) 영업팀' });
    const empSelect = el('select', { name: 'employee_id' },
      ...state.employees.filter((e) => e.status === 'active').map((e) => el('option', { value: String(e.id), text: `${e.emoji} ${e.name} (${e.role})` })));

    const partWrap = el('div', { class: 'check-list' });
    state.employees.filter((e) => e.status === 'active').forEach((e) => {
      partWrap.appendChild(el('label', { class: 'check-pill' },
        el('input', { type: 'checkbox', name: 'participant', value: String(e.id) }),
        `${e.emoji} ${e.name}`));
    });

    const meetingBlock = el('div', { class: 'meeting-block' },
      formField('회의 이름', nameInput),
      formField('안건 (topic)', topicInput),
      formField('참석 직원 (선택 · 비우면 전체 활성 직원에게 전달)', partWrap));
    const deptBlock = el('div', { class: 'dept-block hidden' },
      formField('부서명', deptInput, '부서 단톡방이 만들어집니다. 같은 부서는 하나만 만들 수 있어요.'));
    const dmBlock = el('div', { class: 'dm-block hidden' },
      formField('대화 상대 직원', empSelect, '이미 1:1 방이 있으면 기존 방으로 이동합니다.'));

    const deptList = el('datalist', { id: 'room-dept-list' },
      ...[...new Set(state.employees.map((e) => e.department))].map((d) => el('option', { value: d })));

    const sync = () => {
      const t = typeSelect.value;
      meetingBlock.classList.toggle('hidden', t !== 'meeting');
      deptBlock.classList.toggle('hidden', t !== 'dept');
      dmBlock.classList.toggle('hidden', t !== 'dm');
    };
    typeSelect.addEventListener('change', sync);
    sync();

    openModal({
      title: '새 채팅방 만들기',
      body: [formField('방 종류', typeSelect), meetingBlock, deptBlock, dmBlock, deptList],
      submitLabel: '방 만들기',
      onSubmit: async () => {
        const t = typeSelect.value;
        const payload = { type: t };
        if (t === 'meeting') {
          payload.name = nameInput.value.trim();
          payload.topic = topicInput.value.trim() || payload.name;
          if (!payload.name) throw new Error('회의 이름을 입력해 주세요.');
          payload.participant_ids = $$('input:checked', partWrap).map((i) => Number(i.value));
        } else if (t === 'dept') {
          payload.department = deptInput.value.trim();
          if (!payload.department) throw new Error('부서명을 입력해 주세요.');
        } else {
          if (!empSelect.value) throw new Error('대화 상대 직원을 선택해 주세요.');
          payload.employee_id = Number(empSelect.value);
        }
        const room = await api('/api/rooms', { method: 'POST', body: payload });
        await refreshRooms({ silent: true });
        setTab('chat');
        await openRoom(room.id);
        toast(`'${room.name}' 방이 준비되었습니다.`, 'success');
      },
    });
  }

  // ═════════════════════════ 2. 조직도 ═════════════════════════

  // 5단계 공정 파이프라인: 역할 앞의 'N단계' 숫자로 공정 순서를 정한다.
  function stageNumber(e) {
    const m = /(\d+)\s*단계/.exec(e.role || '');
    return m ? Number(m[1]) : 999;
  }

  function sortByStage(list) {
    return [...list].sort((a, b) => stageNumber(a) - stageNumber(b) || a.id - b.id);
  }

  function renderOrg() {
    const container = $('#org-content');
    if (!container) return;
    const c = state.company || { ceo: { name: '정호' }, manager: { name: '햇살' }, max_employees: 20 };
    const total = state.employees.length;
    const activeCount = state.employees.filter((e) => e.status === 'active').length;
    const maxLabel = c.max_employees ? `정원 ${c.max_employees}명` : '정원 무제한';
    const sub = $('#org-sub');
    if (sub) {
      sub.textContent = `대표 ${c.ceo?.name || '정호'} · 총괄 매니저 ${c.manager?.name || '햇살'} · 5단계 공정 파이프라인 ${activeCount}명 활성 / 전체 ${total}명 (${maxLabel})`;
    }

    container.innerHTML = '';
    container.appendChild(el('div', { class: 'leadership-grid single' },
      el('div', { class: 'leader-card' },
        el('div', { class: 'leader-avatar', text: '👔' }),
        el('div', {},
          el('div', { class: 'leader-name', text: `${c.ceo?.name || '정호'} 대표` }),
          el('div', { class: 'leader-role', text: '대표 (CEO) · 최종 승인 · 네이버 앱 발행' }),
          el('div', { class: 'leader-desc', text: '회사의 모든 최종 결정과 결재 승인, 네이버 앱 발행을 직접 담당합니다.' })))));

    const groups = new Map();
    for (const e of state.employees) {
      if (!groups.has(e.department)) groups.set(e.department, []);
      groups.get(e.department).push(e);
    }
    if (!groups.size) {
      container.appendChild(el('div', { class: 'empty-msg', text: '아직 등록된 직원이 없습니다.\n[＋ 직원 추가]로 첫 직원을 등록해 보세요.' }));
      return;
    }
    for (const [dept, emps] of groups) {
      const sorted = sortByStage(emps);
      const flow = sorted.filter((e) => e.status === 'active')
        .map((e) => `${stageNumber(e) < 999 ? `${stageNumber(e)}단계 ` : ''}${e.name}`)
        .join(' → ');
      container.appendChild(el('div', { class: 'dept-group' },
        el('div', { class: 'dept-head' },
          el('h3', { text: dept }),
          el('span', { class: 'count-pill', text: `${emps.length}명` }),
          flow ? el('span', { class: 'pipeline-flow', text: flow }) : null),
        el('div', { class: 'employee-grid' }, ...sorted.map(employeeCard))));
    }
  }

  function employeeCard(e) {
    return el('div', { class: 'employee-card' + (e.status === 'inactive' ? ' inactive' : '') + (e.is_manager ? ' manager' : '') },
      el('div', { class: 'emp-top' },
        el('div', { class: 'emp-avatar', text: e.emoji || '🙂', style: { borderColor: e.color || '#3A3A3D' } }),
        el('div', { style: { minWidth: '0' } },
          el('div', { class: 'emp-name-row' },
            el('span', { class: 'emp-name', text: e.name }),
            e.is_manager ? el('span', { class: 'manager-badge', text: '총괄 매니저' }) : null,
            el('span', { class: `status-badge ${e.status}`, text: e.status === 'active' ? '활성' : '비활성' })),
          el('div', { class: 'emp-role', text: e.role }))),
      el('div', { class: 'emp-desc', text: e.description || '담당 업무 설명이 아직 없습니다.' }),
      el('div', { class: 'emp-foot' },
        el('span', { class: 'emp-id', text: `ID ${e.id} · ${e.department}` }),
        el('button', { type: 'button', class: 'ghost-btn emp-edit', text: '수정', onclick: () => openEmployeeModal(e) })));
  }

  function openEmployeeModal(emp = null) {
    const isEdit = Boolean(emp);
    const nameInput = el('input', { name: 'name', type: 'text', maxlength: '40', value: emp?.name || '', placeholder: '예) 뮤즈 1' });
    const roleInput = el('input', { name: 'role', type: 'text', maxlength: '80', value: emp?.role || '', placeholder: '예) 3단계 · 사진 제작' });
    const deptInput = el('input', { name: 'department', type: 'text', maxlength: '40', value: emp?.department || '', list: 'emp-dept-list', placeholder: '예) 제작 파이프라인' });
    const emojiInput = el('input', { name: 'emoji', type: 'text', maxlength: '8', value: emp?.emoji || '🙂' });
    const colorInput = el('input', { name: 'color', type: 'color', value: emp?.color || '#8BC34A' });
    const statusSelect = el('select', { name: 'status' },
      el('option', { value: 'active', text: '활성 (업무 대기열 수신)' }),
      el('option', { value: 'inactive', text: '비활성 (대기열 수신 중단)' }));
    statusSelect.value = emp?.status || 'active';
    const descInput = el('textarea', { name: 'description', maxlength: '500', placeholder: '담당 업무를 적어 주세요' });
    descInput.value = emp?.description || '';
    const deptList = el('datalist', { id: 'emp-dept-list' },
      ...[...new Set(state.employees.map((e) => e.department))].map((d) => el('option', { value: d })));

    openModal({
      title: isEdit ? `직원 수정 · ${emp.name}` : '새 직원 추가',
      body: [
        formField('직원 이름 (호칭)', nameInput, '예: 제미나이, 뮤즈 1, 뮤즈 2, 햇살, 와플'),
        el('div', { class: 'field-row' },
          formField('역할', roleInput),
          formField('부서', deptInput)),
        el('div', { class: 'field-row' },
          formField('대표 이모지', emojiInput),
          formField('포인트 색상', colorInput)),
        formField('상태', statusSelect),
        formField('담당 업무 설명 (선택)', descInput),
        deptList,
      ],
      submitLabel: isEdit ? '수정 저장' : '직원 추가',
      onSubmit: async () => {
        const payload = {
          name: nameInput.value.trim(),
          role: roleInput.value.trim(),
          department: deptInput.value.trim() || '미배정',
          emoji: emojiInput.value.trim() || '🙂',
          color: colorInput.value || '#8BC34A',
          status: statusSelect.value,
          description: descInput.value.trim(),
        };
        if (!payload.name) throw new Error('직원 이름을 입력해 주세요.');
        if (!payload.role) throw new Error('역할을 입력해 주세요.');
        if (isEdit) await api(`/api/employees/${emp.id}`, { method: 'PATCH', body: payload });
        else await api('/api/employees', { method: 'POST', body: payload });
        await refreshEmployees();
        if (state.currentRoomId) {
          const roomData = await api(`/api/rooms/${state.currentRoomId}`).catch(() => null);
          if (roomData) {
            state.rooms = state.rooms.map((r) => (r.id === roomData.id ? roomData : r));
            updateChatHeader();
            renderRoomList();
          }
        }
        renderMentionChips();
        toast(isEdit ? `${payload.name} 직원 정보를 수정했습니다.` : `${payload.name} 직원을 추가했습니다.`, 'success');
      },
    });
  }

  // ═════════════════════════ 3. 공유 지식 ═════════════════════════

  async function refreshKnowledge() {
    const data = await api('/api/knowledge');
    state.knowledge = data.items || [];
    if (state.currentKnowledgeId && !state.knowledge.some((k) => k.id === state.currentKnowledgeId)) {
      state.currentKnowledgeId = null;
    }
    renderKnowledgeCategories();
    renderKnowledgeList();
    renderKnowledgeViewer();
  }

  function renderKnowledgeCategories() {
    const wrap = $('#knowledge-categories');
    if (!wrap) return;
    wrap.innerHTML = '';
    const cats = [...new Set(state.knowledge.map((k) => k.category))];
    const counts = {};
    state.knowledge.forEach((k) => { counts[k.category] = (counts[k.category] || 0) + 1; });
    const addChip = (key, label) => {
      const chip = el('button', {
        type: 'button',
        class: 'chip' + (state.knowledgeCategory === key ? ' active' : ''),
        text: label,
        onclick: () => { state.knowledgeCategory = key; renderKnowledgeCategories(); renderKnowledgeList(); },
      });
      wrap.appendChild(chip);
    };
    addChip('all', `전체 ${state.knowledge.length}`);
    cats.forEach((c) => addChip(c, `${c} ${counts[c]}`));
  }

  function filteredKnowledge() {
    const q = state.knowledgeQuery.toLowerCase();
    return state.knowledge.filter((k) => {
      if (state.knowledgeCategory !== 'all' && k.category !== state.knowledgeCategory) return false;
      if (!q) return true;
      return `${k.title} ${k.content} ${k.author || ''}`.toLowerCase().includes(q);
    });
  }

  function renderKnowledgeList() {
    const list = $('#knowledge-list');
    if (!list) return;
    list.innerHTML = '';
    const items = filteredKnowledge();
    if (!items.length) {
      list.appendChild(el('div', { class: 'empty-msg', text: '표시할 지식 문서가 없습니다.' }));
      return;
    }
    for (const k of items) {
      list.appendChild(el('button', {
        type: 'button',
        class: 'list-item' + (k.id === state.currentKnowledgeId ? ' active' : ''),
        onclick: () => openKnowledge(k.id),
      },
        el('div', { class: 'list-item-top' },
          el('span', { class: 'cat-badge', text: k.category }),
          el('span', { class: 'list-item-title', text: k.title })),
        el('div', { class: 'list-item-sub' },
          el('span', { text: `✍️ ${k.author || '-'}` }),
          el('span', { text: `v${k.version}` }),
          el('span', { text: fmtShort(k.updated_at) }))));
    }
  }

  function openKnowledge(id) {
    state.currentKnowledgeId = id;
    renderKnowledgeList();
    renderKnowledgeViewer();
  }

  function detailPlaceholder(icon, title, desc) {
    return el('div', { class: 'detail-empty' },
      el('div', { class: 'detail-empty-icon', text: icon }),
      el('h3', { text: title }),
      el('p', { text: desc }));
  }

  function renderKnowledgeViewer() {
    const viewer = $('#knowledge-viewer');
    if (!viewer) return;
    viewer.innerHTML = '';
    const doc = state.knowledge.find((k) => k.id === state.currentKnowledgeId);
    if (!doc) {
      viewer.appendChild(detailPlaceholder('📚', '지식 문서를 선택하세요', '전 직원이 함께 보는 공통 규칙과 업무 가이드입니다.'));
      return;
    }
    viewer.appendChild(el('div', { class: 'doc-header' },
      el('div', {},
        el('div', { style: { marginBottom: '8px' } }, el('span', { class: 'cat-badge', text: doc.category })),
        el('h2', { class: 'doc-title', text: doc.title })),
      el('div', { class: 'doc-actions' },
        el('button', { type: 'button', class: 'ghost-btn', text: '수정', onclick: () => openKnowledgeModal(doc) }),
        el('button', { type: 'button', class: 'danger-btn', text: '삭제', onclick: () => deleteKnowledge(doc) }))));
    viewer.appendChild(el('div', { class: 'doc-meta' },
      el('span', { text: `✍️ ${doc.author || '-'}` }),
      el('span', { text: `🔖 버전 v${doc.version}` }),
      el('span', { text: `🕒 작성 ${fmtDateTime(doc.created_at)}` }),
      el('span', { text: `♻️ 수정 ${fmtDateTime(doc.updated_at)}${doc.updated_by ? ` (${doc.updated_by})` : ''}` })));
    viewer.appendChild(el('div', { class: 'doc-content', text: doc.content }));
  }

  function openKnowledgeModal(doc = null) {
    const isEdit = Boolean(doc);
    const cats = [...new Set(['운영 원칙', '업무 가이드', '회의록', '일반', ...state.knowledge.map((k) => k.category)])];
    const catList = el('datalist', { id: 'knowledge-cat-list' }, ...cats.map((c) => el('option', { value: c })));
    const catInput = el('input', { name: 'category', type: 'text', maxlength: '40', value: doc?.category || '운영 원칙', list: 'knowledge-cat-list' });
    const titleInput = el('input', { name: 'title', type: 'text', maxlength: '120', value: doc?.title || '', placeholder: '예) 캐시워크 정답 블로그 작성 가이드' });
    const authorInput = el('input', { name: 'author', type: 'text', maxlength: '60', value: doc?.author || '', placeholder: '비우면 현재 로그인한 대표 이름으로 저장' });
    const contentInput = el('textarea', { name: 'content', maxlength: '30000', placeholder: '내용을 입력하세요', style: { minHeight: '200px' } });
    contentInput.value = doc?.content || '';

    openModal({
      title: isEdit ? `지식 수정 · v${doc.version} → v${doc.version + 1}` : '새 지식 작성',
      wide: true,
      body: [
        el('div', { class: 'field-row' },
          formField('카테고리', catInput),
          formField('작성자 (선택)', authorInput)),
        formField('제목', titleInput),
        formField('내용', contentInput),
        catList,
      ],
      submitLabel: isEdit ? '수정 저장' : '등록',
      onSubmit: async () => {
        const payload = {
          category: catInput.value.trim() || '일반',
          title: titleInput.value.trim(),
          content: contentInput.value.trim(),
        };
        if (authorInput.value.trim()) payload.author = authorInput.value.trim();
        if (!payload.title) throw new Error('제목을 입력해 주세요.');
        if (!payload.content) throw new Error('내용을 입력해 주세요.');
        const saved = isEdit
          ? await api(`/api/knowledge/${doc.id}`, { method: 'PUT', body: payload })
          : await api('/api/knowledge', { method: 'POST', body: payload });
        state.currentKnowledgeId = saved.id;
        await refreshKnowledge();
        toast(isEdit ? `'${saved.title}' 문서를 v${saved.version} 으로 수정했습니다.` : '새 지식 문서를 등록했습니다.', 'success');
      },
    });
  }

  async function deleteKnowledge(doc) {
    const ok = await confirmDialog(`'${doc.title}' 문서를 삭제할까요?\n삭제한 문서는 되돌릴 수 없습니다.`, { title: '지식 문서 삭제', confirmLabel: '삭제' });
    if (!ok) return;
    try {
      await api(`/api/knowledge/${doc.id}`, { method: 'DELETE' });
      state.currentKnowledgeId = null;
      await refreshKnowledge();
      toast('지식 문서를 삭제했습니다.');
    } catch (e) {
      toast(e.message, 'error');
    }
  }

  // ═════════════════════════ 4. 전자결재 ═════════════════════════

  function updateApprovalBadge() {
    const count = state.approvals.filter((a) => CEO_DECISION_STATES.includes(a.status)).length;
    ['approval-badge', 'approval-badge-mobile'].forEach((id) => {
      const b = document.getElementById(id);
      if (!b) return;
      b.textContent = String(count);
      b.classList.toggle('hidden', count === 0);
    });
  }

  async function refreshApprovals({ forceDetail = false } = {}) {
    const data = await api('/api/approvals');
    state.approvals = data.items || [];
    updateApprovalBadge();
    renderApprovalFilters();
    renderApprovalList();

    if (state.currentApprovalId) {
      try {
        const detail = await api(`/api/approvals/${state.currentApprovalId}`);
        const sig = `${detail.updated_at}|${(detail.history || []).length}|${detail.status}`;
        if (forceDetail || sig !== state.approvalDetailSig) {
          state.approvalDetail = detail;
          state.approvalDetailSig = sig;
          renderApprovalDetail();
        }
      } catch (e) {
        if (e.status === 404) {
          state.currentApprovalId = null;
          state.approvalDetail = null;
          state.approvalDetailSig = '';
          renderApprovalDetail();
        } else {
          throw e;
        }
      }
    } else {
      renderApprovalDetail();
    }
  }

  function approvalFilterDefs() {
    return [
      { key: 'all', label: '전체', test: () => true },
      { key: 'ceo', label: '대표 결재 대기', test: (a) => CEO_DECISION_STATES.includes(a.status) },
      { key: 'progress', label: '진행 중', test: (a) => ['draft', 'team_review'].includes(a.status) },
      { key: 'done', label: '완료', test: (a) => ['approved', 'rejected'].includes(a.status) },
    ];
  }

  function renderApprovalFilters() {
    const wrap = $('#approval-filters');
    if (!wrap) return;
    wrap.innerHTML = '';
    for (const f of approvalFilterDefs()) {
      const count = state.approvals.filter(f.test).length;
      wrap.appendChild(el('button', {
        type: 'button',
        class: 'chip' + (state.approvalFilter === f.key ? ' active' : ''),
        text: `${f.label} ${count}`,
        onclick: () => { state.approvalFilter = f.key; renderApprovalFilters(); renderApprovalList(); },
      }));
    }
  }

  function renderApprovalList() {
    const list = $('#approval-list');
    if (!list) return;
    list.innerHTML = '';
    const def = approvalFilterDefs().find((f) => f.key === state.approvalFilter) || approvalFilterDefs()[0];
    const items = state.approvals.filter(def.test);
    if (!items.length) {
      list.appendChild(el('div', { class: 'empty-msg', text: '해당하는 결재 문서가 없습니다.\n[＋ 새 기안]으로 기안을 올려 보세요.' }));
      return;
    }
    for (const a of items) {
      list.appendChild(el('button', {
        type: 'button',
        class: 'list-item' + (a.id === state.currentApprovalId ? ' active' : ''),
        onclick: () => openApproval(a.id),
      },
        el('div', { class: 'list-item-top' },
          el('span', { class: `approval-status st-${a.status}`, text: a.status_label }),
          el('span', { class: 'list-item-title', text: a.title })),
        el('div', { class: 'list-item-sub' },
          el('span', { text: `✍️ ${a.drafter_name}` }),
          a.department ? el('span', { text: `· ${a.department}` }) : null,
          el('span', { text: `· ${fmtShort(a.updated_at)}` }))));
    }
  }

  async function openApproval(id) {
    state.currentApprovalId = id;
    state.approvalDraftComment = '';
    renderApprovalList();
    try {
      const detail = await api(`/api/approvals/${id}`);
      state.approvalDetail = detail;
      state.approvalDetailSig = `${detail.updated_at}|${(detail.history || []).length}|${detail.status}`;
      renderApprovalDetail();
    } catch (e) {
      toast(e.message, 'error');
    }
  }

  function metaCell(k, v) {
    return el('div', { class: 'meta-cell' }, el('span', { class: 'k', text: k }), el('span', { class: 'v', text: v }));
  }

  function buildTimeline(history) {
    const tl = el('div', { class: 'timeline' });
    for (const h of history) {
      const label = APPROVAL_LABELS[h.to_status] || h.to_status;
      const title = h.from_status ? `${APPROVAL_LABELS[h.from_status] || h.from_status} → ${label}` : label;
      tl.appendChild(el('div', { class: `tl-item to-${h.to_status}` },
        el('div', { class: 'tl-dot' }),
        el('div', { class: 'tl-body' },
          el('div', { class: 'tl-top' },
            el('span', { text: title }),
            el('span', { class: 'tl-actor', text: `· ${h.actor}` }),
            el('span', { class: 'tl-time', text: fmtDateTime(h.created_at) })),
          h.comment ? el('div', { class: 'tl-comment', text: h.comment }) : null)));
    }
    return tl;
  }

  function buildActionPanel(ap) {
    const st = ap.status;
    const wrap = el('div', { class: 'action-panel' });

    if (st === 'approved' || st === 'rejected') {
      wrap.appendChild(el('h4', { text: '최종 처리 완료' }));
      wrap.appendChild(el('p', { style: { fontSize: '13px', color: 'var(--muted)' }, text: '이 결재는 최종 처리되어 더 이상 변경할 수 없습니다.' }));
      return wrap;
    }

    const isCeoStage = CEO_DECISION_STATES.includes(st);
    wrap.appendChild(el('h4', { text: isCeoStage ? '👔 대표님 최종 결재' : '📋 결재 진행' }));

    const commentInput = el('textarea', {
      class: 'decision-comment',
      placeholder: isCeoStage
        ? '결재 의견을 입력하세요 (반려 · 보류 · 조건부 승인 시 필수)'
        : '진행 메모 (선택)',
    });
    commentInput.value = state.approvalDraftComment || '';
    commentInput.addEventListener('input', () => { state.approvalDraftComment = commentInput.value; });
    wrap.appendChild(commentInput);

    const btnRow = el('div', { class: 'action-buttons' });

    const run = async (action, label, requireComment) => {
      const comment = commentInput.value.trim();
      if (requireComment && !comment) {
        toast(`${label} 처리에는 결재 의견이 필요합니다.`, 'error');
        commentInput.focus();
        return;
      }
      $$('button', btnRow).forEach((b) => { b.disabled = true; });
      try {
        const updated = await api(`/api/approvals/${ap.id}/action`, { method: 'POST', body: { action, comment } });
        state.approvalDraftComment = '';
        state.approvalDetail = updated;
        state.approvalDetailSig = `${updated.updated_at}|${(updated.history || []).length}|${updated.status}`;
        await refreshApprovals();
        renderApprovalDetail();
        toast(`'${updated.status_label}' 처리했습니다.`, 'success');
      } catch (err) {
        toast(err.message, 'error');
        $$('button', btnRow).forEach((b) => { b.disabled = false; });
      }
    };

    if (st === 'draft') {
      wrap.appendChild(el('p', { style: { fontSize: '12.5px', color: 'var(--muted)', marginBottom: '10px' }, text: '기안을 팀 합의 단계로 상정합니다.' }));
      btnRow.appendChild(el('button', { type: 'button', class: 'primary-btn', text: '🤝 팀 합의로 상정', onclick: () => run('team_review', '팀 합의 상정', false) }));
    } else if (st === 'team_review') {
      wrap.appendChild(el('p', { style: { fontSize: '12.5px', color: 'var(--muted)', marginBottom: '10px' }, text: '팀 합의가 끝났다면 부서장 승인 단계로 넘깁니다.' }));
      btnRow.appendChild(el('button', { type: 'button', class: 'primary-btn', text: '📋 부서장 승인으로 진행', onclick: () => run('lead_approved', '부서장 승인', false) }));
    } else {
      wrap.appendChild(el('p', { style: { fontSize: '12.5px', color: 'var(--muted)', marginBottom: '10px' }, text: '반려 · 보류 · 조건부 승인은 의견을 반드시 적어 주세요.' }));
      btnRow.appendChild(el('button', { type: 'button', class: 'btn-approve', text: '✅ 승인', onclick: () => run('approved', '승인', false) }));
      btnRow.appendChild(el('button', { type: 'button', class: 'btn-conditional', text: '🔔 조건부 승인', onclick: () => run('conditional', '조건부 승인', true) }));
      btnRow.appendChild(el('button', { type: 'button', class: 'btn-hold', text: '⏸ 보류', onclick: () => run('hold', '보류', true) }));
      btnRow.appendChild(el('button', { type: 'button', class: 'btn-reject', text: '⛔ 반려', onclick: () => run('rejected', '반려', true) }));
      if (st === 'hold') {
        btnRow.appendChild(el('button', { type: 'button', class: 'ghost-btn', text: '↩ 팀 합의로 재상정', onclick: () => run('team_review', '재상정', false) }));
      }
    }

    wrap.appendChild(btnRow);
    return wrap;
  }

  function renderApprovalDetail() {
    const root = $('#approval-detail');
    if (!root) return;
    root.innerHTML = '';
    const ap = state.approvalDetail;
    if (!state.currentApprovalId || !ap || ap.id !== state.currentApprovalId) {
      root.appendChild(detailPlaceholder('📝', '결재 문서를 선택하세요', '왼쪽 목록에서 결재를 선택하거나 [＋ 새 기안]으로 기안을 올려 보세요.'));
      return;
    }

    root.appendChild(el('div', { class: 'doc-header' },
      el('div', {},
        el('div', { style: { marginBottom: '8px' } }, el('span', { class: 'cat-badge', text: ap.category || '일반' })),
        el('h2', { class: 'doc-title', text: ap.title })),
      el('span', { class: `approval-status st-${ap.status}`, text: ap.status_label })));

    let bannerText = '';
    let bannerClass = '';
    if (ap.status === 'lead_approved') {
      bannerText = '⏳ 대표님의 최종 결정을 기다리고 있습니다. 아래 [승인 / 조건부 승인 / 보류 / 반려] 중 선택해 주세요.';
      bannerClass = 'await';
    } else if (ap.status === 'hold') {
      bannerText = '⏸ 보류 상태입니다. 재상정하거나 대표님이 바로 결정할 수 있습니다.';
      bannerClass = 'await';
    } else if (ap.status === 'conditional') {
      bannerText = '🔔 조건부 승인 상태입니다. 조건 이행을 확인한 뒤 최종 승인 또는 반려해 주세요.';
      bannerClass = 'await';
    } else if (ap.status === 'approved') {
      bannerText = '✅ 대표 승인으로 최종 완료된 결재입니다.';
      bannerClass = 'done-approved';
    } else if (ap.status === 'rejected') {
      bannerText = '⛔ 대표 반려로 종료된 결재입니다.';
      bannerClass = 'done-rejected';
    } else if (ap.status === 'draft') {
      bannerText = '📝 기안 단계입니다. 팀 합의로 상정해 주세요.';
    } else {
      bannerText = '🤝 팀 합의 단계입니다. 합의가 끝나면 부서장 승인으로 넘겨 주세요.';
    }
    root.appendChild(el('div', { class: `approval-banner ${bannerClass}`, text: bannerText }));

    const meta = el('div', { class: 'meta-grid' },
      metaCell('기안자', ap.drafter_name || '-'),
      metaCell('부서', ap.department || '-'),
      metaCell('분류', ap.category || '일반'),
      metaCell('예산', ap.budget !== null && ap.budget !== undefined ? `${Number(ap.budget).toLocaleString('ko-KR')}원` : '-'),
      metaCell('기안일', fmtDateTime(ap.created_at)));
    if (ap.decided_at) meta.appendChild(metaCell('최종 결정', `${fmtDateTime(ap.decided_at)} · ${ap.decided_by || ''}`));
    root.appendChild(meta);

    root.appendChild(el('div', { class: 'section-title', text: '결재 내용' }));
    root.appendChild(el('div', { class: 'doc-content', text: ap.content }));

    if (ap.decision_comment) {
      root.appendChild(el('div', { class: 'decision-box' },
        el('div', { class: 'k', text: '대표 결재 의견' }),
        el('div', { class: 'v', text: ap.decision_comment }),
        el('div', { class: 'by', text: `${ap.decided_by || ''} · ${fmtDateTime(ap.decided_at)}` })));
    }

    root.appendChild(buildActionPanel(ap));

    root.appendChild(el('div', { class: 'section-title', text: '결재 이력' }));
    root.appendChild(buildTimeline(ap.history || []));
  }

  function openApprovalModal() {
    const titleInput = el('input', { name: 'title', type: 'text', maxlength: '120', placeholder: '예) 캐시워크 정답 키워드 블로그 포스팅 발행 건' });
    const catSelect = el('select', { name: 'category' },
      ...['일반', '콘텐츠 발행', '비용 지출', '외부 협업', '시스템 변경', '기타'].map((c) => el('option', { value: c, text: c })));
    const drafterSelect = el('select', { name: 'drafter' },
      el('option', { value: '', text: '정호 대표 (직접 기안)' }),
      ...state.employees.map((e) => el('option', { value: String(e.id), text: `${e.emoji} ${e.name} (${e.role})` })));
    const deptInput = el('input', { name: 'department', type: 'text', maxlength: '40', placeholder: '예) 기획팀' });
    drafterSelect.addEventListener('change', () => {
      const emp = state.employees.find((e) => String(e.id) === drafterSelect.value);
      if (emp) deptInput.value = emp.department || '';
    });
    const budgetInput = el('input', { name: 'budget', type: 'number', min: '0', step: '1000', placeholder: '0 (선택)' });
    const contentInput = el('textarea', { name: 'content', maxlength: '20000', placeholder: '기안 내용, 배경, 기대 효과 등을 적어 주세요', style: { minHeight: '150px' } });

    openModal({
      title: '새 기안 작성',
      wide: true,
      body: [
        formField('기안 제목', titleInput),
        el('div', { class: 'field-row' },
          formField('분류', catSelect),
          formField('기안자', drafterSelect)),
        el('div', { class: 'field-row' },
          formField('부서', deptInput),
          formField('예산 (원, 선택)', budgetInput)),
        formField('기안 내용', contentInput),
      ],
      submitLabel: '기안 올리기',
      onSubmit: async () => {
        const title = titleInput.value.trim();
        const content = contentInput.value.trim();
        if (!title) throw new Error('기안 제목을 입력해 주세요.');
        if (!content) throw new Error('기안 내용을 입력해 주세요.');
        const payload = {
          title,
          content,
          category: catSelect.value,
          department: deptInput.value.trim(),
          budget: budgetInput.value !== '' ? Number(budgetInput.value) : null,
        };
        if (drafterSelect.value) payload.drafter_id = Number(drafterSelect.value);
        else payload.drafter_name = '정호 대표';
        const created = await api('/api/approvals', { method: 'POST', body: payload });
        state.currentApprovalId = created.id;
        state.approvalDetail = created;
        state.approvalDetailSig = `${created.updated_at}|${(created.history || []).length}|${created.status}`;
        state.approvalDraftComment = '';
        await refreshApprovals();
        setTab('approvals');
        renderApprovalDetail();
        toast('기안을 등록했습니다. 팀 합의로 상정해 보세요.', 'success');
      },
    });
  }

  // ───────────────────────── 이벤트 바인딩 / 초기화 ─────────────────────────

  function bindEvents() {
    $('#login-form').addEventListener('submit', handleLogin);
    $('#logout-btn').addEventListener('click', handleLogout);

    $$('[data-tab]').forEach((btn) => btn.addEventListener('click', () => setTab(btn.dataset.tab)));

    $('#new-room-btn').addEventListener('click', openRoomModal);
    $('#add-employee-btn').addEventListener('click', () => openEmployeeModal(null));
    $('#new-knowledge-btn').addEventListener('click', () => openKnowledgeModal(null));
    $('#new-approval-btn').addEventListener('click', openApprovalModal);

    $('#room-filters').addEventListener('click', (e) => {
      const chip = e.target.closest('.chip');
      if (!chip) return;
      state.roomFilter = chip.dataset.filter;
      $$('#room-filters .chip').forEach((c) => c.classList.toggle('active', c === chip));
      renderRoomList();
    });

    $('#send-btn').addEventListener('click', sendMessage);
    $('#message-input').addEventListener('input', autoGrowTextarea);
    $('#message-input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        sendMessage();
      }
    });
    $('#chat-back-btn').addEventListener('click', () => {
      $('#tab-chat').classList.remove('mobile-chat-open');
      renderRoomList();
    });

    $('#knowledge-search').addEventListener('input', (e) => {
      state.knowledgeQuery = e.target.value.trim();
      renderKnowledgeList();
    });
  }

  async function init() {
    bindEvents();
    const savedServer = localStorage.getItem(LS_SERVER) || '';
    const savedToken = localStorage.getItem(LS_TOKEN) || '';
    $('#login-server').value = savedServer || DEFAULT_SERVER_URL;

    if (savedServer && savedToken) {
      state.serverUrl = savedServer;
      state.token = savedToken;
      try {
        await api('/api/auth/me', { quiet401: true });
        await enterApp();
        return;
      } catch (err) {
        clearSession();
        if (err.status === 401) showLogin('세션이 만료되었습니다. 다시 로그인해 주세요.');
        else showLogin(err.message || '서버에 연결할 수 없습니다.');
        return;
      }
    }
    showLogin();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
