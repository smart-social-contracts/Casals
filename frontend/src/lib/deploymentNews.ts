// A deployment runs in its own tab. When it ends there, the Orchestra tab hears of it and shows the new version.

const CHANNEL = 'casals-deployments';

export function announceDeployment(canisterId: string): void {
  if (typeof BroadcastChannel === 'undefined') return;
  const channel = new BroadcastChannel(CHANNEL);
  channel.postMessage(canisterId);
  channel.close();
}

/** Calls `heard` with the canister id of each deployment that ends in another tab; returns how to stop. */
export function onDeployment(heard: (canisterId: string) => void): () => void {
  if (typeof BroadcastChannel === 'undefined') return () => {};
  const channel = new BroadcastChannel(CHANNEL);
  channel.onmessage = (e) => heard(String(e.data));
  return () => channel.close();
}
