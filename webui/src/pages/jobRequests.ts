/** Construction pure des requêtes de jobs (BF-08), testée sans runner React. */

export interface CreateJobInput {
  stage: string;
  params?: Record<string, unknown>;
  stopActive?: boolean;
  stopJobIds?: number[];
}

export interface JobActionInput {
  jobId: number;
  action: string;
  force?: boolean;
  stopActive?: boolean;
  stopJobIds?: number[];
}

export interface JobRequest {
  path: string;
  options: RequestInit;
}

/** « Lancer » : envoie les options actuellement affichées dans la Webui. */
export function createJobRequest(workId: string, input: CreateJobInput): JobRequest {
  return {
    path: `/works/${workId}/jobs`,
    options: {
      method: "POST",
      body: JSON.stringify({
        stage: input.stage,
        params: input.params ?? {},
        stop_active: input.stopActive ?? false,
        stop_job_ids: input.stopJobIds ?? null,
      }),
    },
  };
}

/** « Refaire » : rejoue le job d'origine, sans substituer les options affichées. */
export function jobActionRequest(input: JobActionInput): JobRequest {
  return {
    path: `/jobs/${input.jobId}/${input.action}`,
    options: {
      method: "POST",
      body: JSON.stringify({
        force: input.force ?? false,
        stop_active: input.stopActive ?? false,
        stop_job_ids: input.stopJobIds ?? null,
      }),
    },
  };
}
