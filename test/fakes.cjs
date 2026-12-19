// In-memory stand-ins for the Apps Script services and the Drive and YouTube APIs, so the code runs end to end in Node.
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

function fakeSheet(header) {
  const rows = [header.slice()];
  const range = (r, c, nr, nc) => ({
    getValues: () => Array.from({ length: nr }, (_, i) => Array.from({ length: nc }, (_, j) => ((rows[r - 1 + i] || [])[c - 1 + j] ?? ''))),
    setValues: (v) => v.forEach((row, i) => { rows[r - 1 + i] = rows[r - 1 + i] || []; row.forEach((x, j) => { rows[r - 1 + i][c - 1 + j] = x; }); }),
    createTextFinder: (text) => ({
      matchEntireCell: () => ({
        findNext: () => {
          for (let i = 0; i < nr; i++) if (String((rows[r - 1 + i] || [])[c - 1]) === text) return { getRow: () => r + i };
          return null;
        },
      }),
    }),
  });
  return { rows, getLastRow: () => rows.length, getRange: range, appendRow: (row) => rows.push(row.slice()) };
}

const res = (code, body, headers, bytes) => ({
  getResponseCode: () => code,
  getContentText: () => (typeof body === 'string' ? body : JSON.stringify(body || {})),
  getHeaders: () => headers || {},
  getContent: () => bytes || [],
  getBlob: () => ({ blobBytes: bytes || [], getBytes: () => bytes || [] }),
});
const err = (code, reason) => res(code, { error: { message: reason, errors: [{ reason }] } });

