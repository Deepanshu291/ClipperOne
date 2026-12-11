"use client";

import React, { useState } from "react";
import { Check, Copy, Download, ExternalLink, Maximize2, RotateCcw, Trash2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import type { RenderedClip } from "@/lib/schemas";

interface RenderedClipsCardProps {
  jobId: string;
  clips: RenderedClip[];
  onRerenderOne: (clipN: number) => Promise<void>;
  onDeleteOne: (clipN: number) => Promise<void>;
  onDeleteAll: () => Promise<void>;
}

export function RenderedClipsCard({
  jobId,
  clips,
  onRerenderOne,
  onDeleteOne,
  onDeleteAll,
}: RenderedClipsCardProps) {
  const [sheetPreview, setSheetPreview] = useState<RenderedClip | null>(null);
  const [copiedN, setCopiedN] = useState<number | null>(null);
  const [rerenderingN, setRerenderingN] = useState<number | null>(null);
  const [deletingN, setDeletingN] = useState<number | null>(null);
  const [deletingAll, setDeletingAll] = useState(false);

  function copySocial(item: RenderedClip) {
    const text = `${item.caption}\n\n${(item.hashtags || []).join(" ")}`.trim();
    navigator.clipboard.writeText(text);
    setCopiedN(item.n);
    setTimeout(() => setCopiedN(null), 1500);
  }

  async function handleRerender(n: number) {
    setRerenderingN(n);
    try {
      await onRerenderOne(n);
    } finally {
      setRerenderingN(null);
    }
  }

  async function handleDeleteOne(n: number) {
    setDeletingN(n);
    try {
      await onDeleteOne(n);
    } finally {
      setDeletingN(null);
    }
  }

  async function handleDeleteAll() {
    setDeletingAll(true);
    try {
      await onDeleteAll();
    } finally {
      setDeletingAll(false);
    }
  }

  return (
    <Card>
      <CardHeader className="flex flex-row items-start justify-between gap-4">
        <div className="flex items-center gap-2">
          <span className="h-6 w-6 rounded-full bg-emerald-500/20 text-emerald-300 text-xs font-bold flex items-center justify-center">
            4
          </span>
          <div>
            <CardTitle>Rendered Clips &amp; QA Contact Sheets</CardTitle>
            <CardDescription>
              Inspect contact sheets to verify framing &amp; subtitles, preview playback, or download MP4s.
            </CardDescription>
          </div>
        </div>
        {clips.length > 0 && (
          <Button
            type="button"
            size="sm"
            variant="destructive"
            disabled={deletingAll}
            onClick={handleDeleteAll}
          >
            <Trash2 className="h-3.5 w-3.5" />
            {deletingAll ? "Clearing..." : "Clear All Clips"}
          </Button>
        )}
      </CardHeader>
      <CardContent className="space-y-4">
        {clips.map((item) => {
          const mp4Src = `/api${item.file_url}`;
          const sheetSrc = `/api${item.sheet_url}?t=${item.size_mb}`;
          return (
            <div
              key={item.n}
              className="grid grid-cols-1 md:grid-cols-[260px_1fr] gap-4 rounded-xl border border-border bg-background/70 p-4"
            >
              <div className="space-y-2.5">
                <video
                  controls
                  preload="metadata"
                  src={mp4Src}
                  className="w-full rounded-lg bg-black max-h-[460px] border border-border"
                />
                <div className="flex items-center justify-between gap-2">
                  <Button asChild size="sm" variant="outline" className="flex-1">
                    <a href={mp4Src} download>
                      <Download className="h-3.5 w-3.5" />
                      MP4 ({item.size_mb} MB)
                    </a>
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    disabled={rerenderingN === item.n || deletingN === item.n}
                    onClick={() => handleRerender(item.n)}
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    {rerenderingN === item.n ? "..." : "Re-render"}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="destructive"
                    title="Delete generated clip"
                    disabled={deletingN === item.n || rerenderingN === item.n}
                    onClick={() => handleDeleteOne(item.n)}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </Button>
                </div>
              </div>

              <div className="flex flex-col justify-between space-y-3">
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-sm font-semibold">
                      #{item.n} — {item.title}
                    </span>
                    <Badge variant="primary">{item.style}</Badge>
                    <Badge variant="default">{item.dur}s</Badge>
                    {item.encoder && (
                      <Badge variant={item.encoder === "h264_nvenc" ? "success" : "default"}>
                        {item.encoder}
                      </Badge>
                    )}
                  </div>

                  <div className="text-xs text-muted-foreground flex flex-wrap items-center gap-2">
                    <span>Hook: {item.hook || "—"}</span>
                    <span>·</span>
                    {item.youtube_link ? (
                      <a
                        href={item.youtube_link}
                        target="_blank"
                        rel="noreferrer"
                        className="text-primary hover:underline inline-flex items-center gap-1"
                      >
                        Source {item.timestamp_range}
                        <ExternalLink className="h-3 w-3" />
                      </a>
                    ) : (
                      <span>Source {item.timestamp_range}</span>
                    )}
                  </div>

                  <div className="rounded-lg border border-border bg-card/60 p-3 space-y-1.5">
                    <div className="flex items-start justify-between gap-2">
                      <p className="text-xs text-foreground">{item.caption}</p>
                      <Button
                        type="button"
                        size="xs"
                        variant="ghost"
                        onClick={() => copySocial(item)}
                      >
                        {copiedN === item.n ? (
                          <Check className="h-3.5 w-3.5 text-emerald-400" />
                        ) : (
                          <Copy className="h-3.5 w-3.5" />
                        )}
                      </Button>
                    </div>
                    <div className="text-xs text-indigo-300">
                      {(item.hashtags || []).join(" ")}
                    </div>
                  </div>
                </div>

                <div>
                  <div className="flex items-center justify-between text-[11px] text-muted-foreground mb-1">
                    <span>QA Contact Sheet</span>
                    <button
                      type="button"
                      onClick={() => setSheetPreview(item)}
                      className="text-primary hover:underline inline-flex items-center gap-1 cursor-pointer"
                    >
                      <Maximize2 className="h-3 w-3" /> Expand
                    </button>
                  </div>
                  <img
                    src={sheetSrc}
                    alt={`QA sheet for clip ${item.n}`}
                    onClick={() => setSheetPreview(item)}
                    className="w-full rounded-lg border border-border cursor-pointer hover:opacity-90 transition-opacity"
                  />
                </div>
              </div>
            </div>
          );
        })}
      </CardContent>

      <Dialog open={Boolean(sheetPreview)} onOpenChange={(o) => !o && setSheetPreview(null)}>
        <DialogContent className="max-w-4xl">
          <DialogHeader>
            <DialogTitle>
              QA Contact Sheet — #{sheetPreview?.n} {sheetPreview?.title} ({jobId})
            </DialogTitle>
          </DialogHeader>
          {sheetPreview && (
            <img
              src={`/api${sheetPreview.sheet_url}?t=${sheetPreview.size_mb}`}
              alt="Full QA sheet"
              className="w-full rounded-lg border border-border"
            />
          )}
        </DialogContent>
      </Dialog>
    </Card>
  );
}
