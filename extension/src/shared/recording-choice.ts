export interface PlatformRecording {
  enabled: boolean;
  start: string;
  choose_recorder?: boolean;
  guest_available?: boolean;
  guest_name?: string;
}

export interface ManagedRecorder {
  attempt: string;
  code: string;
  name: string;
}

export interface GuestStatus {
  role: "guest";
  state: "joining" | "waiting" | "recording" | "saving" | "stopped" | "failed";
  name: string;
  error?: string | null;
}

/** Strip query and fragment, which can carry login or invite information. */
export function telemostRoomUrl(url?: string): string | null {
  if (!url) return null;
  const [clean] = url.split(/[?#]/, 1);
  return clean && /^https:\/\/telemost(?:\.360)?\.yandex\.ru\/(?:j|private-join)\/[0-9]{1,32}\/?$/.test(clean) ? clean : null;
}
