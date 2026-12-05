/** Administration des comptes (admin) : création, rôles, sessions, suppression. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api, type AuditEntry, type Role, type User } from "../api";
import { useAuth } from "../auth";
import { HelpField, HelpNote, HelpTip, useConfirm, usePrompt } from "../help";
import { useI18n } from "../i18n";
import {
  Button,
  Chip,
  PageHeader,
  Panel,
  Select,
  Table,
  TD,
  TH,
  TR,
  TEmpty,
  TextInput,
  Toolbar,
} from "../ui";

const ROLES: Role[] = ["admin", "editor", "reader"];

const ROLE_TOPIC: Record<Role, string> = {
  admin: "role.admin",
  editor: "role.editor",
  reader: "role.reader",
};

export function UsersPage() {
  const queryClient = useQueryClient();
  const { user: currentUser } = useAuth();
  const { t, label, locale } = useI18n();
  const confirm = useConfirm();
  const prompt = usePrompt();
  const users = useQuery({ queryKey: ["users"], queryFn: () => api<User[]>("/users") });
  const auditLog = useQuery({
    queryKey: ["audit-log"],
    queryFn: () => api<AuditEntry[]>("/audit-log?limit=100"),
  });

  const activeAdmins = (users.data ?? []).filter((u) => u.role === "admin" && u.is_active);
  const lastActiveAdminId = activeAdmins.length === 1 ? activeAdmins[0].id : null;
  const isLastActiveAdmin = (user: User) => user.id === lastActiveAdminId;
  const isSelf = (user: User) => user.id === currentUser?.id;

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<Role>("reader");
  const [error, setError] = useState<string | null>(null);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["users"] });
    void queryClient.invalidateQueries({ queryKey: ["audit-log"] });
  };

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
    mutationFn: (input: {
      id: number;
      body: Partial<Pick<User, "role" | "is_active">> & {
        password?: string;
        must_change_password?: boolean;
      };
    }) =>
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
      validate: (v) => (v.length >= 8 ? null : t("users.prompt.password_too_short")),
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
      <PageHeader title={t("users.title")} />

      <HelpNote topic="users.intro" className="mb-5">
        <p>{t("users.intro")}</p>
      </HelpNote>

      <Panel className="mb-5" title={t("users.btn.create")}>
        <form onSubmit={submit} className="flex flex-wrap items-end gap-3.5">
          <HelpField
            topic="users.intro"
            label={t("users.field.username.label")}
            hint={t("users.field.username.hint")}
          >
            <TextInput
              className="mt-1 w-44"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              required
              minLength={3}
            />
          </HelpField>
          <HelpField
            topic="users.reset"
            label={t("users.field.password.label")}
            hint={t("users.field.password.hint")}
          >
            <TextInput
              type="password"
              className="mt-1 w-44"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              minLength={8}
            />
          </HelpField>
          <HelpField
            topic="roles"
            label={t("users.field.role.label")}
            hint={t("users.field.role.hint")}
          >
            <Select
              className="mt-1 w-48"
              value={role}
              onChange={(e) => setRole(e.target.value as Role)}
            >
              {ROLES.map((r) => (
                <option key={r} value={r}>
                  {label(`role.${r}`)}
                </option>
              ))}
            </Select>
          </HelpField>
          <Button type="submit" variant="primary" busy={create.isPending}>
            {t("users.btn.create")}
          </Button>
          {error && <span className="text-sm text-danger">{error}</span>}
        </form>
      </Panel>

      <Panel padded={false}>
        <Table>
          <thead>
            <tr>
              <TH>{t("users.col.username")}</TH>
              <TH>
                <span className="flex items-center gap-1">
                  {t("users.col.role")}
                  <HelpTip topic="roles" />
                </span>
              </TH>
              <TH>
                <span className="flex items-center gap-1">
                  {t("users.col.active")}
                  <HelpTip topic="users.intro" />
                </span>
              </TH>
              <TH>{t("users.col.last_login")}</TH>
              <TH>{t("users.col.actions")}</TH>
            </tr>
          </thead>
          <tbody>
            {users.data?.map((u) => (
              <TR key={u.id}>
                <TD>
                  <span className="flex items-center gap-2">
                    <span className="font-medium">{u.username}</span>
                    {u.must_change_password && (
                      <Chip tone="warn">{t("users.badge.must_change_password")}</Chip>
                    )}
                  </span>
                </TD>
                <TD>
                  <span className="flex items-center gap-1">
                    <Select
                      className="w-36"
                      value={u.role}
                      disabled={isLastActiveAdmin(u)}
                      aria-label={t("users.col.role")}
                      title={isLastActiveAdmin(u) ? t("users.hint.last_admin") : undefined}
                      onChange={(e) =>
                        update.mutate({ id: u.id, body: { role: e.target.value as Role } })
                      }
                    >
                      {ROLES.map((r) => (
                        <option key={r} value={r}>
                          {label(`role.${r}`)}
                        </option>
                      ))}
                    </Select>
                    <HelpTip topic={ROLE_TOPIC[u.role]} />
                  </span>
                </TD>
                <TD>
                  <input
                    type="checkbox"
                    aria-label={t("users.col.active")}
                    className="size-4 cursor-pointer accent-[var(--color-accent)] disabled:cursor-not-allowed disabled:opacity-50"
                    checked={u.is_active}
                    disabled={isLastActiveAdmin(u)}
                    title={isLastActiveAdmin(u) ? t("users.hint.last_admin") : undefined}
                    onChange={(e) =>
                      update.mutate({ id: u.id, body: { is_active: e.target.checked } })
                    }
                  />
                </TD>
                <TD className="text-xs text-ink-mute">
                  {u.last_login_at ? new Date(u.last_login_at).toLocaleString(locale) : "—"}
                </TD>
                <TD>
                  {isLastActiveAdmin(u) && (
                    <p className="mb-1 text-xs text-ink-mute">{t("users.hint.last_admin")}</p>
                  )}
                  <Toolbar>
                    <Button size="sm" onClick={() => void revokeSessions(u)}>
                      {t("users.btn.revoke_sessions")}
                      <HelpTip topic="users.revoke" />
                    </Button>
                    <Button size="sm" onClick={() => void resetPassword(u)}>
                      {t("users.btn.reset_password")}
                      <HelpTip topic="users.reset" />
                    </Button>
                    <Button
                      size="sm"
                      variant="quiet"
                      disabled={isLastActiveAdmin(u) || isSelf(u)}
                      onClick={() => void removeUser(u)}
                    >
                      {t("users.btn.delete")}
                      <HelpTip topic="users.intro" />
                    </Button>
                  </Toolbar>
                </TD>
              </TR>
            ))}
          </tbody>
        </Table>
      </Panel>

      <Panel
        className="mt-5"
        padded={false}
        title={
          <span className="flex items-center gap-1">
            {t("users.audit.title")}
            <HelpTip topic="users.intro" />
          </span>
        }
        description={t("users.audit.intro")}
      >
        <Table>
          <thead>
            <tr>
              <TH>{t("users.audit.col.date")}</TH>
              <TH>{t("users.audit.col.user")}</TH>
              <TH>{t("users.audit.col.action")}</TH>
              <TH>{t("users.audit.col.entity")}</TH>
              <TH>{t("users.audit.col.detail")}</TH>
            </tr>
          </thead>
          <tbody>
            {auditLog.data?.map((entry) => (
              <TR key={entry.id}>
                <TD className="whitespace-nowrap text-xs text-ink-mute">
                  {new Date(entry.created_at).toLocaleString(locale)}
                </TD>
                <TD className="ui-mono text-xs">{entry.user_id ?? "—"}</TD>
                <TD className="text-xs font-medium">{entry.action}</TD>
                <TD className="ui-mono text-xs">
                  {entry.entity_type ? `${entry.entity_type}:${entry.entity_id ?? "—"}` : "—"}
                </TD>
                <TD className="max-w-96 truncate text-xs text-ink-mute">
                  {entry.detail ? JSON.stringify(entry.detail) : "—"}
                </TD>
              </TR>
            ))}
            {auditLog.data?.length === 0 && (
              <TEmpty colSpan={5}>{t("users.audit.empty")}</TEmpty>
            )}
          </tbody>
        </Table>
      </Panel>
    </section>
  );
}
