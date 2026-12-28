import { createHash, randomUUID } from 'node:crypto';
import { mkdir, readFile, rename, unlink, writeFile } from 'node:fs/promises';
import { resolve, join } from 'node:path';
import { performance } from 'node:perf_hooks';

const digest = data => createHash('sha256').update(data).digest('hex');

async function fileDigest(path) {
  return digest(await readFile(path));
}

async function atomicWrite(path, data) {
  const tmp = `${path}.${randomUUID()}.tmp`;
  try {
    await writeFile(tmp, data);
    await rename(tmp, path);
  } finally {
    try { await unlink(tmp); } catch (err) { if (err.code !== 'ENOENT') throw err; }
  }
}

// Reuse exact output bytes, not a faster or lower-quality encoding. The caller
// must name every input (including upstream generated sprites) and the build script.
export function createBuildCache({ dir, revisionFile, log = console.log,
                                   build_timeout_ms = 150000,
                                   session_budget_ms = 900000,
                                   max_attempts = 12 }) {
  if (!dir || !revisionFile) throw new Error('cache_dir_and_revision_file_required');
  if (!Number.isFinite(build_timeout_ms) || build_timeout_ms < 1000 || build_timeout_ms > 600000) {
    throw new Error('invalid_build_timeout_ms');
  }
  if (!Number.isFinite(session_budget_ms) || session_budget_ms < 1000) {
    throw new Error('invalid_session_budget_ms');
  }
  if (!Number.isInteger(max_attempts) || max_attempts < 1 || max_attempts > 100) {
    throw new Error('invalid_max_attempts');
  }
  const root = resolve(dir);
  const revision = resolve(revisionFile);
  const budgetPath = join(root, 'build_budget.json');
  const totals = { hits: 0, misses: 0, build_ms: 0, timeouts: 0 };
  const inflight = new Map();
  const readBudget = async () => {
    try {
      const value = JSON.parse(await readFile(budgetPath, 'utf8'));
      return { attempts: Number(value.attempts) || 0, build_ms: Number(value.build_ms) || 0 };
    } catch (err) {
      if (!['ENOENT', 'EISDIR'].includes(err.code) && !(err instanceof SyntaxError)) throw err;
      return { attempts: 0, build_ms: 0 };
    }
  };
  // A build consumes one attempt the moment it starts, so concurrent callers
  // cannot all pass a stale budget snapshot and trigger extra repackages.
  const tryReserveBudget = async () => {
    const state = await readBudget();
    if (state.attempts >= max_attempts || state.build_ms >= session_budget_ms) {
      throw Object.assign(new Error('build_budget_exceeded'), {
        code: 'build_budget_exceeded', manual_fallback_required: true,
        detail: { ...state, session_budget_ms, max_attempts },
      });
    }
    await atomicWrite(budgetPath, Buffer.from(JSON.stringify({
      attempts: state.attempts + 1, build_ms: state.build_ms,
      session_budget_ms, max_attempts, at: new Date().toISOString(),
    })));
    return state;
  };
  const recordBuildMs = async buildMs => {
    const state = await readBudget();
    await atomicWrite(budgetPath, Buffer.from(JSON.stringify({
      attempts: state.attempts, build_ms: state.build_ms + buildMs,
      session_budget_ms, max_attempts, at: new Date().toISOString(),
    })));
  };
  return {
    totals,
    async get(key, { inputs = [], params = {}, build,
                     build_timeout_ms: task_timeout_ms = build_timeout_ms }) {
      if (typeof key !== 'string' || !key || !Array.isArray(inputs) || typeof build !== 'function') {
        throw new Error('invalid_cache_task');
      }
      if (!Number.isFinite(task_timeout_ms) || task_timeout_ms < 1000 || task_timeout_ms > 600000) {
        throw new Error('invalid_build_timeout_ms');
      }
      const started = performance.now();
      const sources = [revision, ...inputs.map(p => resolve(p))];
      const hashes = await Promise.all(sources.map(fileDigest));
      const signature = digest(JSON.stringify({ version: 1, key, sources, hashes, params }));
      const label = digest(key).slice(0, 12);
      const dataPath = join(root, `${label}-${signature}.bin`);
      const failurePath = join(root, `${label}-${signature}.failure.json`);
      await mkdir(root, { recursive: true });
      try {
        const prior = JSON.parse(await readFile(failurePath, 'utf8'));
        if (prior && prior.signature === signature) {
          throw Object.assign(new Error(`cached_build_failure:${key}`), {
            code: 'cached_build_failure', manual_fallback_required: true,
            detail: { error: prior.error, at: prior.at, attempts: prior.attempts },
          });
        }
      } catch (err) {
        if (!['ENOENT', 'EISDIR'].includes(err.code) && !(err instanceof SyntaxError) &&
            err.code !== 'cached_build_failure') throw err;
      }
      try {
        const bundle = await readFile(dataPath);
        if (bundle.length < 4) throw new TypeError('cache_bundle_truncated');
        const metaLength = bundle.readUInt32BE(0);
        if (metaLength <= 0 || 4 + metaLength >= bundle.length) throw new TypeError('cache_bundle_invalid');
        const record = JSON.parse(bundle.subarray(4, 4 + metaLength).toString('utf8'));
        const data = bundle.subarray(4 + metaLength);
        if (record && typeof record === 'object' && record.signature === signature &&
            record.sha256 === digest(data) && record.bytes === data.length) {
          totals.hits++;
          log(JSON.stringify({ stage: key, cache: 'hit', ms: Math.round(performance.now() - started) }));
          return data;
        }
      } catch (err) {
        if (!['ENOENT', 'EISDIR'].includes(err.code) && !(err instanceof SyntaxError) &&
            !(err instanceof TypeError)) throw err;
      }
      // Concurrent callers with the same signature await one bounded build.
      // The deadline is shared: one slow build cannot be re-run by a second caller.
      if (inflight.has(signature)) return inflight.get(signature);
      const task = (async () => {
        // Reserve a session budget slot before starting any real build. This is
        // the hard stop that prevents repeated repackages from accumulating into
        // a 64-minute run. Keep this inside the task and before its try block:
        // an await between the inflight check and inflight.set would let a
        // second concurrent caller miss the dedup and start a duplicate build.
        await tryReserveBudget();
        const buildStarted = performance.now();
        let timer = null;
        let timedOut = false;
        const timeoutPromise = new Promise((_, reject) => {
          timer = setTimeout(() => {
            timedOut = true;
            reject(Object.assign(new Error(`build_timeout:${key}`),
              { code: 'build_timeout', manual_fallback_required: true }));
          }, task_timeout_ms);
        });
        try {
          const buildPromise = (async () => build())();
          buildPromise.catch(() => {}); // a late rejection must not become unhandled
          const result = await Promise.race([buildPromise, timeoutPromise]);
          if (timedOut) throw Object.assign(new Error(`build_timeout:${key}`),
            { code: 'build_timeout', manual_fallback_required: true });
          if (!Buffer.isBuffer(result) || result.length === 0) {
            throw Object.assign(new Error(`cache_task_must_return_nonempty_buffer:${key}`),
              { code: 'empty_build_result', manual_fallback_required: true });
          }
          const buildMs = Math.round(performance.now() - buildStarted);
          // One rename publishes metadata that already describes the final bytes.
          const payload = Buffer.from(JSON.stringify({ signature, sha256: digest(result), bytes: result.length }));
          const bundle = Buffer.concat([Buffer.alloc(4), payload, result]);
          bundle.writeUInt32BE(payload.length, 0);
          await atomicWrite(dataPath, bundle);
          totals.misses++;
          totals.build_ms += buildMs;
          log(JSON.stringify({ stage: key, cache: 'miss', build_ms: buildMs, ms: Math.round(performance.now() - started) }));
          // Budget bookkeeping must never turn an already-successful build into a failure.
          try { await recordBuildMs(buildMs); } catch (err) {
            log(JSON.stringify({ stage: key, budget_record: 'failed', error: String(err) }));
          }
          return result;
        } catch (err) {
          const code = err && (err.code === 'build_timeout' || err.code === 'empty_build_result')
            ? err.code : 'build_failed';
          // Only a genuine deadline expiry counts as a timeout. An empty build
          // result is a distinct failure class and must not inflate this counter.
          if (code === 'build_timeout') {
            totals.timeouts++;
            log(JSON.stringify({ stage: key, cache: 'timeout', build_timeout_ms: task_timeout_ms,
              build_ms: Math.round(performance.now() - buildStarted),
              ms: Math.round(performance.now() - started),
              fallback: 'main_agent_manual_build_after_root_cause' }));
          }
          await atomicWrite(failurePath, Buffer.from(JSON.stringify({
            signature, stage: key, error: code, at: new Date().toISOString(),
            attempts: 1, manual_fallback_required: true,
          })));
          throw err;
        } finally {
          if (timer) clearTimeout(timer);
        }
      })();
      inflight.set(signature, task);
      try {
        return await task;
      } finally {
        inflight.delete(signature);
      }
    },
  };
}