/** Fake Drive + YouTube. `fail` lets a test make one kind of call fail. */
function fakeGoogle() {
  const g = {
    meta: { uploads: {}, published: [] }, files: {}, videos: {}, sessions: {}, thumbnails: {}, captions: [], playlistItems: [],
    playlists: [{ id: 'PLdocs', snippet: { title: 'Documentaries' } }],
    calls: [], fail: {}, li: { parts: [], status: [] },
  };
  g.fetch = (url, p) => {
    const u = new URL(url);
    const m = (p.method || 'get').toLowerCase();
    g.calls.push(`${m} ${u.pathname}`);
    for (const [k, f] of Object.entries(g.fail)) {
      if (!`${m} ${u.pathname}`.includes(k)) continue;
      if (f.skip > 0) { f.skip--; continue; }
      if (f.times > 0) { f.times--; return err(f.code, f.reason); }
    }
    if (u.host === 'oauth2.googleapis.com') {
      return p.payload.refresh_token === 'revoked' ? res(400, { error: 'invalid_grant' }) : res(200, Object.assign({ access_token: 'yt-access', expires_in: 3600 }, p.payload.code ? { refresh_token: 'new-refresh' } : {}));
    }
    const fileId = u.pathname.split('/files/')[1];
    if (u.host === 'www.googleapis.com' && fileId) {
      const f = g.files[decodeURIComponent(fileId)];
      if (!f) return err(404, 'notFound');
      if (u.searchParams.get('alt') !== 'media') return res(200, Object.assign({ name: f.name, size: String(f.bytes.length), mimeType: f.mime }, f.ms != null ? { videoMediaMetadata: { durationMillis: String(f.ms) } } : {}));
      const range = p.headers.Range;
      if (!range) return res(200, '', {}, f.bytes);
      const [a, b] = range.replace('bytes=', '').split('-').map(Number);
      return res(206, '', {}, f.bytes.slice(a, b + 1));
    }
    if (u.pathname === '/upload/youtube/v3/videos') {
      const sid = `s${Object.keys(g.sessions).length + 1}`;
      g.sessions[sid] = { meta: JSON.parse(p.payload), size: Number(p.headers['X-Upload-Content-Length']), got: [] };
      return res(200, '', { Location: `https://upload.example/session/${sid}` });
    }
    if (u.host === 'upload.example') {
      const s = g.sessions[u.pathname.split('/').pop()];
      const [, a, b, total] = /bytes (\d+)-(\d+)\/(\d+)/.exec(p.headers['Content-Range']).map(Number);
      if (a !== s.got.length) return err(400, 'badOffset');
      s.got.push(...p.payload);
      if (s.got.length < total) return res(308, '', { Range: `bytes=0-${b}` });
      const id = `v${Object.keys(g.videos).length + 1}`;
      g.videos[id] = { id, snippet: s.meta.snippet, status: Object.assign({ uploadStatus: 'uploaded' }, s.meta.status, g.locked ? { privacyStatus: 'private' } : {}), bytes: s.got };
      return res(201, { id });
    }
    if (u.pathname === '/youtube/v3/videos' && m === 'get') {
      const items = u.searchParams.get('id').split(',').map((id) => g.videos[id]).filter(Boolean);
      return res(200, { items: items.map((v) => ({ id: v.id, snippet: v.snippet, status: v.status, statistics: v.statistics })) });
    }
    if (u.pathname === '/youtube/v3/videos' && m === 'put') {
      const body = JSON.parse(p.payload);
      Object.assign(g.videos[body.id], { snippet: body.snippet, status: body.status });
      return res(200, body);
    }
    if (u.pathname === '/upload/youtube/v3/thumbnails/set') { g.thumbnails[u.searchParams.get('videoId')] = p.payload; return res(200, {}); }
    if (u.pathname === '/upload/youtube/v3/captions') { g.captions.push(Buffer.from(p.payload).toString('utf8')); return res(200, {}); }
    if (u.pathname === '/youtube/v3/playlists' && m === 'post') {
      const pl = { id: `PLnew${g.playlists.length}`, snippet: JSON.parse(p.payload).snippet };
      g.playlists.push(pl);
      return res(200, pl);
    }
    if (u.pathname === '/youtube/v3/playlists') return res(200, { items: g.playlists });
    if (u.pathname === '/youtube/v3/playlistItems' && m === 'get') return res(200, { items: Object.keys(g.videos).map((id) => ({ contentDetails: { videoId: id } })) });
    if (u.pathname === '/youtube/v3/playlistItems') { g.playlistItems.push(JSON.parse(p.payload).snippet); return res(200, {}); }
    if (u.host === 'api.linkedin.com' || u.host === 'li-upload.example') return fakeLinkedIn(g, u, m, p);
    if (u.host === 'graph.threads.net') return fakeThreads(g, u, m, p);
    if (u.host === 'graph.facebook.com' || u.host === 'rupload.facebook.com') return fakeMeta(g, u, m, p);
    if (u.pathname === '/youtube/v3/commentThreads' && m === 'post') {
      if (g.commentsDown) return res(503, { error: { code: 503, message: 'backend error' } });
      if (g.noComments) return res(403, { error: { code: 403, message: 'comments are off', errors: [{ reason: 'commentsDisabled' }] } });
      (g.firstComments = g.firstComments || []).push(JSON.parse(p.payload).snippet);
      return res(201, { id: 't1' });
    }
    if (u.pathname === '/youtube/v3/commentThreads') return res(200, { items: g.threads || [] });
    if (u.hostname === 'youtubeanalytics.googleapis.com') {
      g.analyticsAuth = (p.headers || {}).Authorization;
      return g.noAnalytics ? res(403, { error: { code: 403, message: 'Insufficient Permission', errors: [{ reason: 'insufficientPermissions' }] } })
        : res(200, { columnHeaders: [], rows: (g.engaged || []).filter((r) => (u.searchParams.get('filters') || '').replace('video==', '').split(',').includes(r[0])) });
    }
    if (u.pathname === '/youtube/v3/comments' && m === 'get') return res(200, { items: g.ytReplies || [] });
    if (u.pathname === '/youtube/v3/comments') {
      const sn = JSON.parse(p.payload).snippet;
      const c = { id: `r${(g.ytReplies || []).length + 1}`, snippet: { parentId: sn.parentId, textOriginal: sn.textOriginal, authorChannelId: { value: 'UC1' } } };
      (g.ytReplies = g.ytReplies || []).push(c);
      return res(200, c);
    }
    if (u.pathname === '/youtube/v3/channels') return res(200, { items: [{ id: 'UC1', snippet: { title: 'My channel' }, statistics: { subscriberCount: '120', viewCount: '5000' }, contentDetails: { relatedPlaylists: { uploads: 'UU1' } } }] });
    return err(500, `unhandled ${m} ${url}`);
  };
  return g;
}

