import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  api,
  type Budget,
  type Health,
  type SessionInfo,
} from "../api";
import { useAuth } from "../auth";
import { HelpNote, HelpTip, useConfirm } from "../help";

const BTN = "rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800 disabled:opacity-40";
const BTN_DANGER = "rounded border border-red-300 px-3 py-1.5 text-sm text-red-700 hover:bg-red-50 dark:border-red-800 dark:text-red-400 dark:hover:bg-red-950";

const AUTO_LABEL: Record<string, string> = {
  ok: "dans les clous",
  pause: "seuil 90 % atteint",
  stop: "plafond atteint",
};

const OPERATOR_LABEL: Record<string, string> = {
  running: "actif",
  paused: "en pause",
  stopped: "arrêté",
};

/** Écran Système (W6.4/W6.5) : santé, budget, sessions personnelles. */
export function SystemPage() {
  const { hasRole, user } = useAuth();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const [error, setError] = useState<string | null>(null);

  const health = useQuery({ queryKey: ["health"], queryFn: () => api<Health>("/system/health") });
  const budget = useQuery({ queryKey: ["budget"], queryFn: () => api<Budget>("/budget") });
  const sessions = useQuery({
    queryKey: ["auth-sessions"],
    queryFn: () => api<SessionInfo[]>("/auth/sessions"),
  });

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : "erreur");

  const budgetCmd = useMutation({
    mutationFn: (action: string) =>
      api<Budget>(`/budget/${action}`, { method: "POST", body: JSON.stringify({}) }),
    onSuccess: () => {
      setError(null);
      void queryClient.invalidateQueries({ queryKey: ["budget"] });
    },
    onError,
  });

  const revoke = useMutation({
    mutationFn: (id: number) => api<{ ok: boolean }>(`/auth/sessions/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setError(null);
      void queryClient.invalidateQueries({ queryKey: ["auth-sessions"] });
    },
    onError,
  });

  async function revokeSession(session: SessionInfo) {
    const ok = await confirm({
      title: "Fermer cette session ?",
      message:
        "L'appareil concerné sera déconnecté immédiatement et devra se reconnecter. " +
        "Les autres sessions de votre compte ne sont pas affectées.",
      topic: "sys.sessions",
      confirmLabel: "Fermer la session",
      danger: true,
    });
    if (ok) {
      revoke.mutate(session.id);
    }
  }

  async function budgetAction(action: "pause" | "resume" | "stop") {
    if (action === "stop") {
      const ok = await confirm({
        title: "Arrêter toutes les étapes en cours ?",
        message:
          "Les étapes qui consomment le service de traduction seront refusées jusqu'à une " +
          "reprise explicite.",
        topic: "sys.budget",
        consequences: [
          "aucune nouvelle étape ne pourra démarrer",
          "les tâches déjà lancées s'arrêtent à la fin de leur unité de travail",
          "la reprise est possible à tout moment",
        ],
        confirmLabel: "Arrêter",
        danger: true,
      });
      if (!ok) {
        return;
      }
    }
    budgetCmd.mutate(action);
  }

  return (
    <section>
      <h1 className="mb-4 text-2xl font-semibold">Système</h1>
      {error && <p className="mb-3 rounded bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-950 dark:text-red-400">{error}</p>}

      <HelpNote topic="sys.health" className="mb-4">
        <p>
          Cette page regroupe les réglages de l'ordinateur de production : l'état des services,{" "}
          le plafond de dépense et les connexions ouvertes à votre compte.
        </p>
      </HelpNote>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          État des services
          <HelpTip topic="sys.health" />
        </h2>
        {health.isLoading && <p className="text-sm text-slate-500 dark:text-slate-400">Chargement…</p>}
        {health.data && (
          <ul className="space-y-2 text-sm">
            {health.data.services.map((s) => (
              <li key={s.name} className="flex items-center gap-2">
                <span
                  className={`rounded px-2 py-0.5 text-xs ${
                    s.ok ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-900 dark:text-emerald-300" : "bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-300"
                  }`}
                >
                  {s.ok ? "ok" : "hors service"}
                </span>
                <span className="font-medium">{s.name}</span>
                {s.detail && <span className="text-slate-500 dark:text-slate-400">{s.detail}</span>}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          Budget de traduction
          <HelpTip topic="sys.budget" />
        </h2>
        {budget.data && (
          <>
            <p className="mb-3 text-sm text-slate-600 dark:text-slate-300">
              {budget.data.spent_usd.toFixed(4)} $ consommés sur {budget.data.limit_usd.toFixed(2)} $
              ({(budget.data.ratio * 100).toFixed(1)} %) · statut auto :{" "}
              <strong>{AUTO_LABEL[budget.data.auto_status] ?? budget.data.auto_status}</strong> ·
              opérateur : <strong>{OPERATOR_LABEL[budget.data.operator_state] ?? budget.data.operator_state}</strong>
            </p>
            <div className="mb-3 h-2 w-full rounded bg-slate-100 dark:bg-slate-800">
              <div
                className={`h-2 rounded ${
                  budget.data.ratio >= 1
                    ? "bg-red-500"
                    : budget.data.ratio >= 0.9
                      ? "bg-amber-500"
                      : "bg-emerald-500"
                }`}
                style={{ width: `${Math.min(100, budget.data.ratio * 100)}%` }}
              />
            </div>
            {canEdit && (
              <div className="flex flex-wrap gap-2">
                <button className={BTN} onClick={() => void budgetAction("pause")}>
                  Pause
                  <HelpTip topic="sys.budget" />
                </button>
                <button className={BTN} onClick={() => void budgetAction("resume")}>
                  Reprendre
                  <HelpTip topic="sys.budget" />
                </button>
                <button className={BTN_DANGER} onClick={() => void budgetAction("stop")}>
                  Arrêter
                  <HelpTip topic="job.stop" />
                </button>
              </div>
            )}
            <p className="mt-3 text-xs text-slate-500 dark:text-slate-400">
              En pause ou arrêté, les étapes qui consomment le service de traduction (pré-passe,
              traduction, banc d'essai) sont refusées ; le plafond automatique (100 %) reste
              appliqué par le serveur.
            </p>
          </>
        )}
      </div>

      <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          Mes sessions ({user?.username})
          <HelpTip topic="sys.sessions" />
        </h2>
        {sessions.data && (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                  <th className="p-2">#</th>
                  <th className="p-2">Ouverte le</th>
                  <th className="p-2">Expire le</th>
                  <th className="p-2">Adresse</th>
                  <th className="p-2">Navigateur</th>
                  <th className="p-2"></th>
                </tr>
              </thead>
              <tbody>
                {sessions.data.map((s) => (
                  <tr key={s.id} className="border-b border-slate-100 dark:border-slate-800">
                    <td className="p-2">
                      {s.id}
                      {s.current && (
                        <span className="ml-2 rounded bg-blue-100 px-1.5 py-0.5 text-xs text-blue-800 dark:bg-blue-900 dark:text-blue-300">
                          courante
                        </span>
                      )}
                    </td>
                    <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                      {new Date(s.created_at).toLocaleString("fr-FR")}
                    </td>
                    <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                      {new Date(s.expires_at).toLocaleString("fr-FR")}
                    </td>
                    <td className="p-2 text-xs text-slate-500 dark:text-slate-400">{s.ip ?? "—"}</td>
                    <td className="p-2 text-xs text-slate-500 dark:text-slate-400">{s.user_agent ?? "—"}</td>
                    <td className="p-2">
                      <button className={BTN_DANGER} onClick={() => void revokeSession(s)}>
                        Fermer cette session
                        <HelpTip topic="sys.sessions" />
                      </button>
                    </td>
                  </tr>
                ))}
                {sessions.data.length === 0 && (
                  <tr>
                    <td colSpan={6} className="p-4 text-center text-slate-500 dark:text-slate-400">
                      Aucune session.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
