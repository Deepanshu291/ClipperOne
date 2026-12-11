import { cookies } from "next/headers";

export const DEFAULT_BACKEND_URL =
  process.env.PYTHON_BACKEND_URL?.replace(/\/+$/, "") || "http://127.0.0.1:8000";

export const BACKEND_COOKIE_NAME = "clipper_backend_url";

export async function getBackendUrl(): Promise<string> {
  try {
    const store = await cookies();
    const val = store.get(BACKEND_COOKIE_NAME)?.value?.trim();
    if (val && (val.startsWith("http://") || val.startsWith("https://"))) {
      return val.replace(/\/+$/, "");
    }
  } catch {
    // cookies() unavailable outside request context
  }
  return DEFAULT_BACKEND_URL;
}

export async function fetchBackendJson<T>(
  path: string,
  init?: RequestInit
): Promise<T | null> {
  const base = await getBackendUrl();
  try {
    const res = await fetch(`${base}${path}`, {
      ...init,
      cache: "no-store",
    });
    if (!res.ok) return null;
    return (await res.json()) as T;
  } catch {
    return null;
  }
}
