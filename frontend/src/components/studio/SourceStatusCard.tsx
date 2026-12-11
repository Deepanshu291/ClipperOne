"use client";

import React, { useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  Download,
  RefreshCw,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import type { JobDetail } from "@/lib/schemas";
import { formatDuration } from "@/lib/utils";

interface SourceStatusCardProps {
  job: JobDetail;
  onRetry: () => Promise<void>;
}

export function SourceStatusCard({ job, onRetry }: SourceStatusCardProps) {
  const [showTranscript, setShowTranscript] = useState(false);
  const [retrying, setRetrying] = useState(false);

  const hasTranscript = Boolean(job.transcript_txt || job.word_count > 0);
  const meta = job.meta;

  async function handleRetry() {
    setRetrying(true);
    try {
      await onRetry();
    } finally {
      setRetrying(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="min-w-0">
            <CardTitle className="truncate">
              {job.title || meta?.title || job.source || "Source Job"}
            </CardTitle>
            <div className="mt-1 flex flex-wrap items-center gap-1.5">
              <Badge variant="default" className="font-mono">
                job_id: {job.job_id}
              </Badge>
              {meta?.width ? (
                <Badge variant="default">
                  {meta.width}x{meta.height}
                </Badge>
              ) : null}
              {meta?.duration ? (
                <Badge variant="default">{formatDuration(meta.duration)}</Badge>
              ) : null}
              {job.transcript_source && (
                <Badge variant="primary">
                  {job.transcript_source}
                  {job.device ? ` (${job.device}/${job.compute_type || ""})` : ""}
                </Badge>
              )}
              {job.lang && <Badge variant="default">lang: {job.lang}</Badge>}
              {job.word_count > 0 && <Badge variant="success">{job.word_count} words</Badge>}
              {meta?.reused_from_job && (
                <Badge variant="success">cached from {meta.reused_from_job}</Badge>
              )}
            </div>
          </div>
          <Badge
            variant={
              job.status === "error"
                ? "destructive"
                : job.status === "done" || job.status === "transcript_ready"
                ? "success"
                : "warning"
            }
          >
            {job.status} · {job.progress}%
          </Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        <div>
          <div className="text-xs text-muted-foreground mb-1.5">
            {job.stage_detail || "Working..."}
          </div>
          <Progress value={job.progress} />
        </div>

        {job.status === "error" && (
          <div className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-start gap-2 text-xs text-red-200">
              <AlertTriangle className="h-4 w-4 shrink-0 text-red-400 mt-0.5" />
              <span>{job.error || "Task failed."}</span>
            </div>
            <Button variant="secondary" size="sm" onClick={handleRetry} disabled={retrying}>
              <RefreshCw className="h-3.5 w-3.5" />
              {retrying ? "Retrying..." : "Retry (Keep Downloaded Source)"}
            </Button>
          </div>
        )}

        {hasTranscript && (
          <div className="rounded-lg border border-border bg-background/50 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => setShowTranscript((v) => !v)}
                className="flex items-center gap-1.5 text-xs font-medium text-indigo-300 hover:text-indigo-200 cursor-pointer"
              >
                {showTranscript ? (
                  <ChevronUp className="h-4 w-4" />
                ) : (
                  <ChevronDown className="h-4 w-4" />
                )}
                {showTranscript ? "Hide Transcript" : "View Transcript"}
              </button>
              <div className="flex items-center gap-2">
                <a
                  href={`/api/jobs/${job.job_id}/transcript/txt`}
                  target="_blank"
                  rel="noreferrer"
                  className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1"
                >
                  <Download className="h-3 w-3" />
                  transcript.txt
                </a>
                <a
                  href={`/api/jobs/${job.job_id}/transcript/json`}
                  target="_blank"
                  rel="noreferrer"
                  className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1"
                >
                  <Download className="h-3 w-3" />
                  transcript.json
                </a>
              </div>
            </div>
            {showTranscript && (
              <pre className="mt-3 max-h-64 overflow-auto rounded-md border border-border bg-background p-3 text-xs font-mono text-zinc-300 whitespace-pre-wrap">
                {job.transcript_txt}
              </pre>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
