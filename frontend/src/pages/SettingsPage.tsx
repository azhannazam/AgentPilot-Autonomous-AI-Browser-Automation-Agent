import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useEffect, useState } from "react";
import { api } from "../api/client";
import { ErrorBanner } from "../components/ErrorBanner";
import type { AdminSettings, AllowedDomain, Credential, Health, Role, ToolInfo, User } from "../types/api";

/** Admin settings (spec 2.10, 8.2): allow-list, credentials, limits, sensitive rules, users, model, tools. */

const input = "w-full rounded border border-slate-400 px-2 py-1";
const btn =
  "rounded border border-slate-400 bg-white px-3 py-1 text-sm hover:bg-slate-100 disabled:opacity-50";
const primary =
  "rounded bg-blue-700 px-3 py-1 text-sm font-semibold text-white hover:bg-blue-800 disabled:opacity-50";
const danger = "rounded border border-red-700 px-2 py-0.5 text-sm text-red-800 hover:bg-red-50";

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="rounded border bg-white p-4">
      <h2 id={id} className="mb-3 text-lg font-semibold">
        {title}
      </h2>
      {children}
    </section>
  );
}

function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : "Something went wrong.";
}

function Saved({ show }: { show: boolean }) {
  return show ? (
    <span role="status" className="text-sm text-green-800">
      ✓ Saved
    </span>
  ) : null;
}

