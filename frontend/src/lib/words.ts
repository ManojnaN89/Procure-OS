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
	if (by.startsWith("service:")) return `${label(by.slice(8))} service`;
	if (by.startsWith("agent:"))
		return `Agent ${by.slice(6).replace(/[_:]/g, " ")}`;
	return by;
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
