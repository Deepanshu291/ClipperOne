"use client";

import React, { useState } from "react";
import { Download, FileAudio, Link2, Sparkles, Upload } from "lucide-react";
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
import { SourceIntakeSchema, WHISPER_DEVICES, WHISPER_MODELS } from "@/lib/schemas";

interface SourceSetupCardProps {
  onJobStarted: (jobId: string) => Promise<void>;
}

export function SourceSetupCard({ onJobStarted }: SourceSetupCardProps) {
  const [tab, setTab] = useState<"url" | "file">("url");
  const [source, setSource] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [lang, setLang] = useState("auto");
  const [model, setModel] = useState<(typeof WHISPER_MODELS)[number]>("small");
  const [device, setDevice] = useState<(typeof WHISPER_DEVICES)[number]>("auto");
  const [height, setHeight] = useState("1080");
  const [preferSource, setPreferSource] = useState(true);
  const [forceWhisper, setForceWhisper] = useState(false);
  const [audioOnly, setAudioOnly] = useState(false);
  const [forceRedownload, setForceRedownload] = useState(false);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);

    const parsed = SourceIntakeSchema.safeParse({
      source: tab === "url" ? source : "",
      lang,
      model,
      device,
      height: Number(height),
      prefer_source_transcript: preferSource,
      force_whisper: forceWhisper,
      audio_only: audioOnly,
      force_redownload: forceRedownload,
    });

    if (!parsed.success) {
      setError(parsed.error.issues[0]?.message || "Invalid input");
      return;
    }
    if (tab === "url" && !parsed.data.source) {
      setError("Enter a YouTube, Twitch, Kick, or podcast URL.");
      return;
    }
    if (tab === "file" && !file) {
      setError("Choose a local video or audio file to upload.");
      return;
    }

    setSubmitting(true);
    try {
      const fd = new FormData();
      if (tab === "file" && file) {
        fd.append("file", file);
      } else {
        fd.append("source", parsed.data.source);
      }
      fd.append("lang", parsed.data.lang);
      fd.append("model", parsed.data.model);
      fd.append("device", parsed.data.device);
      fd.append("height", String(parsed.data.height));
      fd.append("prefer_source_transcript", String(parsed.data.prefer_source_transcript));
      fd.append("force_whisper", String(parsed.data.force_whisper));
      fd.append("audio_only", String(parsed.data.audio_only));
      fd.append("force_redownload", String(parsed.data.force_redownload));

      const res = await fetch("/api/jobs", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) {
        setError(data.detail || "Failed to start job");
        return;
      }
      await onJobStarted(data.job_id);
    } catch (err) {
      setError(String(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-2">
          <span className="h-6 w-6 rounded-full bg-primary/15 text-primary text-xs font-bold flex items-center justify-center">
            1
          </span>
          <div>
            <CardTitle>Source Download &amp; Transcript Setup</CardTitle>
            <CardDescription>
              Downloads or reuses cached media, extracts captions or runs GPU Whisper, and registers the source in SQLite.
            </CardDescription>
          </div>
        </div>
      </CardHeader>
      <CardContent>
        <form onSubmit={handleSubmit} className="space-y-4">
          <Tabs value={tab} onValueChange={(v) => setTab(v as "url" | "file")}>
            <TabsList>
              <TabsTrigger value="url">
                <Link2 className="h-3.5 w-3.5 mr-1.5" />
                Video / Podcast URL
              </TabsTrigger>
              <TabsTrigger value="file">
                <Upload className="h-3.5 w-3.5 mr-1.5" />
                Upload File
              </TabsTrigger>
            </TabsList>

            <TabsContent value="url">
              <Label>Source Link (YouTube, Twitch, Kick, podcast)</Label>
              <Input
                value={source}
                onChange={(e) => setSource(e.target.value)}
                placeholder="https://youtu.be/..."
              />
            </TabsContent>

            <TabsContent value="file">
              <Label>Local Video or Audio File</Label>
              <label className="flex items-center justify-between gap-3 rounded-lg border border-dashed border-border bg-background/60 px-4 py-3 cursor-pointer hover:border-primary/50 transition-colors">
                <div className="flex items-center gap-2.5 text-xs text-muted-foreground">
                  <FileAudio className="h-4 w-4 text-primary" />
                  <span>{file ? `${file.name} (${(file.size / 1e6).toFixed(1)} MB)` : "Click to pick .mp4, .mkv, .mp3, .wav..."}</span>
                </div>
                <input
                  type="file"
                  accept="video/*,audio/*"
                  className="hidden"
                  onChange={(e) => setFile(e.target.files?.[0] || null)}
                />
              </label>
            </TabsContent>
          </Tabs>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
            <div>
              <Label>Spoken Language</Label>
              <Input value={lang} onChange={(e) => setLang(e.target.value)} placeholder="auto" />
            </div>
            <div>
              <Label>Whisper Model</Label>
              <Select value={model} onValueChange={(v) => setModel(v as (typeof WHISPER_MODELS)[number])}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  {WHISPER_MODELS.map((m) => (
                    <SelectItem key={m} value={m}>{m}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label>Whisper Device</Label>
              <Select value={device} onValueChange={(v) => setDevice(v as (typeof WHISPER_DEVICES)[number])}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="auto">auto (GPU preferred)</SelectItem>
                  <SelectItem value="cuda">cuda (Force GPU)</SelectItem>
                  <SelectItem value="cpu">cpu</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label>Max Video Height</Label>
              <Select value={height} onValueChange={setHeight}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="1080">1080p</SelectItem>
                  <SelectItem value="720">720p</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 rounded-lg border border-border bg-background/50 p-3">
            <label className="flex items-center justify-between gap-2 text-xs cursor-pointer">
              <span>Extract source captions first</span>
              <Switch checked={preferSource} onCheckedChange={setPreferSource} />
            </label>
            <label className="flex items-center justify-between gap-2 text-xs cursor-pointer">
              <span>Force Whisper ASR</span>
              <Switch checked={forceWhisper} onCheckedChange={setForceWhisper} />
            </label>
            <label className="flex items-center justify-between gap-2 text-xs cursor-pointer">
              <span>Audio only</span>
              <Switch checked={audioOnly} onCheckedChange={setAudioOnly} />
            </label>
            <label className="flex items-center justify-between gap-2 text-xs cursor-pointer">
              <span>Ignore download cache</span>
              <Switch checked={forceRedownload} onCheckedChange={setForceRedownload} />
            </label>
          </div>

          {error && (
            <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-300">
              {error}
            </div>
          )}

          <div className="flex items-center justify-between gap-2 pt-1">
            <span className="text-[11px] text-muted-foreground flex items-center gap-1.5">
              <Sparkles className="h-3.5 w-3.5 text-primary" />
              Clip creation settings unlock right after transcript finishes.
            </span>
            <Button type="submit" disabled={submitting}>
              <Download className="h-4 w-4" />
              {submitting ? "Starting..." : "Download & Create Transcript"}
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}
