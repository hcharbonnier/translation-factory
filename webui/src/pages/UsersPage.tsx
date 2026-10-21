import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api, type Role, type User } from "../api";
import { HelpField, HelpNote, HelpTip, useConfirm, usePrompt } from "../help";
import { useI18n } from "../i18n";

const ROLES: Role[] = ["admin", "editor", "reader"];

const ROLE_TOPIC: Record<Role, string> = {
  admin: "role.admin",
  editor: "role.editor",
  reader: "role.reader",
};

export function UsersPage() {
  const queryClient = useQueryClient();
  const { t, label } = useI18n();
  const confirm = useConfirm();
  const prompt = usePrompt();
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
    onError: (err) => setError(err instanceof Error ? err.message : t("users.error")),
  });

  const update = useMutation({
    mutationFn: (input: { id: number; body: Partial<Pick<User, "role" | "is_active">> & { password?: string; must_change_password?: boolean } }) =>
      api<User>(`/users/${input.id}`, {
        method: "PATCH",
        body: JSON.stringify(input.body),
      }),
    onSuccess: () => void invalidate(),
    onError: (err) => setError(err instanceof Error ? err.message : t("users.error")),
  });

  const remove = useMutation({
    mutationFn: (id: number) => api(`/users/${id}`, { method: "DELETE" }),
    onSuccess: () => void invalidate(),
    onError: (err) => setError(err instanceof Error ? err.message : t("users.error")),
  });

  const revoke = useMutation({
    mutationFn: (id: number) =>
      api<{ revoked: number }>(`/users/${id}/revoke-sessions`, { method: "POST" }),
    onSuccess: () => void invalidate(),
    onError: (err) => setError(err instanceof Error ? err.message : t("users.error")),
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }

  async function removeUser(user: User) {
    const ok = await confirm({
      title: t("users.confirm.delete_title", { username: user.username }),
      message: t("users.confirm.delete_message"),
      topic: "users.intro",
      consequences: [
        t("users.confirm.delete_consequence_1"),
        t("users.confirm.delete_consequence_2"),
        t("users.confirm.delete_consequence_3"),
      ],
      confirmLabel: t("users.confirm.delete_button"),
      danger: true,
    });
    if (ok) {
      remove.mutate(user.id);
    }
  }

  async function resetPassword(user: User) {
    const value = await prompt({
      title: t("users.prompt.new_password_title", { username: user.username }),
      message: t("users.prompt.new_password_message"),
      label: t("users.prompt.new_password_label"),
      placeholder: t("users.prompt.new_password_placeholder"),
      confirmLabel: t("users.prompt.new_password_button"),
      topic: "users.reset",
      validate: (v) =>
        v.length >= 8 ? null : t("users.prompt.password_too_short"),
    });
    if (value) {
      update.mutate({ id: user.id, body: { password: value, must_change_password: true } });
    }
  }

  async function revokeSessions(user: User) {
    const ok = await confirm({
      title: t("users.confirm.revoke_title", { username: user.username }),
      message: t("users.confirm.revoke_message"),
      topic: "users.revoke",
      confirmLabel: t("users.confirm.revoke_button"),
    });
    if (ok) {
      revoke.mutate(user.id);
    }
  }

  return (
    <section>
      <h1 className="mb-4 text-2xl font-semibold">{t("users.title")}</h1>

      <HelpNote topic="users.intro" className="mb-4">
        <p>{t("users.intro")}</p>
      </HelpNote>

      <form onSubmit={submit} className="mb-6 flex flex-wrap items-end gap-3">
        <HelpField
          topic="users.intro"
          label={t("users.field.username.label")}
          hint={t("users.field.username.hint")}
        >
          <input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            className="mt-1 block w-40 rounded border border-slate-300 px-2 py-1.5 dark:border-slate-700"
            required
            minLength={3}
          />
        </HelpField>
        <HelpField
          topic="users.reset"
          label={t("users.field.password.label")}
          hint={t("users.field.password.hint")}
        >
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="mt-1 block w-40 rounded border border-slate-300 px-2 py-1.5 dark:border-slate-700"
            required
            minLength={8}
          />
        </HelpField>
        <HelpField
          topic="roles"
          label={t("users.field.role.label")}
          hint={t("users.field.role.hint")}
        >
          <select
            value={role}
            onChange={(e) => setRole(e.target.value as Role)}
            className="mt-1 block w-44 rounded border border-slate-300 px-2 py-1.5 dark:border-slate-700"
          >
            {ROLES.map((r) => (
              <option key={r} value={r}>
                {label(`role.${r}`)}
              </option>
            ))}
          </select>
        </HelpField>
        <button
          type="submit"
          className="rounded bg-slate-900 px-4 py-2 text-sm text-white hover:bg-slate-700 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white"
        >
          {t("users.btn.create")}
        </button>
        {error && <span className="text-sm text-red-700 dark:text-red-400">{error}</span>}
      </form>

      <div className="overflow-x-auto">
        <table className="w-full border-collapse rounded bg-white text-sm shadow dark:bg-slate-900">
          <thead>
            <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
              <th className="p-3">{t("users.col.username")}</th>
              <th className="p-3">
                {t("users.col.role")}
                <HelpTip topic="roles" />
              </th>
              <th className="p-3">
                {t("users.col.active")}
                <HelpTip topic="users.intro" />
              </th>
              <th className="p-3">{t("users.col.last_login")}</th>
              <th className="p-3">{t("users.col.actions")}</th>
            </tr>
          </thead>
          <tbody>
            {users.data?.map((u) => (
              <tr key={u.id} className="border-b border-slate-100 dark:border-slate-800">
                <td className="p-3">
                  {u.username}
                  {u.must_change_password && (
                    <span className="ml-2 rounded bg-amber-100 px-1.5 py-0.5 text-xs text-amber-800 dark:bg-amber-900 dark:text-amber-300">
                      {t("users.badge.must_change_password")}
                    </span>
                  )}
                </td>
                <td className="p-3">
                  <select
                    value={u.role}
                    onChange={(e) =>
                      update.mutate({ id: u.id, body: { role: e.target.value as Role } })
                    }
                    className="rounded border border-slate-300 px-1.5 py-1 dark:border-slate-700"
                  >
                    {ROLES.map((r) => (
                      <option key={r} value={r}>
                        {label(`role.${r}`)}
                      </option>
                    ))}
                  </select>
                  <HelpTip topic={ROLE_TOPIC[u.role]} />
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
                <td className="flex flex-wrap gap-2 p-3">
                  <button
                    className="rounded border border-slate-300 px-2 py-1 hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
                    onClick={() => void revokeSessions(u)}
                  >
                    {t("users.btn.revoke_sessions")}
                    <HelpTip topic="users.revoke" />
                  </button>
                  <button
                    className="rounded border border-slate-300 px-2 py-1 hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
                    onClick={() => void resetPassword(u)}
                  >
                    {t("users.btn.reset_password")}
                    <HelpTip topic="users.reset" />
                  </button>
                  <button
                    className="rounded border border-red-300 px-2 py-1 text-red-700 hover:bg-red-50 dark:border-red-800 dark:text-red-400 dark:hover:bg-red-950"
                    onClick={() => void removeUser(u)}
                  >
                    {t("users.btn.delete")}
                    <HelpTip topic="users.intro" />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
