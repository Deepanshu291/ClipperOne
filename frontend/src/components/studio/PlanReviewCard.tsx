"use client";

import React, { useEffect, useState } from "react";
import { Cpu, Play, Plus, Trash2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Textarea } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  PlanDocSchema,
  RENDER_DEVICES,
  SUBTITLE_SCRIPTS,
  SUBTITLE_STYLES,
  type ClipItemSchema,
  type RenderRequestSchema,
} from "@/lib/schemas";
import type { z } from "zod";

type PlanDoc = z.infer<typeof PlanDocSchema>;
type ClipItem = z.infer<typeof ClipItemSchema>;
type RenderReq = z.infer<typeof RenderRequestSchema>;

interface PlanReviewCardProps {
  plan: PlanDoc;
  nvencReady?: boolean;
  onGenerateMore: () => Promise<void>;
  onSaveAndRender: (updatedPlan: PlanDoc, renderOpts: RenderReq) => Promise<void>;
}

export function PlanReviewCard({
  plan,
  nvencReady,
  onGenerateMore,
  onSaveAndRender,
}: PlanReviewCardProps) {
  const [clips, setClips] = useState<ClipItem[]>(plan.clips || []);
  const [fixText, setFixText] = useState(JSON.stringify(plan.fix || {}, null, 2));
  const [renderDevice, setRenderDevice] = useState<(typeof RENDER_DEVICES)[number]>("auto");
  const [fontSize, setFontSize] = useState(plan.font_size ? String(plan.font_size) : "");
  const [subtitleScript, setSubtitleScript] = useState<(typeof SUBTITLE_SCRIPTS)[number]>(
    plan.subtitle_script || "hinglish"
  );
  const [appending, setAppending] = useState(false);
  const [rendering, setRendering] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setClips(plan.clips || []);
    setFixText(JSON.stringify(plan.fix || {}, null, 2));
    setFontSize(plan.font_size ? String(plan.font_size) : "");
    setSubtitleScript(plan.subtitle_script || "hinglish");
  }, [plan]);

  function updateClip(idx: number, patch: Partial<ClipItem>) {
    setClips((prev) => prev.map((c, i) => (i === idx ? { ...c, ...patch } : c)));
  }

  function removeClip(idx: number) {
    setClips((prev) => prev.filter((_, i) => i !== idx));
  }

  async function handleMore() {
    setAppending(true);
    setError(null);
    try {
      await onGenerateMore();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setAppending(false);
    }
  }

  async function handleRender() {
    setError(null);
    let parsedFix: Record<string, string> = {};
    try {
      parsedFix = JSON.parse(fixText || "{}");
    } catch {
      setError("Word Spelling Fixes must be valid JSON.");
      return;
    }

    const parsedPlan = PlanDocSchema.safeParse({
      ...plan,
      font_size: fontSize.trim() ? Number(fontSize) : null,
      subtitle_script: subtitleScript,
      fix: parsedFix,
      clips,
    });
    if (!parsedPlan.success) {
      setError(parsedPlan.error.issues[0]?.message || "Invalid clip plan");
      return;
    }
    if (parsedPlan.data.clips.length === 0) {
      setError("Add or keep at least 1 clip before rendering.");
      return;
    }

    setRendering(true);
    try {
      await onSaveAndRender(parsedPlan.data, {
        quality: "high",
        render_device: renderDevice,
        font_size: parsedPlan.data.font_size,
        subtitle_script: parsedPlan.data.subtitle_script,
        aspect: parsedPlan.data.aspect,
        fit: parsedPlan.data.fit,
        focus: parsedPlan.data.focus,
        hook: parsedPlan.data.hook_on,
        words: parsedPlan.data.words,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setRendering(false);
    }
  }

  const selectableStyles = SUBTITLE_STYLES.filter((s) => s !== "auto");

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <span className="h-6 w-6 rounded-full bg-primary/15 text-primary text-xs font-bold flex items-center justify-center">
              3
            </span>
            <div>
              <CardTitle>Review &amp; Edit Clip Plan</CardTitle>
              <CardDescription>
                Planned by {plan.provider || "ai"} ({plan.llm_model || "auto"}) · {plan.aspect} · {plan.fit} (focus={plan.focus})
              </CardDescription>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="w-36">
              <Select
                value={subtitleScript}
                onValueChange={(v) => setSubtitleScript(v as (typeof SUBTITLE_SCRIPTS)[number])}
              >
                <SelectTrigger className="h-8 text-xs"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="hinglish">Script: Hinglish</SelectItem>
                  <SelectItem value="original">Script: Original</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <Input
              type="number"
              min={24}
              max={160}
              value={fontSize}
              onChange={(e) => setFontSize(e.target.value)}
              placeholder="Font px (auto)"
              className="w-28 h-8 text-xs"
              title="Subtitle font size in px"
            />

            <div className="w-48">
              <Select
                value={renderDevice}
                onValueChange={(v) => setRenderDevice(v as (typeof RENDER_DEVICES)[number])}
              >
                <SelectTrigger className="h-8 text-xs">
                  <Cpu className="h-3.5 w-3.5 mr-1 text-primary" />
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="auto">
                    Render: Auto ({nvencReady ? "NVENC" : "CPU"})
                  </SelectItem>
                  <SelectItem value="gpu">Render: GPU (h264_nvenc)</SelectItem>
                  <SelectItem value="cpu">Render: CPU (libx264)</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <Button type="button" variant="outline" size="sm" onClick={handleMore} disabled={appending}>
              <Plus className="h-3.5 w-3.5" />
              {appending ? "Generating..." : "More Clips"}
            </Button>

            <Button type="button" variant="success" size="sm" onClick={handleRender} disabled={rendering}>
              <Play className="h-3.5 w-3.5" />
              {rendering ? "Starting Render..." : "Render Approved Clips"}
            </Button>
          </div>
        </div>
      </CardHeader>

      <CardContent className="space-y-3">
        {clips.map((c, idx) => {
          const dur = Math.max(0, c.end - c.start).toFixed(1);
          const hookWords = (c.hook || "").trim().split(/\s+/).filter(Boolean).length;
          return (
            <div
              key={`${c.n}-${idx}`}
              className="rounded-lg border border-border bg-background/60 p-3.5 space-y-3"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Badge variant="primary">Clip #{c.n}</Badge>
                  <Badge variant="default">{dur}s</Badge>
                  {hookWords > 12 && (
                    <Badge variant="warning">Hook is {hookWords} words (aim &lt;= 12)</Badge>
                  )}
                </div>
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  className="text-red-400 hover:text-red-300 hover:bg-red-500/10"
                  onClick={() => removeClip(idx)}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  Remove
                </Button>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
                <div>
                  <Label>Start (sec)</Label>
                  <Input
                    type="number"
                    step="0.1"
                    value={c.start}
                    onChange={(e) => updateClip(idx, { start: parseFloat(e.target.value) || 0 })}
                  />
                </div>
                <div>
                  <Label>End (sec)</Label>
                  <Input
                    type="number"
                    step="0.1"
                    value={c.end}
                    onChange={(e) => updateClip(idx, { end: parseFloat(e.target.value) || 0 })}
                  />
                </div>
                <div>
                  <Label>Style</Label>
                  <Select value={c.style} onValueChange={(v) => updateClip(idx, { style: v })}>
                    <SelectTrigger><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {selectableStyles.map((s) => (
                        <SelectItem key={s} value={s}>{s}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div>
                  <Label>Title</Label>
                  <Input
                    value={c.title}
                    onChange={(e) => updateClip(idx, { title: e.target.value })}
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                <div>
                  <Label>Hook Card (&lt;= 12 words, no emoji)</Label>
                  <Input
                    value={c.hook}
                    onChange={(e) => updateClip(idx, { hook: e.target.value })}
                  />
                </div>
                <div>
                  <Label>Social Caption</Label>
                  <Input
                    value={c.caption}
                    onChange={(e) => updateClip(idx, { caption: e.target.value })}
                  />
                </div>
              </div>

              {c.text && (
                <p className="text-xs text-muted-foreground leading-relaxed border-t border-border/60 pt-2">
                  {c.text}
                </p>
              )}
            </div>
          );
        })}

        <div>
          <Label>Word Spelling &amp; Hinglish Fixes JSON (<code>{`{"misheard": "corrected"}`}</code>)</Label>
          <Textarea rows={3} value={fixText} onChange={(e) => setFixText(e.target.value)} />
        </div>

        {error && (
          <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-300">
            {error}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
