import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { Button } from "../components/ui/button";
import { Card, CardBody, CardHeader } from "../components/ui/card";
import { ConfirmDialog } from "../components/ui/dialog";
import { Table, Td, Th } from "../components/ui/table";
import { api } from "../lib/api";
import { formatDateTime } from "../lib/format";
import { can, useMe } from "../lib/me";
import { type Pending, usePending } from "../lib/pending";

export const select =
	"w-full rounded-md border border-control bg-background px-3 py-1.5 text-sm min-h-9";

/** Every change in the setup needs a reason: one box at the top of the page serves all the buttons below it. */
export type Shared = { reason: string; fail: (message: string) => void };

/** A mutation that sends the shared reason along, refreshes a list and reports an error in the shared place. */
export function useChange(
	shared: Shared,
	key: string,
	call: (reason: string) => Promise<unknown>,
	after?: () => void,
) {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: () => {
			if (!shared.reason.trim())
				throw new Error("Write the reason for the change at the top first.");
			return call(shared.reason.trim());
		},
		onSuccess: () => {
			shared.fail("");
			queryClient.invalidateQueries({ queryKey: [key] });
			queryClient.invalidateQueries({ queryKey: ["setup-history"] });
			queryClient.invalidateQueries({ queryKey: ["setup-pending"] });
			after?.();
		},
		onError: (e: Error) => shared.fail(e.message),
	});
}

export function Section({
	title,
	children,
}: {
	title: string;
	children: ReactNode;
}) {
	return (
		<Card className="mb-4">
			<CardHeader className="font-medium">{title}</CardHeader>
			<CardBody>{children}</CardBody>
		</Card>
	);
}

const words = (key: string) => {
	const t = key.replace(/_/g, " ");
	return t.charAt(0).toUpperCase() + t.slice(1);
};

/** A stored value in words: a single value as it is, nothing as a dash, several fields as "Label: value" lines. */
function shown(value: unknown): ReactNode {
	if (value === null || value === undefined || value === "") return "-";
	if (typeof value === "boolean") return value ? "Yes" : "No";
	if (Array.isArray(value))
		return value.length ? value.map((v) => plain(v)).join(", ") : "-";
	if (typeof value === "object") {
		const entries = Object.entries(value as Record<string, unknown>);
		if (entries.length === 1) return shown(entries[0][1]);
		return (
			<>
				{entries.map(([k, v]) => (
					<div key={k}>
						<span className="text-muted-foreground">{words(k)}:</span>{" "}
						{plain(v)}
					</div>
				))}
			</>
		);
	}
	return String(value);
}

function plain(v: unknown): string {
	if (v === null || v === undefined || v === "") return "-";
	if (typeof v === "boolean") return v ? "yes" : "no";
	if (typeof v === "object")
		return Object.entries(v as Record<string, unknown>)
			.map(([k, x]) => `${words(k)} ${plain(x)}`)
			.join(", ");
	return String(v);
}

type AdminList = {
	people: {
		user_id: number;
		name: string;
		active: boolean;
		roles: { role: string }[];
	}[];
};

