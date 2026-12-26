import type { OrchestraView } from './api';
import { shortPrincipal } from './api';
import { CASALS_BACKEND_LABEL, principalLabels } from './principalLabels';

export { CASALS_BACKEND_LABEL };

/** Map principal → friendly label: the conductor, then canister names, then aliases (marked as aliases, with the
 *  principal's short id): lib/principalLabels.ts. */
export function buildPrincipalLabels(view: OrchestraView | null | undefined): Map<string, string> {
  if (!view) return new Map<string, string>();
  return principalLabels(view.orchestra);
}

export function controllerLabel(
  principal: string,
  labels: Map<string, string>,
): { display: string; title: string } {
  const friendly = labels.get(principal);
  if (friendly) {
    return { display: friendly, title: principal };
  }
  return { display: shortPrincipal(principal), title: principal };
}
