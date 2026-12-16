/**
 * SI-KEMAS Dashboard Motion Engine
 * Menggunakan Motion (motion.dev v12) via ESM dengan fallback WAAPI native jika offline.
 * Menghormati prefers-reduced-motion, durasi cepat & responsif (150–380ms).
 */
(function () {
    const prefersReduced =
        typeof window !== 'undefined' &&
        window.matchMedia &&
        window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    let motionLib = null;

    // Muat Motion v12 secara asinkron (tetap jalan mulus via WAAPI fallback bila offline)
    const motionReady = prefersReduced
        ? Promise.resolve(null)
        : import('https://cdn.jsdelivr.net/npm/motion@12/+esm')
              .then((mod) => {
                  motionLib = mod;
                  return mod;
              })
              .catch(() => null);

    // Helper animasi serbaguna (Motion spring/tween -> WAAPI fallback)
    function runAnimate(targets, keyframes, options) {
        if (prefersReduced || !targets) return null;
        const els =
            targets instanceof Element
                ? [targets]
                : Array.from(targets).filter((el) => el && el.nodeType === 1);
        if (!els.length) return null;

        if (motionLib && typeof motionLib.animate === 'function') {
            try {
                return motionLib.animate(els, keyframes, options || {});
            } catch (_) {}
        }

        // Fallback Web Animations API native (zero-error offline)
        const dur = Math.round(((options && options.duration) || 0.32) * 1000);
        const staggerSec = (options && options._stagger) || 0;
        const baseDelay = ((options && options.delay) || 0);
        const easing = 'cubic-bezier(0.22, 1, 0.36, 1)';

        els.forEach((el, idx) => {
            const fromT = [];
            const toT = [];
            const kfFrom = {};
            const kfTo = {};

            if (keyframes.opacity) {
                kfFrom.opacity = keyframes.opacity[0];
                kfTo.opacity = keyframes.opacity[1];
            }
            if (keyframes.y) {
                fromT.push('translateY(' + keyframes.y[0] + 'px)');
                toT.push('translateY(' + keyframes.y[1] + 'px)');
            }
            if (keyframes.x) {
                fromT.push('translateX(' + keyframes.x[0] + 'px)');
                toT.push('translateX(' + keyframes.x[1] + 'px)');
            }
            if (keyframes.scale) {
                fromT.push('scale(' + keyframes.scale[0] + ')');
                toT.push('scale(' + keyframes.scale[1] + ')');
            }
            if (fromT.length) {
                kfFrom.transform = fromT.join(' ');
                kfTo.transform = toT.join(' ');
            }

            const delayMs = Math.round((typeof baseDelay === 'number' ? baseDelay : 0) * 1000 + idx * staggerSec * 1000);
            try {
                el.animate([kfFrom, kfTo], {
                    duration: dur,
                    delay: delayMs,
                    easing,
                    fill: 'both',
                });
            } catch (_) {}
        });
        return null;
    }

    function makeStagger(stepSec, startDelaySec) {
        if (motionLib && typeof motionLib.stagger === 'function') {
            return motionLib.stagger(stepSec, { startDelay: startDelaySec || 0 });
        }
        return startDelaySec || 0;
    }

    // Format angka ribuan gaya Indonesia (1.234)
    function formatIdInt(n) {
        return Math.round(n)
            .toString()
            .replace(/\B(?=(\d{3})+(?!\d))/g, '.');
    }

    // Count-up halus pada angka KPI integer saat load awal
    function animateCounters(root) {
        if (prefersReduced) return;
        const scope = root || document;
        const nodes = scope.querySelectorAll(
            '.dash-stat-banner .font-mono, .qc-cutout-card .font-mono, .prod-cutout-card .font-mono, [data-motion-count]'
        );
        nodes.forEach((el) => {
            if (el.dataset.motionCounted || el.classList.contains('kpi-count-up')) return;
            const raw = (el.textContent || '').trim();
            if (!/^\d[\d.]*$/.test(raw)) return;
            const target = parseInt(raw.replace(/\./g, ''), 10);
            if (!Number.isFinite(target) || target <= 0) return;

            el.dataset.motionCounted = '1';
            const duration = Math.min(520, Math.max(260, 220 + Math.log10(target + 1) * 90));
            const start = performance.now();

            function tick(now) {
                const t = Math.min(1, (now - start) / duration);
                const eased = 1 - Math.pow(1 - t, 3);
                el.textContent = formatIdInt(target * eased);
                if (t < 1) {
                    requestAnimationFrame(tick);
                } else {
                    el.textContent = raw;
                }
            }
            requestAnimationFrame(tick);
        });
    }

    // Stagger kartu-kartu Task List (hanya dipanggil saat render awal / filter / toggle)
    function staggerTasks(container) {
        if (prefersReduced || !container) return;
        const cards = container.querySelectorAll('.tl-task-card');
        if (!cards.length) return;
        runAnimate(
            cards,
            { opacity: [0, 1], y: [10, 0], scale: [0.985, 1] },
            {
                duration: 0.28,
                delay: makeStagger(0.045, 0.02),
                _stagger: 0.045,
                ease: [0.22, 1, 0.36, 1],
            }
        );
    }

    // Animasi expand isi detail kartu Task List
    function expandTask(contentEl) {
        if (prefersReduced || !contentEl) return;
        runAnimate(
            contentEl,
            { opacity: [0, 1], y: [-6, 0] },
            {
                duration: 0.22,
                ease: [0.22, 1, 0.36, 1],
            }
        );
    }

    // Animasi popover dropdown filter Task List
    function popDropdown(menuEl) {
        if (prefersReduced || !menuEl) return;
        runAnimate(
            menuEl,
            { opacity: [0, 1], y: [-6, 0], scale: [0.96, 1] },
            {
                duration: 0.18,
                ease: [0.22, 1, 0.36, 1],
            }
        );
    }

    // Animasi halus saat menutup banner alert dashboard
    function dismissAlert(el) {
        if (!el) return;
        if (prefersReduced) {
            el.remove();
            return;
        }
        const ctrl = runAnimate(
            el,
            { opacity: [1, 0], y: [0, -8], scale: [1, 0.98] },
            { duration: 0.18, ease: [0.4, 0, 1, 1] }
        );
        if (ctrl && ctrl.finished && typeof ctrl.finished.then === 'function') {
            ctrl.finished.then(() => el.remove()).catch(() => el.remove());
        } else {
            setTimeout(() => el.remove(), 190);
        }
    }

    // Micro-interaction spring press pada kartu cutout QC & Produksi
    function bindPressFeedback(selector) {
        if (prefersReduced) return;
        document.querySelectorAll(selector).forEach((el) => {
            el.addEventListener('pointerdown', () => {
                runAnimate(el, { scale: [1, 0.97] }, { duration: 0.12 });
            });
            const release = () => {
                runAnimate(el, { scale: [0.97, 1] }, { duration: 0.22, ease: [0.22, 1, 0.36, 1] });
            };
            el.addEventListener('pointerup', release);
            el.addEventListener('pointercancel', release);
        });
    }

    async function initDashboardMotion() {
        if (prefersReduced) return;
        await motionReady;

        // 1. Alert banners
        const alerts = document.querySelectorAll('[id^="dash-alert-"]');
        if (alerts.length) {
            runAnimate(
                alerts,
                { opacity: [0, 1], y: [-10, 0] },
                { duration: 0.28, delay: makeStagger(0.05, 0), _stagger: 0.05, ease: [0.22, 1, 0.36, 1] }
            );
        }

        // 2. Hero panels Dashboard Utama (Task List + Ketepatan Supplier + Stat Banners)
        const heroMain = [];
        const taskCard = document.getElementById('dash-task-card');
        const supCard = document.getElementById('dash-supplier-chart-card');
        if (taskCard) heroMain.push(taskCard);
        if (supCard) heroMain.push(supCard);

        if (heroMain.length) {
            runAnimate(
                heroMain,
                { opacity: [0, 1], y: [14, 0], scale: [0.99, 1] },
                { duration: 0.36, delay: makeStagger(0.06, 0.02), _stagger: 0.06, ease: [0.22, 1, 0.36, 1] }
            );
        }

        const statBanners = document.querySelectorAll('.dash-stat-banner');
        if (statBanners.length) {
            runAnimate(
                statBanners,
                { opacity: [0, 1], x: [14, 0], scale: [0.985, 1] },
                { duration: 0.34, delay: makeStagger(0.065, 0.08), _stagger: 0.065, ease: [0.22, 1, 0.36, 1] }
            );
        }

        // 3. Kartu cutout QC & Produksi (1x3)
        const cutoutCards = document.querySelectorAll('.qc-cutout-card, .prod-cutout-card');
        if (cutoutCards.length) {
            const springOpts =
                motionLib && typeof motionLib.spring === 'function'
                    ? { type: motionLib.spring, stiffness: 320, damping: 26, delay: makeStagger(0.075, 0.06) }
                    : { duration: 0.38, delay: 0.06, _stagger: 0.075 };
            runAnimate(cutoutCards, { opacity: [0, 1], y: [18, 0], scale: [0.96, 1] }, springOpts);
            bindPressFeedback('.qc-cutout-card, .prod-cutout-card');
        }

        // 4. Header ringkas QC / Produksi
        const homeHeader = document.querySelector('.qc-stagger, .prod-stagger');
        if (homeHeader && !homeHeader.classList.contains('qc-cutout-card') && !homeHeader.classList.contains('prod-cutout-card')) {
            runAnimate(homeHeader, { opacity: [0, 1], y: [10, 0] }, { duration: 0.3, ease: [0.22, 1, 0.36, 1] });
        }

        // 5. Kartu-kartu lanjutan Dashboard Utama (Grafik 6 Bulan, Kalender, Ringkasan)
        const lowerCards = Array.from(document.querySelectorAll('main .ui-card, main .dash-card')).filter(
            (el) => el !== taskCard && el !== supCard && !el.closest('#dash-task-card')
        );
        if (lowerCards.length) {
            runAnimate(
                lowerCards,
                { opacity: [0, 1], y: [14, 0] },
                { duration: 0.34, delay: makeStagger(0.055, 0.14), _stagger: 0.055, ease: [0.22, 1, 0.36, 1] }
            );
        }

        // 6. Stagger kartu Task List awal + count-up angka KPI
        const taskCardsWrap = document.getElementById('dash-task-cards');
        if (taskCardsWrap) staggerTasks(taskCardsWrap);
        animateCounters(document);
    }

    window.DashMotion = {
        staggerTasks,
        expandTask,
        popDropdown,
        dismissAlert,
        animateCounters,
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initDashboardMotion);
    } else {
        initDashboardMotion();
    }
})();
