"use client";

import React, { useState } from "react";
import {
  Film,
  Plus,
  Search,
  Server,
  Trash2,
  FolderX,
  CheckCircle2,
  AlertTriangle,
  Loader2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { BackendUrlSchema, type JobSummary } from "@/lib/schemas";
import { cn } from "@/lib/utils";

interface SidebarProps {
  jobs: JobSummary[];
  activeJobId: string | null;
  backendUrl: string;
  onSelectJob: (jobId: string) => void;
  onNewSource: () => void;
  onDeleteJob: (jobId: string, purgeSource: boolean) => Promise<void>;
  onChangeBackendUrl: (url: string) => Promise<void>;
}

function statusBadgeVariant(status: string) {
  if (status === "error") return "destructive" as const;
  if (status === "done" || status === "transcript_ready") return "success" as const;
  if (status === "awaiting_review") return "primary" as const;
  return "warning" as const;
}

export function Sidebar({
  jobs,
  activeJobId,
  backendUrl,
  onSelectJob,
  onNewSource,
  onDeleteJob,
  onChangeBackendUrl,
}: SidebarProps) {
  const [query, setQuery] = useState("");
  const [confirmDelete, setConfirmDelete] = useState<{
    job: JobSummary;
    purgeSource: boolean;
  } | null>(null);
  const [deleting, setDeleting] = useState(false);

  const [backendDialogOpen, setBackendDialogOpen] = useState(false);
  const [urlInput, setUrlInput] = useState(backendUrl);
  const [urlError, setUrlError] = useState<string | null>(null);
  const [savingUrl, setSavingUrl] = useState(false);

  const filtered = jobs.filter((j) => {
    const q = query.trim().toLowerCase();
    if (!q) return true;
    return (
      (j.title || "").toLowerCase().includes(q) ||
      j.job_id.toLowerCase().includes(q) ||
      j.source.toLowerCase().includes(q)
    );
  });

  async function handleConfirmDelete() {
    if (!confirmDelete) return;
    setDeleting(true);
    try {
      await onDeleteJob(confirmDelete.job.job_id, confirmDelete.purgeSource);
      setConfirmDelete(null);
    } finally {
      setDeleting(false);
    }
  }

  async function handleSaveBackendUrl(e: React.FormEvent) {
    e.preventDefault();
    const parsed = BackendUrlSchema.safeParse({ url: urlInput });
    if (!parsed.success) {
      setUrlError(parsed.error.issues[0]?.message || "Invalid URL");
      return;
    }
    setUrlError(null);
    setSavingUrl(true);
    try {
      await onChangeBackendUrl(parsed.data.url);
      setBackendDialogOpen(false);
    } catch (err) {
      setUrlError(String(err));
    } finally {
      setSavingUrl(false);
    }
  }

  return (
    <aside className="w-full lg:w-80 shrink-0 border-b lg:border-b-0 lg:border-r border-border bg-[#0c0c10] flex flex-col lg:h-screen lg:sticky lg:top-0">
      <div className="p-4 border-b border-border flex items-center justify-between gap-2">
        <div className="flex items-center gap-2.5">
          <div className="h-8 w-8 rounded-lg bg-primary/15 border border-primary/30 flex items-center justify-center text-primary">
            <Film className="h-4 w-4" />
          </div>
          <div>
            <div className="text-sm font-semibold leading-tight">Simple Clipper</div>
            <div className="text-[11px] text-muted-foreground">Next.js Studio</div>
          </div>
        </div>
        <Button size="sm" onClick={onNewSource}>
          <Plus className="h-3.5 w-3.5" />
          New
        </Button>
      </div>

      <div className="p-3 border-b border-border">
        <div className="relative">
          <Search className="h-3.5 w-3.5 text-muted-foreground absolute left-2.5 top-2.5" />
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter by title or job ID..."
            className="pl-8 h-8 text-xs"
          />
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-2.5 space-y-1.5 max-h-64 lg:max-h-none">
        {filtered.length === 0 ? (
          <div className="text-xs text-muted-foreground text-center py-8 px-3">
            {jobs.length === 0
              ? "No sources registered yet. Start Step 1 to create a job."
              : "No matching jobs."}
          </div>
        ) : (
          filtered.map((job) => {
            const active = job.job_id === activeJobId;
            return (
              <div
                key={job.job_id}
                onClick={() => onSelectJob(job.job_id)}
                className={cn(
                  "group rounded-lg border p-2.5 cursor-pointer transition-all",
                  active
                    ? "bg-primary/10 border-primary/50"
                    : "bg-card/40 border-transparent hover:border-border hover:bg-card"
                )}
              >
                <div
                  className="text-xs font-semibold truncate text-foreground"
                  title={job.title || job.source}
                >
                  {job.title || job.source || "Untitled source"}
                </div>

                <div className="mt-1 flex items-center justify-between gap-2">
                  <span className="text-[11px] font-mono text-muted-foreground truncate">
                    {job.job_id}
                  </span>
                  <Badge variant={statusBadgeVariant(job.status)} className="text-[10px] px-1.5 py-0">
                    {job.status === "transcribing_whisper" || job.status === "rendering" ? (
                      <Loader2 className="h-2.5 w-2.5 animate-spin" />
                    ) : job.status === "error" ? (
                      <AlertTriangle className="h-2.5 w-2.5" />
                    ) : job.status === "done" || job.status === "transcript_ready" ? (
                      <CheckCircle2 className="h-2.5 w-2.5" />
                    ) : null}
                    {job.status}
                  </Badge>
                </div>

                <div
                  className="mt-2 flex items-center gap-1.5"
                  onClick={(e) => e.stopPropagation()}
                >
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    className="h-6 text-[10px] px-2 text-muted-foreground hover:text-foreground"
                    onClick={() => setConfirmDelete({ job, purgeSource: false })}
                    title="Delete this job record"
                  >
                    <Trash2 className="h-3 w-3" />
                    Del Job
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    className="h-6 text-[10px] px-2 border-red-500/30 text-red-300 hover:bg-red-500/15 hover:text-red-200"
                    onClick={() => setConfirmDelete({ job, purgeSource: true })}
                    title="Delete job and all downloaded source files for this video"
                  >
                    <FolderX className="h-3 w-3" />
                    Del + Source
                  </Button>
                </div>
              </div>
            );
          })
        )}
      </div>

      <div className="p-3 border-t border-border bg-card/40">
        <div className="flex items-center justify-between gap-2">
          <div className="min-w-0">
            <div className="text-[10px] uppercase tracking-wider text-muted-foreground">
              Python Backend
            </div>
            <div className="text-xs font-mono truncate text-foreground" title={backendUrl}>
              {backendUrl}
            </div>
          </div>
          <Button
            variant="outline"
            size="xs"
            onClick={() => {
              setUrlInput(backendUrl);
              setUrlError(null);
              setBackendDialogOpen(true);
            }}
          >
            <Server className="h-3 w-3" />
            Switch
          </Button>
        </div>
      </div>

      <Dialog open={Boolean(confirmDelete)} onOpenChange={(o) => !o && setConfirmDelete(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>
              {confirmDelete?.purgeSource ? "Delete Job & Source Files?" : "Delete Job?"}
            </DialogTitle>
          </DialogHeader>
          <p className="text-xs text-muted-foreground leading-relaxed">
            {confirmDelete?.purgeSource ? (
              <>
                This will remove job <code className="text-foreground">{confirmDelete?.job.job_id}</code>{" "}
                and delete all cached downloaded media, transcripts, and rendered clips for{" "}
                <strong className="text-foreground">{confirmDelete?.job.title}</strong>.
              </>
            ) : (
              <>
                This will remove job <code className="text-foreground">{confirmDelete?.job.job_id}</code>{" "}
                and its outputs (cached source media is kept if referenced by another job).
              </>
            )}
          </p>
          <div className="mt-4 flex justify-end gap-2">
            <Button variant="outline" size="sm" onClick={() => setConfirmDelete(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              size="sm"
              disabled={deleting}
              onClick={handleConfirmDelete}
            >
              {deleting ? "Deleting..." : confirmDelete?.purgeSource ? "Delete Job + Source" : "Delete Job"}
            </Button>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={backendDialogOpen} onOpenChange={setBackendDialogOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Python Backend Target (Local or Kaggle)</DialogTitle>
          </DialogHeader>
          <form onSubmit={handleSaveBackendUrl} className="space-y-3">
            <div>
              <Label>Python FastAPI URL</Label>
              <Input
                value={urlInput}
                onChange={(e) => setUrlInput(e.target.value)}
                placeholder="http://127.0.0.1:8000 or https://xxx.trycloudflare.com"
              />
              {urlError && <p className="text-xs text-red-400 mt-1">{urlError}</p>}
            </div>
            <div className="flex flex-wrap gap-1.5">
              <Button
                type="button"
                variant="secondary"
                size="xs"
                onClick={() => setUrlInput("http://127.0.0.1:8000")}
              >
                Local (127.0.0.1:8000)
              </Button>
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <Button type="button" variant="outline" size="sm" onClick={() => setBackendDialogOpen(false)}>
                Cancel
              </Button>
              <Button type="submit" size="sm" disabled={savingUrl}>
                {savingUrl ? "Saving..." : "Connect Backend"}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </aside>
  );
}
