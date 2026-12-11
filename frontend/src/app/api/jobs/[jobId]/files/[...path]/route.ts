import { NextRequest, NextResponse } from "next/server";
import { getBackendUrl } from "@/lib/backend";

export async function GET(
  req: NextRequest,
  { params }: { params: Promise<{ jobId: string; path: string[] }> }
) {
  const { jobId, path } = await params;
  const base = await getBackendUrl();
  const relPath = path.map((seg) => encodeURIComponent(seg)).join("/");
  const range = req.headers.get("range");
  const headers: Record<string, string> = {};
  if (range) headers["Range"] = range;

  try {
    const res = await fetch(
      `${base}/jobs/${encodeURIComponent(jobId)}/files/${relPath}`,
      { headers, cache: "no-store" }
    );
    const outHeaders = new Headers();
    for (const h of ["content-type", "content-length", "content-range", "accept-ranges", "content-disposition"]) {
      const val = res.headers.get(h);
      if (val) outHeaders.set(h, val);
    }
    return new NextResponse(res.body, {
      status: res.status,
      headers: outHeaders,
    });
  } catch (err) {
    return NextResponse.json({ detail: String(err) }, { status: 502 });
  }
}
