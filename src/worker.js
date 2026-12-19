/**
 * The worker: a time trigger runs runQueue every 5 minutes and works through queued jobs one at a time.
 * Long uploads stop before Apps Script's time limit and carry on in the next run.
 * A step that is only waiting on its platform answers 'wait': the job steps aside for WAIT_MS, so the
 * jobs behind it are not held up, and the same run comes back to it when it has time left.
 */

let WAIT_MS = 15 * 1000;

function runQueue() {
  return runQueue_();
}

/**
 * Starts the queue about a minute from now, once: a job just added does not wait for the 5-minute trigger.
 * The one-shot trigger runs runQueueSoon, which removes itself. Never throws: the 5-minute trigger is the fallback.
 */
function kickQueue_() {
  try {
    const triggers = ScriptApp.getProjectTriggers();
    if (triggers.some((t) => t.getHandlerFunction() === 'runQueueSoon')) return;
    ScriptApp.newTrigger('runQueueSoon').timeBased().after(1000).create();
  } catch (err) {
    console.error(`kickQueue: ${err.message}`);
  }
}

function runQueueSoon() {
  try {
    ScriptApp.getProjectTriggers().filter((t) => t.getHandlerFunction() === 'runQueueSoon').forEach((t) => ScriptApp.deleteTrigger(t));
  } catch (err) {
    console.error(`runQueueSoon cleanup: ${err.message}`);
  }
  return runQueue_();
}

function runQueue_() {
  const p = props_();
  // Only one worker at a time. A crashed worker's claim runs out after 7 minutes.
  const claimed = withLock_(() => {
    if (Number(p.getProperty('WORKER_UNTIL') || 0) > Date.now()) return false;
    p.setProperty('WORKER_UNTIL', String(Date.now() + 7 * 60 * 1000));
    return true;
  });
  if (!claimed) return { ran: [], note: 'Another worker run is busy' };
  const started = Date.now();
  let ran = [];
  try {
    do {
      const jobs = allJobs_();
      const job = pickNextJob_(jobs, new Date());
      if (!job) {
        // Nothing to do now. If a queued job is due again within this run's time, wait for it.
        const due = jobs.filter((j) => j.status === 'queued' && j.notBefore).map((j) => new Date(j.notBefore).getTime()).sort((a, b) => a - b)[0];
        if (!due || due - started >= WORK_BUDGET_MS) break;
        Utilities.sleep(Math.max(due - Date.now(), 0) + 20);
        continue;
      }
      const paused = runJob_(job, started) === 'paused';
      ran = ran.filter((j) => j.id !== job.id).concat(presentJob_(job));
      if (paused) break; // out of time mid-upload; the next run carries on
    } while (Date.now() - started < WORK_BUDGET_MS);
  } finally {
    p.deleteProperty('WORKER_UNTIL');
  }
  return { ran };
}

function runJob_(job, started) {
  const adapter = adapterFor_(job.platform);
  ACCOUNT = (job.post && job.post.account) || ''; // each job works as its own channel or Page
  const steps = adapter.steps(job.post);
  job.status = 'running';
  job.notBefore = null;
  const warnings = (job.result && job.result.warnings) || [];
  const ctx = {
    outOfTime: () => Date.now() - started > WORK_BUDGET_MS,
    save: () => saveJob_(job),
    warn: (msg) => { if (!warnings.includes(msg)) warnings.push(msg); },
    result: (r) => { job.result = Object.assign({}, r, { warnings }); },
    /** For extras (thumbnail, captions, playlists): a failure that a retry can't fix becomes a warning, not a failed job. */
    optional: (what, fn) => {
      try { fn(); } catch (err) {
        if (err && err.details && err.details.retry) throw err;
        ctx.warn(`${what}: ${err && err.message ? err.message : err}`);
      }
    },
    /**
     * For extras that run after the post is already public (first comment, Reel cover): every failure is a warning,
     * also one a retry might fix. A retry here could fail a job whose post is live, and the caller would post it again.
     */
    afterPublish: (what, fn) => {
      try { fn(); } catch (err) { ctx.warn(`${what}: ${err && err.message ? err.message : err}`); }
    },
  };
  saveJob_(job);
  try {
    for (let i = job.state.stepIndex || 0; i < steps.length; i++) {
      job.state.step = steps[i];
      const answer = adapter.run(steps[i], job, ctx);
      if (answer === 'pause' || answer === 'wait') {
        job.status = 'queued';
        if (answer === 'wait') job.notBefore = new Date(Date.now() + WAIT_MS).toISOString();
        saveJob_(job);
        return answer === 'wait' ? 'waiting' : 'paused';
      }
      job.state.stepIndex = i + 1;
      saveJob_(job);
    }
    job.status = 'done';
    job.error = null;
    if (!job.result) job.result = { warnings };
  } catch (err) {
    console.error(err && err.stack ? err.stack : err);
    Object.assign(job, afterError_(job, err, new Date()));
    // Name the step, so a caller can tell an upload error from a publish error.
    if (job.error && job.state.step) job.error = `${job.state.step} step: ${job.error}`;
  }
  saveJob_(job);
}
