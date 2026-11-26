import { cn } from "../../lib/utils";

// the status soft/text pairs of the main app's tokens (ui/css/tokens.css)
const tones: Record<string, string> = {
	neutral: "bg-muted text-foreground",
	success: "bg-success-soft text-success-text",
	danger: "bg-danger-soft text-danger-text",
	warning: "bg-warning-soft text-warning-text",
	info: "bg-info-soft text-info-text",
};

const byStatus: Record<string, string> = {
	done: "success",
	ok: "success",
	approved: "success",
	published: "success",
	edited: "info",
	running: "info",
	waiting: "warning",
	pending: "warning",
	draft: "warning",
	failed: "danger",
	error: "danger",
	rejected: "danger",
	refusal: "danger",
	invalid: "danger",
	high: "danger",
	medium: "warning",
	low: "neutral",
};

export function Badge({
	children,
	tone,
}: {
	children: string;
	tone?: keyof typeof tones;
}) {
	const key = tone ?? byStatus[children] ?? "neutral";
	return (
		<span
			className={cn(
				"inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-semibold whitespace-nowrap before:h-1.5 before:w-1.5 before:rounded-full before:bg-current before:opacity-70",
				tones[key],
			)}
		>
			{children}
		</span>
	);
}
