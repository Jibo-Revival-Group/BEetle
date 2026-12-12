(function () {
  try { localStorage.setItem('beacon-appearance', 'dark'); } catch (e) {}
  var colours = '--pearl:#0b1f2b;--bg:#0b1f2b;--bg-soft:#0b1f2b;--bg-card:#112d3d;--steel:#a9c6d4;--muted:#a9c6d4;' +
    '--light-grey:#1d4558;--line:#1d4558;--line-solid:#1d4558;--text:#eaf6fb;--hover:#173a4d;--surface-hover:#173a4d;' +
    '--progress-track:#1d4558;--none-banner:#112d3d;--banner-start:#112d3d;--banner-end:#0f3a52;' +
    '--store-muted:#a9c6d4;--sticker-line:#1d4558;--sticker-drop:#061620;';
  var style = document.createElement('style');
  style.textContent = 'html:root, html:root[data-appearance="dark"] {' + colours + 'color-scheme: dark}' +
    '.toolbar, .bottom-nav { display: none !important }' +
    'body { background: radial-gradient(60% 40% at 10% 0%, #112d3d 0%, transparent 70%), #0b1f2b fixed !important;' +
    ' padding-bottom: calc(96px + env(safe-area-inset-bottom, 0px)) !important }' +
    // Store: its Details popup sits between BEep's bars.
    '.theme-details { background: rgba(6,22,32,.6) !important;' +
    ' padding: calc(env(safe-area-inset-top, 0px) + 64px) 16px calc(env(safe-area-inset-bottom, 0px) + 100px) !important }';
  document.documentElement.appendChild(style);
})();
