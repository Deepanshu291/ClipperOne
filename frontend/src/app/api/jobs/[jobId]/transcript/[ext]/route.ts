import { NextRequest, NextResponse } from "next/server";
import { getBackendUrl } from "@/lib/backend";

export async function GET(
  _req: NextRequest,
  { params }: { params: Promise<{ jobId: string; ext: string }> }
) {
  const { jobId, ext } = await params;
  if (ext !== "txt" && ext !== "json") {
    return NextResponse.json({ detail: "Unsupported transcript format" }, { status: 400 });
  }
  const base = await getBackendUrl();
  try {
    const res = await fetch(
      `${base}/jobs/${encodeURIComponent(jobId)}/transcript.${ext}`,
      { cache: "no-store" }
    );
    const outHeaders = new Headers();
    const ct = res.headers.get("content-type");
    if (ct) outHeaders.set("content-type", ct);
    const cd = res.headers.get("content-disposition");
    if (cd) outHeaders.set("content-disposition", cd);
    return new NextResponse(res.body, { status: res.status, headers: outHeaders });
  } catch (err) {
    return NextResponse.json({ detail: String(err) }, { status: 502 });
  }
}
