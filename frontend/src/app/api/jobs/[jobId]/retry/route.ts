import { NextRequest, NextResponse } from "next/server";
import { getBackendUrl } from "@/lib/backend";
import { RetranscribeSchema } from "@/lib/schemas";

export async function POST(
  req: NextRequest,
  { params }: { params: Promise<{ jobId: string }> }
) {
  const { jobId } = await params;
  const base = await getBackendUrl();
  try {
    const rawBody = await req.json().catch(() => ({}));
    const hasFields = rawBody && typeof rawBody === "object" && Object.keys(rawBody).length > 0;
    let payload: Record<string, unknown> = {};
    if (hasFields) {
      const parsed = RetranscribeSchema.partial().safeParse(rawBody);
      if (!parsed.success) {
        return NextResponse.json(
          { detail: parsed.error.issues[0]?.message || "Invalid re-transcribe options" },
          { status: 400 }
        );
      }
      payload = parsed.data;
    }

    const res = await fetch(`${base}/jobs/${encodeURIComponent(jobId)}/retry`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    return NextResponse.json(data, { status: res.status });
  } catch (err) {
    return NextResponse.json({ detail: String(err) }, { status: 502 });
  }
}
