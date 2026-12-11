"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Cpu, ServerOff, Sparkles } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Sidebar } from "@/components/studio/Sidebar";
import { SourceSetupCard } from "@/components/studio/SourceSetupCard";
import { SourceStatusCard } from "@/components/studio/SourceStatusCard";
import { ClipSettingsCard } from "@/components/studio/ClipSettingsCard";
import { PlanReviewCard } from "@/components/studio/PlanReviewCard";
import { RenderedClipsCard } from "@/components/studio/RenderedClipsCard";
import type {
  ClipSettingsValues,
  HealthInfo,
  JobDetail,
  JobSummary,
  LlmStatusInfo,
  PlanDocSchema,
  RenderRequestSchema,
  RetranscribeValues,
} from "@/lib/schemas";
import type { z } from "zod";

type PlanDoc = z.infer<typeof PlanDocSchema>;
type RenderReq = z.infer<typeof RenderRequestSchema>;

const ACTIVE_STATUSES = new Set([
  "queued",
  "downloading",
  "extracting_transcript",
  "transcribing_whisper",
  "planning",
  "rendering",
]);

interface StudioShellProps {
  initialJobs: JobSummary[];
  initialJob: JobDetail | null;
  initialHealth: HealthInfo | null;
  initialLlmStatus: LlmStatusInfo | null;
  initialBackendUrl: string;
}

