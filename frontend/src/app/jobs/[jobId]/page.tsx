import { fetchBackendJson, getBackendUrl } from "@/lib/backend";
import type { HealthInfo, JobDetail, JobSummary, LlmStatusInfo } from "@/lib/schemas";
import { StudioShell } from "@/components/studio/StudioShell";

export const dynamic = "force-dynamic";

export default async function JobPage({
  params,
}: {
  params: Promise<{ jobId: string }>;
}) {
  const { jobId } = await params;

  const [backendUrl, jobs, jobDetail, health, llmStatus] = await Promise.all([
    getBackendUrl(),
    fetchBackendJson<JobSummary[]>("/jobs"),
    fetchBackendJson<JobDetail>(`/jobs/${encodeURIComponent(jobId)}`),
    fetchBackendJson<HealthInfo>("/health"),
    fetchBackendJson<LlmStatusInfo>("/llm/status"),
  ]);

  return (
    <StudioShell
      initialJobs={jobs ?? []}
      initialJob={jobDetail}
      initialHealth={health}
      initialLlmStatus={llmStatus}
      initialBackendUrl={backendUrl}
    />
  );
}
