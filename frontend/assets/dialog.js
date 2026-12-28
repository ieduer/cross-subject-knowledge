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
        function verify(opening = false) {
            if (invalid) return false;
            if (!recorder) return true;
            if (document.hidden) { cover(); return false; }
            if (checking) return checking;
            const read = () => window.BdfzIdentity.api('/api/learning-operations?context=1',
                { signal: AbortSignal.timeout(opening ? 15000 : 8000) });
            const check = Promise.resolve().then(read).catch(async error => {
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
                if (!/^[a-f0-9]{64}$/.test(current?.scope)) { cover(true); return false; }
                if (current.scope !== recorder.scope) { invalidate(); return false; }
                reveal();
                return true;
            }).catch(error => {
                if (!invalid && checking === check) {
                    if (error?.status === 401) invalidate();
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
                recorder = await window.BdfzIdentity.createLearningRecorder({
                    siteKey: 'sun',
                    onState: ({ status: result }) => {
                        if (invalid) return;
                        const labels = { saved: '对话已保存到当前账号。', saved_locally: '对话已暂存，正在同步。',
                            storage_error: '对话未能保存，请先复制。', pending: '对话尚未同步，请保留本页。',
                            needs_attention: '对话同步失败，请先复制。' };
                        if (labels[result]) status(labels[result]);
                    },
                });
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
                if (await confirmed(true) && pending.length) void recorder.flush().catch(() => {});
            } catch (error) {
                if (error.status === 401 && recorder) {
                    // History was refused after the initial scope check. End this
                    // recorder before a focus event can check the stale scope again.
                    invalidate();
                } else if (error.status === 401) {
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
            if (!active || paused) return null;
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
            } catch (_) { status('对话未能保存，请先复制。'); }
        }
        function reset() {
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
            checking = null;
            if (recorder) cover();
        }
        function recheck() {
            if (invalid || document.hidden || !recorder) return;
            cover();
            return verify();
        }
        retry.addEventListener('click', () => {
            if (invalid) window.location.reload();
            else recheck();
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
