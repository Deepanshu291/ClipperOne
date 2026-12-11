"use client";

import React, { useEffect, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  Download,
  RefreshCw,
  RotateCcw,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import {
  WHISPER_DEVICES,
  WHISPER_MODELS,
  type JobDetail,
  type RetranscribeValues,
} from "@/lib/schemas";
import { formatDuration } from "@/lib/utils";

interface SourceStatusCardProps {
  job: JobDetail;
  onRetry: () => Promise<void>;
  onRetranscribe: (opts: RetranscribeValues) => Promise<void>;
}

const ACTIVE_SET = new Set([
  "queued",
  "downloading",
  "extracting_transcript",
  "transcribing_whisper",
  "planning",
  "rendering",
]);

export function SourceStatusCard({ job, onRetry, onRetranscribe }: SourceStatusCardProps) {
  const [showTranscript, setShowTranscript] = useState(false);
  const [showRetranscribe, setShowRetranscribe] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [retranscribing, setRetranscribing] = useState(false);

  const cfg = (job.config || {}) as Record<string, unknown>;
  const [rtLang, setRtLang] = useState(String(cfg.lang || "auto"));
  const [rtModel, setRtModel] = useState<(typeof WHISPER_MODELS)[number]>(
    (WHISPER_MODELS.includes(cfg.model as (typeof WHISPER_MODELS)[number])
      ? cfg.model
      : "small") as (typeof WHISPER_MODELS)[number]
  );
  const [rtDevice, setRtDevice] = useState<(typeof WHISPER_DEVICES)[number]>(
    (WHISPER_DEVICES.includes(cfg.device as (typeof WHISPER_DEVICES)[number])
      ? cfg.device
      : "auto") as (typeof WHISPER_DEVICES)[number]
  );
  const [rtForceWhisper, setRtForceWhisper] = useState(Boolean(cfg.force_whisper ?? false));

  useEffect(() => {
    const c = (job.config || {}) as Record<string, unknown>;
    setRtLang(String(c.lang || "auto"));
    if (WHISPER_MODELS.includes(c.model as (typeof WHISPER_MODELS)[number])) {
      setRtModel(c.model as (typeof WHISPER_MODELS)[number]);
    }
    if (WHISPER_DEVICES.includes(c.device as (typeof WHISPER_DEVICES)[number])) {
      setRtDevice(c.device as (typeof WHISPER_DEVICES)[number]);
    }
    setRtForceWhisper(Boolean(c.force_whisper ?? false));
  }, [job.job_id, job.config]);

  const hasTranscript = Boolean(job.transcript_txt || job.word_count > 0);
  const isBusy = ACTIVE_SET.has(job.status);
  const meta = job.meta;

  async function handleRetry() {
    setRetrying(true);
    try {
      await onRetry();
    } finally {
      setRetrying(false);
    }
  }

  async function handleRetranscribe(e: React.FormEvent) {
    e.preventDefault();
    setRetranscribing(true);
    try {
      await onRetranscribe({
        lang: rtLang.trim() || "auto",
        model: rtModel,
        device: rtDevice,
        prefer_source_transcript: !rtForceWhisper,
        force_whisper: rtForceWhisper,
        force_retranscribe: true,
        force_redownload: false,
      });
      setShowRetranscribe(false);
    } finally {
      setRetranscribing(false);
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

        {(hasTranscript || Boolean(meta)) && (
          <div className="rounded-lg border border-border bg-background/50 p-3 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-3">
                {hasTranscript && (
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
                )}

                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  disabled={isBusy}
                  onClick={() => setShowRetranscribe((v) => !v)}
                >
                  <RotateCcw className="h-3 w-3" />
                  Re-transcribe
                </Button>
              </div>

              {hasTranscript && (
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
              )}
            </div>

            {showRetranscribe && (
              <form
                onSubmit={handleRetranscribe}
                className="rounded-lg border border-border bg-card/60 p-3 space-y-3"
              >
                <div className="grid grid-cols-1 sm:grid-cols-4 gap-2.5 items-end">
                  <div>
                    <Label>Spoken Language</Label>
                    <Input
                      value={rtLang}
                      onChange={(e) => setRtLang(e.target.value)}
                      placeholder="auto (or hi, en...)"
                      className="h-8 text-xs"
                    />
                  </div>
                  <div>
                    <Label>Whisper Model</Label>
                    <Select
                      value={rtModel}
                      onValueChange={(v) => setRtModel(v as (typeof WHISPER_MODELS)[number])}
                    >
                      <SelectTrigger className="h-8 text-xs"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        {WHISPER_MODELS.map((m) => (
                          <SelectItem key={m} value={m}>{m}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <div>
                    <Label>Whisper Device</Label>
                    <Select
                      value={rtDevice}
                      onValueChange={(v) => setRtDevice(v as (typeof WHISPER_DEVICES)[number])}
                    >
                      <SelectTrigger className="h-8 text-xs"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value="auto">auto (GPU preferred)</SelectItem>
                        <SelectItem value="cuda">cuda (Force GPU)</SelectItem>
                        <SelectItem value="cpu">cpu</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                  <label className="flex items-center justify-between gap-2 text-xs h-8 px-2 rounded-md border border-border bg-background/60 cursor-pointer">
                    <span>Force Whisper ASR</span>
                    <Switch checked={rtForceWhisper} onCheckedChange={setRtForceWhisper} />
                  </label>
                </div>

                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] text-muted-foreground">
                    Reuses the already-downloaded source media (no re-download).
                  </span>
                  <div className="flex items-center gap-2">
                    <Button
                      type="button"
                      variant="ghost"
                      size="xs"
                      onClick={() => setShowRetranscribe(false)}
                    >
                      Cancel
                    </Button>
                    <Button type="submit" size="xs" disabled={retranscribing || isBusy}>
                      <RotateCcw className="h-3 w-3" />
                      {retranscribing ? "Starting..." : "Run Re-transcribe"}
                    </Button>
                  </div>
                </div>
              </form>
            )}

            {showTranscript && hasTranscript && (
              <pre className="max-h-64 overflow-auto rounded-md border border-border bg-background p-3 text-xs font-mono text-zinc-300 whitespace-pre-wrap">
                {job.transcript_txt}
              </pre>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
