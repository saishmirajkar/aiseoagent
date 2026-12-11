import { useEffect, useState } from "react";
import { api, post, put } from "../api";

type Site = { id: number; domain: string; score: number | null; checked_at: string | null };
type Account = { id: number; email: string; name: string | null; role: "engineer" | "owner"; active: boolean;
  sites: { id: number; domain: string }[]; last_login_at: string | null };
type Dash = { site: { id: number; domain: string }; ready: boolean;
  top_fixes?: { check_id: string; title: string; status: string; note?: string | null }[];
  updates: { id: number; kind: string; title: string; body?: string | null; author?: string | null; at: string }[] };

const STATUSES: [string, string][] = [["todo", "To do"], ["in_progress", "In progress"], ["waiting", "Waiting for client"], ["done", "Done"]];
const fmt = (s?: string | null) => (s ? new Date(s).toLocaleString() : "never");

export default function Clients() {
  const [sites, setSites] = useState<Site[]>([]);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [err, setErr] = useState("");
  const [created, setCreated] = useState<{ email: string; password: string } | null>(null);
  const [form, setForm] = useState({ email: "", name: "", role: "owner", password: "", site_ids: [] as number[] });
  const [siteId, setSiteId] = useState<number | null>(null);

  const load = () => Promise.all([api<Site[]>("/api/portal/sites"), api<Account[]>("/api/accounts")])
    .then(([s, a]) => { setSites(s); setAccounts(a); setSiteId((c) => c ?? s[0]?.id ?? null); })
    .catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    setErr("");
    try {
      const body: any = { email: form.email, name: form.name || null, role: form.role, site_ids: form.site_ids };
      if (form.password) body.password = form.password;
      const acc = await post<Account & { password: string | null }>("/api/accounts", body);
      if (acc.password) setCreated({ email: acc.email, password: acc.password });
      setForm({ email: "", name: "", role: "owner", password: "", site_ids: [] });
      load();
    } catch (ex: any) { setErr(ex.message); }
  };
  const patch = (id: number, body: any) =>
    api(`/api/accounts/${id}`, { method: "PATCH", body: JSON.stringify(body) }).then(load).catch((e) => setErr(e.message));
  const remove = (a: Account) => {
    if (!confirm(`Delete the account ${a.email}? They will no longer be able to sign in.`)) return;
    api(`/api/accounts/${a.id}`, { method: "DELETE" }).then(load).catch((e) => setErr(e.message));
  };
  const toggleSite = (ids: number[], id: number) => (ids.includes(id) ? ids.filter((x) => x !== id) : [...ids, id]);

  return (
    <div className="stack">
      <h1>Clients</h1>
      <p className="muted">Owners sign in with their e-mail and see a read-only dashboard for their own website(s): results, top fixes and your updates. Engineers see everything here.</p>
      {err && <p className="error">{err}</p>}

      <section className="card stack">
        <h2>Add an account</h2>
        <form onSubmit={create} className="stack">
          <div className="row gap wrapline">
            <label>E-mail<input type="email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></label>
            <label>Name<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></label>
            <label>Role
              <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>
                <option value="owner">Owner / client (view only)</option>
                <option value="engineer">Engineer (full access)</option>
              </select>
            </label>
            <label>Password (optional)<input type="text" minLength={8} placeholder="leave empty to generate" value={form.password}
              onChange={(e) => setForm({ ...form, password: e.target.value })} /></label>
          </div>
          {form.role === "owner" && (
            <div>
              <div className="small muted">Websites this owner can see</div>
              <div className="row gap wrapline">
                {sites.map((s) => (
                  <label key={s.id} className="row gap small">
                    <input type="checkbox" checked={form.site_ids.includes(s.id)}
                      onChange={() => setForm({ ...form, site_ids: toggleSite(form.site_ids, s.id) })} />{s.domain}
                  </label>
                ))}
                {!sites.length && <span className="muted small">Run an audit first: sites appear here after their first audit.</span>}
              </div>
            </div>
          )}
          <div><button className="primary" disabled={!form.email}>Create account</button></div>
        </form>
        {created && (
          <p className="card">✅ Account created for <b>{created.email}</b>. Password: <code>{created.password}</code><br />
            <span className="small muted">Shown once: send it to them securely. They can be given a new one here at any time.</span></p>
        )}
      </section>

      <section className="card">
        <h2>Accounts</h2>
        <div className="scroll">
          <table>
            <thead><tr><th>Account</th><th>Role</th><th>Websites</th><th>Last sign-in</th><th></th></tr></thead>
            <tbody>
              {accounts.map((a) => (
                <tr key={a.id} className={a.active ? "" : "muted"}>
                  <td><b>{a.name || a.email}</b><div className="small muted">{a.email}{a.active ? "" : " · disabled"}</div></td>
                  <td>{a.role === "owner" ? "Owner" : "Engineer"}</td>
                  <td>
                    {a.role === "owner" ? (
                      <div className="stack small">
                        {sites.map((s) => (
                          <label key={s.id} className="row gap">
                            <input type="checkbox" checked={a.sites.some((x) => x.id === s.id)}
                              onChange={() => patch(a.id, { site_ids: toggleSite(a.sites.map((x) => x.id), s.id) })} />{s.domain}
                          </label>
                        ))}
                      </div>
                    ) : <span className="muted small">all</span>}
                  </td>
                  <td className="small">{fmt(a.last_login_at)}</td>
                  <td className="row gap">
                    <button onClick={() => { const pw = prompt(`New password for ${a.email} (8+ characters)`); if (pw) patch(a.id, { password: pw }); }}>Set password</button>
                    <button onClick={() => patch(a.id, { active: !a.active })}>{a.active ? "Disable" : "Enable"}</button>
                    <button onClick={() => remove(a)}>Delete</button>
                  </td>
                </tr>
              ))}
              {!accounts.length && <tr><td colSpan={5} className="muted">No accounts yet.</td></tr>}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card stack">
        <div className="row between wrapline">
          <h2>Updates and fix status</h2>
          {sites.length > 0 && (
            <select value={siteId ?? ""} onChange={(e) => setSiteId(+e.target.value)}>
              {sites.map((s) => <option key={s.id} value={s.id}>{s.domain}</option>)}
            </select>
          )}
        </div>
        {siteId != null && <SitePanel siteId={siteId} onError={setErr} />}
      </section>
    </div>
  );
}

