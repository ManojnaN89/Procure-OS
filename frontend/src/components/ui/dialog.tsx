import {
	type KeyboardEvent,
	type ReactNode,
	useEffect,
	useId,
	useRef,
	useState,
} from "react";
import { Button } from "./button";
import { Field, Input } from "./input";

const FOCUSABLE =
	'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * A modal dialog: focus moves in when it opens, Tab stays inside it, Escape closes it, and focus goes back to
 * whatever opened it.
 */
export function Dialog({
	title,
	children,
	onClose,
	label,
}: {
	title: string;
	children: ReactNode;
	onClose: () => void;
	label?: string;
}) {
	const box = useRef<HTMLDivElement>(null);
	const titleId = useId();
	useEffect(() => {
		const opener = document.activeElement as HTMLElement | null;
		const first = box.current?.querySelector<HTMLElement>("[data-autofocus]");
		(first ?? box.current?.querySelector<HTMLElement>(FOCUSABLE))?.focus();
		return () => opener?.focus();
	}, []);
	function keys(e: KeyboardEvent<HTMLDivElement>) {
		if (e.key === "Escape") {
			e.stopPropagation();
			onClose();
			return;
		}
		if (e.key !== "Tab" || !box.current) return;
		const items = [...box.current.querySelectorAll<HTMLElement>(FOCUSABLE)];
		if (items.length === 0) return;
		const first = items[0];
		const last = items[items.length - 1];
		if (e.shiftKey && document.activeElement === first) {
			e.preventDefault();
			last.focus();
		} else if (!e.shiftKey && document.activeElement === last) {
			e.preventDefault();
			first.focus();
		}
	}
	return (
		// biome-ignore lint/a11y/noStaticElementInteractions: the backdrop only catches a click outside the dialog
		<div
			className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/50 p-3 sm:items-center"
			onMouseDown={(e) => {
				if (e.target === e.currentTarget) onClose();
			}}
			onKeyDown={keys}
		>
			<div
				ref={box}
				role="alertdialog"
				aria-modal="true"
				aria-labelledby={titleId}
				aria-label={label}
				className="my-6 w-full max-w-md rounded-lg border border-border bg-background p-5 shadow-lg"
			>
				<h2 id={titleId} className="text-lg font-semibold">
					{title}
				</h2>
				{children}
			</div>
		</div>
	);
}

/**
 * A question before something that cannot be undone with one click. It says what happens, asks for a reason when the
 * rule needs one, and shows a failure in words without closing.
 */
export function ConfirmDialog({
	title,
	body,
	confirmLabel,
	danger = true,
	reasonLabel = "Reason",
	reasonRequired = false,
	reasonAsk = true,
	initialReason = "",
	onConfirm,
	onClose,
}: {
	title: string;
	body: ReactNode;
	confirmLabel: string;
	danger?: boolean;
	reasonLabel?: string;
	reasonRequired?: boolean;
	reasonAsk?: boolean;
	initialReason?: string;
	onConfirm: (reason: string) => Promise<void>;
	onClose: () => void;
}) {
	const [reason, setReason] = useState(initialReason);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState("");
	async function confirm() {
		if (reasonRequired && !reason.trim()) {
			setError("Write the reason first: it is kept with the change.");
			return;
		}
		setBusy(true);
		try {
			await onConfirm(reason.trim());
			onClose();
		} catch (e) {
			setError((e as Error).message);
		} finally {
			setBusy(false);
		}
	}
	return (
		<Dialog title={title} onClose={onClose}>
			<div className="mt-2 space-y-3 text-sm text-muted-foreground">{body}</div>
			{reasonAsk ? (
				<div className="mt-4">
					<Field
						label={reasonRequired ? reasonLabel : `${reasonLabel} (optional)`}
					>
						<Input
							value={reason}
							onChange={(e) => setReason(e.target.value)}
							aria-required={reasonRequired}
							data-autofocus={reasonRequired ? true : undefined}
						/>
					</Field>
				</div>
			) : null}
			{error ? (
				<p role="alert" className="mt-3 text-sm text-danger-text">
					{error}
				</p>
			) : null}
			<div className="mt-5 flex flex-wrap justify-end gap-2">
				<Button variant="outline" onClick={onClose}>
					Cancel
				</Button>
				<Button
					data-autofocus={reasonRequired ? undefined : true}
					variant={danger ? "danger" : "default"}
					disabled={busy}
					onClick={confirm}
				>
					{confirmLabel}
				</Button>
			</div>
		</Dialog>
	);
}
