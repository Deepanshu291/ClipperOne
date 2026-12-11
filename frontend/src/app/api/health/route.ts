import { NextResponse } from "next/server";
import { getBackendUrl } from "@/lib/backend";

export async function GET() {
  const base = await getBackendUrl();
  try {
    const res = await fetch(`${base}/health`, { cache: "no-store" });
    const data = await res.json();
    return NextResponse.json({ ...data, backend_url: base, reachable: res.ok }, { status: res.status });
  } catch (err) {
    return NextResponse.json(
      { ok: false, reachable: false, backend_url: base, detail: `Cannot reach Python backend at ${base}: ${String(err)}` },
      { status: 502 }
    );
  }
}
