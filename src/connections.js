/**
 * Connection health: is each connected account still signed in, and when does its sign-in run out?
 *
 * connections checks every connected account with one or two small reads (nothing is posted). Each row has a
 * reconnectUrl: a signed link, valid RECONNECT_DAYS, that opens a page with one button starting that account's
 * sign-in. A reconnect only accepts the channel, Page or profile that was connected before, so a link that leaks
 * can't move the account to someone else's, and the owner can't pick the wrong one by mistake.
 */
const RECONNECT_DAYS = 30;
const WARN_DAYS = 14;
const CONN_DAY_MS = 24 * 3600 * 1000;

/** Each sign-in kind: its token property, and whether the main account counts with no token (YouTube's own sign-in). */
const CONNECTION_KINDS = [
  { kind: 'youtube', key: 'YT_REFRESH_TOKEN', main: true },
  { kind: 'meta', key: 'META_PAGE_TOKEN' },
  { kind: 'threads', key: 'THREADS_TOKEN' },
];

function connections_() {
  const keys = props_().getKeys();
  const rows = [];
  CONNECTION_KINDS.forEach((k) => connectedAccounts_(keys, k.key, k.main).forEach((a) => rows.push(...checkConnection_(k.kind, a))));
  return { connections: rows, checkedAt: new Date().toISOString() };
}

/** Account names with a sign-in: '' for the main one, then each extra account (META_PAGE_TOKEN_CHITTI is "chitti"). */
function connectedAccounts_(keys, key, main) {
  const out = main || keys.includes(key) ? [''] : [];
  keys.filter((k) => k.startsWith(`${key}_`)).forEach((k) => out.push(k.slice(key.length + 1).toLowerCase().replace(/_/g, '-')));
  return out;
}

function checkConnection_(kind, account) {
  const before = ACCOUNT;
  ACCOUNT = account;
  try {
    return CONNECTION_CHECKS[kind]().map((r) => connectionRow_(kind, account, r));
  } catch (err) {
    // Meta's rate limits and outages say nothing about the sign-in: "unknown", not "broken".
    const status = err.details && err.details.retry ? 'unknown' : 'broken';
    return (kind === 'meta' ? ['facebook', 'instagram'] : [kind]).map((platform) => connectionRow_(kind, account, { platform, status, error: err.message }));
  } finally {
    ACCOUNT = before;
  }
}

function connectionRow_(kind, account, r) {
  const soon = r.expiresAt && Date.parse(r.expiresAt) - Date.now() < WARN_DAYS * CONN_DAY_MS;
  return {
    platform: r.platform, account: account || null, status: r.status || (soon ? 'expiring' : 'ok'),
    title: r.title || null, id: r.id || null, url: r.url || null, expiresAt: r.expiresAt || null,
    error: r.error || null, note: r.note || null, reconnectUrl: reconnectUrl_(kind, account),
  };
}

const CONNECTION_CHECKS = {
  youtube() {
    const who = YouTube.whoami(); // refreshes the sign-in first, so a revoked one fails here
    if (props_().getProperty(accountKey_('YT_CHANNEL_ID')) !== who.id) props_().setProperty(accountKey_('YT_CHANNEL_ID'), who.id); // what a reconnect must pick again
    return [{ platform: 'youtube', title: who.title, id: who.id, url: who.url }];
  },

  meta() {
    const c = metaConfig_(false);
    const p = props_();
    const d = metaGet_('/debug_token', { input_token: c.token, access_token: `${p.getProperty('META_APP_ID')}|${p.getProperty('META_APP_SECRET')}` }).data || {};
    if (!d.is_valid) throw new ApiError('not_connected', `Meta no longer accepts this sign-in${d.error && d.error.message ? `: ${d.error.message}` : ''}`);
    // A Page token never expires by itself, but Meta stops its data access 90 days after the last sign-in.
    const ends = [d.expires_at, d.data_access_expires_at].map(Number).filter((x) => x > 0);
    const expiresAt = ends.length ? new Date(Math.min(...ends) * 1000).toISOString() : null;
    const missing = META_SCOPES.filter((s) => !(d.scopes || []).includes(s));
    const note = missing.length ? `Missing permissions: ${missing.join(', ')}. Reconnect and accept them.` : null;
    const one = (platform, fn) => {
      try { return Object.assign({ platform, expiresAt, note }, fn()); } catch (err) { return { platform, status: err.details && err.details.retry ? 'unknown' : 'broken', error: err.message }; }
    };
    return [
      one('facebook', () => Facebook.whoami()),
      one('instagram', () => {
        if (!c.igId) throw new ApiError('not_connected', 'No Instagram professional account is linked to this Page');
        return Instagram.whoami();
      }),
    ];
  },

  threads() {
    const who = Threads.whoami(); // renews a sign-in with under 50 days left
    return [{ platform: 'threads', title: who.title, id: who.id, url: who.url, expiresAt: who.tokenExpiresAt }];
  },
};