// ------------------------------------------------------------------ allow-list
function AllowList() {
  const qc = useQueryClient();
  const list = useQuery({
    queryKey: ["allowed-domains"],
    queryFn: () => api<AllowedDomain[]>("/allowed-domains"),
  });
  const [pattern, setPattern] = useState("");
  const [note, setNote] = useState("");
  const add = useMutation({
    mutationFn: () =>
      api("/allowed-domains", { method: "POST", body: { host_pattern: pattern, note: note || null } }),
    onSuccess: () => {
      setPattern("");
      setNote("");
      qc.invalidateQueries({ queryKey: ["allowed-domains"] });
    },
  });
  const remove = useMutation({
    mutationFn: (id: number) => api(`/allowed-domains/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["allowed-domains"] }),
  });
  function submit(e: FormEvent) {
    e.preventDefault();
    add.mutate();
  }
  return (
    <Section id="s-allow" title="Allowed domains">
      <p className="mb-2 text-sm text-slate-600">
        The agent may only open pages on these hosts. Use <code>host[:port]</code> or <code>*.domain</code>.
        Changes apply to runs created afterwards.
      </p>
      {list.isLoading && <p>Loading…</p>}
      {list.isError && <ErrorBanner message={errMsg(list.error)} />}
      {list.data?.length === 0 && <p className="text-sm">No domains yet: the agent cannot open any page.</p>}
      <ul className="mb-3 divide-y">
        {list.data?.map((d) => (
          <li key={d.id} className="flex flex-wrap items-center gap-2 py-1">
            <code className="font-semibold">{d.host_pattern}</code>
            {d.note && <span className="text-sm text-slate-600">— {d.note}</span>}
            <button
              className={`${danger} ml-auto`}
              aria-label={`Remove ${d.host_pattern}`}
              onClick={() => {
                if (window.confirm(`Remove ${d.host_pattern} from the allow-list?`)) remove.mutate(d.id);
              }}
            >
              Remove
            </button>
          </li>
        ))}
      </ul>
      {remove.isError && <ErrorBanner message={errMsg(remove.error)} />}
      <form onSubmit={submit} className="flex flex-wrap items-end gap-2">
        <label className="text-sm">
          Host pattern
          <input className={input} value={pattern} onChange={(e) => setPattern(e.target.value)} required />
        </label>
        <label className="text-sm">
          Note (optional)
          <input className={input} value={note} onChange={(e) => setNote(e.target.value)} />
        </label>
        <button className={primary} disabled={add.isPending || !pattern.trim()}>
          Add domain
        </button>
      </form>
      {add.isError && (
        <div className="mt-2">
          <ErrorBanner message={errMsg(add.error)} />
        </div>
      )}
    </Section>
  );
}

// ------------------------------------------------------------------ credentials
function CredentialForm({ existing, onDone }: { existing?: Credential; onDone: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState(existing?.name ?? "");
  const [host, setHost] = useState(existing?.host_pattern ?? "");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [note, setNote] = useState(existing?.note ?? "");
  const save = useMutation({
    mutationFn: () => {
      if (existing) {
        const body: Record<string, unknown> = { host_pattern: host, note: note || null };
        if (username) body.username = username; // write-only: blank keeps the stored value
        if (password) body.password = password;
        return api(`/credentials/${existing.id}`, { method: "PUT", body });
      }
      return api("/credentials", {
        method: "POST",
        body: { name, host_pattern: host, username, password, note: note || null },
      });
    },
    onSuccess: () => {
      setUsername("");
      setPassword("");
      qc.invalidateQueries({ queryKey: ["credentials"] });
      onDone();
    },
  });
  const keep = existing ? " (leave blank to keep)" : "";
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
      className="grid gap-2 rounded border border-slate-300 p-3 sm:grid-cols-2"
      aria-label={existing ? `Edit ${existing.name}` : "New credential set"}
    >
      <label className="text-sm">
        Name
        <input
          className={input}
          value={name}
          onChange={(e) => setName(e.target.value)}
          disabled={!!existing}
          pattern="[A-Za-z0-9_\-]+"
          title="Letters, digits, _ and - only"
          required
        />
      </label>
      <label className="text-sm">
        Host pattern
        <input className={input} value={host} onChange={(e) => setHost(e.target.value)} required />
      </label>
      <label className="text-sm">
        Username{keep}
        <input
          className={input}
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          autoComplete="off"
          required={!existing}
        />
      </label>
      <label className="text-sm">
        Password{keep}
        <input
          className={input}
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          autoComplete="new-password"
          required={!existing}
        />
      </label>
      <label className="text-sm sm:col-span-2">
        Note (optional)
        <input className={input} value={note} onChange={(e) => setNote(e.target.value)} />
      </label>
      <div className="flex gap-2 sm:col-span-2">
        <button className={primary} disabled={save.isPending}>
          {existing ? "Save changes" : "Add credential set"}
        </button>
        <button type="button" className={btn} onClick={onDone}>
          Cancel
        </button>
      </div>
      {save.isError && (
        <div className="sm:col-span-2">
          <ErrorBanner message={errMsg(save.error)} />
        </div>
      )}
    </form>
  );
}

function Credentials() {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["credentials"], queryFn: () => api<Credential[]>("/credentials") });
  const [editing, setEditing] = useState<number | "new" | null>(null);
  const remove = useMutation({
    mutationFn: (id: number) => api(`/credentials/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["credentials"] }),
  });
  return (
    <Section id="s-creds" title="Credentials">
      <p className="mb-2 text-sm text-slate-600">
        Stored encrypted. Usernames and passwords are never shown again; the model only sees placeholders such
        as <code>{"{{cred:demo.password}}"}</code>.
      </p>
      {list.isLoading && <p>Loading…</p>}
      {list.isError && <ErrorBanner message={errMsg(list.error)} />}
      {list.data?.length === 0 && <p className="text-sm">No credential sets.</p>}
      <ul className="mb-3 divide-y">
        {list.data?.map((c) => (
          <li key={c.id} className="py-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold">{c.name}</span>
              <code className="text-sm">{c.host_pattern}</code>
              {c.note && <span className="text-sm text-slate-600">— {c.note}</span>}
              <span className="ml-auto flex gap-2">
                <button className={btn} aria-label={`Edit ${c.name}`} onClick={() => setEditing(c.id)}>
                  Edit
                </button>
                <button
                  className={danger}
                  aria-label={`Delete ${c.name}`}
                  onClick={() => {
                    if (window.confirm(`Delete the credential set "${c.name}"?`)) remove.mutate(c.id);
                  }}
                >
                  Delete
                </button>
              </span>
            </div>
            {editing === c.id && (
              <div className="mt-2">
                <CredentialForm existing={c} onDone={() => setEditing(null)} />
              </div>
            )}
          </li>
        ))}
      </ul>
      {remove.isError && <ErrorBanner message={errMsg(remove.error)} />}
      {editing === "new" ? (
        <CredentialForm onDone={() => setEditing(null)} />
      ) : (
        <button className={primary} onClick={() => setEditing("new")}>
          New credential set
        </button>
      )}
    </Section>
  );
}

