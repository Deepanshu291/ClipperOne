import { z } from "zod";

export const WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3"] as const;
export const WHISPER_DEVICES = ["auto", "cuda", "cpu"] as const;
export const ASPECT_RATIOS = ["9:16", "1:1", "4:5"] as const;
export const SUBTITLE_STYLES = [
  "auto",
  "hype",
  "comic",
  "arcade",
  "scifi",
  "horror",
  "clean",
  "warm",
  "business",
  "serious",
  "tech",
] as const;
export const FIT_MODES = ["crop", "blur"] as const;
export const SUBTITLE_SCRIPTS = ["hinglish", "original"] as const;
export const QUALITY_MODES = ["high", "fast"] as const;
export const RENDER_DEVICES = ["auto", "gpu", "cpu"] as const;
export const LLM_PROVIDERS = ["ollama", "gemini", "heuristic"] as const;

export const GEMINI_FREE_TIER_MODELS = [
  { id: "gemini-4-hydrogen", label: "gemini-4-hydrogen (Free Tier)" },
  { id: "gemini-3.8-flash", label: "gemini-3.8-flash (Free Tier)" },
  { id: "gemini-3.5-flash-lite", label: "gemini-3.5-flash-lite (Free Tier)" },
] as const;

export const SourceIntakeSchema = z.object({
  source: z.string().trim().optional().default(""),
  lang: z.string().trim().min(1).default("auto"),
  model: z.enum(WHISPER_MODELS).default("small"),
  device: z.enum(WHISPER_DEVICES).default("auto"),
  height: z.coerce.number().int().min(360).max(2160).default(1080),
  prefer_source_transcript: z.boolean().default(true),
  force_whisper: z.boolean().default(false),
  audio_only: z.boolean().default(false),
  force_redownload: z.boolean().default(false),
});

export type SourceIntakeValues = z.infer<typeof SourceIntakeSchema>;

export const RetranscribeSchema = z.object({
  lang: z.string().trim().min(1).default("auto"),
  model: z.enum(WHISPER_MODELS).default("small"),
  device: z.enum(WHISPER_DEVICES).default("auto"),
  prefer_source_transcript: z.boolean().default(true),
  force_whisper: z.boolean().default(false),
  force_retranscribe: z.boolean().default(true),
  force_redownload: z.boolean().default(false),
});

export type RetranscribeValues = z.infer<typeof RetranscribeSchema>;

export const ClipSettingsSchema = z
  .object({
    n: z.coerce.number().int().min(1).max(30).default(10),
    aspect: z.enum(ASPECT_RATIOS).default("9:16"),
    style: z.enum(SUBTITLE_STYLES).default("auto"),
    min_dur: z.coerce.number().min(5).max(300).default(25),
    max_dur: z.coerce.number().min(10).max(600).default(60),
    fit: z.enum(FIT_MODES).default("crop"),
    focus: z.coerce.number().min(0).max(1).default(0.5),
    hook: z.boolean().default(false),
    words: z.coerce.number().refine((v) => v === 2 || v === 3, {
      message: "Words per line must be 2 or 3",
    }).default(3),
    font_size: z.union([
      z.literal(""),
      z.null(),
      z.undefined(),
      z.coerce.number().int().min(24).max(160),
    ]).transform((v) => (v === "" || v === undefined ? null : v)).default(null),
    subtitle_script: z.enum(SUBTITLE_SCRIPTS).default("hinglish"),
    review: z.boolean().default(true),
    quality: z.enum(QUALITY_MODES).default("high"),
    render_device: z.enum(RENDER_DEVICES).default("auto"),
    llm_provider: z.enum(LLM_PROVIDERS).default("ollama"),
    llm_model: z.string().trim().optional().nullable(),
    gemini_api_key: z.string().trim().optional().nullable(),
    ollama_host: z.string().trim().optional().nullable(),
    append: z.boolean().optional().default(false),
  })
  .refine((d) => d.max_dur >= d.min_dur, {
    message: "Max duration must be >= Min duration",
    path: ["max_dur"],
  });

export type ClipSettingsValues = z.infer<typeof ClipSettingsSchema>;

