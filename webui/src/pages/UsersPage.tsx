import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api, type Role, type User } from "../api";

const ROLES: Role[] = ["admin", "editor", "reader"];

export function UsersPage() {
  const queryClient = useQueryClient();
  const users = useQuery({ queryKey: ["users"], queryFn: () => api<User[]>("/users") });

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<Role>("reader");
  const [error, setError] = useState<string | null>(null);

  const invalidate = () => queryClient.invalidateQueries({ queryKey: ["users"] });

  const create = useMutation({
    mutationFn: () =>
      api<User>("/users", {
        method: "POST",
        body: JSON.stringify({ username, password, role }),
      }),
    onSuccess: () => {
      setUsername("");
      setPassword("");
      setRole("reader");
      setError(null);
      void invalidate();
    },
    onError: (err) => setError(err instanceof Error ? err.message : "erreur"),
  });

  const update = useMutation({
    mutationFn: (input: { id: number; body: Partial<Pick<User, "role" | "is_active">> & { password?: string; must_change_password?: boolean } }) =>
      api<User>(`/users/${input.id}`, {
        method: "PATCH",
        body: JSON.stringify(input.body),
      }),
    onSuccess: () => void invalidate(),
    onError: (err) => setError(err instanceof Error ? err.message : "erreur"),
  });

  const remove = useMutation({
    mutationFn: (id: number) => api(`/users/${id}`, { method: "DELETE" }),
    onSuccess: () => void invalidate(),
    onError: (err) => setError(err instanceof Error ? err.message : "erreur"),
  });

  const revoke = useMutation({
    mutationFn: (id: number) =>
      api<{ revoked: number }>(`/users/${id}/revoke-sessions`, { method: "POST" }),
    onSuccess: () => void invalidate(),
    onError: (err) => setError(err instanceof Error ? err.message : "erreur"),
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }

  return (
    <section>
      <h1 className="mb-4 text-2xl font-semibold">Comptes</h1>

      <form onSubmit={submit} className="mb-6 flex flex-wrap items-end gap-3">
        <label className="text-sm">
          Utilisateur
          <input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            className="mt-1 block rounded border border-slate-300 dark:border-slate-700 px-2 py-1.5"
            required
            minLength={3}
          />
        </label>
        <label className="text-sm">
          Mot de passe
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="mt-1 block rounded border border-slate-300 dark:border-slate-700 px-2 py-1.5"
            required
            minLength={8}
          />
        </label>
        <label className="text-sm">
          Rôle
          <select
            value={role}
            onChange={(e) => setRole(e.target.value as Role)}
            className="mt-1 block rounded border border-slate-300 dark:border-slate-700 px-2 py-1.5"
          >
            {ROLES.map((r) => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
          </select>
        </label>
        <button
          type="submit"
          className="rounded bg-slate-900 dark:bg-slate-100 px-4 py-2 text-sm text-white dark:text-slate-900 hover:bg-slate-700 dark:hover:bg-white"
        >
          Créer
        </button>
        {error && <span className="text-sm text-red-700 dark:text-red-400">{error}</span>}
      </form>

      <table className="w-full border-collapse rounded bg-white dark:bg-slate-900 text-sm shadow">
        <thead>
          <tr className="border-b border-slate-200 dark:border-slate-800 text-left text-slate-500 dark:text-slate-400">
            <th className="p-3">Utilisateur</th>
            <th className="p-3">Rôle</th>
            <th className="p-3">Actif</th>
            <th className="p-3">Dernière connexion</th>
            <th className="p-3">Actions</th>
          </tr>
        </thead>
        <tbody>
          {users.data?.map((u) => (
            <tr key={u.id} className="border-b border-slate-100 dark:border-slate-800">
              <td className="p-3">
                {u.username}
                {u.must_change_password && (
                  <span className="ml-2 rounded bg-amber-100 dark:bg-amber-900 px-1.5 py-0.5 text-xs text-amber-800 dark:text-amber-300">
                    mot de passe à changer
                  </span>
                )}
              </td>
              <td className="p-3">
                <select
                  value={u.role}
                  onChange={(e) =>
                    update.mutate({ id: u.id, body: { role: e.target.value as Role } })
                  }
                  className="rounded border border-slate-300 dark:border-slate-700 px-1.5 py-1"
                >
                  {ROLES.map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </select>
              </td>
              <td className="p-3">
                <input
                  type="checkbox"
                  checked={u.is_active}
                  onChange={(e) =>
                    update.mutate({ id: u.id, body: { is_active: e.target.checked } })
                  }
                />
              </td>
              <td className="p-3 text-slate-500 dark:text-slate-400">
                {u.last_login_at ? new Date(u.last_login_at).toLocaleString("fr-FR") : "—"}
              </td>
              <td className="flex gap-2 p-3">
                <button
                  className="rounded border border-slate-300 dark:border-slate-700 px-2 py-1 hover:bg-slate-100 dark:hover:bg-slate-800"
                  onClick={() => revoke.mutate(u.id)}
                >
                  Révoquer les sessions
                </button>
                <button
                  className="rounded border border-slate-300 dark:border-slate-700 px-2 py-1 hover:bg-slate-100 dark:hover:bg-slate-800"
                  onClick={() => {
                    const password = window.prompt(
                      `Nouveau mot de passe pour ${u.username} (8 car. min)`,
                    );
                    if (password && password.length >= 8) {
                      update.mutate({
                        id: u.id,
                        body: { password, must_change_password: true },
                      });
                    }
                  }}
                >
                  Réinitialiser
                </button>
                <button
                  className="rounded border border-red-300 dark:border-red-800 px-2 py-1 text-red-700 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-950"
                  onClick={() => {
                    if (window.confirm(`Supprimer ${u.username} ?`)) {
                      remove.mutate(u.id);
                    }
                  }}
                >
                  Supprimer
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
