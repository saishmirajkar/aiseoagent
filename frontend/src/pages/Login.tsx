import { useState } from "react";
import { post } from "../api";

export default function Login({ configured, onDone }: { configured: boolean; onDone: () => void }) {
  const [email, setEmail] = useState("");
  const [pw, setPw] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr("");
    try {
      await post("/api/auth/login", email.trim() ? { email: email.trim(), password: pw } : { password: pw });
      onDone();
    } catch (ex: any) {
      setErr(ex.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="wrap narrow">
      <h1>Sign in</h1>
      <p className="beta-note"><b>SEO Inspector is in beta.</b> Findings are automated and some checks are still waiting for their data integrations.</p>
      {!configured && (
        <p className="error">ADMIN_PASSWORD is not set. Add it in Replit Secrets and restart the app.</p>
      )}
      <form onSubmit={submit} className="card stack">
        <label>
          E-mail
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoFocus autoComplete="username" />
        </label>
        <label>
          Password
          <input type="password" value={pw} onChange={(e) => setPw(e.target.value)} autoComplete="current-password" />
        </label>
        <button className="primary" disabled={busy || !pw}>{busy ? "Signing in…" : "Sign in"}</button>
        <p className="muted small">Admin: leave the e-mail empty and use the admin password.</p>
        {err && <p className="error">{err}</p>}
      </form>
    </div>
  );
}
