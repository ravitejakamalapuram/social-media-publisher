const test = require('node:test');
const assert = require('node:assert/strict');
const { load } = require('./fakes.cjs');

function withAccounts() {
  const t = load();
  Object.assign(t.store, {
    META_PAGE_TOKEN: 'page-token', META_PAGE_ID: 'page1', META_IG_ID: 'ig1', META_APP_ID: 'app', META_APP_SECRET: 's',
    META_PAGE_TOKEN_CHITTI: 'old-token', META_PAGE_ID_CHITTI: 'page9', META_IG_ID_CHITTI: 'ig9',
    YT_REFRESH_TOKEN_ANAADI: 'revoked', YT_CHANNEL_ID_ANAADI: 'UC9',
  });
  return t;
}

const row = (r, platform, account) => r.connections.find((c) => c.platform === platform && c.account === account);

test('connections: a working sign-in is ok, a revoked one is broken, each with a reconnect link', () => {
  const { call, admin, google, store } = withAccounts();
  google.meta = google.meta || {};
  google.meta.dataUntil = Math.floor(Date.now() / 1000) + 60 * 86400;
  const r = call('GET', { action: 'connections', token: admin });
  assert.equal(r.ok, true, JSON.stringify(r));
  assert.equal(row(r, 'youtube', null).status, 'ok');
  assert.equal(store.YT_CHANNEL_ID, 'UC1'); // remembered, so a reconnect can insist on it
  assert.equal(row(r, 'youtube', 'anaadi').status, 'broken');
  assert.match(row(r, 'youtube', 'anaadi').error, /invalid_grant/);
  assert.equal(row(r, 'facebook', null).status, 'ok');
  assert.equal(row(r, 'instagram', null).title, 'howto');
  assert.match(row(r, 'instagram', null).note, /Missing permissions/);
  assert.equal(row(r, 'facebook', 'chitti').status, 'broken');
  assert.match(row(r, 'instagram', 'chitti').error, /changed their password/);
  assert.match(row(r, 'instagram', 'chitti').reconnectUrl, /^https:\/\/script\.example\/exec\?action=reconnect&kind=meta&account=chitti&until=\d+&sig=/);
});

test('connections: warns before Meta data access ends', () => {
  const { call, admin, google } = withAccounts();
  google.meta = google.meta || {};
  google.meta.dataUntil = Math.floor(Date.now() / 1000) + 5 * 86400;
  const r = call('GET', { action: 'connections', token: admin });
  assert.equal(row(r, 'facebook', null).status, 'expiring');
  assert.ok(row(r, 'facebook', null).expiresAt);
});

test('reconnect: a signed link shows a sign-in button that insists on the same Page; a changed link is refused', () => {
  const { call, admin, run } = withAccounts();
  const link = row(call('GET', { action: 'connections', token: admin }), 'facebook', 'chitti').reconnectUrl;
  const q = Object.fromEntries(new URL(link).searchParams);
  const ok = run(`doGet(${JSON.stringify({ parameter: q })})`).html;
  assert.match(ok, /Sign in<\/a>/);
  assert.match(ok, /expect%22%3A%22page9/); // the state carries the Page that must be picked again
  assert.match(run(`doGet(${JSON.stringify({ parameter: Object.assign({}, q, { account: 'anaadi' }) })})`).html, /not valid/);
  assert.match(run(`doGet(${JSON.stringify({ parameter: Object.assign({}, q, { until: '1' }) })})`).html, /not valid/);
});

