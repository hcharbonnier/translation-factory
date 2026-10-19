import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../auth";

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
    <div className="flex min-h-screen items-center justify-center bg-slate-100 dark:bg-slate-950">
      <form
        onSubmit={(e) => void submit(e)}
        className="w-80 rounded-lg bg-white dark:bg-slate-900 p-8 shadow"
      >
        <h1 className="mb-6 text-xl font-semibold">translation-factory</h1>
        <label className="mb-3 block text-sm">
          Utilisateur
          <input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            className="mt-1 w-full rounded border border-slate-300 dark:border-slate-700 px-2 py-1.5"
          />
        </label>
        <label className="mb-4 block text-sm">
          Mot de passe
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
            className="mt-1 w-full rounded border border-slate-300 dark:border-slate-700 px-2 py-1.5"
          />
        </label>
        {error && <p className="mb-3 text-sm text-red-700 dark:text-red-400">{error}</p>}
        <button
          type="submit"
          className="w-full rounded bg-slate-900 dark:bg-slate-100 py-2 text-white dark:text-slate-900 hover:bg-slate-700 dark:hover:bg-white"
        >
          Se connecter
        </button>
      </form>
    </div>
  );
}
