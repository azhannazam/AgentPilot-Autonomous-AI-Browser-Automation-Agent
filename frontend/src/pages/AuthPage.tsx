import { useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "../api/client";
import { ErrorBanner } from "../components/ErrorBanner";

/** First-run admin creation (mode="setup") or sign-in (mode="login"). */
export function AuthPage({ mode }: { mode: "setup" | "login" }) {
  const qc = useQueryClient();
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      if (mode === "setup") {
        await api("/setup/admin", {
          method: "POST",
          body: { username, display_name: displayName || username, password },
        });
      } else {
        await api("/auth/login", { method: "POST", body: { username, password } });
      }
      await qc.invalidateQueries();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not reach the server.");
    } finally {
      setBusy(false);
    }
  }

  const title = mode === "setup" ? "Create the administrator account" : "Sign in to AgentPilot";
  return (
    <main className="mx-auto mt-16 max-w-sm px-4">
      <h1 className="mb-6 text-2xl font-semibold">{title}</h1>
      <form onSubmit={submit} className="space-y-4">
        <label className="block">
          <span className="text-sm font-medium">Username</span>
          <input
            className="mt-1 w-full rounded border border-slate-300 px-3 py-2"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            required
          />
        </label>
        {mode === "setup" && (
          <label className="block">
            <span className="text-sm font-medium">Display name</span>
            <input
              className="mt-1 w-full rounded border border-slate-300 px-3 py-2"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
            />
          </label>
        )}
        <label className="block">
          <span className="text-sm font-medium">Password</span>
          <input
            type="password"
            className="mt-1 w-full rounded border border-slate-300 px-3 py-2"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete={mode === "setup" ? "new-password" : "current-password"}
            minLength={mode === "setup" ? 10 : 1}
            aria-describedby={mode === "setup" ? "password-hint" : undefined}
            required
          />
        </label>
        {mode === "setup" && (
          <p id="password-hint" className="-mt-3 text-xs text-slate-600">
            At least 10 characters.
          </p>
        )}
        {error && <ErrorBanner message={error} />}
        <button
          type="submit"
          disabled={busy}
          className="w-full rounded bg-blue-800 px-4 py-3 font-medium text-white disabled:opacity-60"
        >
          {busy ? "Please wait…" : mode === "setup" ? "Create account" : "Sign in"}
        </button>
      </form>
    </main>
  );
}
