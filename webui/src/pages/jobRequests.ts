/** Pure construction of job requests (BF-08), tested without a React runner. */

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

/** "Launch": sends the options currently displayed in the Web UI. */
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

/** "Redo": replays the original job, without substituting the displayed options. */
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
