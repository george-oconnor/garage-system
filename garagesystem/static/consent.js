/* Cookie consent and Google Analytics.
 *
 * Analytics is only loaded after the visitor says yes. The choice is kept in
 * a first-party cookie (cookie_consent = granted | denied) for six months.
 * Nothing is sent to Google before that, and nothing at all on pages where
 * the server leaves out the measurement id (see garagesystem/analytics.py).
 *
 * What Google is told about a page is deliberately coarse: the route's
 * pattern ("/cars/<int:car_id>") rather than its real address, the route's
 * name rather than its title, campaign tags only from the query string, and
 * the referring page only when it's another site.
 *
 * Buying is measured as events (garagesystem/analytics.py): the ones the
 * server hands this page in data-events go once Analytics has loaded, and a
 * form or button with data-ga-submit sends its own as the form is submitted,
 * which is how leaving for the payment page is counted.
 */
(function () {
    'use strict';
    var script = document.currentScript;
    var banner = document.getElementById('cookieBanner');
    if (!script || !banner) return;

    var GA_ID = script.getAttribute('data-ga-id');          // blank on pages that must not be measured
    var PAGE_PATH = script.getAttribute('data-page-path') || '/';
    var PAGE_NAME = script.getAttribute('data-page-name') || '';
    var COOKIE = 'cookie_consent';
    var SIX_MONTHS = 60 * 60 * 24 * 182;
    var loaded = false;
    var waiting = [];
    try { waiting = JSON.parse(script.getAttribute('data-events') || '[]') || []; } catch (e) { waiting = []; }

    function send(event) {
        if (!loaded || !event || !event.name) return;
        window.gtag('event', event.name, event.params || {});
    }

    function readChoice() {
        var m = document.cookie.match(/(?:^|;\s*)cookie_consent=(granted|denied)(?:;|$)/);
        return m ? m[1] : null;
    }

    function saveChoice(value) {
        var secure = location.protocol === 'https:' ? '; Secure' : '';
        document.cookie = COOKIE + '=' + value + '; Max-Age=' + SIX_MONTHS + '; Path=/; SameSite=Lax' + secure;
    }

    function campaignQuery() {
        var keep = [];
        try {
            new URLSearchParams(location.search).forEach(function (value, key) {
                if (/^utm_/.test(key) || key === 'gclid') {
                    keep.push(encodeURIComponent(key) + '=' + encodeURIComponent(value));
                }
            });
        } catch (e) { /* old browser: no campaign tags */ }
        return keep.length ? '?' + keep.join('&') : '';
    }

    function outsideReferrer() {
        var ref = document.referrer || '';
        return ref && ref.indexOf(location.origin) !== 0 ? ref : '';
    }

    function loadAnalytics() {
        if (loaded || !GA_ID) return;
        loaded = true;
        window['ga-disable-' + GA_ID] = false;
        window.dataLayer = window.dataLayer || [];
        window.gtag = function () { window.dataLayer.push(arguments); };
        window.gtag('js', new Date());
        window.gtag('config', GA_ID, {
            page_location: location.origin + PAGE_PATH + campaignQuery(),
            page_title: PAGE_NAME,
            page_referrer: outsideReferrer(),
            allow_google_signals: false,
            allow_ad_personalization_signals: false
        });
        var s = document.createElement('script');
        s.async = true;
        s.src = 'https://www.googletagmanager.com/gtag/js?id=' + encodeURIComponent(GA_ID);
        document.head.appendChild(s);
        waiting.forEach(send);
        waiting = [];
    }

    // An order form says what is being bought; with two buttons (a year, a
    // month), the one pressed says it instead.
    document.addEventListener('submit', function (e) {
        var form = e.target, by = e.submitter;
        var source = by && by.hasAttribute && by.hasAttribute('data-ga-submit') ? by : form;
        var raw = source && source.getAttribute && source.getAttribute('data-ga-submit');
        if (!raw) return;
        try { send(JSON.parse(raw)); } catch (err) { /* a mangled attribute measures nothing */ }
    });

    function forgetAnalytics() {
        if (GA_ID) window['ga-disable-' + GA_ID] = true;
        var host = location.hostname;
        var domains = ['', '; Domain=' + host, '; Domain=.' + host];
        document.cookie.split(';').forEach(function (part) {
            var name = part.split('=')[0].trim();
            if (name.indexOf('_ga') !== 0) return;
            domains.forEach(function (domain) {
                document.cookie = name + '=; Max-Age=0; Path=/' + domain;
            });
        });
    }

    function show() { banner.hidden = false; }
    function hide() { banner.hidden = true; }

    function choose(value) {
        saveChoice(value);
        hide();
        if (value === 'granted') loadAnalytics(); else forgetAnalytics();
    }

    document.getElementById('cookieAccept').addEventListener('click', function () { choose('granted'); });
    document.getElementById('cookieDecline').addEventListener('click', function () { choose('denied'); });
    Array.prototype.forEach.call(document.querySelectorAll('[data-cookie-settings]'), function (link) {
        link.addEventListener('click', function (event) { event.preventDefault(); show(); });
    });

    var choice = readChoice();
    if (choice === 'granted') {
        loadAnalytics();
    } else if (choice === null && !navigator.globalPrivacyControl) {
        // A browser sending the Global Privacy Control signal has already
        // said no; it isn't asked, but "Cookie settings" still works.
        show();
    }
})();