/** Fake LinkedIn: userinfo, Videos API (4-byte parts here), Posts API. */
function fakeLinkedIn(g, u, m, p) {
  const li = g.li;
  if (u.pathname === '/v2/userinfo') return res(200, { sub: 'abc', name: 'Pat Doe' });
  if (u.searchParams.get('action') === 'initializeUpload') {
    const r = JSON.parse(p.payload).initializeUploadRequest;
    li.init = r;
    const parts = [];
    for (let a = 0; a < r.fileSizeBytes; a += 4) parts.push({ firstByte: a, lastByte: Math.min(a + 4, r.fileSizeBytes) - 1, uploadUrl: `https://li-upload.example/part/${parts.length}` });
    return res(200, { value: { video: 'urn:li:video:V1', uploadToken: 'tok', uploadInstructions: parts, thumbnailUploadUrl: r.uploadThumbnail ? 'https://li-upload.example/thumb' : undefined } });
  }
  if (u.host === 'li-upload.example') {
    if (u.pathname === '/thumb') { li.thumb = p.payload; return res(201, ''); }
    li.parts.push(...p.payload);
    return res(200, '', { ETag: `"e${u.pathname.split('/').pop()}"` });
  }
  if (u.searchParams.get('action') === 'finalizeUpload') { li.finalize = JSON.parse(p.payload).finalizeUploadRequest; return res(200, ''); }
  if (u.pathname.startsWith('/rest/videos/')) return res(200, { status: li.status.shift() || 'AVAILABLE' });
  if (u.pathname === '/rest/posts') { li.post = JSON.parse(p.payload); li.headers = p.headers; return res(201, '', { 'x-restli-id': 'urn:li:share:7' }); }
  return err(500, `unhandled linkedin ${m} ${u}`);
}

/** Fake Meta Graph API: Instagram containers and Facebook Page Reels. */
/** Fake graph.threads.net: containers finish on the second look; g.th.fail makes the next container end in ERROR. */
function fakeThreads(g, u, m, p) {
  const th = g.th = g.th || { containers: {}, published: [], refreshed: 0 };
  const q = m === 'post' ? new URLSearchParams(p.payload) : u.searchParams;
  const parts = u.pathname.replace('/v1.0/', '').split('/');
  if (u.pathname === '/refresh_access_token') { th.refreshed++; return res(200, { access_token: 'th-new', expires_in: 5184000 }); }
  if (parts[1] === 'threads' && m === 'post') {
    const id = `tc${Object.keys(th.containers).length + 1}`;
    th.containers[id] = { params: Object.fromEntries(q), polls: 0, fail: !!th.fail };
    th.fail = false;
    return res(200, { id });
  }
  if (parts[1] === 'threads_publish') {
    const id = `tm${th.published.length + 1}`; th.published.push(q.get('creation_id'));
    const k = (th.containers[q.get('creation_id')] || {}).params || {};
    if (k.reply_to_id) (th.convo = th.convo || []).push({ id, text: k.text, username: 'howto', replied_to: { id: k.reply_to_id } });
    return res(200, { id });
  }
  if (parts[1] === 'conversation') return res(200, { data: th.convo || [] });
  if (parts[1] === 'replies') return res(200, { data: (th.convo || []).filter((x) => x.replied_to.id === parts[0]) });
  if (parts[1] === 'threads') return res(200, { data: [{ id: 'tm1', permalink: 'https://www.threads.net/@howto/post/A', text: 'Tides\nmore', timestamp: '2026-11-26T00:00:00+0000' }] });
  if (parts[1] === 'threads_insights') return res(200, { data: [{ name: 'followers_count', total_value: { value: 12 } }] });
  if (parts[1] === 'insights') return res(200, { data: ['views', 'likes', 'replies', 'reposts', 'quotes', 'shares'].map((name, i) => ({ name, values: [{ value: 10 - i }] })) });
  const c = th.containers[parts[0]];
  if (c) return res(200, { status: c.fail ? 'ERROR' : c.polls++ < 1 ? 'IN_PROGRESS' : 'FINISHED', error_message: c.fail ? 'FAILED_DOWNLOADING_VIDEO' : undefined });
  if (parts[0] === 'me') return res(200, { id: 'tu1', username: 'howto' });
  if (parts[0].startsWith('tm')) return res(200, { permalink: `https://www.threads.net/@howto/post/${parts[0]}`, timestamp: '2026-11-26T00:00:00+0000' });
  return res(500, { error: { code: 1, message: `unhandled ${m} ${u}` } });
}