// ------------------------------------------------------------------ limits and rules
const LIMITS: { key: keyof AdminSettings; label: string; min: number; max: number }[] = [
  { key: "max_actions_per_run", label: "Max actions per run", min: 1, max: 500 },
  { key: "max_llm_calls_per_run", label: "Max model calls per run", min: 1, max: 1000 },
  { key: "max_run_seconds", label: "Max run time (seconds)", min: 30, max: 86400 },
  { key: "action_timeout_ms", label: "Action timeout (ms)", min: 1000, max: 120000 },
  { key: "navigation_timeout_ms", label: "Navigation timeout (ms)", min: 1000, max: 300000 },
  { key: "max_retries_per_action", label: "Retries per action", min: 0, max: 5 },
  { key: "max_alternatives_per_step", label: "Alternatives per step", min: 0, max: 5 },
  { key: "max_replans_per_run", label: "Replans per run", min: 0, max: 10 },
  { key: "loop_repeat_threshold", label: "Loop repeat threshold", min: 2, max: 10 },
  { key: "approval_timeout_seconds", label: "Approval timeout (seconds)", min: 30, max: 86400 },
  { key: "observation_token_budget", label: "Observation token budget", min: 500, max: 16000 },
  { key: "run_retention_days", label: "Delete finished runs after (days, 0 = keep)", min: 0, max: 3650 },
];

const SWITCHES: { key: keyof AdminSettings; label: string }[] = [
  { key: "screenshot_every_action", label: "Screenshot after every action" },
  { key: "record_trace", label: "Record a Playwright trace" },
  { key: "approve_credentials_once_per_run", label: "Approve credential entry once per run" },
  { key: "download_sensitive_on_demo_host", label: "Ask before downloads on the demo site" },
  { key: "auto_complete_steps", label: "Complete a step as soon as its check passes" },
];

const RULE_LABELS: Record<string, string> = {
  CREDENTIAL_ENTRY: "Typing a stored password",
  DESTRUCTIVE_KEYWORD: "Buttons or links with a sensitive keyword",
  FORM_SUBMIT: "Submitting a form that changes data",
  DIALOG_ACCEPT: "Accepting a confirm dialog",
  DOWNLOAD: "Downloading a file",
  MODEL_FLAGGED: "Actions the model marks as sensitive",
  FIRST_VISIT_NEW_HOST: "First visit to another allowed host",
};

