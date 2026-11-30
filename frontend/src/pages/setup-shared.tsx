import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { Button } from "../components/ui/button";
import { Card, CardBody, CardHeader } from "../components/ui/card";
import { ConfirmDialog } from "../components/ui/dialog";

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
