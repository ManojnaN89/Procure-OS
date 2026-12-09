// Backend wording shown to people: plan codes and system names turned into plain words.

/** "D42: a buyer confirms ..." becomes "A buyer confirms ..."; "(D53)" and "Plan default (D37)" lose the code. */
export function plainWords(text: string | null | undefined): string {
	if (!text) return "";
	const out = text
		.replace(/\(Rs\.?\)/g, "(₹)")
		.replace(/\bPlan default\s*\(D-?\d+\)/g, "Standard setting")
		.replace(/\s*\(D-?\d+\)/g, "")
		.replace(/\bD-?\d{2}:\s*/g, "")
		.replace(/\bD-?\d{2}\b/g, "");
	return /^D-?\d+:/.test(text)
		? out.charAt(0).toUpperCase() + out.slice(1)
		: out;
}

/** The system and its services are the Autopilot, the name the main app uses on every screen. */
export function isAutopilot(by: string | null | undefined): boolean {
	return (
		by === "system" ||
		Boolean(by?.startsWith("system:")) ||
		Boolean(by?.startsWith("service:"))
	);
}

/** Who did it, in words: a person's name, "Autopilot" for the system and its services, "Assistant" for an agent. */
export function actorName(by: string | null | undefined): string {
	if (!by) return "-";
	if (isAutopilot(by)) return "Autopilot";
	if (by.startsWith("agent:")) return "Assistant";
	return by;
}

/** The longer note for a hover: which service or agent it was. */
export function actorTitle(by: string | null | undefined): string {
	if (!by) return "-";
	if (by.startsWith("service:"))
		return `Autopilot (${label(by.slice(8))} service)`;
	if (by.startsWith("agent:")) return `Assistant (${label(by.slice(6))})`;
	return actorName(by);
}

/** "price_threshold" becomes "Price threshold". */
export function label(key: string): string {
	const t = key.replace(/[_.]/g, " ").trim();
	return t.charAt(0).toUpperCase() + t.slice(1);
}

/** A stored value as one short line: yes/no, a dash for nothing, lists joined, objects as "Label value" pairs. */
export function valueText(v: unknown): string {
	if (v === null || v === undefined || v === "") return "-";
	if (typeof v === "boolean") return v ? "Yes" : "No";
	if (Array.isArray(v)) return v.length ? v.map(valueText).join(", ") : "none";
	if (typeof v === "object")
		return (
			Object.entries(v as Record<string, unknown>)
				.map(([k, x]) => `${label(k)} ${valueText(x)}`)
				.join(", ") || "none"
		);
	return String(v);
}