// ---------- reconnect links ----------

function reconnectQuery_(kind, account, until) {
  return `kind=${kind}&account=${account || ''}&until=${until}`;
}

function reconnectUrl_(kind, account) {
  const q = reconnectQuery_(kind, account, Date.now() + RECONNECT_DAYS * CONN_DAY_MS);
  return `${ScriptApp.getService().getUrl()}?action=reconnect&${q}&sig=${reconnectSig_(q)}`;
}

/** HMAC of the link's query with a key only this script knows (made on first use, kept in RECONNECT_KEY). */
function reconnectSig_(q) {
  const p = props_();
  let key = p.getProperty('RECONNECT_KEY');
  if (!key) {
    const lock = LockService.getScriptLock();
    lock.waitLock(10000); // two first calls at once must not make two keys
    try {
      key = p.getProperty('RECONNECT_KEY');
      if (!key) { key = Utilities.getUuid() + Utilities.getUuid(); p.setProperty('RECONNECT_KEY', key); }
    } finally { lock.releaseLock(); }
  }
  return Utilities.base64EncodeWebSafe(Utilities.computeHmacSha256Signature(q, key)).replace(/=+$/, '');
}

/** The id a reconnect must sign in as again, or '' when the script never saw one. */
function reconnectExpect_(kind, account) {
  const key = { youtube: 'YT_CHANNEL_ID', meta: 'META_PAGE_ID', threads: 'THREADS_USER_ID' }[kind];
  return props_().getProperty(accountKey_(key, account)) || '';
}

/** GET ?action=reconnect: checks the signed link and shows one button that starts the sign-in. */
function reconnectPage_(q) {
  const page = (text, url) => HtmlService.createHtmlOutput(
    `<div style="font:16px system-ui,sans-serif;max-width:480px;margin:40px auto;line-height:1.5"><p>${htmlEscape_(text)}</p>${url
      ? `<p><a href="${htmlEscape_(url)}" target="_top" style="display:inline-block;padding:12px 20px;background:#1a73e8;color:#fff;border-radius:8px;text-decoration:none">Sign in</a></p>` : ''}</div>`,
  ).setTitle('Reconnect');
  try {
    const kind = String(q.kind || '');
    if (!sameText_(q.sig, reconnectSig_(reconnectQuery_(kind, q.account, q.until)))) return page('This reconnect link is not valid.');
    if (!(Number(q.until) > Date.now())) return page('This reconnect link has expired. The next daily check sends a new one.');
    const account = accountName_(q.account || '');
    const expect = reconnectExpect_(kind, account);
    const label = { youtube: 'YouTube channel', meta: 'Facebook Page and its Instagram account', threads: 'Threads profile' }[kind];
    if (!label) return page('This reconnect link is not valid.');
    if (!expect) return page(`The script doesn't know which ${label} this account had, so it can't check you pick the same one. An admin reconnects it with connect${kind === 'meta' ? 'Meta' : kind === 'threads' ? 'Threads' : 'YouTube'} (see the FAQ).`);
    const url = kind === 'youtube' ? connectYouTube(account, expect) : kind === 'meta' ? connectMeta(account, expect, expect) : connectThreads(account, expect);
    const who = { youtube: 'with the Google account that owns the channel, then pick it', meta: 'to Facebook as a person who manages the Page, and tick every Page', threads: 'to Threads as that profile' }[kind];
    return page(`Reconnect the ${label}${account ? ` of the account "${account}"` : ''}. Sign in ${who}. The button works for 10 minutes; reload this page for a fresh one.`, url);
  } catch (err) {
    return page(`Reconnect failed: ${err.message}`);
  }
}

