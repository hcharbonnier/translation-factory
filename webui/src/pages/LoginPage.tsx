import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../auth";
import { HelpNote } from "../help";
import { useI18n } from "../i18n";
import { Button, TextInput } from "../ui";

export function LoginPage() {
  const { user, loading, login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const { t } = useI18n();
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);

  if (!loading && user) {
    return <Navigate to="/" replace />;
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await login(username, password);
      const from = (location.state as { from?: string } | null)?.from ?? "/";
      navigate(from, { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : t("login.error"));
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-canvas p-4">
      <form
        onSubmit={(e) => void submit(e)}
        className="w-full max-w-sm rounded-card border border-line bg-surface p-8 shadow-card"
      >
        <div className="mb-6 flex items-center gap-2.5">
          <span className="flex size-9 items-center justify-center rounded-control bg-accent text-sm font-bold text-on-accent">
            tf
          </span>
          <div>
            <h1 className="text-base font-semibold tracking-tight text-ink">translation-factory</h1>
            <p className="text-xs text-ink-mute">{t("login.subtitle")}</p>
          </div>
        </div>

        <label className="mb-3.5 block text-xs font-medium text-ink-soft">
          {t("login.username")}
          <TextInput
            className="mt-1.5"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            autoFocus
          />
        </label>
        <label className="mb-4 block text-xs font-medium text-ink-soft">
          {t("login.password")}
          <TextInput
            type="password"
            className="mt-1.5"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
          />
        </label>

        {error && (
          <p
            role="alert"
            className="mb-3.5 rounded-control border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger"
          >
            {error}
          </p>
        )}

        <Button type="submit" variant="primary" size="lg" className="w-full">
          {t("login.submit")}
        </Button>

        <HelpNote tone="info" className="mt-5">
          <p>
            {t("login.first_use_intro")} <strong>admin</strong> / <strong>admin</strong>
            {t("login.first_use_outro")}
          </p>
        </HelpNote>
      </form>
    </div>
  );
}
