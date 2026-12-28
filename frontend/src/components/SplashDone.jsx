import { useEffect } from 'react';

// The splash screen itself is in index.html, so it shows before any script
// loads. This sits inside <Suspense>, so it runs once the first page is ready.
const FIRST_VISIT_MS = 1200; // long enough to see the logo, once per browser tab
const FADE_MS = 350;
const SEEN_KEY = 'mockai_splash_seen';

function seenBefore() {
  try {
    const seen = sessionStorage.getItem(SEEN_KEY);
    sessionStorage.setItem(SEEN_KEY, '1');
    return Boolean(seen);
  } catch {
    return true; // storage blocked: never hold the page back
  }
}

let started = false;

export default function SplashDone() {
  useEffect(() => {
    const splash = document.getElementById('splash');
    if (!splash || started) return;
    started = true;
    // performance.now() counts from the start of the page load
    const wait = seenBefore() ? 0 : Math.max(0, FIRST_VISIT_MS - performance.now());
    setTimeout(() => {
      splash.classList.add('splash-done');
      setTimeout(() => splash.remove(), FADE_MS);
    }, wait);
  }, []);
  return null;
}
