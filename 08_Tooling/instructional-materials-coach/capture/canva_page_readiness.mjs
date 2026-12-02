// Only bounded state leaves the browser. Never read credentials or return page text.
export const CANVA_ORIGIN = 'https://www.canva.com';
const CANVA_PROBE_URL = CANVA_ORIGIN + '/projects/';
const AUTH_CHALLENGE_STATUS_CODES = new Set([403, 429]);

export async function canvaPageBlocker(page, httpStatus) {
  try {
    const url = new URL(page.url());
    if (url.hostname === 'accounts.google.com'
      || (url.origin === CANVA_ORIGIN && /^\/(?:log-?in|sign-?in|sign-?up|auth)(?:\/|$)/i.test(url.pathname))) {
      return 'auth-required';
    }
    if (url.origin !== CANVA_ORIGIN) return 'quality-canva-unexpected-origin';
    if (AUTH_CHALLENGE_STATUS_CODES.has(httpStatus)) return 'quality-canva-access-challenge';
    if (httpStatus === 401) return 'auth-required';
    const reason = await page.evaluate(() => {
      const visible = (element) => element.getClientRects().length > 0
        && getComputedStyle(element).visibility === 'visible';
      const text = (element, limit) => (element.innerText ?? '').slice(0, limit).replace(/\s+/g, ' ');
      const elements = (selector) => Array.from(document.querySelectorAll(selector)).filter(visible);
      const titleAndHeadings = [document.title, ...elements('h1,h2,[role=heading]').map((e) => text(e, 200))].join(' ');
      if (/we.ll have you designing again soon|verify (?:that )?you are human|checking your browser|just a moment|access denied|attention required/i.test(titleAndHeadings)
        || elements('#challenge-form, iframe[src*="challenges.cloudflare.com"]').length > 0) {
        return 'quality-canva-access-challenge';
      }
      const loginCopy = /\b(?:log[ -]?in|sign[ -]?in|sign[ -]?up|create an account|continue with google)\b/i;
      if (loginCopy.test(titleAndHeadings)
        || elements('[role=dialog],dialog,[aria-modal=true]').some((e) => loginCopy.test(text(e, 1600)))
        || elements('input[type=password]').length > 0
        || elements('header a, header button, [role=banner] a, [role=banner] button')
          .some((e) => /^(?:log[ -]?in|sign[ -]?in|sign[ -]?up)$/i.test(text(e, 80).trim()))) {
        return 'auth-required';
      }

      // Route identity and visible app controls are both required. A bare
      // Projects heading on a public page is not a session attestation.
      const appControl = elements('button,[role=button]').some((e) =>
        /^(?:account(?: menu)?|your account|profile(?: menu)?|account settings)$/i
          .test((e.getAttribute('aria-label') ?? e.getAttribute('title') ?? '').trim()));
      const editorControl = elements('[role=toolbar]').length > 0
        && elements('button,[role=button]').some((e) =>
          /^share$/i.test((e.getAttribute('aria-label') ?? text(e, 50)).trim()));
      const editorRoute = /^\/design\/[^/]+\/edit(?:\/|$)/.test(location.pathname);
      if (editorRoute ? editorControl : appControl) return null;
      return 'quality-canva-readiness-unverified';
    });
    return reason ?? (httpStatus >= 400 ? 'quality-canva-readiness-unverified' : null);
  } catch {
    return 'quality-canva-readiness-unverified';
  }
}

export async function probeCanvaPage(page) {
  try {
    const response = await page.goto(CANVA_PROBE_URL, { waitUntil: 'domcontentloaded', timeout: 15000 });
    // A positive DOM check on a stale or redirected page is not proof that
    // the protected Projects surface loaded in this session.
    if (!response) return 'quality-canva-readiness-unverified';
    const reason = await canvaPageBlocker(page, response.status());
    if (reason) return reason;
    const url = new URL(page.url());
    return /^\/projects\/?$/.test(url.pathname) ? null : 'quality-canva-readiness-unverified';
  } catch {
    return 'quality-canva-readiness-unverified';
  }
}