function fakeMeta(g, u, m, p) {
  const meta = g.meta;
  const parts = u.pathname.split('/').filter(Boolean).slice(1); // drop the version
  if (u.host === 'rupload.facebook.com') {
    const id = parts[parts.length - 1];
    const up = meta.uploads[id];
    if (meta.failNextUpload) { meta.failNextUpload = false; return res(400, {}); }
    if (Number(p.headers.offset) !== up.got.length) return res(400, { error: { code: 100, message: 'bad offset' } });
    // Facebook Reels: Meta refuses a part of the file (seen 28 Nov 2026 on a 20 MB part)
    up.blob = !!(p.payload && p.payload.blobBytes);
    if (up.blob) p = Object.assign({}, p, { payload: p.payload.blobBytes });
    if (meta.wholeOnly && Number(p.headers.offset) + p.payload.length !== Number(p.headers.file_size)) {
      return res(206, { debug_info: { retriable: true, type: 'PartialRequestError', message: 'Partial request (did not match length of file)' } });
    }
    up.got.push(...p.payload);
    // Meta's spurious answer on a whole upload: the bytes arrive, yet it says the request failed.
    if (meta.processingFailed) return res(400, { debug_info: { retriable: false, type: 'ProcessingFailedError', message: 'Request processing failed' } });
    return res(200, { success: true });
  }
  const q = m === 'get' ? Object.fromEntries(u.searchParams) : Object.fromEntries(new URLSearchParams(p.payload));
  if (parts[0] === 'debug_token') {
    const ok = q.input_token === 'page-token' && !meta.revoked;
    return res(200, { data: ok ? { is_valid: true, expires_at: 0, data_access_expires_at: meta.dataUntil || 0, scopes: meta.scopes || [] }
      : { is_valid: false, error: { code: 190, subcode: 460, message: 'The session has been invalidated because the user changed their password' } } });
  }
  if (q.access_token !== 'page-token') return res(400, { error: { code: 190, message: 'Invalid OAuth access token' } });
  if (parts[1] === 'media' && m === 'post') {
    const id = `c${Object.keys(meta.uploads).length + 1}`;
    meta.uploads[id] = { kind: 'ig', params: q, igUser: parts[0], got: [], polls: 0 };
    return res(200, { id, uri: `https://rupload.facebook.com/ig-api-upload/v24.0/${id}` });
  }
  if (parts[1] === 'media_publish') {
    const id = `m${meta.published.length + 1}`;
    meta.published.push({ id, container: q.creation_id });
    return res(200, { id });
  }
  if (parts[1] === 'video_reels' && q.upload_phase === 'start') {
    const id = `r${Object.keys(meta.uploads).length + 1}`;
    meta.uploads[id] = { kind: 'fb', got: [], polls: 0 };
    return res(200, { video_id: id, upload_url: `https://rupload.facebook.com/video-upload/v24.0/${id}` });
  }
  if (parts[0] === 'page1' && parts[1] === 'videos' && m === 'post') {
    const id = `pv${Object.keys(meta.uploads).length + 1}`;
    meta.uploads[id] = { kind: 'fb', got: [], polls: 0, params: q };
    return res(200, { id });
  }
  if (parts[1] === 'video_reels' && q.upload_phase === 'finish') { meta.uploads[q.video_id].finish = q; return res(200, { success: true }); }
  if (parts[1] === 'thumbnails') {
    if (meta.coverDown) return res(500, { error: { code: 2, message: 'temporary', is_transient: true } });
    if (meta.noCover) return res(400, { error: { code: 100, message: 'Invalid parameter' } });
    (meta.covers = meta.covers || []).push({ video: parts[0], preferred: p.payload.is_preferred, bytes: p.payload.source.getBytes(), mime: p.payload.source.mime });
    return res(200, { success: true });
  }
  if (parts[1] === 'comments' || parts[1] === 'replies') {
    meta.comments = meta.comments || {};
    const list = meta.comments[parts[0]] || [];
    const more = (meta.morePages || {})[parts[0]];
    if (m === 'get' && more) return q.after === 'p2' ? res(200, { data: more }) : res(200, { data: list, paging: { next: 'https://next', cursors: { after: 'p2' } } });
    if (m === 'get') return res(200, { data: list });
    const r = parts[1] === 'replies' ? { id: `r${list.length + 1}`, text: q.message, username: 'howto' } : { id: `r${list.length + 1}`, message: q.message, from: { id: 'page1' } };
    meta.comments[parts[0]] = list.concat([r]);
    (meta.replies = meta.replies || []).push({ to: parts[0], text: q.message });
    return res(200, { id: r.id });
  }
  if (parts[0] === 'page1' && parts[1] === 'messages') {
    (meta.messages = meta.messages || []).push({ recipient: q.recipient, message: q.message });
    return res(200, { recipient_id: 'igsid1', message_id: `mid${meta.messages.length}` });
  }
  if (parts[0] === 'v9') return res(200, { id: 'v9', permalink_url: '/reel/v9', description: 'Part 1' });
  if (parts[0] === 'ig1' && parts[1] === 'media') return res(200, { data: [{ id: 'm7', permalink: 'https://www.instagram.com/reel/m7/', caption: 'Why Hubble is falling\n#space', timestamp: '2026-11-15T00:00:00+0000', like_count: 40, comments_count: 3 }, { id: 'm8', permalink: 'p8', caption: 'B', like_count: 1, comments_count: 0, media_type: meta.m8Type }] });
  if (parts[1] === 'insights' && /reels_skip_rate/.test(q.metric)) {
    return meta.noWatch || (meta.noWatchFor || []).includes(parts[0]) ? res(400, { error: { code: 100, message: 'metric not supported for this media' } })
      : res(200, { data: [{ name: 'reels_skip_rate', total_value: { value: 61.5 } }, { name: 'ig_reels_avg_watch_time', total_value: { value: 9200 } }, { name: 'shares', total_value: { value: 4 } }, { name: 'saved', total_value: { value: 2 } }] });
  }
  if (parts[1] === 'insights' && q.metric === 'shares,saved') return res(200, { data: [{ name: 'shares', total_value: { value: 7 } }, { name: 'saved', total_value: { value: 11 } }] });
  if (parts[1] === 'insights') return meta.noInsights ? res(400, { error: { code: 10, message: 'needs instagram_manage_insights' } }) : res(200, { data: [{ name: 'views', values: [{ value: 812 }] }, { name: 'reach', values: [{ value: 700 }] }] });
  if (parts[0] === 'page1' && parts[1] === 'video_reels') return res(200, { data: [{ id: 'v1', permalink_url: '/reel/v1', description: 'Mangroves', created_time: '2026-11-15T00:00:00+0000', likes: { summary: { total_count: 9 } }, comments: { summary: { total_count: 1 } } }] });
  if (parts[1] === 'video_insights') return res(200, { data: [{ name: 'blue_reels_play_count', values: [{ value: 150 }] }] });
  if (parts[0] === 'ig1' && q.fields === 'followers_count') return res(200, { followers_count: 41 });
  if (parts[0] === 'page1' && q.fields === 'followers_count,fan_count') return res(200, { followers_count: 3 });
  if (parts[0] === 'gone1') return res(400, { error: { code: 100, error_subcode: 33, message: "Unsupported get request. Object with ID 'gone1' does not exist" } });
  const found = parts.length === 1 && Object.entries(meta.comments || {}).find(([, l]) => l.some((x) => x.id === parts[0]));
  if (found) {
    const [parent, list] = found;
    if (q.method === 'delete') { meta.comments[parent] = list.filter((x) => x.id !== parts[0]); (meta.deleted = meta.deleted || []).push(parts[0]); return res(200, { success: true }); }
    return res(200, list.find((x) => x.id === parts[0]));
  }
  const up = meta.uploads[parts[0]];
  if (up && up.kind === 'ig') {
    if (meta.gone && meta.gone.includes(parts[0])) return res(400, { error: { code: 100, error_subcode: 33, message: `Unsupported get request. Object with ID '${parts[0]}' does not exist` } });
    if (up.params.video_url && /video_status/.test(q.fields)) return res(400, { error: { code: 100, error_subcode: 2207065, message: 'video_status is not a valid parameter for the media type' } });
    if (up.params.video_url) return res(200, { status_code: up.polls++ < 1 ? 'IN_PROGRESS' : meta.urlStatus || 'FINISHED', status: meta.urlStatus === 'ERROR' ? 'Error: Media upload has failed with error code 2207052' : undefined });
    return res(200, { status_code: up.polls++ < 1 ? 'IN_PROGRESS' : meta.igStatus || 'FINISHED', video_status: { uploading_phase: { bytes_transferred: meta.igBytes != null ? meta.igBytes : up.got.length } } });
  }
  if (up && up.kind === 'fb') return res(200, { status: { video_status: up.polls++ < 1 ? 'processing' : 'ready' }, permalink_url: `/reel/${parts[0]}` });
  if (parts[0].startsWith('m')) return res(200, { permalink: `https://www.instagram.com/reel/${parts[0]}/`, timestamp: '2026-11-15T00:00:00+0000' });
  if (parts[0] === 'ig1') return res(200, { username: 'howto' });
  if (parts[0] === 'page1') return res(200, { name: 'How To', link: 'https://www.facebook.com/howto' });
  return res(500, { error: { code: 1, message: `unhandled ${m} ${u}` } });
}

