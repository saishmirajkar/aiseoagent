import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { Me } from "../App";
import "../portal.css";

type Item = { check_id: string; title: string; found?: string; why?: string; do?: string; agent?: string; icon?: string;
  low_priority?: boolean; confidence?: string };
type Fix = Item & { status: string; status_label: string; note?: string | null; effort?: string };
type Dash = {
  site: { id: number; domain: string }; ready: boolean; checked_at?: string;
  health?: { score: number | null; grade: { label: string; sentence: string; critical?: string }; pages_checked?: number; checks_run: number; items_found: number };
  coverage?: string; areas?: { key: string; label: string; score: number }[];
  results?: { good: { count: number; examples: string[] }; fix: Item[]; better: Item[] };
  top_fixes?: Fix[]; speed?: any; searches?: { search: string; monthly_searches?: number | null; measured: boolean }[];
  team?: { name: string; icon: string; job: string; verdict: string; tone: string; planned: boolean;
    done?: number; pending?: number; state?: string; pending_label?: string | null }[];
  beta?: { label: string; note: string }; score_name?: string; score_note?: string;
  checks?: { completed: number; pending: number; completed_pct: number;
    pending_by_kind: { kind: string; label: string; count: number }[];
    groups: { kind: string; kind_label: string; need: string; for: string[]; more: number }[] };
  needs?: { what: string; for: string[] }[];
  updates: { id: number; kind: string; title: string; body?: string | null; author?: string | null; at: string }[];
  history: { audit_id: number; at: string | null; score: number | null }[];
};

const NAV = [
  ["hero", "🏠", "SEO Center"], ["health", "🩺", "Web Health"], ["checked", "✅", "What We Checked"], ["fixes", "🔧", "Top Fixes"], ["items", "📋", "All Items"],
  ["speed", "⚡", "Speed"], ["searches", "🔎", "What Customers Search"], ["team", "🤖", "AI Team"],
  ["needs", "🙋", "What We Need"], ["updates", "📰", "Updates"],
];
const fmtDate = (s?: string | null) => (s ? new Date(s).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "—");
const colour = (n?: number | null) => (n == null ? "var(--p-muted)" : n >= 90 ? "var(--p-green)" : n >= 50 ? "var(--p-amber)" : "var(--p-red)");

function Gauge({ score, label }: { score?: number | null; label: string }) {
  const r = 60, c = 2 * Math.PI * r, v = score == null ? 0 : Math.max(0, Math.min(100, score));
  return (
    <div className="p-gauge">
      <svg viewBox="0 0 150 150" role="img" aria-label={`${label}: ${score ?? "no data"} out of 100`}>
        <circle cx="75" cy="75" r={r} fill="none" stroke="var(--p-line)" strokeWidth="12" />
        <circle cx="75" cy="75" r={r} fill="none" stroke={colour(score)} strokeWidth="12" strokeLinecap="round"
          strokeDasharray={`${(v / 100) * c} ${c}`} transform="rotate(-90 75 75)" />
        <text x="75" y="85" textAnchor="middle" fontFamily="Bebas Neue, sans-serif" fontSize="44" fill="currentColor">{score ?? "–"}</text>
      </svg>
      <div className="lbl">{label}</div>
    </div>
  );
}

