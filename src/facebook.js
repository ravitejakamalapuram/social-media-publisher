/**
 * Facebook adapter: posts a video from Drive as a Reel on the connected Facebook Page (see src/meta.js).
 * It can publish now, schedule with publishAt, or leave the Reel as a draft with "state": "draft".
 */

const FB_STATES = ['published', 'draft'];

const Facebook = {
  name: 'facebook',

  validate(p, now) {
    const video = optFile_(p.video, 'video');
    if (!video) throw new ApiError('invalid', 'Send video: {"driveFileId": ...}');
    const state = optText_(p.state, 'state', 20) || 'published';
    if (!FB_STATES.includes(state)) throw new ApiError('invalid', `state must be one of ${FB_STATES.join(', ')}`);
    const publishAt = optFutureTime_(p.publishAt, 'publishAt', now);
    if (publishAt && state === 'draft') throw new ApiError('invalid', 'Send publishAt or "state": "draft", not both');
    const description = optText_(p.description, 'description', 5000);
    return {
      video, description, state, publishAt,
      title: optText_(p.title, 'title', 100) || (description || '').split('\n')[0].slice(0, 100),
    };
  },

  steps() {
    return ['start', 'upload', 'finish', 'check'];
  },

  run(step, job, ctx) {
    return FB_STEPS[step](job.post, job.state, ctx, metaConfig_(false));
  },

  /** Page followers and the newest Reels with likes, comments and plays (plays need read_insights). */
  stats(limit) {
    const c = metaConfig_(false);
    const page = metaGet_(`/${c.pageId}`, { fields: 'followers_count,fan_count', access_token: c.token });
    const reels = metaGet_(`/${c.pageId}/video_reels`, {
      fields: 'id,permalink_url,description,created_time,likes.summary(true).limit(0),comments.summary(true).limit(0)', limit, access_token: c.token,
    }).data || [];
    const ins = metaInsightsEach_(reels, (v) => metaGet_(`/${v.id}/video_insights`, { metric: 'blue_reels_play_count,post_impressions_unique', access_token: c.token }));
    const total = (x) => (x && x.summary && x.summary.total_count != null ? x.summary.total_count : null);
    const followers = page.followers_count != null ? page.followers_count : page.fan_count;
    return {
      followers: followers == null ? null : followers,
      posts: reels.map((v, i) => ({
        url: /^https?:/.test(v.permalink_url || '') ? v.permalink_url : `https://www.facebook.com${v.permalink_url || `/reel/${v.id}`}`,
        title: firstLine_(v.description), at: v.created_time, likes: total(v.likes), comments: total(v.comments),
        views: ins[i] && metaMetric_(ins[i], 'blue_reels_play_count'), reach: ins[i] && metaMetric_(ins[i], 'post_impressions_unique'),
      })),
    };
  },

  /** Newest comments on the Page's newest Reels, minus the Page's own, with whether the Page replied (needs pages_read_user_content). */
  comments(limit) {
    const c = metaConfig_(false);
    const reels = (metaGet_(`/${c.pageId}/video_reels`, {
      fields: 'id,permalink_url,description,comments.summary(true).limit(0)', limit: 25, access_token: c.token,
    }).data || []).filter((v) => v.comments && v.comments.summary && v.comments.summary.total_count);
    const out = [];
    reels.forEach((v) => {
      const list = metaGet_(`/${v.id}/comments`, {
        fields: 'id,message,from,created_time,like_count,comments{from,message}', filter: 'toplevel', order: 'reverse_chronological', limit: 50, access_token: c.token,
      }).data || [];
      list.filter((x) => !(x.from && x.from.id === c.pageId)).forEach((x) => {
        const replies = (x.comments && x.comments.data) || [];
        out.push({
          id: x.id, author: (x.from && x.from.name) || 'Facebook user', text: x.message, at: x.created_time, likes: x.like_count == null ? 0 : x.like_count,
          videoId: v.id, videoTitle: firstLine_(v.description),
          url: /^https?:/.test(v.permalink_url || '') ? v.permalink_url : `https://www.facebook.com${v.permalink_url || `/reel/${v.id}`}`,
          replies: replies.length, replied: replies.some((r) => r.from && r.from.id === c.pageId),
        });
      });
    });
    out.sort((a, b) => String(b.at).localeCompare(String(a.at)));
    return { comments: out.slice(0, limit) };
  },

  /** Replies to a comment as the Page. Sending the same text again returns the first reply instead of posting twice. */
  reply(commentId, text) {
    const c = metaConfig_(false);
    const id = encodeURIComponent(commentId);
    const mine = (metaGet_(`/${id}/comments`, { fields: 'id,message,from', limit: 100, access_token: c.token }).data || [])
      .find((x) => x.from && x.from.id === c.pageId && x.message === text);
    const r = mine || metaPost_(`/${id}/comments`, { message: text, access_token: c.token });
    return { reply: { id: r.id, commentId, text, existing: !!mine } };
  },

  /** Deletes one of the Page's own replies. */
  deleteReply(replyId) {
    const c = metaConfig_(false);
    const id = encodeURIComponent(replyId);
    let r;
    try { r = metaGet_(`/${id}`, { fields: 'from', access_token: c.token }); } catch (e) {
      if (/does not exist/i.test(e.message)) return { deleted: replyId, gone: true }; // already deleted: a retry is safe
      throw e;
    }
    if (!r.from || r.from.id !== c.pageId) throw new ApiError('forbidden', 'Only the Page\'s own replies can be deleted.');
    metaPost_(`/${id}`, { method: 'delete', access_token: c.token });
    return { deleted: replyId };
  },

  whoami() {
    const c = metaConfig_(false);
    const r = metaGet_(`/${c.pageId}`, { fields: 'name,link', access_token: c.token });
    return { id: c.pageId, title: r.name, url: r.link || `https://www.facebook.com/${c.pageId}` };
  },
};

