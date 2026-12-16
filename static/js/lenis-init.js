/**
 * SI-KEMAS Global Smooth Scroll (Lenis)
 * - Setelan cepat & presisi untuk operasional WMS (lerp: 0.14, desktop wheel only).
 * - Touch/HP dibiarkan native (syncTouch: false) agar tetap ringan & alami.
 * - Proteksi otomatis untuk modal, dialog, sidebar, dropdown, textarea, dan kontainer scrollable.
 * - Menghormati prefers-reduced-motion & aman bila offline.
 */
(function () {
    const prefersReduced =
        typeof window !== 'undefined' &&
        window.matchMedia &&
        window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    if (prefersReduced) return;

    function isInsideScrollableContainer(node) {
        let el = node;
        while (el && el !== document.body && el !== document.documentElement) {
            if (el.nodeType === 1) {
                if (
                    el.hasAttribute('data-lenis-prevent') ||
                    el.getAttribute('role') === 'dialog' ||
                    el.tagName === 'TEXTAREA' ||
                    el.tagName === 'SELECT' ||
                    el.id === 'sidebar' ||
                    el.id === 'toasts' ||
                    el.id === 'ntf-toasts' ||
                    el.classList.contains('sikemas-modal-card')
                ) {
                    return true;
                }
                const style = window.getComputedStyle(el);
                const oy = style.overflowY;
                if ((oy === 'auto' || oy === 'scroll') && el.scrollHeight > el.clientHeight + 2) {
                    return true;
                }
            }
            el = el.parentElement;
        }
        return false;
    }

    function injectLenisCss() {
        if (document.getElementById('wms-lenis-style')) return;
        const st = document.createElement('style');
        st.id = 'wms-lenis-style';
        st.textContent =
            'html.lenis,html.lenis body{height:auto}' +
            '.lenis.lenis-smooth{scroll-behavior:auto!important}' +
            '.lenis.lenis-smooth [data-lenis-prevent]{overscroll-behavior:contain}' +
            '.lenis.lenis-stopped{overflow:hidden}';
        document.head.appendChild(st);
    }

    async function bootLenis() {
        let LenisCtor = null;
        try {
            const mod = await import('https://cdn.jsdelivr.net/npm/lenis@1.3.11/+esm');
            LenisCtor = mod && (mod.default || mod.Lenis);
        } catch (_) {
            return; // Offline / CDN tidak terjangkau: biarkan native scroll tanpa error
        }
        if (typeof LenisCtor !== 'function') return;

        injectLenisCss();

        const lenis = new LenisCtor({
            lerp: 0.14,
            wheelMultiplier: 1.0,
            smoothWheel: true,
            syncTouch: false,
            autoRaf: true,
            prevent: isInsideScrollableContainer,
        });

        window.WMSLenis = lenis;

        // Auto-stop saat modal/drawer mengunci scroll body (overflow-hidden)
        function syncBodyLock() {
            const locked =
                document.body.classList.contains('overflow-hidden') ||
                document.documentElement.classList.contains('overflow-hidden') ||
                document.body.style.overflow === 'hidden';
            if (locked) {
                lenis.stop();
            } else {
                lenis.start();
            }
        }

        const lockObserver = new MutationObserver(syncBodyLock);
        lockObserver.observe(document.body, { attributes: true, attributeFilter: ['class', 'style'] });
        lockObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'style'] });
        syncBodyLock();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', bootLenis);
    } else {
        bootLenis();
    }
})();