function SitePanel({ siteId, onError }: { siteId: number; onError: (m: string) => void }) {
  const [dash, setDash] = useState<Dash | null>(null);
  const [upd, setUpd] = useState({ kind: "note", title: "", body: "" });
  const [notes, setNotes] = useState<Record<string, string>>({});
  const load = () => api<Dash>(`/api/portal/sites/${siteId}`).then((d) => {
    setDash(d);
    setNotes(Object.fromEntries((d.top_fixes || []).map((f) => [f.check_id, f.note || ""])));
  }).catch((e) => onError(e.message));
  useEffect(() => { load(); }, [siteId]);

  const postUpdate = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await post(`/api/sites/${siteId}/updates`, { kind: upd.kind, title: upd.title, body: upd.body || null });
      setUpd({ kind: "note", title: "", body: "" });
      load();
    } catch (ex: any) { onError(ex.message); }
  };
  const setStatus = (check_id: string, status: string) =>
    put(`/api/sites/${siteId}/fixes/${encodeURIComponent(check_id)}`, { status, note: notes[check_id] || null }).then(load)
      .catch((e) => onError(e.message));
  const delUpdate = (id: number) => api(`/api/sites/${siteId}/updates/${id}`, { method: "DELETE" }).then(load).catch((e) => onError(e.message));

  if (!dash) return <p className="muted">Loading…</p>;
  return (
    <div className="stack">
      <p><a href={`#/portal/${siteId}`}>👁 Open the client view for {dash.site.domain}</a></p>
      <h3>Top fixes</h3>
      {!dash.ready && <p className="muted small">No completed audit yet.</p>}
      {(dash.top_fixes || []).map((f, i) => (
        <div key={f.check_id} className="row gap wrapline" style={{ alignItems: "center" }}>
          <span style={{ minWidth: 24 }}>{i + 1}.</span>
          <span style={{ flex: "1 1 220px" }}>{f.title}</span>
          <input style={{ flex: "2 1 240px" }} placeholder="Note for the client (optional)" value={notes[f.check_id] || ""}
            onChange={(e) => setNotes({ ...notes, [f.check_id]: e.target.value })} />
          <select value={f.status} onChange={(e) => setStatus(f.check_id, e.target.value)} aria-label={`Status of ${f.title}`}>
            {STATUSES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
          <button onClick={() => setStatus(f.check_id, f.status)}>Save note</button>
        </div>
      ))}
      <h3>Post an update</h3>
      <form onSubmit={postUpdate} className="stack">
        <div className="row gap wrapline">
          <select value={upd.kind} onChange={(e) => setUpd({ ...upd, kind: e.target.value })}>
            <option value="note">Update / progress note</option>
            <option value="request">Request: something we need from the client</option>
          </select>
          <input style={{ flex: 1 }} required placeholder="Title, e.g. Homepage images compressed" value={upd.title}
            onChange={(e) => setUpd({ ...upd, title: e.target.value })} />
        </div>
        <textarea rows={3} placeholder="Details (optional)" value={upd.body} onChange={(e) => setUpd({ ...upd, body: e.target.value })} />
        <div><button className="primary" disabled={upd.title.trim().length < 2}>Post to client dashboard</button></div>
      </form>
      <h3>Updates feed</h3>
      {dash.updates.map((u) => (
        <div key={u.id} className="row between" style={{ borderBottom: "1px solid var(--line)", padding: "6px 0" }}>
          <span><span className="pill">{u.kind}</span> <b>{u.title}</b>{u.body ? <span className="muted small"> · {u.body}</span> : null}
            <span className="muted small"> · {fmt(u.at)}{u.author ? ` · ${u.author}` : ""}</span></span>
          <button onClick={() => delUpdate(u.id)} aria-label={`Delete update ${u.title}`}>Delete</button>
        </div>
      ))}
      {!dash.updates.length && <p className="muted small">No updates yet. Check-ups and fix pull requests are added automatically.</p>}
    </div>
  );
}
