"use client";

import React, { useEffect, useState } from "react";
import { Bot, Cpu, RefreshCw, Sparkles, Terminal, Wand2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  ASPECT_RATIOS,
  ClipSettingsSchema,
  FIT_MODES,
  GEMINI_FREE_TIER_MODELS,
  QUALITY_MODES,
  SUBTITLE_SCRIPTS,
  SUBTITLE_STYLES,
  type ClipSettingsValues,
  type LlmStatusInfo,
} from "@/lib/schemas";

interface ClipSettingsCardProps {
  llmStatus: LlmStatusInfo | null;
  onRefreshLlm: (ollamaHost?: string) => Promise<void>;
  onCreatePlan: (settings: ClipSettingsValues) => Promise<void>;
  disabled?: boolean;
}

export function ClipSettingsCard({
  llmStatus,
  onRefreshLlm,
  onCreatePlan,
  disabled,
}: ClipSettingsCardProps) {
  const [n, setN] = useState("10");
  const [aspect, setAspect] = useState<(typeof ASPECT_RATIOS)[number]>("9:16");
  const [style, setStyle] = useState<(typeof SUBTITLE_STYLES)[number]>("auto");
  const [minDur, setMinDur] = useState("25");
  const [maxDur, setMaxDur] = useState("60");
  const [fit, setFit] = useState<(typeof FIT_MODES)[number]>("crop");
  const [focus, setFocus] = useState("0.5");
  const [hook, setHook] = useState(false);
  const [words, setWords] = useState("3");
  const [fontSize, setFontSize] = useState("");
  const [subtitleScript, setSubtitleScript] = useState<(typeof SUBTITLE_SCRIPTS)[number]>("hinglish");
  const [review, setReview] = useState(true);
  const [quality, setQuality] = useState<(typeof QUALITY_MODES)[number]>("high");

  const [llmProvider, setLlmProvider] = useState<"ollama" | "gemini" | "heuristic">("ollama");
  const [ollamaHost, setOllamaHost] = useState("http://127.0.0.1:11434");
  const [ollamaModel, setOllamaModel] = useState("");
  const [geminiModel, setGeminiModel] = useState<string>(GEMINI_FREE_TIER_MODELS[0].id);
  const [geminiApiKey, setGeminiApiKey] = useState("");
  const [pullingModel, setPullingModel] = useState<string | null>(null);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const ol = llmStatus?.ollama;

  useEffect(() => {
    if (ol?.models?.length && !ollamaModel) {
      setOllamaModel(ol.models[0]);
    }
  }, [ol?.models, ollamaModel]);

  async function handlePullOllama(modelName: string) {
    setPullingModel(modelName);
    setError(null);
    try {
      const res = await fetch("/api/llm/ollama/pull", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: modelName, ollama_host: ollamaHost }),
      });
      const d = await res.json();
      if (!res.ok) {
        setError(d.detail || `Failed to pull ${modelName}`);
      } else {
        await onRefreshLlm(ollamaHost);
        setOllamaModel(modelName);
      }
    } finally {
      setPullingModel(null);
    }
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);

    const raw = {
      n: Number(n),
      aspect,
      style,
      min_dur: Number(minDur),
      max_dur: Number(maxDur),
      fit,
      focus: Number(focus),
      hook,
      words: Number(words),
      font_size: fontSize.trim() ? Number(fontSize) : null,
      subtitle_script: subtitleScript,
      review,
      quality,
      render_device: "auto" as const,
      llm_provider: llmProvider,
      llm_model:
        llmProvider === "ollama"
          ? ollamaModel || ol?.models?.[0] || "qwen2.5:7b"
          : llmProvider === "gemini"
          ? geminiModel
          : null,
      gemini_api_key: geminiApiKey.trim() || null,
      ollama_host: ollamaHost.trim() || null,
      append: false,
    };

    const parsed = ClipSettingsSchema.safeParse(raw);
    if (!parsed.success) {
      setError(parsed.error.issues[0]?.message || "Invalid clip settings");
      return;
    }

    setSubmitting(true);
    try {
      await onCreatePlan(parsed.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-2">
          <span className="h-6 w-6 rounded-full bg-primary/15 text-primary text-xs font-bold flex items-center justify-center">
            2
          </span>
          <div>
            <CardTitle>Clip Creation Settings &amp; AI Planner (MASTER_PROMPT)</CardTitle>
            <CardDescription>
              Unlocked after Step 1. Configure aspect ratio, Hinglish/original script, font size, framing, and local Ollama or Gemini AI.
            </CardDescription>
          </div>
        </div>
      </CardHeader>
      <CardContent>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
            <div>
              <Label>Number of Clips</Label>
              <Input type="number" min={1} max={30} value={n} onChange={(e) => setN(e.target.value)} />
            </div>
            <div>
              <Label>Aspect Ratio</Label>
              <Select value={aspect} onValueChange={(v) => setAspect(v as (typeof ASPECT_RATIOS)[number])}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="9:16">9:16 (Reel / Short / TikTok)</SelectItem>
                  <SelectItem value="1:1">1:1 (Instagram Square)</SelectItem>
                  <SelectItem value="4:5">4:5 (Instagram Portrait)</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label>Subtitle Typography</Label>
              <Select value={style} onValueChange={(v) => setStyle(v as (typeof SUBTITLE_STYLES)[number])}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  {SUBTITLE_STYLES.map((s) => (
                    <SelectItem key={s} value={s}>
                      {s === "auto" ? "auto (match topic & tone)" : s}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label>Clip Length (Min / Max sec)</Label>
              <div className="grid grid-cols-2 gap-2">
                <Input type="number" min={5} value={minDur} onChange={(e) => setMinDur(e.target.value)} />
                <Input type="number" min={10} value={maxDur} onChange={(e) => setMaxDur(e.target.value)} />
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
            <div>
              <Label>Wide Video Framing</Label>
              <Select value={fit} onValueChange={(v) => setFit(v as (typeof FIT_MODES)[number])}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="crop">crop (fill frame)</SelectItem>
                  <SelectItem value="blur">blur (whole frame + blur bg)</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label>Horizontal Focus</Label>
              <Select value={focus} onValueChange={setFocus}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="0.3">left (0.3)</SelectItem>
                  <SelectItem value="0.5">center (0.5)</SelectItem>
                  <SelectItem value="0.7">right (0.7)</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label>Subtitle Script (Default: Hinglish)</Label>
              <Select
                value={subtitleScript}
                onValueChange={(v) => setSubtitleScript(v as (typeof SUBTITLE_SCRIPTS)[number])}
              >
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="hinglish">Hinglish (Romanized Hindi + En)</SelectItem>
                  <SelectItem value="original">Original Spoken Script</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label>Subtitle Font Size (px)</Label>
              <Input
                type="number"
                min={24}
                max={160}
                value={fontSize}
                onChange={(e) => setFontSize(e.target.value)}
                placeholder="Auto (style default)"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 rounded-lg border border-border bg-background/50 p-3">
            <div>
              <Label>Words / Subtitle Line</Label>
              <Select value={words} onValueChange={setWords}>
                <SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="3">3 words</SelectItem>
                  <SelectItem value="2">2 words</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label>Render Quality</Label>
              <Select value={quality} onValueChange={(v) => setQuality(v as (typeof QUALITY_MODES)[number])}>
                <SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="high">High (CRF 18 / CQ 19)</SelectItem>
                  <SelectItem value="fast">Fast (CRF 21 / CQ 22)</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <label className="flex items-center justify-between gap-2 text-xs pt-4 cursor-pointer">
              <span>Hook title card</span>
              <Switch checked={hook} onCheckedChange={setHook} />
            </label>
            <label className="flex items-center justify-between gap-2 text-xs pt-4 cursor-pointer">
              <span>Review plan before render</span>
              <Switch checked={review} onCheckedChange={setReview} />
            </label>
          </div>

          <div className="rounded-xl border border-border bg-background/60 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
              <div className="text-xs font-semibold flex items-center gap-1.5">
                <Bot className="h-4 w-4 text-primary" />
                AI Clip Planner Model
              </div>
              {ol && (
                <Badge variant={ol.running && ol.models.length > 0 ? "success" : "warning"}>
                  {ol.running
                    ? `Ollama running (${ol.models.length} model${ol.models.length === 1 ? "" : "s"})`
                    : "Ollama offline"}
                </Badge>
              )}
            </div>

            <Tabs
              value={llmProvider}
              onValueChange={(v) => setLlmProvider(v as "ollama" | "gemini" | "heuristic")}
            >
              <TabsList>
                <TabsTrigger value="ollama">
                  <Cpu className="h-3.5 w-3.5 mr-1.5" />
                  Local Ollama
                </TabsTrigger>
                <TabsTrigger value="gemini">
                  <Sparkles className="h-3.5 w-3.5 mr-1.5" />
                  Gemini Free Tier
                </TabsTrigger>
                <TabsTrigger value="heuristic">Heuristic (No LLM)</TabsTrigger>
              </TabsList>

              <TabsContent value="ollama" className="space-y-3">
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <div>
                    <div className="flex items-center justify-between">
                      <Label>Installed Ollama Model</Label>
                      <button
                        type="button"
                        onClick={() => onRefreshLlm(ollamaHost)}
                        className="text-[11px] text-primary hover:underline inline-flex items-center gap-1 mb-1 cursor-pointer"
                      >
                        <RefreshCw className="h-3 w-3" /> Refresh
                      </button>
                    </div>
                    {ol?.models?.length ? (
                      <Select value={ollamaModel || ol.models[0]} onValueChange={setOllamaModel}>
                        <SelectTrigger><SelectValue /></SelectTrigger>
                        <SelectContent>
                          {ol.models.map((m) => (
                            <SelectItem key={m} value={m}>{m}</SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    ) : (
                      <Input
                        value={ollamaModel}
                        onChange={(e) => setOllamaModel(e.target.value)}
                        placeholder="qwen2.5:7b"
                      />
                    )}
                  </div>
                  <div>
                    <Label>Ollama Host</Label>
                    <Input value={ollamaHost} onChange={(e) => setOllamaHost(e.target.value)} />
                  </div>
                </div>

                {ol && (
                  <div className="rounded-lg border border-dashed border-border bg-card/50 p-3 text-xs space-y-2">
                    <div className="font-medium text-muted-foreground flex items-center gap-1.5">
                      <Terminal className="h-3.5 w-3.5" />
                      {ol.models.length > 0
                        ? "Suggested local models (click to pull):"
                        : "No pulled Ollama models detected — install/pull one or switch to Gemini Free Tier:"}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {ol.suggested_models.map((s) => (
                        <Button
                          key={s.name}
                          type="button"
                          variant="outline"
                          size="xs"
                          disabled={!ol.running || Boolean(pullingModel)}
                          onClick={() => handlePullOllama(s.name)}
                          title={s.note}
                        >
                          {pullingModel === s.name ? "Pulling..." : `Pull ${s.name}`}
                        </Button>
                      ))}
                    </div>
                    {!ol.running && (
                      <div className="text-[11px] font-mono text-muted-foreground space-y-1 pt-1">
                        <div>Windows: {ol.install_hints.windows}</div>
                        <div>Linux/Kaggle: {ol.install_hints.linux_kaggle}</div>
                      </div>
                    )}
                  </div>
                )}
              </TabsContent>

              <TabsContent value="gemini" className="grid grid-cols-1 md:grid-cols-2 gap-3">
                <div>
                  <Label>Gemini Model (Current Free Tier)</Label>
                  <Select value={geminiModel} onValueChange={setGeminiModel}>
                    <SelectTrigger><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {GEMINI_FREE_TIER_MODELS.map((m) => (
                        <SelectItem key={m.id} value={m.id}>{m.label}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div>
                  <Label>
                    Gemini API Key{" "}
                    {llmStatus?.gemini?.env_configured && (
                      <span className="text-emerald-400">(server env key detected)</span>
                    )}
                  </Label>
                  <Input
                    type="password"
                    value={geminiApiKey}
                    onChange={(e) => setGeminiApiKey(e.target.value)}
                    placeholder="AIza... (optional if GEMINI_API_KEY env set)"
                  />
                </div>
              </TabsContent>

              <TabsContent value="heuristic">
                <p className="text-xs text-muted-foreground">
                  Uses deterministic hook-phrase, number density, and YouTube replay heatmap scoring locally with zero LLM calls.
                </p>
              </TabsContent>
            </Tabs>
          </div>

          {error && (
            <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-300">
              {error}
            </div>
          )}

          <div className="flex justify-end">
            <Button type="submit" disabled={disabled || submitting}>
              <Wand2 className="h-4 w-4" />
              {submitting ? "Planning..." : review ? "Create Clip Plan" : "Plan & Auto-Render"}
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}