/** Compares a signature in constant time. */
function sameText_(a, b) {
  a = String(a || ''); b = String(b || '');
  let d = a.length ^ b.length;
  for (let i = 0; i < Math.max(a.length, b.length); i++) d |= (a.charCodeAt(i) | 0) ^ (b.charCodeAt(i) | 0);
  return d === 0 && a.length > 0;
}

function htmlEscape_(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// ---------- open sign-in return ----------
// By default a sign-in returns to the script's /usercallback, which Google only accepts in a browser signed in to the
// script owner's Google account. When the Script Property OAUTH_OPEN_REDIRECT lists a kind (youtube, meta, threads),
// that kind's reconnects (a sign-in that must pick an account already known) return to this web app's own address
// instead, so they work in any browser profile. The state is then signed with RECONNECT_KEY, runs out after 10 minutes
// and works once. A first connect (no known account to insist on) keeps /usercallback, so a leaked link can't attach
// someone else's account. The web app address must first be added as a redirect URI in that provider's app settings
// (see the FAQ).

const OAUTH_CALLBACKS = { youtube: () => youTubeCallback, meta: () => metaCallback, threads: () => threadsCallback };

function oauthOpen_(kind) {
  return String(props_().getProperty('OAUTH_OPEN_REDIRECT') || '').split(',').map((s) => s.trim()).includes(kind);
}

/** Whether this sign-in returns to the web app: only reconnects (with an id to insist on) of a listed kind. */
function oauthUseOpen_(kind, expect) {
  return !!expect && oauthOpen_(kind);
}

/** The redirect URI: the web app for an open return, else /usercallback. The exchange must send the same one. */
function oauthRedirect_(open) {
  return open ? ScriptApp.getService().getUrl() : ytRedirectUri_();
}

/** The OAuth state: a signed one-time state for an open return, else an Apps Script state token for /usercallback. */
function oauthState_(kind, method, args, open) {
  if (!open) {
    let t = ScriptApp.newStateToken().withMethod(method);
    Object.keys(args).forEach((k) => { t = t.withArgument(k, args[k]); });
    return t.withTimeout(600).createToken();
  }
  const id = Utilities.getUuid();
  CacheService.getScriptCache().put(`oauth:${id}`, '1', 600);
  const body = Utilities.base64EncodeWebSafe(JSON.stringify({ k: kind, a: args, u: Date.now() + 600000, i: id }), Utilities.Charset.UTF_8).replace(/=+$/, '');
  return `${body}.${reconnectSig_(`oauth:${body}`)}`;
}

/** True when a GET is a provider sending the user back with our signed state. */
function isOauthReturn_(q) {
  return !!(q && q.state && /^[\w-]+\.[\w-]+$/.test(String(q.state)) && (q.code || q.error));
}

/** GET ?code=...&state=... from the provider: checks the signed state, then runs that kind's callback. */
function oauthReturn_(q) {
  const fail = (text) => HtmlService.createHtmlOutput(`<div style="font:16px system-ui,sans-serif;max-width:480px;margin:40px auto">${htmlEscape_(text)}</div>`).setTitle('Sign-in');
  const [body, sig] = String(q.state).split('.');
  if (!sameText_(sig, reconnectSig_(`oauth:${body}`))) return fail('This sign-in link is not valid. Open the reconnect link again.');
  let s;
  try { s = JSON.parse(Utilities.newBlob(Utilities.base64DecodeWebSafe(body)).getDataAsString()); } catch (e) { return fail('This sign-in link is not valid. Open the reconnect link again.'); }
  if (!(s.u > Date.now())) return fail('This sign-in took longer than 10 minutes. Open the reconnect link again.');
  if (q.error) return fail(`Sign-in was cancelled (${q.error_description || q.error}). Nothing changed.`);
  const cb = OAUTH_CALLBACKS[s.k];
  if (!cb) return fail('This sign-in link is not valid.');
  const cache = CacheService.getScriptCache();
  if (!s.i || cache.get(`oauth:${s.i}`) !== '1') return fail('This sign-in was already used. Open the reconnect link again.');
  cache.remove(`oauth:${s.i}`); // one use only
  try {
    return cb()({ parameter: Object.assign({}, s.a, { code: q.code, via: 'open' }) });
  } catch (err) {
    return fail(`Sign-in failed, nothing changed: ${err.message}`);
  }
}
