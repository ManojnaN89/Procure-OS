import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { can, useMe } from "../lib/me";
import { Button } from "./ui/button";
import { ConfirmDialog } from "./ui/dialog";

const PATH = "/api/setup/automation-kill-switch";

/** Whether automation is stopped; only the administrator may read or change it. */
export function useAutomationStopped() {
	const me = useMe();
	const q = useQuery({
		queryKey: ["automation-state"],
		queryFn: () => api<{ kill_switch: boolean }>("/api/setup/automation"),
		enabled: can(me.data, "admin.settings"),
		refetchInterval: 15000,
	});
	return q.data ? q.data.kill_switch : null;
}

/** Sends the stop (at once) or the request to start again (a second administrator approves it). */
export function useSwitch() {
	const queryClient = useQueryClient();
	return async (on: boolean, reason: string) => {
		await api(PATH, {
			method: "PUT",
			json: { on, reason: reason || "Emergency stop from the admin app" },
		});
		await queryClient.invalidateQueries({ queryKey: ["setup-automation"] });
		await queryClient.invalidateQueries({ queryKey: ["automation-state"] });
		await queryClient.invalidateQueries({ queryKey: ["setup-history"] });
		await queryClient.invalidateQueries({ queryKey: ["setup-pending"] });
	};
}

/**
 * The stop and start question, one for every place that has the button. Stopping asks nothing that slows it: what
 * stops is restated, the reason is optional. Starting again is a proposal, so it asks for a reason.
 */
export function SwitchDialog({
	stopped,
	onClose,
}: {
	stopped: boolean;
	onClose: () => void;
}) {
	const send = useSwitch();
	return stopped ? (
		<ConfirmDialog
			title="Ask to start automation again?"
			confirmLabel="Send for approval"
			danger={false}
			reasonRequired
			reasonLabel="Why is it safe to start again"
			onClose={onClose}
			onConfirm={(reason) => send(false, reason)}
			body={
				<p>
					Automation stays stopped until a second administrator approves this.
					People can do everything by hand in the meantime.
				</p>
			}
		/>
	) : (
		<ConfirmDialog
			title="Stop all automation?"
			confirmLabel="Stop automation now"
			onClose={onClose}
			onConfirm={(reason) => send(true, reason)}
			body={
				<>
					<p>
						Everything the platform does by itself stops at its next decision:
						sending quotation requests, issuing orders without a buyer, reading
						documents, chasing suppliers. It takes effect immediately.
					</p>
					<p>
						People can still do everything by hand. Starting automation again
						needs a second administrator.
					</p>
				</>
			}
		/>
	);
}

/** In the header of every page: the state, and the button that changes it. */
export function AutomationControl() {
	const stopped = useAutomationStopped();
	const [open, setOpen] = useState(false);
	if (stopped === null) return null;
	return (
		<>
			<span
				role="status"
				className={`hidden items-center gap-1.5 text-xs font-semibold lg:inline-flex ${stopped ? "text-danger-text" : "text-success-text"}`}
			>
				<span
					aria-hidden="true"
					className={`h-2 w-2 rounded-full ${stopped ? "bg-danger" : "bg-success"}`}
				/>
				{stopped ? "Automation is STOPPED" : "Automation is ON"}
			</span>
			<Button
				variant={stopped ? "outline" : "danger"}
				onClick={() => setOpen(true)}
				aria-label={
					stopped ? "Automation is STOPPED: ask to start it" : "Stop automation"
				}
			>
				{stopped ? (
					"Stopped"
				) : (
					<>
						<span className="sm:hidden">Stop</span>
						<span className="hidden sm:inline">Stop automation</span>
					</>
				)}
			</Button>
			{open ? (
				<SwitchDialog stopped={stopped} onClose={() => setOpen(false)} />
			) : null}
		</>
	);
}
