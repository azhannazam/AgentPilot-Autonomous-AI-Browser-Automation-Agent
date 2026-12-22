import { useQueryClient } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { api } from "./api/client";
import { AppShell } from "./components/AppShell";
import { ErrorBanner } from "./components/ErrorBanner";
import { useMe, useSetupStatus } from "./hooks/useAuth";
import { ApprovalPage, ApprovalsPage } from "./pages/ApprovalsPage";
import { AuditPage } from "./pages/AuditPage";
import { AuthPage } from "./pages/AuthPage";
import { EvaluationPage } from "./pages/EvaluationPage";
import { MorePage } from "./pages/MorePage";
import { NewTaskPage } from "./pages/NewTaskPage";
import { ReportPage } from "./pages/ReportPage";
import { RunDetailPage } from "./pages/RunDetailPage";
import { RunsPage } from "./pages/RunsPage";
import { SettingsPage } from "./pages/SettingsPage";

export function App() {
  const setup = useSetupStatus();
  const me = useMe();
  const qc = useQueryClient();

  if (setup.isLoading || me.isLoading) return <p className="p-6">Loading…</p>;
  if (setup.isError || me.isError)
    return (
      <div className="p-6">
        <ErrorBanner message="The AgentPilot backend is not reachable." />
      </div>
    );
  if (setup.data?.needs_setup) return <AuthPage mode="setup" />;
  if (!me.data) return <AuthPage mode="login" />;

  const user = me.data;
  async function logout() {
    await api("/auth/logout", { method: "POST" });
    await qc.invalidateQueries();
  }

  return (
    <BrowserRouter>
      <AppShell user={user} onLogout={logout}>
        <Routes>
          <Route path="/" element={<NewTaskPage user={user} />} />
          <Route path="/runs" element={<RunsPage user={user} />} />
          <Route path="/runs/:id" element={<RunDetailPage user={user} />} />
          <Route path="/runs/:id/report" element={<ReportPage />} />
          <Route path="/approvals" element={<ApprovalsPage />} />
          <Route path="/approvals/:id" element={<ApprovalPage user={user} />} />
          <Route path="/evaluation" element={<EvaluationPage user={user} />} />
          <Route path="/audit" element={<AuditPage user={user} />} />
          <Route path="/settings" element={<SettingsPage user={user} />} />
          <Route path="/more" element={<MorePage user={user} onLogout={logout} />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </AppShell>
    </BrowserRouter>
  );
}
