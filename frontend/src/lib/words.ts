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

/** Who did it, in words: the system and its agents are not people. */
export function actorName(by: string | null | undefined): string {
	if (!by) return "-";
	if (by === "system" || by.startsWith("system:")) return "The system";
	if (by.startsWith("agent:"))
		return `Agent ${by.slice(6).replace(/[_:]/g, " ")}`;
	return by;
}