export const ClipItemSchema = z.object({
  n: z.coerce.number().int().min(1),
  start: z.coerce.number().min(0),
  end: z.coerce.number().min(0.5),
  dur: z.coerce.number().optional(),
  title: z.string().min(1, "Title is required"),
  hook: z.string().default(""),
  style: z.string().default("clean"),
  caption: z.string().default(""),
  hashtags: z.array(z.string()).default([]),
  reason: z.string().optional().default(""),
  text: z.string().optional().default(""),
});

export const PlanDocSchema = z.object({
  aspect: z.enum(ASPECT_RATIOS).default("9:16"),
  style: z.string().default("auto"),
  fit: z.enum(FIT_MODES).default("crop"),
  focus: z.coerce.number().min(0).max(1).default(0.5),
  hook_on: z.boolean().default(false),
  words: z.coerce.number().default(3),
  font_size: z.number().int().min(24).max(160).nullable().optional(),
  subtitle_script: z.enum(SUBTITLE_SCRIPTS).default("hinglish"),
  provider: z.string().optional(),
  llm_model: z.string().optional(),
  fix: z.record(z.string(), z.string()).default({}),
  clips: z.array(ClipItemSchema).default([]),
});

export const RenderRequestSchema = z.object({
  only: z.array(z.number().int().min(1)).nullable().optional(),
  quality: z.enum(QUALITY_MODES).default("high"),
  render_device: z.enum(RENDER_DEVICES).default("auto"),
  font_size: z.number().int().min(24).max(160).nullable().optional(),
  subtitle_script: z.enum(SUBTITLE_SCRIPTS).optional(),
  aspect: z.enum(ASPECT_RATIOS).optional(),
  fit: z.enum(FIT_MODES).optional(),
  focus: z.coerce.number().min(0).max(1).optional(),
  hook: z.boolean().optional(),
  words: z.coerce.number().optional(),
});

export const BackendUrlSchema = z.object({
  url: z
    .string()
    .trim()
    .url("Must be a valid http:// or https:// URL")
    .refine((u) => u.startsWith("http://") || u.startsWith("https://"), {
      message: "Must start with http:// or https://",
    }),
});

export interface HealthInfo {
  ok: boolean;
  ffmpeg: boolean;
  ffprobe: boolean;
  yt_dlp: string | null;
  faster_whisper: boolean;
  whisper_gpu_ready: boolean;
  nvenc_ready: boolean;
  cuda_gpus: number;
  gpu_name: string | null;
  supported_compute_types: string[];
  gemini_env_configured: boolean;
  work_dir: string;
}

export interface LlmStatusInfo {
  ollama: {
    installed_cli: boolean;
    running: boolean;
    host: string;
    models: string[];
    error: string | null;
    suggested_models: { name: string; note: string }[];
    install_hints: { windows: string; linux_kaggle: string };
  };
  gemini: {
    env_configured: boolean;
    suggested_models: { name: string; note: string }[];
  };
  styles: Record<string, string>;
}

export interface JobSummary {
  job_id: string;
  source: string;
  source_key: string;
  title: string | null;
  status: string;
  progress: number;
  stage_detail: string | null;
  error: string | null;
  transcript_source: string | null;
  lang: string | null;
  device: string | null;
  compute_type: string | null;
  word_count: number;
  sentence_count: number;
  created_at: number;
  updated_at: number;
}

export interface RenderedClip {
  n: number;
  title: string;
  hook: string;
  style: string;
  encoder?: string;
  start: number;
  end: number;
  dur: number;
  timestamp_range: string;
  youtube_link: string | null;
  caption: string;
  hashtags: string[];
  file_url: string;
  sheet_url: string;
  file_path: string;
  size_mb: number;
}

export interface JobDetail extends JobSummary {
  config?: Record<string, unknown> | null;
  meta?: {
    id?: string;
    title?: string;
    url?: string;
    width?: number;
    height?: number;
    duration?: number;
    reused_from_job?: string;
    is_url?: boolean;
  } | null;
  plan?: z.infer<typeof PlanDocSchema> | null;
  rendered_clips?: RenderedClip[] | null;
  transcript_txt?: string | null;
}
