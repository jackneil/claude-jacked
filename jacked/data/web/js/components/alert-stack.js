/**
 * jacked web dashboard: unified top alert banner stack.
 *
 * Loaded after app.js. Banners (auto-swap stall, swap notice, switch
 * recommendation, drain advisor) used to each pin themselves at a fixed top
 * offset and overlap. mountTopAlertBanner() moves a banner into the shared
 * #alert-banner-stack column so they stack with an even gap instead.
 * A page without the stack (or a test harness) falls back to document.body,
 * where the banner keeps its own fixed position classes.
 */

// Per-banner position and width classes that the stack column replaces (the
// column sets one width, so every banner in it lines up on both edges).
const _ALERT_POSITION_CLASSES = ['fixed', 'top-4', 'top-16', 'left-1/2', '-translate-x-1/2', 'z-50', 'max-w-lg', 'max-w-xl'];

/**
 * Put a banner element into the top alert stack (or document.body).
 * @param {HTMLElement} bannerEl
 * @returns {HTMLElement} the banner
 */
function mountTopAlertBanner(bannerEl) {
    if (!bannerEl) return bannerEl;
    const stack = typeof document !== 'undefined' ? document.getElementById('alert-banner-stack') : null;
    if (!stack) {
        document.body.appendChild(bannerEl);
        return bannerEl;
    }
    if (bannerEl.classList) {
        _ALERT_POSITION_CLASSES.forEach((c) => bannerEl.classList.remove(c));
        bannerEl.classList.add('pointer-events-auto', 'w-full');
    }
    stack.appendChild(bannerEl);
    return bannerEl;
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = { mountTopAlertBanner };
}
