// Sets the colour theme before the page is drawn, so a light theme does not open dark first. A file
// rather than an inline script, which the Content-Security-Policy (script-src 'self') would block.
// Reads the choice src/utils/theme.ts saves (logshed.theme: "dark", "light" or "system"); the app
// sets the same attribute again when it starts, and follows the device from then on.
/* global window, document */
(function () {
  var choice = 'dark';
  try {
    var saved = JSON.parse(window.localStorage.getItem('logshed.theme'));
    if (saved === 'light' || saved === 'system') choice = saved;
  } catch {
    // Storage blocked or unreadable: the default, dark
  }
  if (choice === 'system') {
    choice = window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }
  document.documentElement.setAttribute('data-theme', choice);
})();