export function StudioShell({
  initialJobs,
  initialJob,
  initialHealth,
  initialLlmStatus,
  initialBackendUrl,
}: StudioShellProps) {
  const router = useRouter();
  const [jobs, setJobs] = useState<JobSummary[]>(initialJobs);
  const [activeJob, setActiveJob] = useState<JobDetail | null>(initialJob);
  const [health, setHealth] = useState<HealthInfo | null>(initialHealth);
  const [llmStatus, setLlmStatus] = useState<LlmStatusInfo | null>(initialLlmStatus);
  const [backendUrl, setBackendUrl] = useState<string>(initialBackendUrl);
  const [lastSettings, setLastSettings] = useState<ClipSettingsValues | null>(null);
  const pollRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const stopPolling = useCallback(() => {
    if (pollRef.current) {
      clearTimeout(pollRef.current);
      pollRef.current = null;
    }
  }, []);

  const refreshSidebar = useCallback(async () => {
    try {
      const res = await fetch("/api/jobs", { cache: "no-store" });
      if (res.ok) {
        const data = (await res.json()) as JobSummary[];
        setJobs(data);
      }
    } catch {
      // ignore transient errors
    }
  }, []);

  const refreshHealthAndLlm = useCallback(async (ollamaHost?: string) => {
    try {
      const [hRes, lRes] = await Promise.all([
        fetch("/api/health", { cache: "no-store" }),
        fetch(
          `/api/llm/status${ollamaHost ? `?ollama_host=${encodeURIComponent(ollamaHost)}` : ""}`,
          { cache: "no-store" }
        ),
      ]);
      if (hRes.ok) {
        setHealth((await hRes.json()) as HealthInfo);
      } else {
        setHealth(null);
      }
      if (lRes.ok) {
        setLlmStatus((await lRes.json()) as LlmStatusInfo);
      }
    } catch {
      setHealth(null);
    }
  }, []);

  const fetchAndPollJob = useCallback(
    async (jobId: string) => {
      stopPolling();
      try {
        const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, { cache: "no-store" });
        if (!res.ok) return;
        const job = (await res.json()) as JobDetail;
        setActiveJob(job);
        await refreshSidebar();
        if (ACTIVE_STATUSES.has(job.status)) {
          pollRef.current = setTimeout(() => {
            void fetchAndPollJob(jobId);
          }, 1500);
        }
      } catch {
        // ignore
      }
    },
    [refreshSidebar, stopPolling]
  );

  useEffect(() => {
    if (initialJob && ACTIVE_STATUSES.has(initialJob.status)) {
      pollRef.current = setTimeout(() => {
        void fetchAndPollJob(initialJob.job_id);
      }, 1500);
    }
    return () => stopPolling();
  }, [initialJob, fetchAndPollJob, stopPolling]);

  async function handleSelectJob(jobId: string) {
    router.push(`/jobs/${jobId}`, { scroll: false });
    await fetchAndPollJob(jobId);
  }

  function handleNewSource() {
    stopPolling();
    setActiveJob(null);
    router.push("/", { scroll: false });
  }

  async function handleJobStarted(jobId: string) {
    router.push(`/jobs/${jobId}`, { scroll: false });
    await fetchAndPollJob(jobId);
  }

  async function handleRetry() {
    if (!activeJob) return;
    await fetch(`/api/jobs/${encodeURIComponent(activeJob.job_id)}/retry`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    await fetchAndPollJob(activeJob.job_id);
  }

  async function handleRetranscribe(opts: RetranscribeValues) {
    if (!activeJob) return;
    await fetch(`/api/jobs/${encodeURIComponent(activeJob.job_id)}/retry`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(opts),
    });
    await fetchAndPollJob(activeJob.job_id);
  }

  async function handleCreatePlan(settings: ClipSettingsValues) {
    if (!activeJob) return;
    setLastSettings(settings);
    const res = await fetch(`/api/jobs/${encodeURIComponent(activeJob.job_id)}/plan`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(settings),
    });
    const data = await res.json();
    if (!res.ok) {
      await fetchAndPollJob(activeJob.job_id);
      throw new Error(data.detail || "Clip planning failed");
    }
    await fetchAndPollJob(activeJob.job_id);
  }

  async function handleGenerateMore() {
    if (!activeJob) return;
    const baseSettings: ClipSettingsValues = lastSettings || {
      n: 5,
      aspect: activeJob.plan?.aspect || "9:16",
      style: "auto",
      min_dur: 25,
      max_dur: 60,
      fit: activeJob.plan?.fit || "crop",
      focus: activeJob.plan?.focus ?? 0.5,
      hook: activeJob.plan?.hook_on ?? false,
      words: activeJob.plan?.words === 2 ? 2 : 3,
      font_size: activeJob.plan?.font_size ?? null,
      subtitle_script: activeJob.plan?.subtitle_script || "hinglish",
      review: true,
      quality: "high",
      render_device: "auto",
      llm_provider:
        (activeJob.plan?.provider as "ollama" | "gemini" | "heuristic") || "ollama",
      llm_model: activeJob.plan?.llm_model || null,
      gemini_api_key: null,
      ollama_host: null,
      append: true,
    };

    const res = await fetch(`/api/jobs/${encodeURIComponent(activeJob.job_id)}/plan`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...baseSettings, append: true }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Failed to generate more clips");
    }
    await fetchAndPollJob(activeJob.job_id);
  }

  async function handleSaveAndRender(updatedPlan: PlanDoc, renderOpts: RenderReq) {
    if (!activeJob) return;
    const putRes = await fetch(`/api/jobs/${encodeURIComponent(activeJob.job_id)}/plan`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(updatedPlan),
    });
    if (!putRes.ok) {
      const d = await putRes.json();
      throw new Error(d.detail || "Failed to save plan");
    }

    const rRes = await fetch(`/api/jobs/${encodeURIComponent(activeJob.job_id)}/render`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(renderOpts),
    });
    if (!rRes.ok) {
      const d = await rRes.json();
      throw new Error(d.detail || "Failed to start render");
    }
    await fetchAndPollJob(activeJob.job_id);
  }

  async function handleRerenderOne(clipN: number) {
    if (!activeJob) return;
    await fetch(`/api/jobs/${encodeURIComponent(activeJob.job_id)}/render`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        only: [clipN],
        quality: "high",
        render_device: "auto",
        font_size: activeJob.plan?.font_size ?? null,
        subtitle_script: activeJob.plan?.subtitle_script || "hinglish",
      }),
    });
    await fetchAndPollJob(activeJob.job_id);
  }

  async function handleDeleteRenderedClip(clipN: number) {
    if (!activeJob) return;
    const res = await fetch(
      `/api/jobs/${encodeURIComponent(activeJob.job_id)}/clips/${encodeURIComponent(String(clipN))}`,
      { method: "DELETE" }
    );
    if (!res.ok) return;
    await fetchAndPollJob(activeJob.job_id);
  }

  async function handleDeleteAllRenderedClips() {
    if (!activeJob) return;
    const res = await fetch(
      `/api/jobs/${encodeURIComponent(activeJob.job_id)}/clips`,
      { method: "DELETE" }
    );
    if (!res.ok) return;
    await fetchAndPollJob(activeJob.job_id);
  }

  async function handleDeleteJob(jobId: string, purgeSource: boolean) {
    const qs = purgeSource ? "delete_source=true&purge_all=true" : "delete_source=true&purge_all=false";
    const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}?${qs}`, { method: "DELETE" });
    if (!res.ok) return;
    const data = (await res.json()) as { deleted?: string[] };
    if (activeJob && data.deleted?.includes(activeJob.job_id)) {
      handleNewSource();
    }
    await refreshSidebar();
  }

  async function handleChangeBackendUrl(url: string) {
    const res = await fetch("/api/backend", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.detail || "Failed to switch backend");
    setBackendUrl(d.url);
    setActiveJob(null);
    await Promise.all([refreshHealthAndLlm(), refreshSidebar()]);
  }

  const hasTranscript = Boolean(activeJob && (activeJob.transcript_txt || activeJob.word_count > 0));
  const hasPlan = Boolean(activeJob?.plan);
  const hasRendered = Boolean(activeJob?.rendered_clips && activeJob.rendered_clips.length > 0);

  return (
    <div className="min-h-screen flex flex-col lg:flex-row bg-background text-foreground">
      <Sidebar
        jobs={jobs}
        activeJobId={activeJob?.job_id ?? null}
        backendUrl={backendUrl}
        onSelectJob={handleSelectJob}
        onNewSource={handleNewSource}
        onDeleteJob={handleDeleteJob}
        onChangeBackendUrl={handleChangeBackendUrl}
      />

      <main className="flex-1 min-w-0 p-4 sm:p-6 lg:p-8 max-w-6xl mx-auto w-full space-y-5">
        <header className="flex flex-wrap items-center justify-between gap-3 pb-2 border-b border-border">
          <div>
            <h1 className="text-xl font-bold tracking-tight">Pipeline Studio</h1>
            <p className="text-xs text-muted-foreground">
              Download &amp; Transcribe (cached) → AI Clip Plan → Review &amp; Edit → FFmpeg NVENC Render &amp; QA
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {health?.ok ? (
              <Badge variant={health.whisper_gpu_ready || health.nvenc_ready ? "success" : "warning"}>
                <Cpu className="h-3 w-3" />
                {health.whisper_gpu_ready || health.nvenc_ready
                  ? `${health.gpu_name || "CUDA"} (${[
                      health.whisper_gpu_ready ? "Whisper" : null,
                      health.nvenc_ready ? "NVENC" : null,
                    ]
                      .filter(Boolean)
                      .join(" + ")})`
                  : "CPU Mode"}
              </Badge>
            ) : (
              <Badge variant="destructive">
                <ServerOff className="h-3 w-3" />
                Python Backend Offline ({backendUrl})
              </Badge>
            )}

            {llmStatus?.ollama && (
              <Badge variant={llmStatus.ollama.running && llmStatus.ollama.models.length > 0 ? "primary" : "warning"}>
                <Sparkles className="h-3 w-3" />
                {llmStatus.ollama.running
                  ? `Ollama: ${llmStatus.ollama.models.join(", ") || "0 models"}`
                  : "Ollama offline"}
              </Badge>
            )}
          </div>
        </header>

        {!activeJob ? (
          <SourceSetupCard onJobStarted={handleJobStarted} />
        ) : (
          <div className="space-y-5">
            <SourceStatusCard
              job={activeJob}
              onRetry={handleRetry}
              onRetranscribe={handleRetranscribe}
            />

            {hasTranscript && (
              <ClipSettingsCard
                llmStatus={llmStatus}
                onRefreshLlm={(h) => refreshHealthAndLlm(h)}
                onCreatePlan={handleCreatePlan}
                disabled={ACTIVE_STATUSES.has(activeJob.status)}
              />
            )}

            {hasPlan && activeJob.plan && (
              <PlanReviewCard
                plan={activeJob.plan}
                nvencReady={health?.nvenc_ready}
                onGenerateMore={handleGenerateMore}
                onSaveAndRender={handleSaveAndRender}
              />
            )}

            {hasRendered && activeJob.rendered_clips && (
              <RenderedClipsCard
                jobId={activeJob.job_id}
                clips={activeJob.rendered_clips}
                onRerenderOne={handleRerenderOne}
                onDeleteOne={handleDeleteRenderedClip}
                onDeleteAll={handleDeleteAllRenderedClips}
              />
            )}
          </div>
        )}
      </main>
    </div>
  );
}
