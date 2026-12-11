import { NextRequest, NextResponse } from "next/server";
import { getBackendUrl } from "@/lib/backend";

export async function DELETE(
  _req: NextRequest,
  { params }: { params: Promise<{ jobId: string; clipN: string }> }
) {
  const { jobId, clipN } = await params;
  const base = await getBackendUrl();
  try {
    const res = await fetch(
      `${base}/jobs/${encodeURIComponent(jobId)}/clips/${encodeURIComponent(clipN)}`,
      { method: "DELETE" }
    );
    const data = await res.json();
    return NextResponse.json(data, { status: res.status });
  } catch (err) {
    return NextResponse.json({ detail: String(err) }, { status: 502 });
  }
}
