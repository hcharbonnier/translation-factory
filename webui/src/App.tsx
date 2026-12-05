import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import type { ReactNode } from "react";
import { useAuth } from "./auth";
import { AppShell } from "./components/AppShell";
import { AnalyticsPage } from "./pages/AnalyticsPage";
import { BiblePage } from "./pages/BiblePage";
import { BibleEntityPage } from "./pages/BibleEntityPage";
import { DashboardPage } from "./pages/DashboardPage";
import { AuditPage } from "./pages/AuditPage";
import { EvaluationPage } from "./pages/EvaluationPage";
import { ExportPage } from "./pages/ExportPage";
import { ImportPage } from "./pages/ImportPage";
import { LoginPage } from "./pages/LoginPage";
import { ModelsPage } from "./pages/ModelsPage";
import { ProvenancePage } from "./pages/ProvenancePage";
import { ReviewPage } from "./pages/ReviewPage";
import { SystemPage } from "./pages/SystemPage";
import { UsersPage } from "./pages/UsersPage";
import { WorkPage } from "./pages/WorkPage";
import { GuidePage } from "./pages/GuidePage";
import { HelpNote } from "./help";
import { useI18n } from "./i18n";

function RequireAuth({ children }: { children: ReactNode }) {
  const { user, loading } = useAuth();
  const location = useLocation();
  if (loading) {
    return <p className="p-8 text-sm text-ink-mute">Chargement…</p>;
  }
  if (!user) {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }
  return <AppShell>{children}</AppShell>;
}

function RequireRole({ role, children }: { role: "admin" | "editor"; children: ReactNode }) {
  const { hasRole } = useAuth();
  const { t, label } = useI18n();
  if (!hasRole(role)) {
    return (
      <div className="p-8">
        <HelpNote tone="warning" title={t("error.insufficient_rights.title")}>
          <p>
            {t("error.insufficient_rights.body", {
              role: label(role === "admin" ? "role.admin" : "role.editor"),
            })}
          </p>
        </HelpNote>
      </div>
    );  }
  return <>{children}</>;
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route
        path="/"
        element={
          <RequireAuth>
            <DashboardPage />
          </RequireAuth>
        }
      />
      <Route
        path="/import"
        element={
          <RequireAuth>
            <RequireRole role="editor">
              <ImportPage />
            </RequireRole>
          </RequireAuth>
        }
      />
      <Route
        path="/system"
        element={
          <RequireAuth>
            <SystemPage />
          </RequireAuth>
        }
      />
      <Route
        path="/analytics"
        element={
          <RequireAuth>
            <AnalyticsPage />
          </RequireAuth>
        }
      />
      <Route
        path="/models"
        element={
          <RequireAuth>
            <ModelsPage />
          </RequireAuth>
        }
      />
      <Route
        path="/guide"
        element={
          <RequireAuth>
            <GuidePage />
          </RequireAuth>
        }
      />
      <Route
        path="/works/:workId"
        element={
          <RequireAuth>
            <WorkPage />
          </RequireAuth>
        }
      />
      <Route
        path="/works/:workId/eval"
        element={
          <RequireAuth>
            <EvaluationPage />
          </RequireAuth>
        }
      />
      <Route
        path="/works/:workId/provenance"
        element={
          <RequireAuth>
            <ProvenancePage />
          </RequireAuth>
        }
      />
      <Route
        path="/works/:workId/bible"
        element={
          <RequireAuth>
            <BiblePage />
          </RequireAuth>
        }
      />
      <Route
        path="/works/:workId/bible/:entityId"
        element={
          <RequireAuth>
            <BibleEntityPage />
          </RequireAuth>
        }
      />
      <Route
        path="/works/:workId/review"
        element={
          <RequireAuth>
            <ReviewPage />
          </RequireAuth>
        }
      />
      <Route
        path="/works/:workId/audit"
        element={
          <RequireAuth>
            <AuditPage />
          </RequireAuth>
        }
      />
      <Route
        path="/works/:workId/export"
        element={
          <RequireAuth>
            <ExportPage />
          </RequireAuth>
        }
      />
      <Route
        path="/users"
        element={
          <RequireAuth>
            <RequireRole role="admin">
              <UsersPage />
            </RequireRole>
          </RequireAuth>
        }
      />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
