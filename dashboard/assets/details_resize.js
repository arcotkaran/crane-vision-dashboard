/* Charts inside a folded <details> are drawn while hidden; resize them when it opens. */
document.addEventListener('toggle', function (e) {
  if (e.target.tagName === 'DETAILS' && e.target.open) window.dispatchEvent(new Event('resize'));
}, true);
