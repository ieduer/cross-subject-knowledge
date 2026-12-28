/* Account-scoped SUN conversations. My owns the private append-only journal.
 * This adapter can read a prior result, never start a generation. */
(() => {
    'use strict';
    const version = 'sun-dialog-v1';
    const status = text => {
        const box = document.getElementById('dialog-status');
        if (box) box.textContent = text;
    };
    const id = () => crypto.randomUUID().replaceAll('-', '');
    const serialize = topic => JSON.stringify(topic);
    const validTopic = topic => Array.isArray(topic) && topic.length === 7
        && ['search', 'dict'].includes(topic[0]) && typeof topic[1] === 'string'
        && topic[1].trim() && topic[1].length <= 400 && ['', '初中', '高中'].includes(topic[2])
        && topic.slice(3, 6).every(value => typeof value === 'string') && typeof topic[6] === 'boolean';
    const keyFor = (owner, topic) => 'sun:dialog:v1:' + owner + ':' + serialize(topic);

    function read(key) {
        try { return JSON.parse(sessionStorage.getItem(key)); } catch (_) { return null; }
    }
    function store(key, value) {
        try {
            if (value) sessionStorage.setItem(key, JSON.stringify(value));
            else sessionStorage.removeItem(key);
        } catch (_) { status('浏览器未能保存草稿，请先复制。'); }
    }

    function attach(mode, input, clearPage) {
        const rows = new Map();
        let recorder = null;
        let guest = false;
        let guestTopic = null;
        let joining = null;
        let waitingForLogin = false;
        let sync = null;
        let syncNeeded = false;
        let active = null;
        let invalid = false;
        let incomplete = false;
        const app = document.getElementById('app');
        const notice = document.getElementById('dialog-account');
        const retry = document.getElementById('dialog-retry');
        const message = document.getElementById('dialog-check');
        let checking = null;
        let paused = false;
        let resume;
        let confirmation;
        function cover(failed = false) {
            if (invalid) return;
            if (!paused) confirmation = new Promise(resolve => { resume = resolve; });
            paused = true;
            app.inert = true;
            app.classList.add('hidden');
            notice.hidden = !failed;
            message.textContent = failed ? '暂时无法核实账号。已隐藏对话和草稿，请稍后重试。' : '';
            retry.disabled = !failed;
        }
        function reveal() {
            if (invalid || !paused || document.hidden) return;
            paused = false;
            app.classList.remove('hidden');
            app.inert = false;
            notice.hidden = true;
            resume(true);
        }
        const recentKey = () => 'sun:recent:v1:' + recorder.scope + ':' + mode;
        function invalidate() {
            if (invalid) return;
            invalid = true;
            active = null;
            rows.clear();
            recorder?.close();
            input.value = '';
            clearPage();
            app.inert = false;
            app.classList.add('hidden');
            notice.hidden = false;
            message.textContent = '登录状态已变化，已隐藏本页对话。';
            retry.textContent = '重新载入';
            retry.disabled = false;
            resume?.(false);
        }
        function waitForOwner() {
            if (invalid) return;
            waitingForLogin = true;
            syncNeeded = true;
            cover(true);
            message.textContent = '对话仍在本机。请登录原账号后重新核实，继续同步。';
            retry.textContent = '重新核实并同步';
        }
        function makeRecorder() {
            return window.BdfzIdentity.createLearningRecorder({
                siteKey: 'sun',
                // Every SUN reconnect and restored page must verify its owner first.
                events: null,
                online: () => !invalid && !paused && !waitingForLogin && !document.hidden
                    && window.navigator?.onLine !== false,
                onState: ({ status: result, code }) => {
                    if (invalid) return;
                    if (result === 'saved') syncNeeded = false;
                    if (['saved_locally', 'offline', 'pending', 'needs_attention'].includes(result)) syncNeeded = true;
                    if (result === 'needs_attention' && code === 'authentication_required') {
                        checking = null;
                        waitForOwner();
                        return;
                    }
                    const labels = { saved: '对话已保存到当前账号。', saved_locally: '对话已暂存，正在同步。',
                        storage_error: '对话未能保存，请先复制。', pending: '对话尚未同步，请保留本页。',
                        needs_attention: '对话同步失败，请先复制。' };
                    if (labels[result]) status(labels[result]);
                },
            });
        }
        // Keep the original operation, content, parent and ID. Only an explicit
        // authentication refusal is recoverable here. Conflicts stay in review.
        function resumeOutbox(owner) {
            if (sync) return sync;
            const current = () => owner === recorder && !invalid && !paused && !waitingForLogin
                && !document.hidden && window.navigator?.onLine !== false;
            const refused = row => row.state === 'review' && row.lastErrorCode === 'authentication_required'
                && row.scope === owner.scope && row.siteKey === 'sun'
                && row.operation?.scope === owner.scope && row.operation.siteKey === 'sun'
                && row.operation.action === 'dialog.turn' && row.operation.resourceVersion === version
                && row.operation.status === 'succeeded' && row.operation.actor === 'assistant'
                && row.operation.schemaVersion === 'bdfz-learning-operation-v1' && !row.leaseUntil
                && row.operation.operationId && row.key === owner.scope + ':sun:' + row.operation.operationId;
            async function drain() {
                if (!current()) return;
                const pending = await owner.pending();
                if (!current()) return;
                if (!pending.length) { syncNeeded = false; return; }
                if (pending.some(refused)) {
                    const { createIndexedDbStore } = await import('https://my.bdfz.net/learning-recorder.js');
                    const storage = createIndexedDbStore();
                    const identity = await window.BdfzIdentity.api('/api/learning-operations?context=1',
                        { signal: AbortSignal.timeout(8000) });
                    if (!current()) return;
                    if (identity?.scope !== owner.scope) { invalidate(); return; }
                    if (identity.schemaVersion !== 'bdfz-learning-operation-v1') {
                        status('同步服务版本已变化，原对话仍在本机。请保留本页。');
                        return;
                    }
                    for (const row of await storage.list(owner.scope, 'sun')) {
                        if (!current()) return;
                        if (refused(row)) await storage.settle(row.key,
                            { state: 'pending', attempts: 0, nextAttemptAt: 0, lastErrorCode: '' });
                    }
                }
                if (current()) await owner.flush();
            }
            // Serialize review -> pending across tabs. The SDK still claims the
            // row in IndexedDB and validates the server receipt before removal.
            const locks = window.navigator?.locks;
            sync = (locks ? locks.request('sun-dialog-outbox-v1', drain) : drain()).catch(error => {
                if (!current()) return;
                if (error?.status === 401) waitForOwner();
                else status('对话仍在本机，暂时无法同步。请保留本页，稍后重试。');
            }).finally(() => { sync = null; });
            return sync;
        }
        // A guest page can become signed in without a navigation. Never adopt
        // the previous transcript, a guest ticket, or a different owner's draft.
        function joinGuest() {
            if (joining) return joining;
            if (!guest || invalid || document.hidden) return false;
            const join = (async () => {
                const session = await window.BdfzIdentity.getSession();
                if (invalid || joining !== join || document.hidden) return false;
                if (!session?.authenticated) return session?.authenticated === false;
                const next = await makeRecorder();
                if (invalid || joining !== join || document.hidden || !guest) { next.close(); return false; }
                recorder = next;
                guest = false;
                syncNeeded = true;
                return verify();
            })().catch(() => {
                if (!invalid && joining === join) status('暂时无法确认登录状态。请保留输入，稍后重试。');
                return false;
            }).finally(() => { if (joining === join) joining = null; });
            joining = join;
            return join;
        }
        function verify(opening = false) {
            if (invalid) return false;
            if (!recorder) return guest ? joinGuest() : true;
            if (document.hidden) { cover(); return false; }
            if (checking) return checking;
            const read = () => window.BdfzIdentity.api('/api/learning-operations?context=1',
                { signal: AbortSignal.timeout(opening ? 15000 : 8000) });
            const check = Promise.resolve().then(async () => {
                if (waitingForLogin) {
                    const session = await window.BdfzIdentity.getSession();
                    if (!session?.authenticated || invalid || checking !== check || document.hidden) return null;
                }
                return read();
            }).catch(async error => {
                // Only the final startup context may be read again. Never replay
                // journal loading, a foreground check or a request to send work.
                const transient = error?.status === 408 || (error?.status >= 500 && error.retryable !== false)
                    || (!error?.status && ['TypeError', 'AbortError', 'TimeoutError'].includes(error?.name));
                if (!opening || !transient || invalid || checking !== check || document.hidden) throw error;
                cover();
                await new Promise(resolve => setTimeout(resolve, 450));
                if (invalid || checking !== check || document.hidden) throw error;
                return read();
            }).then(current => {
                if (invalid || checking !== check || document.hidden) return false;
                if (!/^[a-f0-9]{64}$/.test(current?.scope)) {
                    if (waitingForLogin) waitForOwner();
                    else cover(true);
                    return false;
                }
                if (current.scope !== recorder.scope) { invalidate(); return false; }
                if (guestTopic && !active) {
                    // Only new user actions are eligible. Never hydrate an old
                    // conversation into a page that was opened anonymously.
                    const topic = guestTopic;
                    active = { topic, key: keyFor(recorder.scope, topic), session: id(), parent: '' };
                    guestTopic = null;
                    status('已登录。从下一条新对话开始保存。');
                }
                waitingForLogin = false;
                retry.textContent = '重新核实';
                reveal();
                if (syncNeeded) void resumeOutbox(recorder);
                return true;
            }).catch(error => {
                if (!invalid && checking === check) {
                    if (waitingForLogin) waitForOwner();
                    else if (error?.status === 401) invalidate();
                    else cover(true);
                }
                return false;
            }).finally(() => { if (checking === check) checking = null; });
            checking = check;
            return check;
        }
        // Only reads and already-returned answers may wait for revalidation.
        // A failed pre-dispatch check always leaves sending to the user.
        async function confirmed(opening = false) {
            if (guest && !invalid) return true;
            if (await verify(opening)) return !invalid;
            return !invalid && paused ? confirmation : false;
        }
        function add(op) {
            if (invalid || !recorder || op?.scope !== recorder.scope || op.siteKey !== 'sun'
                || op.resourceVersion !== version || op.action !== 'dialog.turn' || op.status !== 'succeeded'
                || !validTopic(op.context?.topic) || op.context.topic[0] !== mode
                || !op.operationId || !op.sessionKey || typeof op.occurredAt !== 'string' || !op.content) return;
            const { reply, question } = op.content;
            if (typeof question !== 'string' || reply?.role !== 'assistant'
                || typeof reply.content !== 'string' || !reply.content.trim() || reply.isError || reply.pending
                || (mode === 'search' && (!Array.isArray(reply.sources) || !Array.isArray(reply.followups)
                    || !reply.sources.every(src => src && typeof src === 'object')))) return;
            rows.set(op.operationId, op);
        }
        async function init() {
            if (document.readyState === 'loading') {
                await new Promise(resolve => document.addEventListener('DOMContentLoaded', resolve, { once: true }));
            }
            if (invalid) return;
            if (!window.BdfzIdentity?.createLearningRecorder) {
                status('账号服务不可用，本次对话仅在页面中显示。');
                return;
            }
            try {
                recorder = await makeRecorder();
                if (invalid) { recorder.close(); return; }
                // Load the local outbox first. A concurrent flush can only add a
                // duplicate to the journal, never hide a just-completed turn.
                const pending = await recorder.pending();
                for (const row of pending) add(row.operation);
                let cursor = 0;
                for (let page = 0; page < 20; page++) {
                    const batch = await window.BdfzIdentity.api('/api/learning-operations?siteKey=sun&limit=100&after=' + cursor,
                        { signal: AbortSignal.timeout(8000) });
                    if (!batch.ok || !Array.isArray(batch.items)) throw new Error();
                    for (const row of batch.items) {
                        if (row.operation?.scope !== recorder.scope) { invalidate(); return; }
                        if (row.scoringEligibility === 'record_only') add(row.operation);
                    }
                    if (batch.nextCursor === null) break;
                    if (!Number.isSafeInteger(batch.nextCursor) || batch.nextCursor <= cursor || page === 19) throw new Error();
                    cursor = batch.nextCursor;
                }
                syncNeeded = pending.length > 0;
                await confirmed(true);
            } catch (error) {
                if (error.status === 401 && recorder) {
                    // History was refused after the initial scope check. End this
                    // recorder before a focus event can check the stale scope again.
                    invalidate();
                } else if (error.status === 401) {
                    guest = true;
                    status('登录后可保存对话。');
                } else {
                    incomplete = true;
                    status('未能读取已存对话，本次仅在页面中显示。');
                }
            }
        }
        const ready = init();
        function latest(stage) {
            if (!recorder || invalid || incomplete || paused) return null;
            const tab = read(recentKey());
            if (validTopic(tab) && tab[0] === mode && (!stage || tab[2] === stage)) return tab;
            const records = [...rows.values()].filter(op => !stage || op.context.topic[2] === stage);
            return records.sort((a, b) => b.occurredAt.localeCompare(a.occurredAt))[0]?.context.topic || null;
        }
        function chain(tip, topic) {
            const turns = [];
            const visited = new Set();
            for (let op = tip; op; op = rows.get(op.parentOperationId)) {
                if (visited.has(op.operationId) || op.sessionKey !== tip.sessionKey
                    || serialize(op.context.topic) !== serialize(topic)) return [];
                visited.add(op.operationId);
                turns.push(op);
                if (op.parentOperationId && !rows.has(op.parentOperationId)) return [];
            }
            return turns.reverse();
        }
        function open(topic) {
            active = null;
            guestTopic = guest && validTopic(topic) && topic[0] === mode ? topic : null;
            if (!recorder || invalid || incomplete || paused || !validTopic(topic)) return [];
            const key = keyFor(recorder.scope, topic);
            const local = read(key) || {};
            let turns = [];
            const parents = new Set([...rows.values()].filter(op => op.parentOperationId
                && rows.get(op.parentOperationId)?.sessionKey === op.sessionKey
                && serialize(op.context.topic) === serialize(topic)).map(op => op.parentOperationId));
            for (const op of rows.values()) {
                if (parents.has(op.operationId) || serialize(op.context.topic) !== serialize(topic)) continue;
                const candidate = chain(op, topic);
                if (candidate.length > turns.length || (candidate.length && candidate.length === turns.length
                    && op.occurredAt > turns.at(-1).occurredAt)) turns = candidate;
            }
            const tip = turns.at(-1);
            active = { topic, key, session: tip?.sessionKey || id(), parent: tip?.operationId || '' };
            store(recentKey(), topic);
            input.value = typeof local.draft === 'string' ? local.draft : '';
            status(turns.length ? '已恢复当前账号的对话。' : '登录后，对话保存在当前账号中。');
            return turns.flatMap(({ content }) => content.question
                ? [{ role: 'user', content: content.question }, content.reply] : [content.reply]);
        }
        function begin(kind, question) {
            if (!active || invalid || paused || waitingForLogin) return null;
            store(recentKey(), active.topic);
            const ticket = { receipt: id(), operationId: id(), kind, question, parent: active.parent,
                session: active.session, started: Date.now() };
            active.ticket = ticket;
            store(active.key, { ticket, draft: '' });
            return ticket;
        }
        async function commit(ticket, reply) {
            if (!active || !ticket || invalid || !reply?.content || reply.isError) return;
            const current = active;
            if (current.ticket !== ticket || ticket.parent !== current.parent) return;
            current.ticket = null;
            const operation = {
                resourceVersion: version, sessionKey: ticket.session, operationId: ticket.operationId,
                resourceKey: 'sun:' + mode + ':' + ticket.session, parentOperationId: ticket.parent || null,
                action: 'dialog.turn', actor: 'assistant', status: 'succeeded', occurredAt: new Date().toISOString(),
                context: { topic: current.topic }, content: { question: ticket.question, reply },
            };
            try {
                await recorder.record(operation);
                if (invalid) return;
                add({ ...operation, siteKey: 'sun', scope: recorder.scope });
                current.parent = ticket.operationId;
                current.session = ticket.session;
                const local = read(current.key);
                if (local?.ticket?.receipt === ticket.receipt) store(current.key, local.draft ? { draft: local.draft } : null);
            } catch (_) {
                if (!invalid && active === current && !current.ticket) current.ticket = ticket;
                if (!invalid) status('对话未能保存，请先复制。');
            }
        }
        function reset() {
            guestTopic = null;
            active = null;
        }
        function abandon(ticket) {
            if (!active || !ticket || read(active.key)?.ticket?.receipt !== ticket.receipt) return;
            store(active.key, null);
        }
        async function recover(convert) {
            if (!active) return [];
            const current = active;
            const ticket = read(current.key)?.ticket;
            if (!ticket || ticket.parent !== current.parent || rows.has(ticket.operationId)) return [];
            current.ticket = ticket;
            const question = ticket.question ? [{ role: 'user', content: ticket.question }] : [];
            try {
                if (Date.now() - ticket.started >= 600000 || !/^[a-f0-9]{32}$/.test(ticket.receipt)) throw new Error();
                const result = await window.SunAI.ask('/api/ai/result', { receipt: ticket.receipt }).promise;
                if (!result?.answer || !(await confirmed()) || active !== current) throw new Error();
                const reply = convert(result, ticket.kind, ticket.question);
                await commit(ticket, reply);
                return [...question, reply];
            } catch (_) {
                return [...question, { role: 'assistant', kind: ticket.kind, isError: true, content: '上次请求未取回回答，未重复提交。' }];
            }
        }
        input.addEventListener('input', () => {
            if (active) store(active.key, { ...read(active.key), draft: input.value });
        });
        window.addEventListener('bdfz:session-invalidated', invalidate);
        // Visibility, pageshow and focus can describe one return, even after a fast response.
        let returnCheck;
        function leaveWindow() { returnCheck = null; }
        async function foreground() {
          if (document.hidden || returnCheck) return returnCheck;
          const read = recheck();
          returnCheck = read;
          try { await read; }
          finally {
            if (returnCheck === read && (!document.hasFocus?.() || !(recorder && !invalid && !paused))) leaveWindow();
          }
        }
        window.addEventListener('blur', leaveWindow);
        function suspend() {
            leaveWindow();
            joining = null;
            checking = null;
            if (recorder) cover();
        }
        function recheck() {
            if (invalid || document.hidden) return;
            if (guest) return joinGuest();
            if (!recorder) return;
            cover();
            return verify();
        }
        retry.addEventListener('click', () => {
            if (invalid) window.location.reload();
            else recheck();
        });
        window.addEventListener('online', () => {
            if (waitingForLogin || syncNeeded || guest) void recheck();
        });
        window.addEventListener('pagehide', suspend);
        document.addEventListener('visibilitychange', () => document.hidden ? suspend() : foreground());
        window.addEventListener('pageshow', event => { if (event.persisted) foreground(); });
        window.addEventListener('focus', foreground);
        return { ready, verify, confirmed, latest, open, begin, commit, recover, reset, abandon };
    }
    // Retry is safe only for a definitive pre-dispatch refusal.
    function canRetry(error) {
        return error?.status >= 400 && error.status < 500 && ![409, 429].includes(error.status)
            || ['rate_limited', 'AI_DISABLED', 'AI_BUSY', 'AI_BUDGET_EXHAUSTED', 'AI_SUBJECT_BUDGET_EXHAUSTED'].includes(error?.code);
    }
    window.SunDialog = { attach, canRetry };
})();
