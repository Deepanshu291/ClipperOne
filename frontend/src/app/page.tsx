import { fetchBackendJson, getBackendUrl } from "@/lib/backend";
import type { HealthInfo, JobSummary, LlmStatusInfo } from "@/lib/schemas";
import { StudioShell } from "@/components/studio/StudioShell";

export const dynamic = "force-dynamic";

export default async function HomePage() {
  const [backendUrl, jobs, health, llmStatus] = await Promise.all([
    getBackendUrl(),
    fetchBackendJson<JobSummary[]>("/jobs"),
    fetchBackendJson<HealthInfo>("/health"),
    fetchBackendJson<LlmStatusInfo>("/llm/status"),
  ]);

  return (
    <StudioShell
      initialJobs={jobs ?? []}
      initialJob={null}
      initialHealth={health}
      initialLlmStatus={llmStatus}
      initialBackendUrl={backendUrl}
    />
  );
}
