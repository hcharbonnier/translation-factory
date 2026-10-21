import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../auth";
import { HelpNote } from "../help";

export function LoginPage() {
  const { user, loading, login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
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
      setError(err instanceof Error ? err.message : "échec de connexion");
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-100 dark:bg-slate-950 p-4">
      <form
        onSubmit={(e) => void submit(e)}
        className="w-96 rounded-lg bg-white p-8 shadow dark:bg-slate-900"
      >
        <h1 className="mb-1 text-xl font-semibold">translation-factory</h1>
        <p className="mb-6 text-sm text-slate-500 dark:text-slate-400">
          Espace de traduction : importez un livre, suivez sa traduction, relisez et exportez.
        </p>
        <label className="mb-3 block text-sm">
          Identifiant
          <input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5 dark:border-slate-700"
          />
        </label>
        <label className="mb-4 block text-sm">
          Mot de passe
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
            className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5 dark:border-slate-700"
          />
        </label>
        {error && (
          <p className="mb-3 rounded bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-950 dark:text-red-400">
            {error}
          </p>
        )}
        <button
          type="submit"
          className="w-full rounded bg-slate-900 py-2 text-white hover:bg-slate-700 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white"
        >
          Se connecter
        </button>
        <HelpNote tone="info" className="mt-4">
          <p>
            Première utilisation ? Le compte par défaut est <strong>admin</strong> /{" "}
            <strong>admin</strong>. L'application vous demandera de changer ce mot de passe
            juste après la connexion.
          </p>
        </HelpNote>
      </form>
    </div>
  );
}