test('reconnect: refuses when the script never saw which channel it was', () => {
  const { call, admin, run, store } = withAccounts();
  const link = row(call('GET', { action: 'connections', token: admin }), 'youtube', 'anaadi').reconnectUrl;
  delete store.YT_CHANNEL_ID_ANAADI;
  assert.match(run(`doGet(${JSON.stringify({ parameter: Object.fromEntries(new URL(link).searchParams) })})`).html, /can&#39;t check you pick the same one/);
});

test('reconnect: the YouTube sign-in keeps the old token when another channel is picked', () => {
  const { run, store } = withAccounts();
  const html = run(`youTubeCallback({ parameter: { code: 'c', account: 'anaadi', expect: 'UC9' } })`).html;
  assert.match(html, /different channel \(UC1\)/);
  assert.equal(store.YT_REFRESH_TOKEN_ANAADI, 'revoked');
  assert.match(run(`youTubeCallback({ parameter: { code: 'c', account: 'anaadi', expect: 'UC1' } })`).html, /^Connected/);
  assert.equal(store.YT_REFRESH_TOKEN_ANAADI, 'new-refresh');
});

test('reconnect: a Meta sign-in that shares a look-alike Page keeps the old token', () => {
  const { run, store, google } = withAccounts();
  google.meta = google.meta || {};
  run(`metaGet_ = (path) => path === '/me/accounts' ? { data: [{ id: 'evil', name: 'page9', access_token: 'evil-token' }] } : { access_token: 'x' }`);
  const html = run(`metaCallback({ parameter: { code: 'c', account: 'chitti', match: 'page9', expect: 'page9' } })`).html;
  assert.match(html, /nothing changed/);
  assert.equal(store.META_PAGE_TOKEN_CHITTI, 'old-token');
});

test('open sign-in return: with OAUTH_OPEN_REDIRECT the provider returns to the web app with a signed state', () => {
  const { call, admin, run, store } = withAccounts();
  Object.assign(store, { OAUTH_OPEN_REDIRECT: 'youtube, meta', YT_CLIENT_ID: 'c', YT_CLIENT_SECRET: 's' });
  const link = row(call('GET', { action: 'connections', token: admin }), 'youtube', 'anaadi').reconnectUrl;
  const page = run(`doGet(${JSON.stringify({ parameter: Object.fromEntries(new URL(link).searchParams) })})`).html;
  const signIn = new URL(page.match(/href="([^"]+)"/)[1].replace(/&amp;/g, '&'));
  assert.equal(signIn.searchParams.get('redirect_uri'), 'https://script.example/exec'); // the web app, not /usercallback
  const state = signIn.searchParams.get('state');
  assert.match(state, /^[\w-]+\.[\w-]+$/);
  // the provider sends the user back: the state's account and expect reach the callback, which insists on the same channel
  assert.match(run(`doGet(${JSON.stringify({ parameter: { code: 'c', state } })})`).html, /different channel \(UC1\)/);
  assert.equal(store.YT_REFRESH_TOKEN_ANAADI, 'revoked');
  // a state works once
  assert.match(run(`doGet(${JSON.stringify({ parameter: { code: 'c', state } })})`).html, /already used/);
  // a first connect (nothing to insist on) keeps /usercallback, so a leaked link can't attach another account
  assert.match(new URL(run(`connectYouTube('anaadi', '')`)).searchParams.get('redirect_uri'), /usercallback$/);
  // a changed state, a cancelled sign-in and an expired one change nothing
  const [body, sig] = state.split('.');
  assert.match(run(`doGet(${JSON.stringify({ parameter: { code: 'c', state: `${body}x.${sig}` } })})`).html, /not valid/);
  const fresh = () => new URL(run(`connectYouTube('anaadi', 'UC9')`)).searchParams.get('state');
  assert.match(run(`doGet(${JSON.stringify({ parameter: { error: 'access_denied', state: fresh() } })})`).html, /cancelled/);
  const late = fresh();
  run('Date.now = () => 9e15');
  assert.match(run(`doGet(${JSON.stringify({ parameter: { code: 'c', state: late } })})`).html, /longer than 10 minutes/);
});

test('open sign-in return: kinds not listed keep the /usercallback state token', () => {
  const { run, store } = withAccounts();
  Object.assign(store, { OAUTH_OPEN_REDIRECT: 'meta', THREADS_APP_ID: 't', THREADS_APP_SECRET: 's' });
  const url = new URL(run(`connectThreads('', 'someone')`));
  assert.match(url.searchParams.get('redirect_uri'), /usercallback$/);
});
