/* Slides over a page: a car just added, a History Check (templates/cars/_welcome.html). */
document.addEventListener('DOMContentLoaded', function () {
    var box = document.querySelector('.cw');
    if (!box) return;
    var slides = [].slice.call(box.querySelectorAll('.cw-slide'));
    var dots = [].slice.call(box.querySelectorAll('.cw-dots span'));
    var back = box.querySelector('[data-cw="back"]'), next = box.querySelector('[data-cw="next"]');
    var still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    var key = box.dataset.seen, at = 0, run = 0;
    var modal = new bootstrap.Modal(box);

    // Numbers run up to their figure. The figure itself is in the page, so
    // without motion, or when the slide is left early, it is simply there.
    function count(slide) {
        var mine = ++run;
        slide.querySelectorAll('[data-count]').forEach(function (el) {
            var end = Number(el.dataset.count), began = null;
            if (still || !end) { el.textContent = end.toLocaleString('en-IE'); return; }
            el.textContent = '0';
            requestAnimationFrame(function step(now) {
                if (began === null) began = now;
                var t = mine === run ? Math.min(1, (now - began) / 1100) : 1;
                el.textContent = Math.round(end * (1 - Math.pow(1 - t, 3))).toLocaleString('en-IE');
                if (t < 1) requestAnimationFrame(step);
            });
        });
    }
    function show(i, focus) {
        box.classList.toggle('cw-back', i < at);
        at = i;
        slides.forEach(function (s, n) {
            s.hidden = n !== i;
            s.classList.toggle('is-on', n === i);
            s.querySelectorAll('.cw-in').forEach(function (el, k) { el.style.setProperty('--i', k); });
        });
        dots.forEach(function (d, n) { d.classList.toggle('is-on', n === i); });
        back.hidden = i === 0;
        next.textContent = i === slides.length - 1 ? box.dataset.done : 'Next';
        box.setAttribute('aria-labelledby', 'cw-title-' + i);
        count(slides[i]);
        if (focus) next.focus();
    }
    next.addEventListener('click', function () { if (at < slides.length - 1) show(at + 1); else modal.hide(); });
    back.addEventListener('click', function () { if (at) show(at - 1, true); });
    box.addEventListener('keydown', function (e) {
        if (e.key === 'ArrowRight' && at < slides.length - 1) show(at + 1);
        if (e.key === 'ArrowLeft' && at) show(at - 1);
    });
    var from = null;
    box.addEventListener('touchstart', function (e) { from = e.touches[0]; }, { passive: true });
    box.addEventListener('touchend', function (e) {
        if (!from) return;
        var x = e.changedTouches[0].clientX - from.clientX, y = e.changedTouches[0].clientY - from.clientY;
        from = null;
        if (Math.abs(x) < 50 || Math.abs(x) < Math.abs(y)) return;
        if (x < 0 && at < slides.length - 1) show(at + 1);
        if (x > 0 && at) show(at - 1);
    });

    // A tap on either side turns them too, as in a story: the left third goes back and the rest goes on.
    // Anything with a job of its own keeps its taps, text being selected isn't one, and the last slide stays.
    var stage = box.querySelector('.cw-stage');
    stage.addEventListener('click', function (e) {
        if (e.target.closest('a, button') || String(window.getSelection())) return;
        var side = stage.getBoundingClientRect();
        if (e.clientX - side.left < side.width / 3) { if (at) show(at - 1); }
        else if (at < slides.length - 1) show(at + 1);
    });

    var mileage = box.querySelector('[data-cw-mileage]');
    if (mileage) mileage.addEventListener('click', function () {
        box.addEventListener('hidden.bs.modal', function () {
            bootstrap.Modal.getOrCreateInstance(document.getElementById('mileageModal')).show();
        }, { once: true });
        modal.hide();
    });
    function open() { show(0); modal.show(); }
    document.querySelectorAll('[data-cw-open]').forEach(function (b) { b.addEventListener('click', open); });

    // By itself once in each browser, and not on top of something else that needs reading.
    var seen = null;
    try { seen = localStorage.getItem(key); } catch (e) { seen = '1'; }
    if (box.dataset.greet === 'yes' && !seen && !document.getElementById('refundModal')) {
        open();
        try { localStorage.setItem(key, '1'); } catch (e) {}
    }
});
