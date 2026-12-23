/** «Turn off when joining»: two switches kept in the extension's own storage, so the content script reads
 *  them without the background or the daemon (which may be cold or not running). Both are off by default. */

export const DEVICES = ["camera", "mic"] as const;
export type Device = (typeof DEVICES)[number];
export type JoinOff = Record<Device, boolean>;

/** The keys in `storage.local`: one per switch, so two quick changes cannot overwrite each other. */
export const JOIN_OFF_KEYS: Readonly<Record<Device, string>> = { camera: "joinOffCamera", mic: "joinOffMic" };
export const JOIN_OFF_DEFAULT: Readonly<JoinOff> = { camera: false, mic: false };

export async function loadJoinOff(store: { get(keys: string[]): Promise<Record<string, unknown>> }): Promise<JoinOff> {
  const stored = await store.get(Object.values(JOIN_OFF_KEYS));
  return { camera: stored[JOIN_OFF_KEYS.camera] === true, mic: stored[JOIN_OFF_KEYS.mic] === true };
}

export const saveJoinOff = (store: { set(items: Record<string, unknown>): Promise<void> }, device: Device, on: boolean): Promise<void> =>
  store.set({ [JOIN_OFF_KEYS[device]]: on });