function load() {
  const store = {};
  const cache = new Map();
  const google = fakeGoogle();
  const triggers = [];
  const ctx = vm.createContext({
    console: { log() {}, error() {} },
    ScriptApp: {
      getProjectTriggers: () => triggers.slice(),
      deleteTrigger: (t) => { const i = triggers.indexOf(t); if (i >= 0) triggers.splice(i, 1); },
      newTrigger: (fn) => { const t = { getHandlerFunction: () => fn }; const b = { timeBased: () => b, after: () => b, everyMinutes: () => b, create: () => { triggers.push(t); return t; } }; return b; },
      getOAuthToken: () => 'oauth',
      getScriptId: () => 'script1',
      getService: () => ({ getUrl: () => 'https://script.example/exec' }),
      newStateToken: () => { const a = {}; const b = { withMethod: () => b, withArgument: (k, v) => { a[k] = v; return b; }, withTimeout: () => b, createToken: () => `state:${JSON.stringify(a)}` }; return b; },
    },
    CacheService: { getScriptCache: () => ({ get: (k) => (cache.has(k) && !String(k).includes('ACCESS') ? cache.get(k) : null), put: (k, v) => { cache.set(k, v); }, remove: (k) => { cache.delete(k); } }) },
    HtmlService: { createHtmlOutput: (s) => ({ html: s, setTitle() { return this; } }) },
    UrlFetchApp: { fetch: google.fetch },
    PropertiesService: { getScriptProperties: () => ({ getProperty: (k) => store[k] ?? null, getKeys: () => Object.keys(store), getProperties: () => Object.assign({}, store), setProperty: (k, v) => { store[k] = String(v); }, deleteProperty: (k) => { delete store[k]; }, setProperties: (o) => { Object.entries(o).forEach(([k, v]) => { store[k] = String(v); }); } }) },
    LockService: { getScriptLock: () => ({ tryLock: () => true, waitLock: () => {}, releaseLock: () => {} }) },
    ContentService: { MimeType: { JSON: 'json' }, createTextOutput: (s) => ({ setMimeType: () => ({ body: s }) }) },
    Utilities: {
      DigestAlgorithm: { SHA_256: 'sha256' },
      Charset: { UTF_8: 'utf8' },
      computeDigest: (alg, s) => [...crypto.createHash('sha256').update(s, 'utf8').digest()].map((b) => (b > 127 ? b - 256 : b)),
      getUuid: () => crypto.randomUUID(),
      computeHmacSha256Signature: (v, k) => [...crypto.createHmac('sha256', k).update(v, 'utf8').digest()].map((b) => (b > 127 ? b - 256 : b)),
      base64EncodeWebSafe: (bytes) => (typeof bytes === 'string' ? Buffer.from(bytes, 'utf8') : Buffer.from(bytes.map((b) => b & 255))).toString('base64').replace(/\+/g, '-').replace(/\//g, '_'),
      base64DecodeWebSafe: (str) => [...Buffer.from(String(str).replace(/-/g, '+').replace(/_/g, '/'), 'base64')],
      sleep: () => {},
      newBlob: (data, mime, name) => ({ getBytes: () => (typeof data === 'string' ? [...Buffer.from(data, 'utf8')] : data), getDataAsString: () => (typeof data === 'string' ? data : Buffer.from(data.map((b) => b & 255)).toString('utf8')), mime, name }),
    },
  });
  for (const f of ['core', 'google', 'youtube', 'youtube-auth', 'meta', 'instagram', 'facebook', 'linkedin', 'threads', 'connections', 'store', 'worker', 'deploy', 'api']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'src', `${f}.js`), 'utf8'), ctx, { filename: `${f}.js` });
  }
  vm.runInContext('WAIT_MS = 0', ctx); // a waiting job is due again at once, so tests don't sit out the wait
  const sheet = fakeSheet(vm.runInContext('JOB_COLS', ctx));
  ctx.SpreadsheetApp = { openById: () => ({ getSheetByName: () => sheet }) };
  store.SHEET_ID = 'fake';
  const admin = vm.runInContext("issueToken_('admin', true)", ctx);
  const call = (method, body) => {
    const e = method === 'GET' ? { parameter: body } : { parameter: {}, postData: { contents: JSON.stringify(body) } };
    return JSON.parse(ctx[method === 'GET' ? 'doGet' : 'doPost'](e).body);
  };
  const run = (code) => vm.runInContext(code, ctx);
  return { call, admin, google, sheet, run, store, triggers };
}

module.exports = { load };
