(() => {
  const VALID = ['jobright', 'midnight', 'claude', 'green', 'slate', 'system', 'juice-1', 'juice-2', 'juice-3', 'juice-4'];
  const FALLBACK_BG = {
    jobright: '#151515',
    midnight: '#0b0f19',
    claude: '#f5f3ed',
    green: '#f5f7f8',
    slate: '#f3f5f8',
    'juice-1': '#fbfbfc',
    'juice-2': '#ffffff',
    'juice-3': '#faf8f5',
    'juice-4': '#f7f7fa',
  };
  const normalizeTheme = (v) => (v === 'juice-genz' ? 'juice-4' : v);
  let saved = null;
  try {
    saved = normalizeTheme(localStorage.getItem('job-hunter-theme'));
  } catch (_) {}
  const query = normalizeTheme(new URLSearchParams(window.location.search).get('theme'));
  const theme = VALID.includes(query) ? query : VALID.includes(saved) ? saved : 'jobright';
  document.documentElement.dataset.theme = theme;

  const mq = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)');
  const resolvedDark = theme === 'jobright' || theme === 'midnight' || (theme === 'system' && !!mq?.matches);
  const schemeMeta = document.querySelector('meta[name="color-scheme"]');
  if (schemeMeta) schemeMeta.content = resolvedDark ? 'dark' : 'light';

  const colorMeta = document.querySelector('meta[name="theme-color"]');
  if (colorMeta) {
    colorMeta.content = theme === 'system'
      ? (resolvedDark ? FALLBACK_BG.midnight : FALLBACK_BG.claude)
      : (FALLBACK_BG[theme] || FALLBACK_BG.jobright);
  }
})();