function Spark({ history }: { history: Dash["history"] }) {
  const pts = history.filter((h) => h.score != null);
  if (pts.length < 2) return null;
  const w = 300, h = 60, step = w / (pts.length - 1);
  const y = (s: number) => h - 6 - ((s as number) / 100) * (h - 12);
  const d = pts.map((p, i) => `${i ? "L" : "M"}${(i * step).toFixed(1)},${y(p.score as number).toFixed(1)}`).join(" ");
  return (
    <svg className="p-spark" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" role="img"
      aria-label={`Site health score over ${pts.length} check-ups, from ${pts[0].score} to ${pts[pts.length - 1].score}`}>
      <path d={d} fill="none" stroke="var(--p-orange)" strokeWidth="2.5" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

export default function Portal({ me, siteId, onLogout, preview }: { me: Me; siteId?: number; onLogout: () => void; preview?: boolean }) {
  const [sites, setSites] = useState<{ id: number; domain: string; score: number | null }[] | null>(null);
  const [current, setCurrent] = useState<number | undefined>(siteId);
  const [dash, setDash] = useState<Dash | null>(null);
  const [err, setErr] = useState("");
  const [tab, setTab] = useState<"all" | "fix" | "better">("all");

  useEffect(() => {
    api("/api/portal/sites").then((s) => {
      setSites(s);
      setCurrent((c) => c ?? s[0]?.id);
    }).catch((e) => setErr(e.message));
  }, []);
  useEffect(() => {
    if (current == null) return;
    setDash(null);
    api<Dash>(`/api/portal/sites/${current}`).then(setDash).catch((e) => setErr(e.message));
  }, [current]);

  const items = useMemo(() => {
    const r = dash?.results;
    if (!r) return [];
    const all = [...r.fix.map((i) => ({ ...i, tier: "FAIL" })), ...r.better.map((i) => ({ ...i, tier: "WARNING" }))];
    return tab === "all" ? all : all.filter((i) => i.tier === (tab === "fix" ? "FAIL" : "WARNING"));
  }, [dash, tab]);

  const brand = me.brand || "783 Labs";
  const h = dash?.health;
  return (
    <div className="portal">
      <aside className="p-side">
        <div className="p-logo">
          <div className="mark">{brand.split(" ")[0]}</div>
          <div className="txt"><b>{brand.split(" ").slice(1).join(" ") || "SEO"}</b>SEO Intelligence Center</div>
        </div>
        <div className="p-beta-tag" title="This platform is in beta">Beta</div>
        {NAV.map(([id, ic, label]) => (
          <a key={id} className="nav" href={`#${id}`} onClick={(e) => { e.preventDefault(); document.getElementById(`p-${id}`)?.scrollIntoView({ behavior: "smooth" }); }}>
            <span aria-hidden>{ic}</span>{label}
          </a>
        ))}
        <div className="who">
          {preview ? <a href="#/clients">← Back to engineer tools</a> : <>Signed in as {me.name}</>}
          <br /><button onClick={onLogout}>Log out</button>
        </div>
      </aside>

      <main className="p-main">
        {preview && <div className="p-preview">Engineer preview: this is exactly what the site owner sees.</div>}
        <div className="p-beta" role="note"><b>Beta</b> {dash?.beta?.note ?? "This platform is in beta. Findings are automated, some checks are still waiting for their data integrations, and results can change as we improve the agents."}</div>
        {err && <p className="error">{err}</p>}
        {sites && sites.length > 1 && (
          <div className="p-sites">
            {sites.map((s) => (
              <button key={s.id} className={s.id === current ? "on" : ""} onClick={() => setCurrent(s.id)}>{s.domain}</button>
            ))}
          </div>
        )}
        {sites && sites.length === 0 && <p className="p-empty">No website is linked to your account yet. Your SEO team will add it.</p>}
        {!dash && current != null && !err && <p className="p-empty">Loading…</p>}

        {dash && (
          <>
            <section id="p-hero">
              <div className="p-kicker">// {dash.site.domain}: website check-up · checked {fmtDate(dash.checked_at)}</div>
              <h1 className="p-title">Website <span>Health</span><br />Dashboard</h1>
              <p className="p-lead">Our AI agents check your website, find what's holding you back in Google, and your SEO team fixes it with you. Nothing public changes without your OK.</p>
              {!dash.ready ? (
                <p className="p-empty">Your first check-up hasn't finished yet. Results appear here as soon as it's done.</p>
              ) : (
                <div className="p-grid c4">
                  <a href="#health" className="p-card p-stat" onClick={(e) => { e.preventDefault(); document.getElementById("p-health")?.scrollIntoView({ behavior: "smooth" }); }}>
                    <div className="n" style={{ color: colour(h?.score) }}>{h?.score != null ? Math.round(h.score) : "–"}</div><div className="l">Site health score</div>
                    <div className="p-kicker">Our checklist · not a Google ranking</div>
                  </a>
                  <div className="p-card p-stat"><div className="n">{h?.pages_checked ?? "–"}</div><div className="l">Pages checked</div></div>
                  <a href="#checked" className="p-card p-stat" onClick={(e) => { e.preventDefault(); document.getElementById("p-checked")?.scrollIntoView({ behavior: "smooth" }); }}>
                    <div className="n">{h?.checks_run ?? "–"}</div><div className="l">Checks completed</div>
                    {dash.checks && dash.checks.pending > 0 && <div className="p-kicker">{dash.checks.pending} more pending</div>}
                  </a>
                  <div className="p-card p-stat"><div className="n">{h?.items_found ?? "–"}</div><div className="l">Items found</div></div>
                </div>
              )}
            </section>

            {dash.ready && dash.results && (
              <>
                <section className="p-sec" id="p-results">
                  <h2>Key results this check-up</h2>
                  <p className={"sub" + (h?.grade.critical ? " p-critical" : "")}>{h?.grade.critical ? "⚠️ " : ""}{h?.grade.label}: {h?.grade.sentence}</p>
                  <div className="p-grid c4">
                    <div className="p-card p-tier good"><div className="n">{dash.results.good.count}</div><div className="h">✓ Looks good</div>
                      <div className="d">Checks your website passes today{dash.results.good.examples.length ? `, e.g. ${dash.results.good.examples.slice(0, 2).join("; ")}` : ""}</div></div>
                    <div className="p-card p-tier fix"><div className="n">{dash.results.fix.length}</div><div className="h">⚠ Needs fixing</div>
                      <div className="d">Problems hurting you in Google right now</div></div>
                    <div className="p-card p-tier better"><div className="n">{dash.results.better.length}</div><div className="h">↗ Could be better</div>
                      <div className="d">Easy wins to bring in more visitors</div></div>
                    <div className="p-card p-tier team"><div className="n">{dash.team?.filter((t) => !t.planned).length ?? 0}</div><div className="h">◎ Your AI team</div>
                      <div className="d">Agents checking your site on every run</div></div>
                  </div>
                </section>

                <section className="p-sec" id="p-health">
                  <h2>Website health by area</h2>
                  <p className="sub">{dash.score_note ?? "This is our own checklist score, not a Google ranking or a Google score."}</p>
                  <div className="p-grid c2">
                    <div className="p-card">
                      {(dash.areas || []).map((a) => (
                        <div key={a.key} className="p-area">
                          <span>{a.label}</span>
                          <div className="p-bar"><i style={{ width: `${a.score}%`, background: colour(a.score) }} /></div>
                          <b style={{ textAlign: "right" }}>{Math.round(a.score)}</b>
                        </div>
                      ))}
                    </div>
                    <div className="p-card">
                      <div style={{ fontWeight: 600 }}>Your score over time</div>
                      {dash.history.filter((x) => x.score != null).length > 1 ? <Spark history={dash.history} /> :
                        <p className="p-empty">Your trend appears after the next check-up.</p>}
                      <div className="p-kicker">{dash.history.length} check-up(s) · latest {fmtDate(dash.checked_at)}</div>
                      {dash.coverage && <p className="p-empty" style={{ marginBottom: 0 }}>{dash.coverage}</p>}
                    </div>
                  </div>
                </section>

                {dash.checks && (
                  <section className="p-sec" id="p-checked">
                    <h2>What we checked</h2>
                    <p className="sub">The score only counts the checks we completed. Pending checks aren't counted for or against you; here is what each one still needs.</p>
                    <div className="p-grid c2">
                      <div className="p-card p-tier good"><div className="n">{dash.checks.completed}</div><div className="h">✅ Checks completed</div>
                        <div className="d">{dash.checks.completed_pct}% of the checks that apply to your site</div></div>
                      <div className="p-card p-tier pending"><div className="n">{dash.checks.pending}</div><div className="h">⏳ Checks pending</div>
                        <div className="d">{dash.checks.pending_by_kind.length ? dash.checks.pending_by_kind.map((k) => `${k.count} ${k.label.toLowerCase()}`).join(" · ") : "None: every check that applies was completed."}</div></div>
                    </div>
                    {dash.checks.groups.length > 0 && (
                      <div className="p-card" style={{ marginTop: 14 }}>
                        {dash.checks.groups.map((g) => (
                          <details key={g.need} className="p-item">
                            <summary><span className={`p-pill ${g.kind === "integration" ? "pending" : "todo"}`}>{g.kind_label}</span>
                              <span>{g.need}</span></summary>
                            <div className="body"><div>{g.for.join(" · ")}{g.more ? ` · and ${g.more} more` : ""}</div></div>
                          </details>
                        ))}
                      </div>
                    )}
                  </section>
                )}

                <section className="p-sec" id="p-fixes">
                  <h2>Your top fixes, in order</h2>
                  <p className="sub">Ordered by what each one costs you if it's left alone. Your SEO team updates the status as work progresses.</p>
                  <div className="p-card">
                    {(dash.top_fixes || []).map((f, i) => (
                      <div key={f.check_id} className="p-fix">
                        <div className="num">{i + 1}</div>
                        <div>
                          <div className="t">{f.icon} {f.title}</div>
                          <div className="f">{f.found}</div>
                          {f.do && <div className="f"><b>What we'll do:</b> {f.do}</div>}
                          {f.note && <div className="note">💬 {f.note}</div>}
                        </div>
                        <div style={{ textAlign: "right" }}>
                          <span className={`p-pill ${f.status}`}>{f.status_label}</span>
                          {f.effort && <div className="p-kicker" style={{ marginTop: 6 }}>{f.effort}</div>}
                        </div>
                      </div>
                    ))}
                    {!dash.top_fixes?.length && <p className="p-empty">Nothing urgent to fix. 🎉</p>}
                  </div>
                </section>

                <section className="p-sec" id="p-items">
                  <h2>All items found</h2>
                  <div className="p-tabs" role="tablist">
                    {(["all", "fix", "better"] as const).map((t) => (
                      <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "on" : ""} onClick={() => setTab(t)}>
                        {t === "all" ? `All (${dash.results!.fix.length + dash.results!.better.length})` : t === "fix" ? `Needs fixing (${dash.results!.fix.length})` : `Could be better (${dash.results!.better.length})`}
                      </button>
                    ))}
                  </div>
                  <div className="p-card">
                    {items.map((i) => (
                      <details key={i.check_id} className="p-item">
                        <summary><span className={`p-pill ${i.tier}`}>{i.tier === "FAIL" ? "Fix" : "Improve"}</span>
                          <span>{i.icon} <b>{i.title}</b>{i.low_priority && <span className="p-kicker"> · low priority</span>}</span></summary>
                        <div className="body">
                          {i.found && <div>{i.found}</div>}
                          {i.why && <div><b>Why it matters:</b> {i.why}</div>}
                          {i.do && <div><b>What to do:</b> {i.do}</div>}
                          {i.agent && <div className="p-kicker">Found by the {i.agent}{i.confidence ? ` · confidence ${i.confidence.toLowerCase()}` : ""}</div>}
                        </div>
                      </details>
                    ))}
                    {!items.length && <p className="p-empty">Nothing here.</p>}
                  </div>
                </section>

                <section className="p-sec" id="p-speed">
                  <h2>Speed &amp; what customers are asking</h2>
                  <div className="p-grid c2">
                    <div className="p-card">
                      <div style={{ fontWeight: 600 }}>Speed score: phone vs. computer</div>
                      <p className="sub">Google's speed test, out of 100. 90+ is good.</p>
                      <div style={{ display: "flex", justifyContent: "space-around", flexWrap: "wrap", gap: 12 }}>
                        <Gauge score={dash.speed?.mobile?.score} label="📱 Phone" />
                        <Gauge score={dash.speed?.desktop?.score} label="💻 Computer" />
                      </div>
                      {dash.speed?.mobile?.load_s && (
                        <p className="p-empty">On a phone, the main part of your homepage took <b>{dash.speed.mobile.load_s}</b> to appear in Google's test. Most visitors leave after about 3 seconds.</p>
                      )}
                      {dash.speed?.real_visitors?.load_s && (
                        <p className="p-empty">Real visitors on phones: <b>{dash.speed.real_visitors.load_s}</b> ({dash.speed.real_visitors.scope}).</p>
                      )}
                      {!dash.speed?.mobile && <p className="p-empty">The speed test didn't run on this check-up.</p>}
                    </div>
                    <div className="p-card" id="p-searches">
                      <div style={{ fontWeight: 600 }}>What customers search that you don't answer yet</div>
                      <p className="sub">Real Google searches and questions. Today these people find a competitor.</p>
                      {(dash.searches || []).map((q) => (
                        <div key={q.search} className="p-q"><span>🔎 {q.search}</span>
                          <span className="p-kicker">{q.measured ? `${q.monthly_searches?.toLocaleString()}/month` : ""}</span></div>
                      ))}
                      {!dash.searches?.length && <p className="p-empty">No new searches found this time.</p>}
                    </div>
                  </div>
                </section>

                <section className="p-sec" id="p-team">
                  <h2>Meet your AI team</h2>
                  <div className="p-grid c4">
                    {(dash.team || []).map((t) => (
                      <div key={t.name} className="p-card p-agent">
                        <div className="ic" aria-hidden>{t.icon}</div>
                        <div><div className="nm">{t.name}</div><div className="vd">{t.planned ? "Joining soon" : t.verdict}</div>
                          {!t.planned && t.pending ? <div className="p-kicker">{t.done} completed · {t.pending} pending</div> : null}</div>
                      </div>
                    ))}
                  </div>
                </section>

                <section className="p-sec" id="p-needs">
                  <h2>What we need from you</h2>
                  <div className="p-card">
                    {(dash.needs || []).map((n, i) => (
                      <div key={i} className="p-q"><span>🙋 {n.what}</span></div>
                    ))}
                    {!dash.needs?.length && <p className="p-empty">Nothing right now. We'll ask here when we need something.</p>}
                  </div>
                </section>
              </>
            )}

            <section className="p-sec" id="p-updates">
              <h2>Updates</h2>
              <p className="sub">What's been happening on your website: check-ups, fixes and notes from your SEO team.</p>
              <div className="p-card">
                {dash.updates.length ? (
                  <div className="p-feed">
                    {dash.updates.map((u) => (
                      <div key={u.id} className={`e ${u.kind}`}>
                        <div className="when">{fmtDate(u.at)}{u.author ? ` · ${u.author}` : ""}</div>
                        <div className="tt">{u.title}</div>
                        {u.body && <div className="bd">{u.body}</div>}
                      </div>
                    ))}
                  </div>
                ) : <p className="p-empty">No updates yet.</p>}
              </div>
            </section>
            <p className="p-foot">Prepared by {brand} SEO agents · SEO Inspector beta · The site health score is our own checklist, not a Google ranking · Speed numbers are Google lab tests; real visitors may differ.</p>
          </>
        )}
      </main>
    </div>
  );
}