/** Changes to the controls wait for a second administrator. Who proposed one cannot approve it, and says why. */
export function PendingChanges() {
	const me = useMe();
	const queryClient = useQueryClient();
	const [error, setError] = useState("");
	const [rejecting, setRejecting] = useState<Pending | null>(null);
	const data = usePending();
	const people = useQuery({
		queryKey: ["setup-people"],
		queryFn: () => api<AdminList>("/api/setup/people"),
		enabled: can(me.data, "admin.users"),
	});
	const others = (people.data?.people ?? [])
		.filter(
			(x) =>
				x.active &&
				x.user_id !== me.data?.user_id &&
				x.roles.some((r) => r.role === "Admin"),
		)
		.map((x) => x.name);
	const decide = useMutation({
		mutationFn: (d: { id: number; approve: boolean; why?: string }) =>
			api<{ execution?: string; result?: { error?: string } }>(
				`/api/admin/proposals/${d.id}/${d.approve ? "approve" : "reject"}`,
				{ method: "POST", json: d.approve ? {} : { reason: d.why ?? "" } },
			),
		onSuccess: (r) => {
			setError(
				r?.execution === "failed"
					? `Approved, but it could not apply: ${r.result?.error ?? ""}`
					: "",
			);
			queryClient.invalidateQueries();
		},
		onError: (e: Error) => setError(e.message),
	});
	const rows = data.data ?? [];
	if (rows.length === 0) return null;
	const approver = others.length
		? others.join(" or ")
		: "another administrator";
	return (
		<Card className="mb-4" id="changes-waiting">
			<CardHeader className="font-medium">
				Changes waiting for a second administrator
			</CardHeader>
			<CardBody className="space-y-3">
				<p className="text-sm text-muted-foreground">
					Every change to rules, policies, automation, roles, limits, who may
					log in or a person's manager needs two people: one proposes it and a
					different administrator approves it. A change not approved within 7
					days expires and nothing is applied.
				</p>
				<Table>
					<thead>
						<tr>
							<Th>Change</Th>
							<Th>Now</Th>
							<Th>Becomes</Th>
							<Th>Reason</Th>
							<Th>Proposed by</Th>
							<Th>Decide</Th>
						</tr>
					</thead>
					<tbody>
						{rows.map((p) => (
							<tr key={p.proposal_id}>
								<Td>
									{p.area.replace(/_/g, " ")}: {p.label ?? p.key}
									{p.problem ? (
										<div className="text-xs text-danger-text">{p.problem}</div>
									) : null}
									{p.expired ? (
										<div className="text-xs text-danger-text">
											Expired unapproved: nothing was applied. Propose it again
											if it is still needed.
										</div>
									) : null}
								</Td>
								<Td>{shown(p.old)}</Td>
								<Td>{shown(p.new)}</Td>
								<Td>{p.reason}</Td>
								<Td>
									{p.by_name}, {formatDateTime(p.at)}
								</Td>
								<Td>
									{p.expired ? (
										<span className="text-xs text-muted-foreground">
											Expired {p.expires_at ? formatDateTime(p.expires_at) : ""}
										</span>
									) : (
										<div className="flex flex-wrap items-center gap-2">
											{p.mine ? (
												<span className="max-w-56 text-xs text-muted-foreground">
													Yours: you proposed this, so {approver} must approve
													it. Two people sign off every control change.
												</span>
											) : (
												<Button
													disabled={decide.isPending}
													onClick={() =>
														decide.mutate({ id: p.proposal_id, approve: true })
													}
												>
													Approve
												</Button>
											)}
											<Button
												variant="outline"
												disabled={decide.isPending}
												onClick={() => setRejecting(p)}
											>
												{p.mine ? "Withdraw" : "Reject"}
											</Button>
										</div>
									)}
								</Td>
							</tr>
						))}
					</tbody>
				</Table>
				{error ? (
					<p role="alert" className="text-sm text-danger-text">
						{error}
					</p>
				) : null}
			</CardBody>
			{rejecting ? (
				<ConfirmDialog
					title={`${rejecting.mine ? "Withdraw" : "Reject"} this change?`}
					confirmLabel={rejecting.mine ? "Withdraw change" : "Reject change"}
					reasonRequired
					reasonLabel={
						rejecting.mine
							? "Why you are withdrawing it"
							: "Why you are rejecting it"
					}
					onClose={() => setRejecting(null)}
					onConfirm={async (why) => {
						await decide.mutateAsync({
							id: rejecting.proposal_id,
							approve: false,
							why,
						});
					}}
					body={
						<p>
							{rejecting.area.replace(/_/g, " ")}:{" "}
							{rejecting.label ?? rejecting.key} will not be applied.{" "}
							{rejecting.by_name} is told.
						</p>
					}
				/>
			) : null}
		</Card>
	);
}

/** A remove button that asks first: what goes, what happens next, and why (a reason, prefilled from the page's box). */
export function RemoveButton({
	name,
	title,
	body,
	shared,
	onRemove,
}: {
	name: string;
	title: string;
	body: string;
	shared: Shared;
	onRemove: (reason: string) => Promise<void>;
}) {
	const [open, setOpen] = useState(false);
	return (
		<>
			<Button
				variant="outline"
				className="min-h-8 px-2 py-0.5 text-xs text-danger-text"
				aria-label={name}
				onClick={() => setOpen(true)}
			>
				Remove
			</Button>
			{open ? (
				<ConfirmDialog
					title={title}
					body={<p>{body}</p>}
					confirmLabel="Remove"
					reasonRequired
					initialReason={shared.reason}
					onClose={() => setOpen(false)}
					onConfirm={async (why) => {
						await onRemove(why);
						shared.fail("");
					}}
				/>
			) : null}
		</>
	);
}
