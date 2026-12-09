// Indian number format: 12,34,567.50 with lakh and crore, never floating point arithmetic on money.

const inr = new Intl.NumberFormat("en-IN", {
	style: "currency",
	currency: "INR",
	minimumFractionDigits: 2,
	maximumFractionDigits: 2,
});
const plain = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 3 });

/** ₹1,25,000.00: full rupees with paise, Indian grouping. The one money format of every table. */
export function formatInr(value: string | number | null | undefined): string {
	if (value === null || value === undefined || value === "") return "";
	return inr.format(value as number);
}

export function formatNumber(
	value: string | number | null | undefined,
): string {
	if (value === null || value === undefined || value === "") return "";
	return plain.format(value as number);
}

export function formatDateTime(iso: string | null | undefined): string {
	if (!iso) return "";
	return new Date(iso).toLocaleString("en-IN", {
		day: "2-digit",
		month: "short",
		year: "numeric",
		hour: "2-digit",
		minute: "2-digit",
		timeZone: "Asia/Kolkata",
	});
}
