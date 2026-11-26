/* Заменяет claude.use('db') на хранилище в Turso через локальный server.py.
   Повторяет нужную часть Firestore-API: doc().set/delete/onSnapshot, collection().add/onSnapshot. */
(() => {
  const POLL = 5000;
  const api = async (method, path, body) => {
    const r = await fetch('/api/' + path, { method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(j.error || 'HTTP ' + r.status), { code: 'unavailable' });
    return j;
  };
  const listeners = {}; // col -> Set<fn(rows)>
  const timers = {};
  const meta = { fromCache: false };
  async function refresh(col) {
    const fns = listeners[col]; if (!fns || !fns.size) return;
    const rows = await api('GET', col);
    for (const f of [...fns]) f.ok(rows);
  }
  function listen(col, ok, err) {
    const l = { ok, err };
    (listeners[col] ||= new Set()).add(l);
    const run = () => refresh(col).catch(e => { for (const x of listeners[col]) x.err && x.err(e); });
    run();
    timers[col] ||= setInterval(run, POLL);
    return () => listeners[col].delete(l);
  }
  const snapDocs = rows => rows.map(r => ({ id: r.id, data: () => r.data }));
  const db = {
    collection: col => ({
      onSnapshot: (ok, err) => listen(col, rows => ok({ docs: snapDocs(rows), metadata: meta }), err),
      add: async data => { const r = await api('POST', col, data); await refresh(col); return { id: r.id }; },
    }),
    doc: path => {
      const [col, id] = path.split('/');
      return {
        onSnapshot: (ok, err) => listen(col, rows => {
          const r = rows.find(x => x.id === id);
          ok({ exists: !!r, data: () => r && r.data, metadata: meta });
        }, err),
        set: async data => { await api('PUT', col + '/' + id, data); await refresh(col); },
        delete: async () => { await api('DELETE', col + '/' + id); await refresh(col); },
      };
    },
  };
  const role = () => fetch('/api/_me', { cache: 'no-store' }).then(r => r.json()).then(j => j.role).catch(() => 'viewer');
  window.claude = { use: async name => name === 'db' ? db : { can: async () => (await role()) === 'admin' } };
})();
