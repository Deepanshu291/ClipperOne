import { NextRequest, NextResponse } from "next/server";
import { getBackendUrl } from "@/lib/backend";
import { SourceIntakeSchema } from "@/lib/schemas";

export async function GET() {
  const base = await getBackendUrl();
  try {
    const res = await fetch(`${base}/jobs`, { cache: "no-store" });
    const data = await res.json();
    return NextResponse.json(data, { status: res.status });
  } catch (err) {
    return NextResponse.json({ detail: String(err) }, { status: 502 });
  }
}

export async function POST(req: NextRequest) {
  const base = await getBackendUrl();
  try {
    const ctype = req.headers.get("content-type") || "";
    if (ctype.includes("multipart/form-data")) {
      const incoming = await req.formData();
      const rawFields = {
        source: String(incoming.get("source") ?? ""),
        lang: String(incoming.get("lang") ?? "auto"),
        model: String(incoming.get("model") ?? "small"),
        device: String(incoming.get("device") ?? "auto"),
        height: incoming.get("height") ?? 1080,
        prefer_source_transcript: incoming.get("prefer_source_transcript") === "true",
        force_whisper: incoming.get("force_whisper") === "true",
        audio_only: incoming.get("audio_only") === "true",
        force_redownload: incoming.get("force_redownload") === "true",
      };
      const file = incoming.get("file");
      const parsed = SourceIntakeSchema.safeParse(rawFields);
      if (!parsed.success) {
        return NextResponse.json(
          { detail: parsed.error.issues[0]?.message || "Invalid intake values" },
          { status: 400 }
        );
      }
      if (!parsed.data.source && !(file instanceof File && file.size > 0)) {
        return NextResponse.json(
          { detail: "Provide a source URL/path or upload a video/audio file." },
          { status: 400 }
        );
      }
      const forward = new FormData();
      if (file instanceof File && file.size > 0) {
        forward.append("file", file, file.name);
      } else {
        forward.append("source", parsed.data.source);
      }
      forward.append("lang", parsed.data.lang);
      forward.append("model", parsed.data.model);
      forward.append("device", parsed.data.device);
      forward.append("height", String(parsed.data.height));
      forward.append("prefer_source_transcript", String(parsed.data.prefer_source_transcript));
      forward.append("force_whisper", String(parsed.data.force_whisper));
      forward.append("audio_only", String(parsed.data.audio_only));
      forward.append("force_redownload", String(parsed.data.force_redownload));

      const res = await fetch(`${base}/jobs`, { method: "POST", body: forward });
      const data = await res.json();
      return NextResponse.json(data, { status: res.status });
    }

    const body = await req.json();
    const parsed = SourceIntakeSchema.safeParse(body);
    if (!parsed.success || !parsed.data.source) {
      return NextResponse.json(
        { detail: parsed.success ? "Source is required" : parsed.error.issues[0]?.message },
        { status: 400 }
      );
    }
    const res = await fetch(`${base}/jobs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(parsed.data),
    });
    const data = await res.json();
    return NextResponse.json(data, { status: res.status });
  } catch (err) {
    return NextResponse.json({ detail: String(err) }, { status: 502 });
  }
}
