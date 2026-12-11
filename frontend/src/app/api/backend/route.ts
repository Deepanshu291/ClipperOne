import { NextRequest, NextResponse } from "next/server";
import { BACKEND_COOKIE_NAME, DEFAULT_BACKEND_URL, getBackendUrl } from "@/lib/backend";
import { BackendUrlSchema } from "@/lib/schemas";

export async function GET() {
  const url = await getBackendUrl();
  return NextResponse.json({ url, defaultUrl: DEFAULT_BACKEND_URL });
}

export async function POST(req: NextRequest) {
  try {
    const body = await req.json();
    const parsed = BackendUrlSchema.safeParse(body);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: parsed.error.issues[0]?.message || "Invalid backend URL" },
        { status: 400 }
      );
    }
    const cleanUrl = parsed.data.url.replace(/\/+$/, "");
    const res = NextResponse.json({ url: cleanUrl });
    res.cookies.set(BACKEND_COOKIE_NAME, cleanUrl, {
      path: "/",
      httpOnly: false,
      sameSite: "lax",
      maxAge: 60 * 60 * 24 * 30,
    });
    return res;
  } catch (err) {
    return NextResponse.json({ detail: String(err) }, { status: 400 });
  }
}