function LimitsAndRules() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["settings"], queryFn: () => api<AdminSettings>("/settings") });
  const [draft, setDraft] = useState<AdminSettings | null>(null);
  const [keywords, setKeywords] = useState("");
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    if (q.data) {
      setDraft(q.data);
      setKeywords(q.data.sensitive_keywords.join("\n"));
    }
  }, [q.data]);
  const save = useMutation({
    mutationFn: (body: Partial<AdminSettings>) => api<AdminSettings>("/settings", { method: "PUT", body }),
    onSuccess: (data) => {
      qc.setQueryData(["settings"], data);
      setSaved(true);
    },
  });
  if (q.isLoading || !draft)
    return (
      <Section id="s-limits" title="Limits and safety rules">
        {q.isError ? <ErrorBanner message={errMsg(q.error)} /> : <p>Loading…</p>}
      </Section>
    );

  function set<K extends keyof AdminSettings>(key: K, value: AdminSettings[K]) {
    setSaved(false);
    setDraft((d) => (d ? { ...d, [key]: value } : d));
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!draft) return;
    const words = keywords
      .split("\n")
      .map((w) => w.trim())
      .filter(Boolean);
    save.mutate({ ...draft, sensitive_keywords: words });
  }
  return (
    <Section id="s-limits" title="Limits and safety rules">
      <form onSubmit={submit} className="space-y-4">
        <p className="text-sm text-slate-600">New values apply to runs created afterwards.</p>
        <fieldset className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          <legend className="mb-1 font-semibold">Limits</legend>
          {LIMITS.map((l) => (
            <label key={l.key} className="text-sm">
              {l.label}
              <input
                className={input}
                type="number"
                min={l.min}
                max={l.max}
                required
                value={String(draft[l.key])}
                onChange={(e) => set(l.key, Number(e.target.value) as never)}
              />
            </label>
          ))}
        </fieldset>
        <fieldset className="space-y-1">
          <legend className="mb-1 font-semibold">Ask for approval before</legend>
          {Object.keys(draft.sensitive_rules).map((rule) => (
            <label key={rule} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={draft.sensitive_rules[rule]}
                onChange={(e) =>
                  set("sensitive_rules", { ...draft.sensitive_rules, [rule]: e.target.checked })
                }
              />
              {RULE_LABELS[rule] ?? rule}{" "}
              <code className="text-xs text-slate-500 [overflow-wrap:break-word]">{rule}</code>
            </label>
          ))}
        </fieldset>
        <label className="block text-sm">
          <span className="font-semibold">Sensitive keywords</span> (one per line)
          <textarea
            className={`${input} h-32 font-mono`}
            value={keywords}
            onChange={(e) => {
              setSaved(false);
              setKeywords(e.target.value);
            }}
          />
        </label>
        <fieldset className="space-y-1">
          <legend className="mb-1 font-semibold">Behaviour</legend>
          {SWITCHES.map((s) => (
            <label key={s.key} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={Boolean(draft[s.key])}
                onChange={(e) => set(s.key, e.target.checked as never)}
              />
              {s.label}
            </label>
          ))}
        </fieldset>
        <div className="flex items-center gap-3">
          <button className={primary} disabled={save.isPending}>
            Save settings
          </button>
          <Saved show={saved} />
        </div>
        {save.isError && <ErrorBanner message={errMsg(save.error)} />}
      </form>
    </Section>
  );
}

