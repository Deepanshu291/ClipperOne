import { NextRequest, NextResponse } from "next/server";
import { getBackendUrl } from "@/lib/backend";

export async function GET(req: NextRequest) {
  const base = await getBackendUrl();
  const host = req.nextUrl.searchParams.get("ollama_host") || "";
  const qs = host ? `?ollama_host=${encodeURIComponent(host)}` : "";
  try {
    const res = await fetch(`${base}/llm/status${qs}`, { cache: "no-store" });
    const data = await res.json();
    return NextResponse.json(data, { status: res.status });
  } catch (err) {
    return NextResponse.json({ detail: String(err) }, { status: 502 });
  }
}
