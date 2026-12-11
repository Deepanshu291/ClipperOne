import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";
import { getBackendUrl } from "@/lib/backend";

const PullSchema = z.object({
  model: z.string().trim().min(1, "Model name is required"),
  ollama_host: z.string().trim().optional().nullable(),
});

export async function POST(req: NextRequest) {
  const base = await getBackendUrl();
  try {
    const body = await req.json();
    const parsed = PullSchema.safeParse(body);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: parsed.error.issues[0]?.message || "Invalid request" },
        { status: 400 }
      );
    }
    const res = await fetch(`${base}/llm/ollama/pull`, {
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