// ------------------------------------------------------------------ users
function Users({ me }: { me: User }) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["users"], queryFn: () => api<User[]>("/users") });
  const [form, setForm] = useState({
    username: "",
    display_name: "",
    password: "",
    role: "operator" as Role,
  });
  const create = useMutation({
    mutationFn: () => api("/users", { method: "POST", body: form }),
    onSuccess: () => {
      setForm({ username: "", display_name: "", password: "", role: "operator" });
      qc.invalidateQueries({ queryKey: ["users"] });
    },
  });
  const patch = useMutation({
    mutationFn: ({ id, body }: { id: number; body: Partial<User> }) =>
      api(`/users/${id}`, { method: "PATCH", body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["users"] }),
  });
  return (
    <Section id="s-users" title="Users">
      {list.isLoading && <p>Loading…</p>}
      {list.isError && <ErrorBanner message={errMsg(list.error)} />}
      <div className="mb-3 overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b">
              <th className="py-1 pr-2">User</th>
              <th className="py-1 pr-2">Role</th>
              <th className="py-1 pr-2">Active</th>
            </tr>
          </thead>
          <tbody>
            {list.data?.map((u) => (
              <tr key={u.id} className="border-b">
                <td className="py-1 pr-2">
                  {u.display_name} <span className="text-slate-500">({u.username})</span>
                </td>
                <td className="py-1 pr-2">
                  <select
                    aria-label={`Role of ${u.username}`}
                    className="rounded border border-slate-400 px-1"
                    value={u.role}
                    disabled={u.id === me.id}
                    onChange={(e) => patch.mutate({ id: u.id, body: { role: e.target.value as Role } })}
                  >
                    <option value="admin">admin</option>
                    <option value="operator">operator</option>
                    <option value="viewer">viewer</option>
                  </select>
                </td>
                <td className="py-1 pr-2">
                  <input
                    type="checkbox"
                    aria-label={`${u.username} is active`}
                    checked={u.is_active}
                    disabled={u.id === me.id}
                    onChange={(e) => patch.mutate({ id: u.id, body: { is_active: e.target.checked } })}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {patch.isError && <ErrorBanner message={errMsg(patch.error)} />}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate();
        }}
        className="grid gap-2 sm:grid-cols-2"
        aria-label="New user"
      >
        <label className="text-sm">
          Username
          <input
            className={input}
            value={form.username}
            required
            minLength={3}
            onChange={(e) => setForm({ ...form, username: e.target.value })}
          />
        </label>
        <label className="text-sm">
          Display name
          <input
            className={input}
            value={form.display_name}
            required
            onChange={(e) => setForm({ ...form, display_name: e.target.value })}
          />
        </label>
        <label className="text-sm">
          Password (at least 10 characters)
          <input
            className={input}
            type="password"
            autoComplete="new-password"
            value={form.password}
            required
            minLength={10}
            onChange={(e) => setForm({ ...form, password: e.target.value })}
          />
        </label>
        <label className="text-sm">
          Role
          <select
            className={input}
            value={form.role}
            onChange={(e) => setForm({ ...form, role: e.target.value as Role })}
          >
            <option value="operator">operator</option>
            <option value="viewer">viewer</option>
            <option value="admin">admin</option>
          </select>
        </label>
        <div className="sm:col-span-2">
          <button className={primary} disabled={create.isPending}>
            Add user
          </button>
        </div>
        {create.isError && (
          <div className="sm:col-span-2">
            <ErrorBanner message={errMsg(create.error)} />
          </div>
        )}
      </form>
    </Section>
  );
}

// ------------------------------------------------------------------ model and tools (read-only)
function ModelAndTools() {
  const health = useQuery({ queryKey: ["health"], queryFn: () => api<Health>("/health") });
  const tools = useQuery({ queryKey: ["tools"], queryFn: () => api<ToolInfo[]>("/tools") });
  return (
    <Section id="s-model" title="Model and tools">
      <p className="text-sm">
        Model: <code className="font-semibold">{health.data?.model ?? "…"}</code>{" "}
        <span className="text-slate-600">
          (set with the OLLAMA_MODEL environment variable; restart to change)
        </span>
      </p>
      {tools.isError && <ErrorBanner message={errMsg(tools.error)} />}
      <details className="mt-2">
        <summary className="cursor-pointer text-sm font-semibold">
          Tool registry ({tools.data?.length ?? "…"} tools)
        </summary>
        <ul className="mt-2 space-y-2">
          {tools.data?.map((t) => (
            <li key={t.name} className="text-sm">
              <code className="font-semibold">{t.name}</code>
              {t.sensitivity_hint && (
                <span className="ml-2 rounded bg-amber-100 px-1 text-xs text-amber-900">
                  {t.sensitivity_hint}
                </span>
              )}
              <p className="text-slate-700">{t.description}</p>
            </li>
          ))}
        </ul>
      </details>
    </Section>
  );
}

export function SettingsPage({ user }: { user: User }) {
  if (user.role !== "admin") return <ErrorBanner message="Only administrators can change settings." />;
  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <h1 className="text-xl font-semibold">Settings</h1>
      <AllowList />
      <Credentials />
      <LimitsAndRules />
      <Users me={user} />
      <ModelAndTools />
    </div>
  );
}