const FB_STEPS = {
  start(p, s, ctx, c) {
    if (s.reelId) return 'next';
    const r = metaPost_(`/${c.pageId}/video_reels`, { upload_phase: 'start', access_token: c.token });
    s.reelId = r.video_id;
    s.uploadUrl = r.upload_url || `https://rupload.facebook.com/video-upload/${GRAPH_VERSION}/${r.video_id}`;
    ctx.save();
    return 'next';
  },

  upload(p, s, ctx, c) {
    metaFileSize_(p, s);
    return metaSendFile_(p, s, ctx, s.uploadUrl, c.token);
  },

  finish(p, s, ctx, c) {
    if (s.videoId) return 'next';
    metaPost_(`/${c.pageId}/video_reels`, {
      upload_phase: 'finish', video_id: s.reelId, access_token: c.token,
      video_state: p.publishAt ? 'SCHEDULED' : p.state.toUpperCase(),
      scheduled_publish_time: p.publishAt ? Math.floor(new Date(p.publishAt).getTime() / 1000) : null,
      description: p.description, title: p.title || null,
    });
    s.videoId = s.reelId;
    ctx.save();
    return 'next';
  },

  /** Waits for Facebook to finish processing, so a broken video shows up as a failed job. */
  check(p, s, ctx, c) {
    for (;;) {
      const r = metaGet_(`/${s.videoId}`, { fields: 'status,permalink_url', access_token: c.token });
      const st = r.status || {};
      const phases = [st.uploading_phase, st.processing_phase, st.publishing_phase].filter(Boolean);
      const bad = phases.find((x) => x.status === 'error');
      if (st.video_status === 'error' || bad) {
        throw new ApiError('upstream', `Facebook could not process the Reel: ${(bad && bad.errors && bad.errors[0] && bad.errors[0].message) || 'no reason given'}`);
      }
      if (st.video_status === 'ready' || (st.publishing_phase && st.publishing_phase.status === 'complete') || p.state === 'draft' || p.publishAt) {
        const link = r.permalink_url ? (r.permalink_url.startsWith('http') ? r.permalink_url : `https://www.facebook.com${r.permalink_url}`) : `https://www.facebook.com/reel/${s.videoId}`;
        ctx.result({ videoId: s.videoId, url: link, state: p.publishAt ? 'scheduled' : p.state, publishAt: p.publishAt || null, videoStatus: st.video_status || null });
        return 'next';
      }
      if (ctx.outOfTime()) return 'pause';
      Utilities.sleep(10 * 1000);
    }
  },
};
