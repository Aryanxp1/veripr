// SPDX-License-Identifier: Apache-2.0
// Adapted from alibaba/open-code-review internal/viewer/static/a11y.js

(() => {
    window.ocrArrowScroll = (region) => {
        if (!region || region.dataset.ocrArrowBound) return;
        region.dataset.ocrArrowBound = "1";
        const scrolls = () => region.scrollWidth > region.clientWidth;
        const sync = () => {
            region.tabIndex = scrolls() ? 0 : -1;
        };
        sync();
        window.addEventListener("resize", sync);
        const owner = region.closest("details");
        if (owner) owner.addEventListener("toggle", sync);
        region.addEventListener("keydown", (event) => {
            if (event.target !== region || !scrolls()) return;
            const step = {
                ArrowLeft: -40,
                ArrowRight: 40,
                Home: -Number.MAX_SAFE_INTEGER,
                End: Number.MAX_SAFE_INTEGER,
            }[event.key];
            if (step === undefined) return;
            region.scrollBy({ left: step });
            event.preventDefault();
        });
    };
})();
