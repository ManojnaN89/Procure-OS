import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import { can, useMe } from "./me";

export type Pending = {
	proposal_id: number;
	area: string;
	key: string;
	label?: string;
	old: unknown;
	new: unknown;
	reason: string;
	by_name: string;
	at: string;
	mine: boolean;
	problem: string | null;
	expired: boolean;
	expires_at: string | null;
};

/** The changes waiting for a second administrator, refreshed every few seconds. */
export function usePending() {
	const me = useMe();
	return useQuery({
		queryKey: ["setup-pending"],
		queryFn: () => api<Pending[]>("/api/setup/pending"),
		enabled: can(me.data, "audit.view"),
		refetchInterval: 5000,
	});
}

/** How many wait for this person to decide, and how many are their own (which another administrator decides). */
export function pendingCounts(rows: Pending[] | undefined) {
	const live = (rows ?? []).filter((p) => !p.expired);
	return {
		forMe: live.filter((p) => !p.mine).length,
		mine: live.filter((p) => p.mine).length,
	};
}
