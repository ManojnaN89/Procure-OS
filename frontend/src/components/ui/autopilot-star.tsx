import { actorTitle, isAutopilot } from "../../lib/words";

/** The one mark for "done by the system": a small star, never a robot icon (the same star as the main app's). */
export function AutopilotStar() {
	return (
		<span
			role="img"
			aria-label="Autopilot"
			title="Autopilot"
			className="mr-1 text-[0.85em] text-ai-text"
		>
			✦
		</span>
	);
}

/** Who did it: a person's name, or the star and "Autopilot" for the system and its services. */
export function Actor({ by }: { by: string | null | undefined }) {
	if (isAutopilot(by))
		return (
			<span className="font-semibold text-ai-text" title={actorTitle(by)}>
				<AutopilotStar />
				Autopilot
			</span>
		);
	return <span title={actorTitle(by)}>{actorTitle(by)}</span>;
}
