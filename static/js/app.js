/* WMS Bahan Kemas — perilaku global: jam realtime & shift, inbox (polling), toast, drawer, animasi kecil.
   Konfigurasi dibaca dari atribut data-* pada <body> (lihat templates/base.html). */
(function () {
    'use strict';
    const body = document.body, D = body.dataset;
    const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const $ = (s, r) => (r || document).querySelector(s);
    const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
    const csrf = ($('meta[name=csrf-token]') || {}).content || '';

    const ICON = {
        info: 'M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z',
        ok: 'M5 13l4 4L19 7',
        warn: 'M12 9v4m0 4h.01M10.3 3.9L1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z',
        danger: 'M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z',
    };
    const svg = (lv) => `<svg fill="none" stroke="currentColor" stroke-width="2.2" viewBox="0 0 24 24" stroke-linecap="round" stroke-linejoin="round"><path d="${ICON[lv] || ICON.info}"/></svg>`;
    const esc = (t) => String(t == null ? '' : t).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const parse = (iso) => Date.parse(String(iso).replace(/(\.\d{3})\d+/, '$1'));   // jam server = waktu lokal polos
    const pad = (n) => String(n).padStart(2, '0');

    /* ------------------------------------------------------------ bunyi (opsional, bisa dibisukan) */
    let audio = null;
    const muted = () => { try { return localStorage.getItem('wms_mute') === '1'; } catch (e) { return false; } };
    function beep(kind) {
        if (muted()) return;
        try {
            audio = audio || new (window.AudioContext || window.webkitAudioContext)();
            const t = audio.currentTime, o = audio.createOscillator(), g = audio.createGain();
            o.type = 'sine';
            o.frequency.value = { ok: 988, danger: 330, warn: 523 }[kind] || 784;
            g.gain.setValueAtTime(0.0001, t);
            g.gain.exponentialRampToValueAtTime(0.1, t + 0.02);
            g.gain.exponentialRampToValueAtTime(0.0001, t + 0.28);
            o.connect(g); g.connect(audio.destination); o.start(t); o.stop(t + 0.3);
        } catch (e) { /* perangkat tanpa audio */ }
    }

    /* ------------------------------------------------------------ toast popup modal & corner mini-toast */
    const stack = $('#toasts');
    const cornerStack = $('#toasts-corner');
    const TOAST_HEADING = {
        ok: 'BERHASIL!',
        warn: 'PERHATIAN!',
        danger: 'GAGAL!',
        info: 'INFORMASI',
    };
    const TOAST_WAVE_SVG = `
        <svg class="toast-wave" viewBox="0 0 340 142" preserveAspectRatio="none" aria-hidden="true">
            <path d="M-6,104 Q118,84 232,40" fill="none" stroke="rgba(255,255,255,.88)" stroke-width="2.2" stroke-dasharray="6 6" stroke-linecap="round"/>
            <polygon points="198,74 278,44 246,98 228,80" fill="rgba(0,0,0,.11)"/>
            <path d="M0,130 Q168,78 340,104 L340,142 L0,142 Z" fill="var(--modal-surface, #F8F2E6)"/>
        </svg>`;
    const TOAST_PLANE_SVG = `
        <svg class="toast-plane" viewBox="0 0 120 120" fill="none" aria-hidden="true">
            <polygon points="108,12 12,56 49,68" fill="#FFFFFF"/>
            <polygon points="108,12 49,68 62,90" fill="#E2E8F0"/>
            <polygon points="108,12 62,90 88,96" fill="#F8FAFC"/>
            <polygon points="49,68 62,90 67,74" fill="#CBD5E1"/>
        </svg>`;

    if (stack) {
        stack.addEventListener('click', (e) => {
            if (e.target === stack) {
                $$('.toast', stack).forEach((t) => t._close && t._close());
            }
        });
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && stack.children.length) {
                $$('.toast', stack).forEach((t) => t._close && t._close());
            }
        });
    }

    function toast(opt) {
        const level = opt.level || 'info';
        const subText = opt.text || opt.message || '';

        // Mode pojok kanan (khusus scan cepat agar tidak menghalangi kamera/scanner)
        if ((opt.mode === 'corner' || opt.corner) && cornerStack) {
            const ms = opt.ms || 4500;
            const el = document.createElement(opt.url ? 'a' : 'div');
            if (opt.url) el.href = opt.url;
            el.className = 'toast-mini lv-' + level;
            el.setAttribute('role', 'status');
            el.style.setProperty('--ms', ms + 'ms');
            el.innerHTML = `<span class="ic">${svg(level)}</span><div class="min-w-0"><b>${esc(opt.title)}</b>${subText ? `<p>${esc(subText)}</p>` : ''}</div><button class="x" type="button" aria-label="Tutup">&times;</button><i class="life"></i>`;
            let timer, closed = false;
            const close = () => {
                if (closed) return;
                closed = true;
                clearTimeout(timer);
                el.classList.add('out');
                setTimeout(() => el.remove(), 240);
            };
            const start = () => { clearTimeout(timer); timer = setTimeout(close, ms); };
            const stop = () => { clearTimeout(timer); };
            el.querySelector('.x').addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); close(); });
            el.addEventListener('mouseenter', stop);
            el.addEventListener('mouseleave', start);
            cornerStack.appendChild(el);
            while (cornerStack.children.length > 4) cornerStack.firstChild.remove();
            start();
            return el;
        }

        // Default: Popup Modal Tengah (pesan flash server, inbox realtime, dan aksi penting)
        if (!stack) return;
        const ms = opt.ms || 6500;
        const heading = opt.heading || TOAST_HEADING[level] || 'INFORMASI';
        const el = document.createElement('div');
        el.className = 'toast lv-' + level;
        el.setAttribute('role', 'alert');
        el.style.setProperty('--ms', ms + 'ms');
        el.innerHTML =
            `<button class="x" type="button" aria-label="Tutup">&times;</button>` +
            TOAST_PLANE_SVG +
            `<div class="toast-hero">${TOAST_WAVE_SVG}</div>` +
            `<div class="toast-body">` +
                `<span class="toast-heading">${esc(heading)}</span>` +
                `<p class="toast-msg">${esc(opt.title)}</p>` +
                (subText ? `<p class="toast-sub">${esc(subText)}</p>` : '') +
                (opt.url ? `<a class="toast-link" href="${esc(opt.url)}">Lihat Detail &rarr;</a>` : '') +
                `<i class="life"></i>` +
            `</div>`;
        let timer, closed = false;
        const close = () => {
            if (closed) return;
            closed = true;
            clearTimeout(timer);
            el.classList.add('out');
            setTimeout(() => el.remove(), 260);
        };
        el._close = close;
        const start = () => { clearTimeout(timer); timer = setTimeout(close, ms); };
        const stop = () => { clearTimeout(timer); };
        el.querySelector('.x').addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); close(); });
        el.addEventListener('mouseenter', stop);
        el.addEventListener('mouseleave', start);
        while (stack.children.length >= 1) stack.firstChild.remove();
        stack.appendChild(el);
        start();
        return el;
    }

    function confirmDialog(opt) {
        if (!stack) {
            if (window.confirm(opt.title || opt.text || 'Lanjutkan aksi ini?')) {
                opt.onConfirm && opt.onConfirm();
            }
            return;
        }
        const level = opt.level || 'warn';
        const heading = opt.heading || TOAST_HEADING[level] || 'PERHATIAN!';
        const confirmText = opt.confirmText || 'Ya, Lanjutkan';
        const cancelText = opt.cancelText || 'Batal';
        const subText = opt.text || opt.message || '';

        const el = document.createElement('div');
        el.className = 'toast toast-confirm lv-' + level;
        el.setAttribute('role', 'alertdialog');
        el.setAttribute('aria-modal', 'true');
        el.innerHTML =
            TOAST_PLANE_SVG +
            `<div class="toast-hero">${TOAST_WAVE_SVG}</div>` +
            `<div class="toast-body">` +
                `<span class="toast-heading">${esc(heading)}</span>` +
                `<p class="toast-msg">${esc(opt.title || '')}</p>` +
                (subText ? `<p class="toast-sub">${esc(subText)}</p>` : '') +
                `<div class="toast-actions">` +
                    `<button type="button" class="toast-btn-cancel">${esc(cancelText)}</button>` +
                    `<button type="button" class="toast-btn-ok">${esc(confirmText)}</button>` +
                `</div>` +
            `</div>`;

        let closed = false;
        const close = () => {
            if (closed) return;
            closed = true;
            el.classList.add('out');
            setTimeout(() => el.remove(), 240);
        };
        el._close = close;

        el.querySelector('.toast-btn-cancel').addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); close(); opt.onCancel && opt.onCancel(); });
        el.querySelector('.toast-btn-ok').addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            close();
            if (opt.onConfirm) opt.onConfirm();
        });

        while (stack.children.length >= 1) stack.firstChild.remove();
        stack.appendChild(el);
        return el;
    }

    // Delegasi otomatis untuk tombol/form dengan atribut data-wms-confirm
    document.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-wms-confirm]');
        if (!btn) return;
        e.preventDefault();
        e.stopPropagation();
        const title = btn.getAttribute('data-wms-confirm') || 'Lanjutkan aksi ini?';
        const sub = btn.getAttribute('data-wms-confirm-sub') || '';
        const confirmText = btn.getAttribute('data-wms-confirm-ok') || 'Ya, Lanjutkan';
        const level = btn.getAttribute('data-wms-confirm-level') || 'warn';
        confirmDialog({
            level,
            title,
            text: sub,
            confirmText,
            onConfirm: () => {
                const form = btn.closest('form');
                if (form) {
                    if (btn.name) {
                        let hidden = form.querySelector('input[type="hidden"][data-wms-submit-flag="' + btn.name + '"]');
                        if (!hidden) {
                            hidden = document.createElement('input');
                            hidden.type = 'hidden';
                            hidden.name = btn.name;
                            hidden.setAttribute('data-wms-submit-flag', btn.name);
                            form.appendChild(hidden);
                        }
                        hidden.value = btn.value || '1';
                    }
                    form.submit();
                } else if (btn.href) {
                    window.location.href = btn.href;
                }
            },
        });
    });

    // Tentukan apakah pesan perlu Popup Besar Tengah (error / milestone penting)
    // atau cukup Corner Mini-Toast non-blocking (aksi rutin sukses/info)
    const IMPORTANT_MSG_RE = /password|sandi sementara|reset sandi|stock opname.*(selesai|final|disetujui)|retur.*(disetujui|selesai|diretur|dicatat)|serah terima.*(selesai|dikonfirmasi)|keputusan qc|inspeksi.*(disetujui|ditolak|lolos)/i;
    function isImportantNotification(level, text, tags) {
        if (level === 'danger') return true;
        if (Array.isArray(tags) && (tags.includes('modal') || tags.includes('important'))) return true;
        if (text && IMPORTANT_MSG_RE.test(text)) return true;
        return false;
    }

    // pesan flash dari server (Django messages) -> 2-tier (corner mini-toast vs modal penting)
    const LV = { ok: 'ok', success: 'ok', error: 'danger', danger: 'danger', warning: 'warn', warn: 'warn', info: 'info' };
    $$('#flash-data [data-tag]').forEach((el, i) => {
        const rawTags = (el.dataset.tag || '').trim().split(/\s+/);
        let level = 'info';
        for (const t of rawTags) {
            if (LV[t]) { level = LV[t]; break; }
        }
        const title = el.textContent.trim();
        const useModal = isImportantNotification(level, title, rawTags);
        const mode = useModal ? 'modal' : 'corner';
        const ms = useModal ? (level === 'ok' ? 5500 : 9000) : (level === 'warn' ? 5000 : 3500);
        setTimeout(() => toast({ level, title, mode, ms }), 150 + i * 160);
    });

    /* ------------------------------------------------------------ fetch JSON + util scan (dipakai halaman scan) */
    async function post(url, data) {
        const opts = { method: 'POST', credentials: 'same-origin', headers: { 'Accept': 'application/json', 'X-CSRFToken': csrf } };
        if (data !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(data); }
        let r;
        try { r = await fetch(url, opts); } catch (e) { return { ok: false, status: 0, data: { message: 'Gagal menghubungi server.' } }; }
        if (r.status === 401) { location.href = D.login || '/login'; }
        const json = await r.json().catch(() => ({ message: 'Respons tidak valid (' + r.status + ')' }));
        return { ok: r.ok, status: r.status, data: json };
    }

    function feed(box, ok, text) {
        const d = document.createElement('div');
        d.className = 'ui-line ' + (ok ? 'ok' : 'err');
        d.textContent = text;
        box.prepend(d);
        while (box.children.length > 40) box.lastChild.remove();
    }

    function pulse(el, ok) {
        if (!el) return;
        el.classList.remove('sc-ok', 'sc-bad'); void el.offsetWidth;
        el.classList.add(ok ? 'sc-ok' : 'sc-bad');
        if (navigator.vibrate) navigator.vibrate(ok ? 40 : [60, 40, 60]);
        beep(ok ? 'ok' : 'danger');
    }

    /** Pasang pemroses scan beruntun pada <input>. Scan datang lewat Enter (scanner fisik / tombol kamera). */
    function onScan(input, fn) {
        let chain = Promise.resolve();
        input.addEventListener('keydown', (e) => {
            if (e.key !== 'Enter') return;
            e.preventDefault();
            const code = input.value.trim();
            if (!code) return;
            input.value = '';
            chain = chain.then(() => fn(code)).catch(() => {}).then(() => input.focus());
        });
    }

    /** Cincin progres: <div class="ring" data-total=".."> .. </div> */
    function setRing(ring, done, total) {
        const fg = ring.querySelector('.fg');
        const circ = parseFloat(getComputedStyle(ring).getPropertyValue('--circ')) || 226;
        fg.style.strokeDashoffset = total ? circ * (1 - Math.min(done / total, 1)) : circ;
    }

    window.WMS = { post, toast, confirm: confirmDialog, feed, pulse, onScan, setRing, beep, esc, csrf };

    /* ------------------------------------------------------------ jam realtime */
    const hh = $('#clk-h'), mm = $('#clk-m'), ss = $('#clk-s'), dd = $('#clk-date');
    let offset = 0;
    if (D.serverNow) {
        const parsedServer = parse(D.serverNow);
        if (!isNaN(parsedServer)) {
            offset = parsedServer - Date.now();
        }
    }
    const nowMs = () => Date.now() + offset;
    let lastSec = -1;

    function tick() {
        const t = new Date(nowMs());
        if (isNaN(t.getTime())) {
            // Fallback ke waktu lokal perangkat jika terjadi error parsing waktu
            const fallback = new Date();
            const s = fallback.getSeconds();
            if (s === lastSec) return;
            lastSec = s;
            if (hh) { hh.textContent = pad(fallback.getHours()); mm.textContent = pad(fallback.getMinutes()); ss.textContent = pad(s); }
            if (dd) dd.textContent = fallback.toLocaleDateString('id-ID', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
            return;
        }
        const s = t.getSeconds();
        if (s === lastSec) return;
        lastSec = s;
        if (hh) {
            hh.textContent = pad(t.getHours());
            mm.textContent = pad(t.getMinutes());
            ss.textContent = pad(s);
            if (!reduce) {
                ss.classList.remove('sec-tick');
                void ss.offsetWidth;
                ss.classList.add('sec-tick');
            }
        }
        if (dd) dd.textContent = t.toLocaleDateString('id-ID', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
        const sbMonth = $('#sb-cal-month');
        if (sbMonth) sbMonth.textContent = t.toLocaleDateString('id-ID', { month: 'short' }).toUpperCase();
        const sbDay = $('#sb-cal-day');
        if (sbDay) sbDay.textContent = pad(t.getDate());
        const sbFull = $('#sb-cal-full');
        if (sbFull) sbFull.textContent = t.toLocaleDateString('id-ID', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
        const grText = $('#dynamic-greeting-text');
        const grIcon = $('#dynamic-greeting-icon');
        if (grText) {
            const hr = t.getHours();
            let g = 'Selamat Pagi', ic = '🌅';
            if (hr >= 11 && hr < 15) { g = 'Selamat Siang'; ic = '☀️'; }
            else if (hr >= 15 && hr < 18) { g = 'Selamat Sore'; ic = '☕'; }
            else if (hr >= 18 || hr < 5) { g = 'Selamat Malam'; ic = '🌙'; }
            const uName = grText.getAttribute('data-user') || '';
            const newText = g + (uName ? ', ' + uName : '');
            if (grText.textContent.trim() !== newText) grText.textContent = newText;
            if (grIcon && grIcon.textContent.trim() !== ic) grIcon.textContent = ic;
        }
    }
    tick();
    setInterval(tick, 250);

    /* ------------------------------------------------------------ sticky glassmorphism header scroll */
    const topHeader = $('#top-header');
    if (topHeader) {
        window.addEventListener('scroll', () => {
            const isScrolled = window.scrollY > 15;
            topHeader.classList.toggle('shadow-sm', isScrolled);
            topHeader.classList.toggle('border-slate-300/80', isScrolled);
            topHeader.classList.toggle('bg-white/90', isScrolled);
            topHeader.classList.toggle('bg-[#efeff1]/80', !isScrolled);
        }, { passive: true });
    }

    /* ------------------------------------------------------------ inbox: lonceng + polling */
    const bell = $('#bell'), panel = $('#bell-panel'), list = $('#bell-list');
    let lastId = parseInt(D.latestId || '0', 10) || 0;
    const baseTitle = document.title;

    function positionDropdown(btn, panelEl) {
        if (!btn || !panelEl) return;
        panelEl.style.left = '';
        panelEl.style.right = '';
        panelEl.style.width = '';
        panelEl.style.maxWidth = '';

        const vw = document.documentElement.clientWidth || window.innerWidth;
        const margin = 10;
        const targetWidth = Math.min(380, vw - margin * 2);
        panelEl.style.width = targetWidth + 'px';
        panelEl.style.maxWidth = (vw - margin * 2) + 'px';

        const btnRect = btn.getBoundingClientRect();
        const parent = panelEl.offsetParent || document.body;
        const parentRect = parent.getBoundingClientRect();

        let panelRightInVw = btnRect.right + (vw < 640 ? 55 : 0);
        if (panelRightInVw > vw - margin) {
            panelRightInVw = vw - margin;
        }
        let panelLeftInVw = panelRightInVw - targetWidth;
        if (panelLeftInVw < margin) {
            panelLeftInVw = margin;
            panelRightInVw = panelLeftInVw + targetWidth;
        }

        const cssRight = parentRect.right - panelRightInVw;
        panelEl.style.right = cssRight + 'px';
    }

    function setUnread(n) {
        $$('[data-unread-badge]').forEach((el) => {
            el.textContent = n > 99 ? '99+' : n;
            el.classList.toggle('on', n > 0);
            if (el.tagName === 'SPAN' && (el.classList.contains('rounded-full') || el.classList.contains('hidden'))) {
                el.classList.toggle('hidden', n <= 0);
            }
        });
        document.title = (n > 0 ? '(' + n + ') ' : '') + baseTitle;
    }

    function renderList(items) {
        if (!list) return;
        if (!items.length) { list.innerHTML = '<div class="dd-empty">Belum ada notifikasi.</div>'; return; }
        list.innerHTML = items.map((n, i) => `
            <a class="nt lv-${esc(n.level)}${n.unread ? ' unread' : ''}" style="animation-delay:${i * 40}ms" href="${esc(n.url || D.inbox)}" data-id="${n.id}">
                <span class="ic">${svg(n.level)}</span>
                <span class="tx">
                    <span class="tt">${esc(n.title)}</span>
                    <span class="bd">${esc(n.body)}</span>
                    <span class="tm"><span class="tm-kind">${esc(n.kind_label)}</span><span class="tm-time">${esc(n.date)} · ${esc(n.time)}</span></span>
                </span>
            </a>`).join('');
    }

    async function poll() {
        if (!D.poll || document.hidden) return;
        let r;
        try { r = await fetch(D.poll, { headers: { Accept: 'application/json' }, credentials: 'same-origin' }); } catch (e) { return; }
        if (r.status === 401) { location.href = D.login || '/login'; return; }
        if (!r.ok) return;
        const j = await r.json();
        if (j.server_time) offset = parse(j.server_time) - Date.now();
        if (shift && bound && j.shift) endMs = nowMs() + j.shift.seconds_left * 1000;
        setUnread(j.unread);
        renderList(j.items);
        const fresh = j.items.filter((n) => n.id > lastId && n.unread).reverse();
        if (fresh.length) {
            fresh.slice(-3).forEach((n, i) => setTimeout(() => toast({
                level: n.level,
                title: n.title,
                text: n.body,
                url: n.url || D.inbox,
                mode: n.level === 'danger' ? 'modal' : 'corner',
                ms: n.level === 'danger' ? 12000 : 5000,
            }), i * 220));
            if (bell) { bell.classList.remove('ring'); void bell.offsetWidth; bell.classList.add('ring'); }
            beep(fresh.some((n) => n.level === 'danger') ? 'danger' : 'info');
        }
        if (j.latest_id > lastId) lastId = j.latest_id;
    }
    if (D.poll) {
        setTimeout(poll, 800);
        setInterval(poll, 10000);
        document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
    }

    if (bell && panel) {
        const toggle = (open) => {
            const on = open === undefined ? !panel.classList.contains('open') : open;
            panel.classList.toggle('open', on);
            bell.setAttribute('aria-expanded', on);
            if (on) {
                positionDropdown(bell, panel);
                poll();
                const up = $('#user-menu-panel'), ub = $('#user-menu-btn');
                if (up) up.classList.remove('open');
                if (ub) ub.setAttribute('aria-expanded', false);
            }
        };
        bell.addEventListener('click', (e) => { e.stopPropagation(); toggle(); });
        document.addEventListener('click', (e) => { if (!panel.contains(e.target)) toggle(false); });
        document.addEventListener('keydown', (e) => { if (e.key === 'Escape') toggle(false); });
        panel.addEventListener('click', async (e) => {
            const a = e.target.closest('a.nt');
            if (!a) return;
            e.preventDefault();
            try { await fetch(D.open.replace('/0/', '/' + a.dataset.id + '/'), { method: 'POST', credentials: 'same-origin', redirect: 'manual', headers: { 'X-CSRFToken': csrf } }); } catch (x) { /* tetap lanjut */ }
            location.href = a.getAttribute('href');
        });
        const mute = $('#bell-mute');
        if (mute) {
            const SVG_VOL_ON = '<svg class="h-3.5 w-3.5 shrink-0" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M11 5L6 9H2v6h4l5 4V5z"/><path stroke-linecap="round" stroke-linejoin="round" d="M15.54 8.46a5 5 0 010 7.07M19.07 4.93a10 10 0 010 14.14"/></svg>';
            const SVG_VOL_OFF = '<svg class="h-3.5 w-3.5 shrink-0" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M11 5L6 9H2v6h4l5 4V5z"/><path stroke-linecap="round" stroke-linejoin="round" d="M23 9l-6 6M17 9l6 6"/></svg>';
            const paint = () => { mute.innerHTML = muted() ? SVG_VOL_OFF + '<span>Suara mati</span>' : SVG_VOL_ON + '<span>Suara aktif</span>'; };
            paint();
            mute.addEventListener('click', () => { try { localStorage.setItem('wms_mute', muted() ? '0' : '1'); } catch (x) { /* abaikan */ } paint(); if (!muted()) beep('info'); });
        }
        const markAllForm = $('#bell-read-all-form') || panel.querySelector('form');
        if (markAllForm) {
            markAllForm.addEventListener('submit', async (e) => {
                e.preventDefault();
                try {
                    const r = await fetch(markAllForm.action, {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: {
                            'Accept': 'application/json',
                            'X-CSRFToken': csrf,
                        },
                    });
                    if (r.ok) {
                        setUnread(0);
                        $$('#bell-list .nt.unread').forEach((n) => n.classList.remove('unread'));
                        toast({ level: 'ok', title: 'Semua notifikasi ditandai dibaca', mode: 'corner', ms: 2800 });
                    } else {
                        markAllForm.submit();
                    }
                } catch (err) {
                    markAllForm.submit();
                }
            });
        }
    }

    /* ------------------------------------------------------------ menu profil pengguna (circle kanan atas) */
    const userBtn = $('#user-menu-btn'), userPanel = $('#user-menu-panel');
    if (userBtn && userPanel && !userBtn.dataset.bound) {
        userBtn.dataset.bound = '1';
        const toggleUserMenu = (open) => {
            const on = open === undefined ? !userPanel.classList.contains('open') : open;
            userPanel.classList.toggle('open', on);
            userBtn.setAttribute('aria-expanded', on ? 'true' : 'false');
            if (on) {
                positionDropdown(userBtn, userPanel);
                if (panel) panel.classList.remove('open');
                if (bell) bell.setAttribute('aria-expanded', 'false');
            }
        };
        userBtn.addEventListener('click', (e) => { e.stopPropagation(); toggleUserMenu(); });
        document.addEventListener('click', (e) => { if (!userPanel.contains(e.target) && !userBtn.contains(e.target)) toggleUserMenu(false); });
        document.addEventListener('keydown', (e) => { if (e.key === 'Escape') toggleUserMenu(false); });
    }

    window.addEventListener('resize', () => {
        if (panel && panel.classList.contains('open')) positionDropdown(bell, panel);
        if (userPanel && userPanel.classList.contains('open')) positionDropdown(userBtn, userPanel);
    });

    document.addEventListener('pointerdown', (e) => {
        if (panel && panel.classList.contains('open') && !panel.contains(e.target) && !bell.contains(e.target)) {
            panel.classList.remove('open');
            bell.setAttribute('aria-expanded', 'false');
        }
        if (userPanel && userPanel.classList.contains('open') && !userPanel.contains(e.target) && !userBtn.contains(e.target)) {
            userPanel.classList.remove('open');
            userBtn.setAttribute('aria-expanded', 'false');
        }
    });

    /* ------------------------------------------------------------ drawer mobile & desktop collapse */
    document.body.classList.remove('overflow-hidden');
    const side = $('#sidebar'), shade = $('#nav-shade'), burger = $('#burger');
    const sideClose = $('#sidebar-close-btn');
    if (side) {
        const toggleDrawer = () => {
            const isOpen = side.classList.contains('open');
            side.classList.toggle('open', !isOpen);
            if (shade) shade.classList.toggle('open', !isOpen);
        };
        const closeDrawer = () => {
            side.classList.remove('open');
            if (shade) shade.classList.remove('open');
        };

        if (burger) {
            const isDash = window.location.pathname === '/' || window.location.pathname === '/dashboard' || window.location.pathname.startsWith('/dashboard/');
            const state = localStorage.getItem('wms_sidebar_collapsed');
            const shouldCollapse = state === '1' || (state === null && isDash) || document.documentElement.classList.contains('sidebar-collapsed');
            if (shouldCollapse && window.innerWidth >= 768) {
                document.body.classList.add('sidebar-collapsed');
                document.documentElement.classList.add('sidebar-collapsed');
            }
            if (!burger.onclick) {
                burger.addEventListener('click', (e) => {
                    if (window.toggleSidebar) {
                        window.toggleSidebar(e);
                    } else if (window.innerWidth < 768) {
                        toggleDrawer();
                    } else {
                        const isCollapsed = document.body.classList.toggle('sidebar-collapsed');
                        document.documentElement.classList.toggle('sidebar-collapsed', isCollapsed);
                        localStorage.setItem('wms_sidebar_collapsed', isCollapsed ? '1' : '0');
                    }
                });
            }
        }
        if (sideClose) {
            sideClose.addEventListener('click', closeDrawer);
        }
        if (shade) {
            shade.addEventListener('click', closeDrawer);
        }
        $$('a', side).forEach((a) => a.addEventListener('click', () => {
            if (window.innerWidth < 768) {
                closeDrawer();
            }
        }));
    }

    /* ------------------------------------------------------------ angka menghitung naik: [data-count] & .ui-stat .n */
    $$('[data-count], .ui-stat .n, .count-up').forEach((el, i) => {
        const raw = el.getAttribute('data-count') || el.textContent.trim().replace(/\./g, '');
        const to = parseInt(raw, 10);
        if (reduce || isNaN(to) || to <= 0) return;
        const t0 = performance.now() + 80 + i * 50, dur = 800 + Math.min(to, 20) * 18;
        (function step(now) {
            const p = Math.min(Math.max((now - t0) / dur, 0), 1);
            el.textContent = Math.round(to * (1 - Math.pow(1 - p, 4))).toLocaleString('id-ID');
            if (p < 1) requestAnimationFrame(step);
        })(performance.now());
    });

    /* ------------------------------------------------------------ ripple dinonaktifkan agar tidak ada distorsi visual/membesar saat diklik */

    /* ------------------------------------------------------------ handler Escape global untuk keluar dari modal/popup/drawer */
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            if (side && side.classList.contains('open')) {
                side.classList.remove('open');
                if (shade) shade.classList.remove('open');
            }
            const scanClose = document.getElementById('scanClose');
            const scanModal = document.getElementById('scanModal');
            if (scanModal && !scanModal.classList.contains('hidden') && scanClose) {
                scanClose.click();
            }
            document.querySelectorAll('.v-drp-popup:not(.hidden)').forEach(p => p.classList.add('hidden'));
        }
    });
})();
